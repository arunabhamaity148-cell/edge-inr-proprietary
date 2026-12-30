"""S7-CASCADE: extreme forced liquidation plus OI-flush refill.

All thresholds are UNCALIBRATED research priors from the 2027 edges report.
The scanner emits nothing when required liquidation, OI, or bar data is missing.
"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from edge.bus.schemas import Candidate
from edge.features.indicators import atr
from edge.strategies.candidate_util import build_candidate
from edge.strategies.skip import SkipCb, note_skip

# UNCALIBRATED
FLUSH_ATR_MULT = 2.5
FLUSH_SIGMA = 3.0
OI_DROP_PCT = 0.025
LIQ_PEAK_FRAC = 0.20
TAKER_SELL_LO = 0.45
TAKER_SELL_HI = 0.55
SL_ATR15_MULT = 0.5
TP1_R = 1.5
TP2_R = 2.5
TTL_S = 1500  # 25 minutes, inside the report's 20-30 minute band
MAX_HOLD_H = 4
BUCKETS_10H = 120  # 10h of 5m buckets


@dataclass
class _Flush:
    direction: str
    flush_low: float
    flush_high: float
    peak_liq: float
    bars_waited: int = 0


@dataclass
class CascadeScanner:
    """Per-symbol S7 state. Bounded to 10h of 5m liquidation buckets."""

    STRAT_ID: str = "S7-CASCADE"
    _buckets: dict[str, deque[float]] = field(default_factory=dict)
    _pending: dict[str, _Flush] = field(default_factory=dict)
    _cur_bucket_notional: dict[str, float] = field(default_factory=dict)
    _cur_bucket_side: dict[str, str] = field(default_factory=dict)

    def record_liquidation(self, symbol: str, side: str, price: float, qty: float) -> None:
        if not (math.isfinite(price) and math.isfinite(qty) and price > 0.0 and qty > 0.0):
            return
        key = _key(symbol)
        # Binance forceOrder side "sell" is a long liquidation.
        self._cur_bucket_notional[key] = self._cur_bucket_notional.get(key, 0.0) + price * qty
        self._cur_bucket_side[key] = side.lower()

    def on_bar_5m(
        self,
        *,
        pair: str,
        opens: np.ndarray,
        highs: np.ndarray,
        lows: np.ndarray,
        closes: np.ndarray,
        volumes: np.ndarray,
        taker_buy: np.ndarray,
        oi_hist: list[tuple[float, float]],
        atr_15: float,
        now_ms: int,
        risk_cfg: Any = None,
        skip_cb: SkipCb = None,
    ) -> Candidate | None:
        key = _key(pair)
        n = min(len(opens), len(highs), len(lows), len(closes), len(volumes), len(taker_buy))
        if n < 30:
            note_skip(skip_cb, "S7_SKIP_SHORT_HISTORY")
            return None
        if atr_15 <= 0.0 or not math.isfinite(atr_15):
            note_skip(skip_cb, "S7_SKIP_MISSING_ATR15")
            return None

        bucket = self._cur_bucket_notional.pop(key, 0.0)
        side = self._cur_bucket_side.pop(key, "")
        hist = self._buckets.setdefault(key, deque(maxlen=BUCKETS_10H))
        prior_max = max(hist) if hist else 0.0
        hist.append(bucket)

        atr5 = float(atr(highs[:n], lows[:n], closes[:n], 14)[-1])
        if not math.isfinite(atr5) or atr5 <= 0.0:
            note_skip(skip_cb, "S7_SKIP_MISSING_ATR5")
            return None

        pending = self._pending.get(key)
        if pending is not None:
            return self._confirm(key, pending, highs, lows, closes, volumes, taker_buy, n, atr_15, pair, now_ms, risk_cfg, skip_cb)

        if len(hist) < BUCKETS_10H or prior_max <= 0.0:
            note_skip(skip_cb, "S7_SKIP_LIQ_HISTORY")
            return None
        if bucket < prior_max:
            note_skip(skip_cb, "S7_SKIP_NOT_TOP_BURST")
            return None

        drop = float(closes[n - 1] - opens[n - 1])
        rets = np.diff(closes[:n]) / np.maximum(closes[: n - 1], 1e-12)
        sigma = float(np.std(rets[-30:])) if len(rets) >= 30 else 0.0
        long_flush = drop <= -FLUSH_ATR_MULT * atr5 or (sigma > 0.0 and (closes[n - 1] / closes[n - 2] - 1.0) <= -FLUSH_SIGMA * sigma)
        short_flush = drop >= FLUSH_ATR_MULT * atr5 or (sigma > 0.0 and (closes[n - 1] / closes[n - 2] - 1.0) >= FLUSH_SIGMA * sigma)
        if long_flush and side == "sell":
            direction = "LONG"
        elif short_flush and side == "buy":
            direction = "SHORT"
        else:
            note_skip(skip_cb, "S7_SKIP_NO_FLUSH")
            return None

        oi_drop = _oi_drop(oi_hist, now_ms)
        if oi_drop is None:
            note_skip(skip_cb, "S7_SKIP_MISSING_OI")
            return None
        if oi_drop > -OI_DROP_PCT:
            note_skip(skip_cb, "S7_SKIP_OI_NOT_FLUSHED")
            return None

        self._pending[key] = _Flush(
            direction=direction,
            flush_low=float(lows[n - 1]),
            flush_high=float(highs[n - 1]),
            peak_liq=bucket,
        )
        note_skip(skip_cb, "S7_SKIP_WAIT_EXHAUSTION")
        return None

    def _confirm(
        self,
        key: str,
        pending: _Flush,
        highs: np.ndarray,
        lows: np.ndarray,
        closes: np.ndarray,
        volumes: np.ndarray,
        taker_buy: np.ndarray,
        n: int,
        atr_15: float,
        pair: str,
        now_ms: int,
        risk_cfg: Any,
        skip_cb: SkipCb,
    ) -> Candidate | None:
        pending.bars_waited += 1
        new_extreme = (pending.direction == "LONG" and float(lows[n - 1]) < pending.flush_low) or (
            pending.direction == "SHORT" and float(highs[n - 1]) > pending.flush_high
        )
        bucket = self._buckets.get(key, deque())[-1] if self._buckets.get(key) else 0.0
        if new_extreme or bucket >= LIQ_PEAK_FRAC * pending.peak_liq:
            if pending.bars_waited >= 2:
                self._pending.pop(key, None)
                note_skip(skip_cb, "S7_SKIP_NO_EXHAUSTION")
            else:
                note_skip(skip_cb, "S7_SKIP_WAIT_EXHAUSTION")
            return None
        vol = float(volumes[n - 1])
        if vol <= 0.0:
            note_skip(skip_cb, "S7_SKIP_MISSING_TAKER")
            return None
        sell_ratio = 1.0 - (float(taker_buy[n - 1]) / vol)
        if not (TAKER_SELL_LO <= sell_ratio <= TAKER_SELL_HI):
            if pending.bars_waited >= 2:
                self._pending.pop(key, None)
                note_skip(skip_cb, "S7_SKIP_TAKER_NOT_NORMAL")
            else:
                note_skip(skip_cb, "S7_SKIP_WAIT_EXHAUSTION")
            return None

        self._pending.pop(key, None)
        if pending.direction == "LONG":
            entry = pending.flush_low + 0.10 * atr_15
            sl = pending.flush_low - SL_ATR15_MULT * atr_15
        else:
            entry = pending.flush_high - 0.10 * atr_15
            sl = pending.flush_high + SL_ATR15_MULT * atr_15
        cand = build_candidate(
            strat=self.STRAT_ID,
            pair=pair,
            direction=pending.direction,
            entry=entry,
            sl=sl,
            tp1_r=TP1_R,
            tp2_r=TP2_R,
            ttl_s=TTL_S,
            max_hold_h=MAX_HOLD_H,
            reason=f"S7 cascade refill {pending.direction}: peak_liq={pending.peak_liq:.0f}",
            now_ms=now_ms,
            risk_cfg=risk_cfg,
            atr_15=atr_15,
            feature_vector=[pending.peak_liq, pending.flush_low, pending.flush_high, sell_ratio],
        )
        if cand is None:
            note_skip(skip_cb, "S7_SKIP_B0_COST")
        return cand


def _oi_drop(oi_hist: list[tuple[float, float]], now_ms: int) -> float | None:
    if len(oi_hist) < 2:
        return None
    latest_ts, latest = oi_hist[-1]
    if now_ms - latest_ts > 180_000:
        return None
    target = now_ms - 30 * 60 * 1000
    base = None
    for ts, val in oi_hist:
        if ts <= target:
            base = val
    if base is None or base <= 0.0 or latest <= 0.0:
        # Fall back to the oldest sample inside 30m only if it is at least 15m old.
        oldest_ts, oldest = oi_hist[0]
        if now_ms - oldest_ts < 15 * 60 * 1000 or oldest <= 0.0:
            return None
        base = oldest
    return (latest - base) / base


def _key(symbol: str) -> str:
    return symbol.upper().replace("/", "").replace(":", "").replace("-", "").replace("_", "")
