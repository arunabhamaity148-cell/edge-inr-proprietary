"""Scheduled-macro event phases (FOMC / CPI / NFP / PCE / PPI) for the veto service.

Zero network I/O: events come from config/macro_calendar.yaml, stored in US Eastern local time and
converted with zoneinfo (DST-safe). Evaluated at 15m *bar close*, using the bar's open/close times.
Fail-soft: any load/parse problem yields an empty calendar (phase NONE), never an exception.

Phases relative to release time T (dt = bar_close - T, minutes):
  BLACKOUT   -15 <= dt <= +5, or the bar overlaps [T-5, T+5]      -> no entries
  IMPULSE     +5 <  dt <= +45                                     -> reduced size
  PRE_DRIFT -120 <= dt <  -15                                     -> reduced size, no breakouts
  DECAY       +45 <  dt <= +180                                   -> size multiplier ramps back to 1
Multipliers are priors (not fitted); review outcomes by phase before trusting them.
"""

from __future__ import annotations

import logging
import math
from bisect import bisect_left
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger("edge.macro")

NONE = "NONE"
BLACKOUT = "BLACKOUT"
IMPULSE = "IMPULSE"
PRE_DRIFT = "PRE_DRIFT"
DECAY = "DECAY"
_PRIORITY = {BLACKOUT: 4, IMPULSE: 3, PRE_DRIFT: 2, DECAY: 1, NONE: 0}

# tier -> (pre_mult, impulse_mult, decay_amplitude, blackout_before_min)
_TIER = {
    "A": (0.70, 0.75, 0.25, 15.0),
    "B": (0.85, 0.90, 0.10, 5.0),
}
_PRE_WINDOW_MIN = 120.0
_IMPULSE_END_MIN = 45.0
_DECAY_END_MIN = 180.0
_BLACKOUT_AFTER_MIN = 5.0
_DECAY_HALF_LIFE_MIN = 30.0


@dataclass(frozen=True, slots=True)
class MacroState:
    phase: str = NONE
    event: str = ""
    tier: str = ""
    minutes_to_event: float = 0.0  # negative after the release
    size_mult: float = 1.0
    block_mr: bool = False
    block_breakout: bool = False


_EMPTY = MacroState()


def _us_eastern_offset_hours(utc_dt: datetime) -> int:
    """Fallback US/Eastern offset (EST=-5, EDT=-4) if the tz database is unavailable."""
    y = utc_dt.year
    mar1 = datetime(y, 3, 1, tzinfo=timezone.utc)
    dst_start = mar1 + timedelta(days=(6 - mar1.weekday()) % 7 + 7, hours=7)  # 2nd Sunday Mar 02:00 EST
    nov1 = datetime(y, 11, 1, tzinfo=timezone.utc)
    dst_end = nov1 + timedelta(days=(6 - nov1.weekday()) % 7, hours=6)  # 1st Sunday Nov 02:00 EDT
    return -4 if dst_start <= utc_dt < dst_end else -5


def local_to_utc_ts(local: str, tz_name: str = "America/New_York") -> float:
    """'YYYY-MM-DD HH:MM' in US Eastern wall-clock -> UTC epoch seconds."""
    naive = datetime.strptime(local.strip(), "%Y-%m-%d %H:%M")
    try:
        from zoneinfo import ZoneInfo

        return naive.replace(tzinfo=ZoneInfo(tz_name)).timestamp()
    except Exception:
        guess = naive.replace(tzinfo=timezone.utc) - timedelta(hours=-5)
        off = _us_eastern_offset_hours(guess)
        return (naive.replace(tzinfo=timezone.utc) - timedelta(hours=off)).timestamp()


class MacroCalendar:
    __slots__ = ("_ts", "_meta", "path")

    def __init__(self, events: list[tuple[float, str, str]] | None = None, path: str = "") -> None:
        ev = sorted(events or [])
        self._ts: list[float] = [e[0] for e in ev]
        self._meta: list[tuple[str, str]] = [(e[1], e[2]) for e in ev]
        self.path = path

    def __len__(self) -> int:
        return len(self._ts)

    @classmethod
    def load(cls, path: str | Path | None = None) -> MacroCalendar:
        p = Path(path) if path else Path(__file__).resolve().parents[2] / "config" / "macro_calendar.yaml"
        try:
            import yaml

            with open(p, encoding="utf-8") as fh:
                raw: dict[str, Any] = yaml.safe_load(fh) or {}
            tz_name = str(raw.get("timezone", "America/New_York"))
            events: list[tuple[float, str, str]] = []
            for item in raw.get("events") or []:
                try:
                    tier = str(item.get("tier", "B")).upper()
                    if tier not in _TIER:
                        continue
                    events.append((local_to_utc_ts(str(item["local"]), tz_name), str(item.get("name", "?")), tier))
                except Exception as exc:
                    logger.warning("[MACRO] skipping bad calendar row %r: %s", item, exc)
            cal = cls(events, str(p))
            logger.info("[MACRO] Loaded %d events from %s", len(cal), p)
            return cal
        except Exception as exc:
            logger.warning("[MACRO] calendar unavailable (%s); macro phase will be NONE", exc)
            return cls([], str(p))

    def state_for_bar(self, bar_open_s: float, bar_close_s: float) -> MacroState:
        """Highest-priority phase among events within [-180m, +120m] of the bar close. Never raises."""
        try:
            if not self._ts or not (math.isfinite(bar_open_s) and math.isfinite(bar_close_s)):
                return _EMPTY
            lo = bar_close_s - _DECAY_END_MIN * 60.0
            hi = bar_close_s + _PRE_WINDOW_MIN * 60.0
            i = bisect_left(self._ts, lo)
            best = _EMPTY
            best_p = 0
            while i < len(self._ts) and self._ts[i] <= hi:
                t = self._ts[i]
                name, tier = self._meta[i]
                i += 1
                pre_mult, imp_mult, decay_amp, bo_before = _TIER[tier]
                dt = (bar_close_s - t) / 60.0
                overlap = bar_open_s < t + _BLACKOUT_AFTER_MIN * 60.0 and bar_close_s > t - 5.0 * 60.0
                if overlap or (-bo_before <= dt <= _BLACKOUT_AFTER_MIN):
                    st = MacroState(BLACKOUT, name, tier, -dt, 0.0, True, True)
                elif _BLACKOUT_AFTER_MIN < dt <= _IMPULSE_END_MIN:
                    st = MacroState(IMPULSE, name, tier, -dt, imp_mult, False, False)
                elif -_PRE_WINDOW_MIN <= dt < -bo_before:
                    st = MacroState(PRE_DRIFT, name, tier, -dt, pre_mult, False, tier == "A")
                elif _IMPULSE_END_MIN < dt <= _DECAY_END_MIN:
                    m = 1.0 - decay_amp * 2.0 ** (-(dt - _IMPULSE_END_MIN) / _DECAY_HALF_LIFE_MIN)
                    st = MacroState(DECAY, name, tier, -dt, m, False, False)
                else:
                    continue
                p = _PRIORITY[st.phase]
                if p > best_p or (p == best_p and abs(st.minutes_to_event) < abs(best.minutes_to_event)):
                    best, best_p = st, p
            return best
        except Exception:
            return _EMPTY
