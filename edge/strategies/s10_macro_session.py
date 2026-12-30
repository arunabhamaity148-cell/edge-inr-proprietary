"""S10-MACRO-SESSION: post-macro re-entry and IST session filter.

All thresholds are UNCALIBRATED. Mode A uses CPI, FOMC, and NFP from the local calendar.
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from typing import Any

import numpy as np

from edge.bus.schemas import Candidate
from edge.news.macro_calendar import MacroCalendar
from edge.strategies.candidate_util import build_candidate
from edge.strategies.skip import SkipCb, note_skip

# UNCALIBRATED
IMPULSE_ATR_MULT = 1.5
HOLD_FRAC = 0.35
RETRACE_LO = 0.38
RETRACE_HI = 0.50
SL_ATR1H_MULT = 1.0
TP1_R = 1.5
TP2_R = 3.0
TTL_S = 1800
MAX_HOLD_H = 6
MODE_A_EVENTS = frozenset({"CPI", "FOMC", "NFP"})
IST = timezone(timedelta(hours=5, minutes=30))


class MacroSessionScanner:
    STRAT_ID = "S10-MACRO-SESSION"

    def __init__(self, calendar: MacroCalendar | None = None) -> None:
        self.calendar = calendar or MacroCalendar.load()

    def evaluate(
        self,
        *,
        pair: str,
        highs_5m: np.ndarray,
        lows_5m: np.ndarray,
        closes_5m: np.ndarray,
        volumes_5m: np.ndarray,
        atr_1h: float,
        atr_15: float,
        now_ms: int,
        risk_cfg: Any = None,
        skip_cb: SkipCb = None,
    ) -> Candidate | None:
        if atr_1h <= 0.0 or not math.isfinite(atr_1h) or len(closes_5m) < 12:
            note_skip(skip_cb, "S10_SKIP_MISSING_BARS")
            return None
        event = self._active_reentry(now_ms)
        if event is None:
            note_skip(skip_cb, "S10_SKIP_OUTSIDE_REENTRY")
            return None
        event_ts, _name = event
        # First 30m impulse = six 5m bars after release.
        impulse_high = float(np.max(highs_5m[-7:-1]))
        impulse_low = float(np.min(lows_5m[-7:-1]))
        impulse = impulse_high - impulse_low
        if impulse < IMPULSE_ATR_MULT * atr_1h:
            note_skip(skip_cb, "S10_SKIP_IMPULSE_SMALL")
            return None
        impulse_close = float(closes_5m[-2])
        close = float(closes_5m[-1])
        up = impulse_close >= impulse_low + (1.0 - HOLD_FRAC) * impulse
        down = impulse_close <= impulse_low + HOLD_FRAC * impulse
        if up and not down:
            direction = "LONG"
        elif down and not up:
            direction = "SHORT"
        else:
            note_skip(skip_cb, "S10_SKIP_IMPULSE_NOT_HELD")
            return None

        vwap = _vwap(highs_5m[-7:-1], lows_5m[-7:-1], closes_5m[-7:-1], volumes_5m[-7:-1])
        if direction == "LONG":
            retrace = (impulse_high - close) / impulse
            near_vwap = vwap is not None and abs(close - vwap) <= 0.15 * atr_1h
            if not (near_vwap or RETRACE_LO <= retrace <= RETRACE_HI):
                note_skip(skip_cb, "S10_SKIP_NO_RETEST")
                return None
            sl = min(impulse_low, close - SL_ATR1H_MULT * atr_1h)
        else:
            retrace = (close - impulse_low) / impulse
            near_vwap = vwap is not None and abs(close - vwap) <= 0.15 * atr_1h
            if not (near_vwap or RETRACE_LO <= retrace <= RETRACE_HI):
                note_skip(skip_cb, "S10_SKIP_NO_RETEST")
                return None
            sl = max(impulse_high, close + SL_ATR1H_MULT * atr_1h)

        cand = build_candidate(
            strat=self.STRAT_ID,
            pair=pair,
            direction=direction,
            entry=close,
            sl=sl,
            tp1_r=TP1_R,
            tp2_r=TP2_R,
            ttl_s=TTL_S,
            max_hold_h=MAX_HOLD_H,
            reason=f"S10 post-macro {direction} retest after {event_ts:.0f}",
            now_ms=now_ms,
            risk_cfg=risk_cfg,
            atr_15=atr_15 if atr_15 > 0.0 else atr_1h,
            feature_vector=[impulse, atr_1h, close, retrace],
        )
        if cand is None:
            note_skip(skip_cb, "S10_SKIP_B0_COST")
        return cand

    def _active_reentry(self, now_ms: int) -> tuple[float, str] | None:
        now_s = now_ms / 1000.0
        for ts, (name, _tier) in zip(self.calendar._ts, self.calendar._meta, strict=False):
            if name.upper() not in MODE_A_EVENTS:
                continue
            dt_m = (now_s - ts) / 60.0
            # T-15m through T+30m: no trade. Re-entry is T+30m through T+90m.
            if 30.0 <= dt_m <= 90.0:
                return ts, name
        return None


def session_blocks_breakout(now_ms: int) -> bool:
    """Weekend or Kolkata 13:30-17:30 IST chop window. UNCALIBRATED session rule."""
    now = datetime.fromtimestamp(now_ms / 1000.0, tz=IST)
    if now.weekday() >= 5:
        return True
    minutes = now.hour * 60 + now.minute
    return (13 * 60 + 30) <= minutes < (17 * 60 + 30)


def _vwap(highs: np.ndarray, lows: np.ndarray, closes: np.ndarray, volumes: np.ndarray) -> float | None:
    vol = float(np.sum(volumes))
    if vol <= 0.0:
        return None
    typical = (highs + lows + closes) / 3.0
    return float(np.sum(typical * volumes) / vol)
