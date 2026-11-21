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
import time

import numpy as np

try:
    import uvloop
    uvloop.install()
except (ImportError, RuntimeError, AttributeError) as exc:
    _ = exc  # Fallback to standard asyncio on Windows

from edge.bus.nats_client import AsyncNatsBus
from edge.bus.schemas import Bar, FeatureEvent, Heartbeat, decode
from edge.bus.subjects import SUBJECT_HEALTH_BEAT, SUBJECT_V2_FEATURE_PREFIX
from edge.common.instruments import InstrumentRegistry
from edge.common.logger import MemoryBreaker, get_rss_kb, setup_logger
from edge.config import load_config
from edge.features.indicators import atr, ema, rsi, rvol
from edge.features.regime import RegimeClassifier, RegimeState
from edge.store.ring import Ring

logger = setup_logger("edge.features")


def _norm_sym(sym: str, venue: str | None = None) -> str:
    return InstrumentRegistry.to_canonical(sym, venue=venue).lower()


class FeaturesService:
    """Real-time feature calculation engine with pre-allocated NumPy ring buffers."""

    def __init__(self, bus: AsyncNatsBus):
        self.bus = bus
        # Dictionary of ring buffers: key -> Ring(cols=6, cap=500)
        # Columns: [open_ts, open, high, low, close, volume]
        self._rings: dict[str, Ring] = {}
        # Keep closes & rolling RVOL for regime classification (P1-16 O(1) rolling history)
        self._regime_states: dict[str, RegimeState] = {}
        self._rvol_history: dict[str, list[float]] = {}
        self._last_event_ts = time.time()

    def _get_ring(self, key: str) -> Ring:
        if key not in self._rings:
            self._rings[key] = Ring(cols=6, cap=500)
        return self._rings[key]

    async def on_bar_msg(self, raw_bytes: bytes) -> None:
        """Process incoming Bar, update ring buffer, calculate indicators, and publish features."""
        try:
            bar = decode(raw_bytes, Bar)
            self._last_event_ts = time.time()

            if not bar.is_closed:
                return

            norm_sym = _norm_sym(bar.symbol, venue=bar.venue)
            key = f"{bar.venue}:{norm_sym}:{bar.timeframe}"
            ring = self._get_ring(key)

            # Push bar with int64 timestamp tracking, deduplication, and stale rejection (P1-41)
            if not ring.push_bar(bar):
                return

            # Compute features only when sufficient history is available
            tail = ring.tail(ring.n)
            if len(tail) < 2:
                return

            highs = tail[:, 2]
            lows = tail[:, 3]
            closes = tail[:, 4]
            volumes = tail[:, 5]

            # 1. ATR (14)
            atr_series = atr(highs, lows, closes, 14)
            atr_val = float(atr_series[-1]) if len(atr_series) > 0 else (bar.close * 0.015)

            # 2. RVOL (20) with O(1) rolling history (P1-16)
            rvol_val = float(rvol(volumes, 20))
            self._rvol_history.setdefault(key, []).append(rvol_val)
            if len(self._rvol_history[key]) > 200:
                self._rvol_history[key] = self._rvol_history[key][-200:]

            # 3. RSI (14)
            rsi_series = rsi(closes, 14)
            rsi_val = float(rsi_series[-1]) if len(rsi_series) > 0 else 50.0

            # 4. EMAs
            ema50_series = ema(closes, 50)
            ema50_val = float(ema50_series[-1]) if len(ema50_series) > 0 else bar.close

            ema200_series = ema(closes, 200)
            ema200_val = float(ema200_series[-1]) if len(ema200_series) > 0 else ema50_val

            # 5. Regime Classification (P1-16 O(1) rolling history, P1-17 separate 4h vs 1h)
            regime_key_tf = f"{bar.venue}:{norm_sym}:{bar.timeframe}"
            if bar.timeframe in ("4h", "1h"):
                rvol_hist = np.array(self._rvol_history[key], dtype=np.float32)
                regime = RegimeClassifier.classify(closes, rvol_hist)
                self._regime_states[regime_key_tf] = regime
            else:
                # Fallback: check 4h regime first, then 1h, then default CHOP
                regime = (
                    self._regime_states.get(f"{bar.venue}:{norm_sym}:4h")
                    or self._regime_states.get(f"{bar.venue}:{norm_sym}:1h")
                    or RegimeState(
                        trend="CHOP" if ema50_val == ema200_val else ("TREND_UP" if ema50_val > ema200_val else "TREND_DOWN"),
                        vol="VOL_MED",
                        ema50=ema50_val,
                        ema200=ema200_val,
                        slope=0.0,
                        rvol_percentile=0.5,
                    )
                )

            feat = FeatureEvent(
                venue=bar.venue,
                symbol=bar.symbol,
                timeframe=bar.timeframe,
                ts=int(time.time() * 1000),
                close=bar.close,
                atr_14=round(atr_val, 4),
                rvol_20=round(rvol_val, 2),
                rsi_14=round(rsi_val, 2),
                ema_50=round(ema50_val, 4),
                ema_200=round(ema200_val, 4),
                trend_state=regime.trend,
                vol_state=regime.vol,
            )

            subject = f"{SUBJECT_V2_FEATURE_PREFIX}{bar.venue}.{norm_sym}"
            subject_tf = f"{SUBJECT_V2_FEATURE_PREFIX}{bar.venue}.{norm_sym}.{bar.timeframe}"
            await self.bus.publish(subject, feat)
            await self.bus.publish(subject_tf, feat)
            logger.debug(
                f"[FEATURES] Published {subject} and {subject_tf}: "
                f"close={bar.close} atr={atr_val:.2f} rvol={rvol_val:.2f} trend={regime.trend}"
            )

        except Exception as exc:
            logger.error(f"[FEATURES] Error calculating features: {exc}", exc_info=True)


