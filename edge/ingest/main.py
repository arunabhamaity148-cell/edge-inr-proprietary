"""EDGE Ingest Service Main Entry Point (Process P1/P2)."""

from __future__ import annotations

import asyncio
import gc
import time

try:
    import uvloop
    uvloop.install()
except (ImportError, RuntimeError, AttributeError) as exc:
    _ = exc  # Fallback to standard asyncio on Windows

from edge.bus.nats_client import AsyncNatsBus
from edge.bus.schemas import (
    Bar,
    DepthEvent,
    FundingEvent,
    Heartbeat,
    LiquidationEvent,
    MarkPriceEvent,
    OpenInterestEvent,
    Tick,
)
from edge.bus.subjects import (
    SUBJECT_HEALTH_BEAT,
    SUBJECT_V2_FUNDING_PREFIX,
    SUBJECT_V2_LIQ_PREFIX,
    SUBJECT_V2_MARK_PREFIX,
    SUBJECT_V2_OI_PREFIX,
    SUBJECT_V2_TICK_PREFIX,
)
from edge.common.instruments import InstrumentRegistry
from edge.common.logger import MemoryBreaker, get_rss_kb, setup_logger
from edge.config import load_config
from edge.ingest.binance import BinanceFeed
from edge.ingest.coindcx import CoinDCXFeed
from edge.store.parquet_writer import ParquetDailyWriter

logger = setup_logger("edge.ingest")


def _norm_sym(sym: str, venue: str | None = None) -> str:
    """Canonicalize symbol using InstrumentRegistry SSOT."""
    return InstrumentRegistry.to_canonical(sym, venue=venue).lower()


