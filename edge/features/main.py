"""EDGE Features & Regime Service Main Entry Point (Process P3).

Blueprint §1.4, §2 & Institutional Upgrade:
- Subscribes to closed bar streams (v2.bar.> and edge.bar.>).
- Maintains pre-allocated NumPy ring buffers per symbol/timeframe (O(1) zero-allocation).
- Strictly closed-bar calculation for ATR, RVOL, RSI, EMA50, EMA200.
- Classifies market dynamics deterministically via RegimeClassifier (TREND_UP, TREND_DOWN, CHOP).
- Publishes FeatureEvent to v2.feature.<venue>.<symbol>.
- Zero pandas, zero polars on hot stream path.
"""

from __future__ import annotations

import asyncio
import gc
import math
import time
from collections import deque

import numpy as np

from edge.common.loop import setup_event_loop

setup_event_loop()

from edge.bus.nats_client import AsyncNatsBus
from edge.bus.schemas import Bar, FeatureEvent, Heartbeat, decode
from edge.bus.subjects import SUBJECT_HEALTH_BEAT, SUBJECT_V2_FEATURE_PREFIX
from edge.common.instruments import InstrumentRegistry
from edge.common.health_status import status_from_lag
from edge.common.logger import MemoryBreaker, get_rss_kb, setup_logger
from edge.config import load_config
from edge.features.indicators import atr, ema, rsi, rvol
from edge.features.regime import RegimeClassifier, RegimeState
from edge.ingest.backfill import bootstrap_klines
from edge.store.ring import Ring

logger = setup_logger("edge.features")


def _norm_sym(sym: str, venue: str | None = None) -> str:
    return InstrumentRegistry.to_canonical(sym, venue=venue).lower()


def _format_indicator_precision(val: float, ref_price: float) -> float:
    """Preserve sub-$1 precision for ATR and EMAs (avoid 4-decimal truncation for DOGE/XRP/ADA)."""
    if ref_price < 1.0:
        return round(val, 8)
    elif ref_price < 10.0:
        return round(val, 6)
    return round(val, 4)


