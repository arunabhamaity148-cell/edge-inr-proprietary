"""EDGE Ingest Service Main Entry Point (Process P1/P2)."""

from __future__ import annotations

import asyncio
import gc
import time

from edge.common.loop import setup_event_loop

setup_event_loop()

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
    logger.info("[INGEST] Parquet base dir=%s", parquet_writer.base_dir)
    try:
        parquet_writer.base_dir.mkdir(parents=True, exist_ok=True)
        probe = parquet_writer.base_dir / ".write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        parquet_writer._writes_disabled = True
        parquet_writer._warn_write_failure(exc)
        logger.error("[INGEST] Parquet dir is not writable: %s (%s). Ingest continues without parquet.", parquet_writer.base_dir, exc)
    breaker_p1 = MemoryBreaker(memory_max_mb=180, proc_name="P1:ingest.binance")
    breaker_p2 = MemoryBreaker(memory_max_mb=180, proc_name="P2:ingest.coindcx")

    last_event_ts = time.time()
    last_binance_ts = time.time()
    last_coindcx_ts = time.time()
    binance_ticks_since_hb = 0
    coindcx_ticks_since_hb = 0
    last_hb_sample_ts = time.time()
    last_parquet_flush_ts = time.time()
    first_hb_sent = False
    parquet_flush_interval_s = 300.0  # Flush every 5 minutes or >= 200 buffered rows
    parquet_flush_row_threshold = 200

    async def heartbeat_loop() -> None:
        nonlocal binance_ticks_since_hb, coindcx_ticks_since_hb, last_hb_sample_ts, last_parquet_flush_ts, first_hb_sent
        logger.info("[INGEST] Heartbeat loop started (proc=P1:ingest.binance, P2:ingest.coindcx).")
        while True:
            breaker_p1.check_or_exit()
            breaker_p2.check_or_exit()
            try:
                now_s = time.time()
                if (
                    (now_s - last_parquet_flush_ts) >= parquet_flush_interval_s
                    or parquet_writer.pending_rows_count() >= parquet_flush_row_threshold
                ):
                    try:
                        await asyncio.to_thread(parquet_writer.flush_all)
                        last_parquet_flush_ts = now_s
                    except Exception as flush_err:
                        logger.error(f"[INGEST] Parquet flush_all failed (heartbeats continuing): {flush_err}", exc_info=True)
                now_ms = int(now_s * 1000)
                dt = max(0.001, now_s - last_hb_sample_ts)
                binance_tick_rate = round(binance_ticks_since_hb / dt, 1)
                coindcx_tick_rate = round(coindcx_ticks_since_hb / dt, 1)
                binance_ticks_since_hb = 0
                coindcx_ticks_since_hb = 0
                last_hb_sample_ts = now_s
                rss = get_rss_kb()

                # P1: Binance Ingest Feed
                binance_lag_ms = max(0, int((now_s - last_binance_ts) * 1000))
                coindcx_lag_ms = max(0, int((now_s - last_coindcx_ts) * 1000))
                stale_ms = int(float(getattr(cfg.binance, "stale_timeout_s", 60.0) or 60.0) * 1000)
                hb_binance = Heartbeat(
                    proc="P1:ingest.binance",
                    ts=now_ms,
                    rss_kb=rss,
                    lag_ms=binance_lag_ms,
                    last_bar_ts=int(last_binance_ts * 1000),
                    status="OK" if binance_lag_ms <= stale_ms else "DEGRADED",
                    tick_rate=binance_tick_rate,
                )
                await asyncio.wait_for(bus.publish(SUBJECT_HEALTH_BEAT, hb_binance), timeout=3.0)

                # P2: CoinDCX Ingest Feed
                hb_coindcx = Heartbeat(
                    proc="P2:ingest.coindcx",
                    ts=now_ms,
                    rss_kb=rss,
                    lag_ms=coindcx_lag_ms,
                    last_bar_ts=int(last_coindcx_ts * 1000),
                    status="OK" if coindcx_lag_ms <= stale_ms else "DEGRADED",
                    tick_rate=coindcx_tick_rate,
                )
                await asyncio.wait_for(bus.publish(SUBJECT_HEALTH_BEAT, hb_coindcx), timeout=3.0)

                # Generic proc="ingest" for legacy consumers (tick_rate=0.0 avoids double-counting P1)
                hb_generic = Heartbeat(
                    proc="ingest",
                    ts=now_ms,
                    rss_kb=rss,
                    lag_ms=max(0, int((now_s - last_event_ts) * 1000)),
                    last_bar_ts=int(last_event_ts * 1000),
                    status="OK" if max(binance_lag_ms, coindcx_lag_ms) <= stale_ms else "DEGRADED",
                    tick_rate=0.0,
                )
                await asyncio.wait_for(bus.publish(SUBJECT_HEALTH_BEAT, hb_generic), timeout=3.0)

                sleep_s = 5.0 if not first_hb_sent else 15.0
                first_hb_sent = True
                await asyncio.sleep(sleep_s)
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

        # P1-42: Historical bar persistence via ParquetDailyWriter off the event loop
        if bar.is_closed:
            try:
                await asyncio.to_thread(
                    parquet_writer.write_bar,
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
                logger.warning(f"[INGEST] Parquet write error: {exc}")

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
        nonlocal binance_ticks_since_hb, coindcx_ticks_since_hb
        last_event_ts = time.time()
        if tick.venue == "binance":
            last_binance_ts = last_event_ts
            binance_ticks_since_hb += 1
        elif tick.venue == "coindcx":
            last_coindcx_ts = last_event_ts
            coindcx_ticks_since_hb += 1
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

    india_task = None
    india_poller = None
    edges = getattr(cfg, "edges_2027", None)
    s8_on = bool(getattr(edges, "s8_funding_oi_enabled", False)) if edges is not None else False
    s9_on = bool(getattr(edges, "s9_inr_flow_enabled", False)) if edges is not None else False
    if (s8_on or s9_on) and cfg.env != "test":
        from edge.ingest.india_public import IndiaPublicPoller

        async def _india_publish(subject: str, event: object) -> None:
            await bus.publish(subject, event)

        india_poller = IndiaPublicPoller(
            symbols=list(binance_symbols),
            publish=_india_publish,
            s8_enabled=s8_on,
            s9_enabled=s9_on,
        )
        india_task = asyncio.create_task(india_poller.run())
        logger.info("[INGEST] India public poller started s8=%s s9=%s", s8_on, s9_on)

    try:
        feed_results = await asyncio.gather(
            binance_feed.run(),
            coindcx_feed.run(),
            return_exceptions=True,
        )
        for feed_name, res in zip(("binance_feed", "coindcx_feed"), feed_results, strict=False):
            if isinstance(res, Exception) and not isinstance(res, asyncio.CancelledError):
                logger.error(f"[INGEST] Feed {feed_name} exited with exception: {res}", exc_info=res)
    except asyncio.CancelledError:
        logger.info("[INGEST] Service shutdown requested.")
    finally:
        hb_task.cancel()
        try:
            await asyncio.wait_for(hb_task, timeout=1.0)
        except (TimeoutError, asyncio.CancelledError) as exc:
            _ = exc
        if india_poller is not None:
            india_poller.stop()
        if india_task is not None and not india_task.done():
            india_task.cancel()
        binance_feed.stop()
        coindcx_feed.stop()
        parquet_writer.close()
        await coindcx_feed.close()
        await bus.close()


if __name__ == "__main__":
    asyncio.run(main())