async def main() -> None:
    logger.info("[INGEST] Starting Ingest Service (Institutional Pipeline)...")
    gc.set_threshold(1000, 12, 12)

    cfg = load_config()
    bus = AsyncNatsBus(url=cfg.nats.url, env=cfg.env)
    await bus.connect()

    parquet_writer = ParquetDailyWriter()
    breaker_p1 = MemoryBreaker(memory_max_mb=180, proc_name="P1:ingest.binance")
    breaker_p2 = MemoryBreaker(memory_max_mb=180, proc_name="P2:ingest.coindcx")

    last_event_ts = time.time()
    last_binance_ts = time.time()
    last_coindcx_ts = time.time()

    async def heartbeat_loop() -> None:
        logger.info("[INGEST] Heartbeat loop started (proc=P1:ingest.binance, P2:ingest.coindcx).")
        while True:
            breaker_p1.check_or_exit()
            breaker_p2.check_or_exit()
            try:
                parquet_writer.flush_all()
                now_ms = int(time.time() * 1000)
                rss = get_rss_kb()

                # P1: Binance Ingest Feed
                hb_binance = Heartbeat(
                    proc="P1:ingest.binance",
                    ts=now_ms,
                    rss_kb=rss,
                    lag_ms=max(0, int((time.time() - last_binance_ts) * 1000)),
                    last_bar_ts=int(last_binance_ts * 1000),
                    status="OK",
                )
                await asyncio.wait_for(bus.publish(SUBJECT_HEALTH_BEAT, hb_binance), timeout=3.0)

                # P2: CoinDCX Ingest Feed
                hb_coindcx = Heartbeat(
                    proc="P2:ingest.coindcx",
                    ts=now_ms,
                    rss_kb=rss,
                    lag_ms=max(0, int((time.time() - last_coindcx_ts) * 1000)),
                    last_bar_ts=int(last_coindcx_ts * 1000),
                    status="OK",
                )
                await asyncio.wait_for(bus.publish(SUBJECT_HEALTH_BEAT, hb_coindcx), timeout=3.0)

                # Generic proc="ingest" for legacy consumers
                hb_generic = Heartbeat(
                    proc="ingest",
                    ts=now_ms,
                    rss_kb=rss,
                    lag_ms=max(0, int((time.time() - last_event_ts) * 1000)),
                    last_bar_ts=int(last_event_ts * 1000),
                    status="OK",
                )
                await asyncio.wait_for(bus.publish(SUBJECT_HEALTH_BEAT, hb_generic), timeout=3.0)

                await asyncio.sleep(30.0)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"[INGEST] Heartbeat emission error: {e}")
                await asyncio.sleep(5.0)

    hb_task = asyncio.create_task(heartbeat_loop())

    _last_pub_err_log: dict[str, float] = {}

    def _log_pub_error(channel: str, subject: str, exc: Exception, interval_s: float = 10.0) -> None:
        """P2-9: Rate-limited warning for NATS transport drops instead of swallowed debug logs."""
        now = time.time()
        if now - _last_pub_err_log.get(channel, 0.0) >= interval_s:
            _last_pub_err_log[channel] = now
            logger.warning(f"[INGEST] Failed to publish {channel} on {subject}: {exc}")

    _last_funding_pub: dict[str, tuple[float, float]] = {}

    async def on_bar(bar: Bar) -> None:
        nonlocal last_event_ts, last_binance_ts, last_coindcx_ts
        last_event_ts = time.time()
        if bar.venue == "binance":
            last_binance_ts = last_event_ts
        elif bar.venue == "coindcx":
            last_coindcx_ts = last_event_ts

        # P1-42: Historical bar persistence via ParquetDailyWriter
        if bar.is_closed:
            try:
                parquet_writer.write_bar(
                    venue=bar.venue,
                    symbol=bar.symbol,
                    ts_utc_ms=bar.open_ts,
                    open_=bar.open,
                    high=bar.high,
                    low=bar.low,
                    close=bar.close,
                    volume=bar.volume,
                    stale=bar.stale,
                    timeframe=bar.timeframe,
                )
            except Exception as exc:
                logger.debug(f"[INGEST] Parquet write error: {exc}")

        if not bar.is_closed:
            return

        norm = _norm_sym(bar.symbol, venue=bar.venue)
        # R3 & P1-41 (P0-02): Single canonical v2 stream; remove duplicate edge.bar stream
        v2_subject = f"v2.bar.{bar.venue}.{norm}.{bar.timeframe}"
        try:
            await bus.publish(v2_subject, bar)
        except Exception as exc:
            _log_pub_error("bar", v2_subject, exc)

    async def on_tick(tick: Tick) -> None:
        nonlocal last_event_ts, last_binance_ts, last_coindcx_ts
        last_event_ts = time.time()
        if tick.venue == "binance":
            last_binance_ts = last_event_ts
        elif tick.venue == "coindcx":
            last_coindcx_ts = last_event_ts
        norm = _norm_sym(tick.symbol, venue=tick.venue)
        v2_subject = f"{SUBJECT_V2_TICK_PREFIX}{tick.venue}.{norm}"
        try:
            await bus.publish(v2_subject, tick)
        except Exception as exc:
            _log_pub_error("tick", v2_subject, exc)

    async def on_mark(mark: MarkPriceEvent) -> None:
        nonlocal last_event_ts, last_binance_ts
        last_event_ts = time.time()
        last_binance_ts = last_event_ts
        norm = _norm_sym(mark.symbol, venue=mark.venue)
        subject = f"{SUBJECT_V2_MARK_PREFIX}{mark.venue}.{norm}"
        try:
            await bus.publish(subject, mark)
        except Exception as exc:
            _log_pub_error("mark", subject, exc)

    async def on_depth(depth: DepthEvent) -> None:
        nonlocal last_event_ts, last_binance_ts, last_coindcx_ts
        last_event_ts = time.time()
        if depth.venue == "binance":
            last_binance_ts = last_event_ts
        elif depth.venue == "coindcx":
            last_coindcx_ts = last_event_ts
        norm = _norm_sym(depth.sym, venue=depth.venue)
        subject = f"v2.depth.{depth.venue}.{norm}"
        try:
            await bus.publish(subject, depth)
        except Exception as exc:
            _log_pub_error("depth", subject, exc)

    async def on_funding(fund: FundingEvent) -> None:
        nonlocal last_event_ts, last_binance_ts
        last_event_ts = time.time()
        last_binance_ts = last_event_ts
        norm = _norm_sym(fund.symbol, venue=fund.venue)
        key = f"{fund.venue}:{norm}"
        now = time.time()
        last_ts, last_rate = _last_funding_pub.get(key, (0.0, -999.0))
        # P2-10: Throttle funding JetStream publishes to once per 60s or on material rate change (> 1e-6)
        if (now - last_ts < 60.0) and abs(fund.funding_rate - last_rate) <= 1e-6:
            return
        _last_funding_pub[key] = (now, fund.funding_rate)

        subject = f"{SUBJECT_V2_FUNDING_PREFIX}{fund.venue}.{norm}"
        try:
            await bus.publish(subject, fund)
        except Exception as exc:
            _log_pub_error("funding", subject, exc)

    async def on_liq(liq: LiquidationEvent) -> None:
        nonlocal last_event_ts, last_binance_ts
        last_event_ts = time.time()
        last_binance_ts = last_event_ts
        norm = _norm_sym(liq.symbol, venue=liq.venue)
        subject = f"{SUBJECT_V2_LIQ_PREFIX}{liq.venue}.{norm}"
        try:
            await bus.publish(subject, liq)
        except Exception as exc:
            _log_pub_error("liq", subject, exc)

    async def on_oi(oi: OpenInterestEvent) -> None:
        nonlocal last_event_ts, last_binance_ts
        last_event_ts = time.time()
        last_binance_ts = last_event_ts
        norm = _norm_sym(oi.symbol, venue=oi.venue)
        subject = f"{SUBJECT_V2_OI_PREFIX}{oi.venue}.{norm}"
        try:
            await bus.publish(subject, oi)
        except Exception as exc:
            _log_pub_error("oi", subject, exc)

    binance_symbols = cfg.binance.symbols if hasattr(cfg.binance, "symbols") and cfg.binance.symbols else ["BTCUSDT", "ETHUSDT"]
    binance_feed = BinanceFeed(
        symbols=binance_symbols,
        timeframes=cfg.binance.timeframes,
        on_bar_cb=on_bar,
        on_tick_cb=on_tick,
        on_mark_cb=on_mark,
        on_funding_cb=on_funding,
        on_liq_cb=on_liq,
        on_oi_cb=on_oi,
        on_depth_cb=on_depth,
        mock_mode=(cfg.env == "test"),
    )

    coindcx_pairs = cfg.coindcx.pairs if hasattr(cfg.coindcx, "pairs") and cfg.coindcx.pairs else ["BTCINR", "USDTINR"]
    coindcx_feed = CoinDCXFeed(
        pairs=coindcx_pairs,
        on_bar_cb=on_bar,
        on_tick_cb=on_tick,
        on_depth_cb=on_depth,
        mock_mode=(cfg.env == "test"),
        rate_limit_hz=getattr(cfg.coindcx, "rate_limit_hz", 1.0),
    )

    try:
        await asyncio.gather(
            binance_feed.run(),
            coindcx_feed.run(),
        )
    except asyncio.CancelledError:
        logger.info("[INGEST] Service shutdown requested.")
    finally:
        hb_task.cancel()
        binance_feed.stop()
        coindcx_feed.stop()
        parquet_writer.close()
        await coindcx_feed.close()
        await bus.close()


if __name__ == "__main__":
    asyncio.run(main())