class FeaturesService:
    """Real-time feature calculation engine with pre-allocated NumPy ring buffers."""

    def __init__(self, bus: AsyncNatsBus):
        self.bus = bus
        # Dictionary of ring buffers: key -> Ring(cols=6, cap=500)
        # Columns: [open_ts, open, high, low, close, volume]
        self._rings: dict[str, Ring] = {}
        # Keep closes & rolling RVOL for regime classification (P1-16 O(1) rolling history)
        self._regime_states: dict[str, RegimeState] = {}
        self._rvol_history: dict[str, deque[float]] = {}
        self._last_event_ts = time.time()

        # Startup bootstrap & live WS seam buffer
        self._bootstrapping: bool = False
        self._pending_live_bars: deque[Bar] = deque(maxlen=2000)
        self._last_backfilled_close_ts: dict[tuple[str, str, str], int] = {}

    def _get_ring(self, key: str) -> Ring:
        if key not in self._rings:
            self._rings[key] = Ring(cols=6, cap=500)
        return self._rings[key]

    def _compute_feature_event(self, bar: Bar, norm_sym: str) -> FeatureEvent | None:
        """Compute technical features and resolve 4H master regime from current ring buffer."""
        key = f"{bar.venue}:{norm_sym}:{bar.timeframe}"
        ring = self._get_ring(key)
        tail = ring.tail(ring.n)
        if len(tail) < 2:
            return None

        highs = tail[:, 2]
        lows = tail[:, 3]
        closes = tail[:, 4]
        volumes = tail[:, 5]

        warmup_ready = len(tail) >= 21

        # 1. ATR (14)
        atr_series = atr(highs, lows, closes, 14)
        atr_val = float(atr_series[-1]) if len(atr_series) > 0 else 0.0

        # 2. RVOL (20)
        rvol_val = float(rvol(volumes, 20))

        # 3. RSI (14)
        rsi_series = rsi(closes, 14)
        rsi_val = float(rsi_series[-1]) if len(rsi_series) > 0 else 50.0

        # 4. EMAs
        ema50_series = ema(closes, 50)
        ema50_val = float(ema50_series[-1]) if len(ema50_series) > 0 else bar.close

        ema200_series = ema(closes, 200)
        ema200_val = float(ema200_series[-1]) if len(ema200_series) > 0 else ema50_val

        # 5. Regime Classification (P1-16 O(1) rolling history, 4H master regime propagation)
        regime_key_tf = f"{bar.venue}:{norm_sym}:{bar.timeframe}"
        if bar.timeframe == "4h":
            regime = self._regime_states.get(regime_key_tf)
            if regime is None:
                rvol_hist = np.array(self._rvol_history.get(key, []), dtype=np.float32)
                regime = RegimeClassifier.classify(closes, rvol_hist)
                self._regime_states[regime_key_tf] = regime
            if not getattr(regime, "is_ready", True):
                return None
        elif bar.timeframe == "1h":
            regime_4h = self._regime_states.get(f"{bar.venue}:{norm_sym}:4h")
            if regime_4h is not None and getattr(regime_4h, "is_ready", True):
                regime = regime_4h
            else:
                regime = self._regime_states.get(regime_key_tf)
                if regime is None:
                    rvol_hist = np.array(self._rvol_history.get(key, []), dtype=np.float32)
                    regime = RegimeClassifier.classify(closes, rvol_hist)
                    self._regime_states[regime_key_tf] = regime
        else:
            # Fallback: check 4h regime first (only when ready), then 1h, then default CHOP
            regime_4h = self._regime_states.get(f"{bar.venue}:{norm_sym}:4h")
            regime_1h = self._regime_states.get(f"{bar.venue}:{norm_sym}:1h")
            regime = (
                (regime_4h if (regime_4h is not None and getattr(regime_4h, "is_ready", True)) else None)
                or (regime_1h if (regime_1h is not None and getattr(regime_1h, "is_ready", True)) else None)
                or RegimeState(
                    trend="CHOP" if ema50_val == ema200_val else ("TREND_UP" if ema50_val > ema200_val else "TREND_DOWN"),
                    vol="VOL_MED",
                    ema50=ema50_val,
                    ema200=ema200_val,
                    slope=0.0,
                    rvol_percentile=0.5,
                )
            )

        if not (
            math.isfinite(bar.close)
            and bar.close > 0.0
            and math.isfinite(atr_val)
            and math.isfinite(rvol_val)
            and math.isfinite(rsi_val)
            and math.isfinite(ema50_val)
            and math.isfinite(ema200_val)
        ):
            return None

        px_ref = bar.close if bar.close > 0 else 100.0
        return FeatureEvent(
            venue=bar.venue,
            symbol=bar.symbol,
            timeframe=bar.timeframe,
            ts=int(time.time() * 1000),
            close=bar.close,
            atr_14=_format_indicator_precision(atr_val, px_ref),
            rvol_20=round(rvol_val, 2),
            rsi_14=round(rsi_val, 2),
            ema_50=_format_indicator_precision(ema50_val, px_ref),
            ema_200=_format_indicator_precision(ema200_val, px_ref),
            trend_state=regime.trend,
            vol_state=regime.vol,
            is_ready=warmup_ready and atr_val > 0.0,
        )

    async def _publish_feature_event(self, feat: FeatureEvent, norm_sym: str) -> None:
        """Publish FeatureEvent strictly to the per-timeframe subject (P1-14 deduplication)."""
        subject_tf = f"{SUBJECT_V2_FEATURE_PREFIX}{feat.venue}.{norm_sym}.{feat.timeframe}"
        await self.bus.publish(subject_tf, feat)
        logger.debug(
            f"[FEATURES] Published {subject_tf}: "
            f"close={feat.close} atr={feat.atr_14:.2f} rvol={feat.rvol_20:.2f} trend={feat.trend_state}"
        )

    async def process_bar(self, bar: Bar, publish: bool = True) -> FeatureEvent | None:
        """Push closed bar into ring, roll indicators/regime, and conditionally publish."""
        norm_sym = _norm_sym(bar.symbol, venue=bar.venue)
        key = f"{bar.venue}:{norm_sym}:{bar.timeframe}"
        ring = self._get_ring(key)

        # Push bar with int64 timestamp tracking, deduplication, and stale rejection (P1-41)
        if not ring.push_bar(bar):
            return None

        tail = ring.tail(ring.n)
        if len(tail) < 2:
            return None

        # Update RVOL history
        volumes = tail[:, 5]
        rvol_val = float(rvol(volumes, 20))
        if key not in self._rvol_history:
            self._rvol_history[key] = deque(maxlen=200)
        self._rvol_history[key].append(rvol_val)

        # Update Regime states
        closes = tail[:, 4]
        regime_key_tf = f"{bar.venue}:{norm_sym}:{bar.timeframe}"
        if bar.timeframe in ("4h", "1h"):
            rvol_hist = np.array(self._rvol_history[key], dtype=np.float32)
            self._regime_states[regime_key_tf] = RegimeClassifier.classify(closes, rvol_hist)

        feat = self._compute_feature_event(bar, norm_sym)
        if feat and publish:
            await self._publish_feature_event(feat, norm_sym)
        return feat

    async def on_bar_msg(self, raw_bytes: bytes) -> None:
        """Process incoming Bar, buffering if bootstrapping, else computing features."""
        try:
            bar = decode(raw_bytes, Bar)
            self._last_event_ts = time.time()

            if not bar.is_closed:
                return

            if self._bootstrapping:
                self._pending_live_bars.append(bar)
                return

            await self.process_bar(bar, publish=True)

        except Exception as exc:
            logger.error(f"[FEATURES] Error calculating features: {exc}", exc_info=True)

    async def bootstrap_and_replay(
        self,
        symbols: list[str],
        timeframes: list[str] | None = None,
        base_url: str = "https://fapi.binance.com",
        env: str = "paper",
        force_fetch: bool = False,
    ) -> None:
        """Fetch 5-TF REST klines, silently replay into rings, publish latest snapshots, and drain seam."""
        self._bootstrapping = True
        try:
            backfilled = await bootstrap_klines(
                symbols=symbols,
                timeframes=timeframes,
                base_url=base_url,
                env=env,
                force_fetch=force_fetch,
            )

            # Replay 4h bars first so macro regime is established before lower TFs
            sorted_keys = sorted(
                backfilled.keys(),
                key=lambda k: (0 if k[1] == "4h" else (1 if k[1] == "1h" else 2), k[0]),
            )

            latest_bars: dict[tuple[str, str, str], Bar] = {}

            for (sym, tf) in sorted_keys:
                bars = backfilled[(sym, tf)]
                for bar in bars:
                    norm = _norm_sym(bar.symbol, venue=bar.venue)
                    seam_key = (bar.venue, norm, bar.timeframe)
                    self._last_backfilled_close_ts[seam_key] = max(
                        self._last_backfilled_close_ts.get(seam_key, 0),
                        bar.close_ts,
                    )
                    await self.process_bar(bar, publish=False)
                    latest_bars[seam_key] = bar

            # After replay, publish ONE fresh FeatureSnapshot per (symbol, timeframe)
            for _seam_key, bar in latest_bars.items():
                norm = _norm_sym(bar.symbol, venue=bar.venue)
                feat = self._compute_feature_event(bar, norm)
                if feat:
                    await self._publish_feature_event(feat, norm)

            # Drain seam buffer strictly for bars newer than last backfilled close_ts
            drained_count = 0
            for bar in self._pending_live_bars:
                norm = _norm_sym(bar.symbol, venue=bar.venue)
                seam_key = (bar.venue, norm, bar.timeframe)
                last_ts = self._last_backfilled_close_ts.get(seam_key, 0)
                if bar.close_ts > last_ts:
                    await self.process_bar(bar, publish=True)
                    drained_count += 1

            logger.info(
                f"[FEATURES] Seam buffer drained: {drained_count} bars processed, "
                f"{len(self._pending_live_bars) - drained_count} stale/duplicate bars dropped."
            )
        finally:
            self._pending_live_bars.clear()
            self._bootstrapping = False