async def main() -> None:
    logger.info("[FEATURES] Starting Features & Regime Service...")
    gc.set_threshold(1000, 12, 12)

    cfg = load_config()
    bus = AsyncNatsBus(url=cfg.nats.url, env=cfg.env)
    await bus.connect()

    svc = FeaturesService(bus)

    breaker = MemoryBreaker(memory_max_mb=220, proc_name="P3:features")

    async def heartbeat_loop() -> None:
        logger.info("[FEATURES] Heartbeat loop started (proc=P3:features).")
        while True:
            breaker.check_or_exit()
            try:
                now_ms = int(time.time() * 1000)
                rss = get_rss_kb()
                lag = max(0, int((time.time() - svc._last_event_ts) * 1000))
                last_bar = int(svc._last_event_ts * 1000)

                hb_p3 = Heartbeat(
                    proc="P3:features",
                    ts=now_ms,
                    rss_kb=rss,
                    lag_ms=lag,
                    last_bar_ts=last_bar,
                    status="OK",
                )
                await asyncio.wait_for(bus.publish(SUBJECT_HEALTH_BEAT, hb_p3), timeout=3.0)

                hb_legacy = Heartbeat(
                    proc="features",
                    ts=now_ms,
                    rss_kb=rss,
                    lag_ms=lag,
                    last_bar_ts=last_bar,
                    status="OK",
                )
                await asyncio.wait_for(bus.publish(SUBJECT_HEALTH_BEAT, hb_legacy), timeout=3.0)

                await asyncio.sleep(30.0)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"[FEATURES] Heartbeat emission error: {e}")
                await asyncio.sleep(5.0)

    hb_task = asyncio.create_task(heartbeat_loop())

    # Subscribe to canonical closed bars across venues and symbols (R3, P0-02)
    await bus.subscribe("v2.bar.>", svc.on_bar_msg)
    logger.info("[FEATURES] Subscribed to v2.bar.>")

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
