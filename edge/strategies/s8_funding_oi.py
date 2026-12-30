"""S8-FUNDING-OI: raw funding level, OI-price divergence, India venue check.

All thresholds are UNCALIBRATED. Missing Binance, CoinDCX, or Delta funding fails closed.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any

import numpy as np

from edge.bus.schemas import Candidate
from edge.strategies.candidate_util import build_candidate
from edge.strategies.skip import SkipCb, note_skip

# UNCALIBRATED. Binance rates are decimals (0.0005 = 0.05%).
BINANCE_FUNDING_ABS = 0.0005
INDIA_FUNDING_ABS = 0.0004
OI_RISE_PCT = 0.04
SL_ATR1H_MULT = 0.8
TP1_R = 1.5
TP2_R = 3.0
TTL_S = 1800
MAX_HOLD_H = 16
IST = timezone(timedelta(hours=5, minutes=30))
SETTLEMENTS_IST = ((5, 30), (13, 30), (21, 30))


class FundingOiScanner:
    STRAT_ID = "S8-FUNDING-OI"

    @classmethod
    def evaluate(
        cls,
        *,
        pair: str,
        highs_1h: np.ndarray,
        lows_1h: np.ndarray,
        closes_1h: np.ndarray,
        binance_funding: float | None,
        coindcx_funding: float | None,
        delta_funding: float | None,
        oi_hist: list[tuple[float, float]],
        atr_1h: float,
        atr_15: float,
        now_ms: int,
        risk_cfg: Any = None,
        skip_cb: SkipCb = None,
    ) -> Candidate | None:
        if binance_funding is None or not math.isfinite(binance_funding):
            note_skip(skip_cb, "S8_SKIP_MISSING_BINANCE_FUNDING")
            return None
        india = _india_funding(coindcx_funding, delta_funding)
        if india is None:
            note_skip(skip_cb, "S8_SKIP_MISSING_INDIA_FUNDING")
            return None
        if atr_1h <= 0.0 or not math.isfinite(atr_1h) or len(closes_1h) < 10:
            note_skip(skip_cb, "S8_SKIP_MISSING_1H")
            return None
        if not _in_settlement_window(now_ms):
            note_skip(skip_cb, "S8_SKIP_OUTSIDE_SETTLEMENT_WINDOW")
            return None

        crowded_long = binance_funding >= BINANCE_FUNDING_ABS and india >= INDIA_FUNDING_ABS
        crowded_short = binance_funding <= -BINANCE_FUNDING_ABS and india <= -INDIA_FUNDING_ABS
        if not crowded_long and not crowded_short:
            note_skip(skip_cb, "S8_SKIP_FUNDING_NOT_EXTREME")
            return None

        oi_rise = _oi_rise(oi_hist, now_ms)
        if oi_rise is None:
            note_skip(skip_cb, "S8_SKIP_MISSING_OI")
            return None
        if oi_rise < OI_RISE_PCT:
            note_skip(skip_cb, "S8_SKIP_OI_NOT_RISING")
            return None

        last_high = float(highs_1h[-1])
        prev_high = float(np.max(highs_1h[-6:-1]))
        last_low = float(lows_1h[-1])
        prev_low = float(np.min(lows_1h[-6:-1]))
        last_close = float(closes_1h[-1])
        prev_close = float(closes_1h[-2])

        if crowded_long:
            stalled = last_high <= prev_high and last_close <= prev_close
            broke = last_close < float(np.min(lows_1h[-4:-1]))
            if not (stalled and broke):
                note_skip(skip_cb, "S8_SKIP_NO_STRUCTURE_BREAK")
                return None
            direction = "SHORT"
            swing = float(np.max(highs_1h[-6:]))
            sl = swing + SL_ATR1H_MULT * atr_1h
            entry = last_close
        else:
            stalled = last_low >= prev_low and last_close >= prev_close
            broke = last_close > float(np.max(highs_1h[-4:-1]))
            if not (stalled and broke):
                note_skip(skip_cb, "S8_SKIP_NO_STRUCTURE_BREAK")
                return None
            direction = "LONG"
            swing = float(np.min(lows_1h[-6:]))
            sl = swing - SL_ATR1H_MULT * atr_1h
            entry = last_close

        cand = build_candidate(
            strat=cls.STRAT_ID,
            pair=pair,
            direction=direction,
            entry=entry,
            sl=sl,
            tp1_r=TP1_R,
            tp2_r=TP2_R,
            ttl_s=TTL_S,
            max_hold_h=MAX_HOLD_H,
            reason=(
                f"S8 {direction}: binance_fr={binance_funding:.6f} india_fr={india:.6f} oi_rise={oi_rise:.3f}"
            ),
            now_ms=now_ms,
            risk_cfg=risk_cfg,
            atr_15=atr_15 if atr_15 > 0.0 else atr_1h,
            feature_vector=[binance_funding, india, oi_rise, atr_1h],
        )
        if cand is None:
            note_skip(skip_cb, "S8_SKIP_B0_COST")
        return cand


def _india_funding(coindcx_funding: float | None, delta_funding: float | None) -> float | None:
    vals = [v for v in (coindcx_funding, delta_funding) if v is not None and math.isfinite(v)]
    if not vals:
        return None
    # Use the venue with the larger absolute carry, as the report asks to compare venues.
    return max(vals, key=lambda v: abs(v))


def _oi_rise(oi_hist: list[tuple[float, float]], now_ms: int) -> float | None:
    if len(oi_hist) < 2:
        return None
    latest_ts, latest = oi_hist[-1]
    if now_ms - latest_ts > 180_000 or latest <= 0.0:
        return None
    base = None
    for ts, val in oi_hist:
        age_h = (now_ms - ts) / 3_600_000.0
        if 4.0 <= age_h <= 8.0 and val > 0.0:
            base = val
            break
    if base is None:
        return None
    return (latest - base) / base


def _in_settlement_window(now_ms: int) -> bool:
    now = datetime.fromtimestamp(now_ms / 1000.0, tz=IST)
    for hour, minute in SETTLEMENTS_IST:
        settle = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        delta_m = (now - settle).total_seconds() / 60.0
        if -90.0 <= delta_m <= 60.0:
            return True
    return False