async def main() -> None:
    logger.info("[FEATURES] Starting Features & Regime Service...")
    gc.set_threshold(1000, 12, 12)

    cfg = load_config()
    bus = AsyncNatsBus(url=cfg.nats.url, env=cfg.env)
    await bus.connect()

    svc = FeaturesService(bus)

    breaker = MemoryBreaker(memory_max_mb=150, proc_name="P3:features")

    async def heartbeat_loop() -> None:
        logger.info("[FEATURES] Heartbeat loop started (proc=P3:features).")
        while True:
            breaker.check_or_exit()
            try:
                now_ms = int(time.time() * 1000)
                rss = get_rss_kb()
                lag = max(0, int((time.time() - svc._last_event_ts) * 1000))
                last_bar = int(svc._last_event_ts * 1000)

                hb_status = status_from_lag(lag, 120_000)
                hb_p3 = Heartbeat(
                    proc="P3:features",
                    ts=now_ms,
                    rss_kb=rss,
                    lag_ms=lag,
                    last_bar_ts=last_bar,
                    status=hb_status,
                )
                await asyncio.wait_for(bus.publish(SUBJECT_HEALTH_BEAT, hb_p3), timeout=3.0)

                hb_legacy = Heartbeat(
                    proc="features",
                    ts=now_ms,
                    rss_kb=rss,
                    lag_ms=lag,
                    last_bar_ts=last_bar,
                    status=hb_status,
                )
                await asyncio.wait_for(bus.publish(SUBJECT_HEALTH_BEAT, hb_legacy), timeout=3.0)

                await asyncio.sleep(30.0)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"[FEATURES] Heartbeat emission error: {e}")
                await asyncio.sleep(5.0)

    hb_task = asyncio.create_task(heartbeat_loop())

    # 1. Subscribe to canonical closed bars FIRST with seam buffer active
    svc._bootstrapping = True
    await bus.subscribe("v2.bar.>", svc.on_bar_msg)
    logger.info("[FEATURES] Subscribed to v2.bar.> (buffering incoming live bars)")

    # 2. Run 5-TF REST bootstrap, silent replay, single snapshot emission, and seam drainage
    binance_symbols = (
        cfg.binance.symbols
        if (hasattr(cfg.binance, "symbols") and cfg.binance.symbols)
        else ["BTCUSDT", "ETHUSDT"]
    )
    await svc.bootstrap_and_replay(
        symbols=binance_symbols,
        timeframes=cfg.binance.timeframes,
        base_url=cfg.binance.fapi_url,
        env=cfg.env,
    )
    logger.info("[FEATURES] Bootstrap and seam sync complete. Live mode active.")

    try:
        while True:
            await asyncio.sleep(60.0)
    except asyncio.CancelledError:
        logger.info("[FEATURES] Service shutdown requested.")
    finally:
        hb_task.cancel()
        await bus.close()


if __name__ == "__main__":
    asyncio.run(main())
