"""S6: Institutional Session-Open Range Breakout + Retest (15m, O(1) Pure Python).

Uses stdlib `zoneinfo.ZoneInfo` (DST-aware London 08:00-08:30 & NY 09:30-10:00) cached daily.
Pure Python (`__slots__`, zero `pandas`/`numpy`).
"""

from __future__ import annotations

import logging
import math
import time
from datetime import UTC, datetime, time as dt_time, timedelta, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from edge.bus.schemas import Bar, Candidate, SubScores
from edge.strategies.confluence import CoreAnchoredConfluence, clip_z

logger = logging.getLogger("edge.strategies.s6_orb")


def _last_sunday(year: int, month: int) -> datetime:
    """Return last Sunday of (year, month) as naive date midnight."""
    if month == 12:
        dt = datetime(year + 1, 1, 1) - timedelta(days=1)
    else:
        dt = datetime(year, month + 1, 1) - timedelta(days=1)
    offset = (dt.weekday() + 1) % 7
    return dt - timedelta(days=offset)


def _nth_sunday(year: int, month: int, n: int) -> datetime:
    """Return n-th (1-based) Sunday of (year, month) as naive date midnight."""
    first = datetime(year, month, 1)
    days_to_sun = (6 - first.weekday()) % 7
    return first + timedelta(days=days_to_sun + (n - 1) * 7)


class _UKDstFallback(tzinfo):
    """Pure-Python UK Europe/London DST rules fallback when system tzdata is absent."""

    def utcoffset(self, dt: datetime | None) -> timedelta:
        if dt is None:
            return timedelta(0)
        start = _last_sunday(dt.year, 3).replace(hour=1)
        end = _last_sunday(dt.year, 10).replace(hour=1)
        naive = dt.replace(tzinfo=None)
        return timedelta(hours=1) if start <= naive < end else timedelta(0)

    def dst(self, dt: datetime | None) -> timedelta:
        return self.utcoffset(dt)

    def tzname(self, dt: datetime | None) -> str:
        return "BST" if self.utcoffset(dt) != timedelta(0) else "GMT"


class _USNewYorkDstFallback(tzinfo):
    """Pure-Python America/New_York DST rules fallback when system tzdata is absent."""

    def utcoffset(self, dt: datetime | None) -> timedelta:
        if dt is None:
            return timedelta(hours=-5)
        start = _nth_sunday(dt.year, 3, 2).replace(hour=2)
        end = _nth_sunday(dt.year, 11, 1).replace(hour=2)
        naive = dt.replace(tzinfo=None)
        return timedelta(hours=-4) if start <= naive < end else timedelta(hours=-5)

    def dst(self, dt: datetime | None) -> timedelta:
        return timedelta(hours=1) if self.utcoffset(dt) == timedelta(hours=-4) else timedelta(0)

    def tzname(self, dt: datetime | None) -> str:
        return "EDT" if self.dst(dt) != timedelta(0) else "EST"


def _load_tz(iana_name: str, fallback: tzinfo) -> tzinfo:
    try:
        return ZoneInfo(iana_name)
    except ZoneInfoNotFoundError as exc:
        logger.warning(f"[S6-ORB] System tzdata missing {iana_name} ({exc}); using pure-Python DST rules.")
        return fallback


_TZ_LONDON: tzinfo = _load_tz("Europe/London", _UKDstFallback())
_TZ_NEW_YORK: tzinfo = _load_tz("America/New_York", _USNewYorkDstFallback())


class _SessionORState:
    """O(1) Opening Range tracker for a single (symbol, session) pair."""

    __slots__ = (
        "armed",
        "day_key",
        "last_bar_ts",
        "or_bars",
        "or_high",
        "or_imb_num",
        "or_low",
        "or_vol",
        "triggered",
    )

    def __init__(self) -> None:
        self.day_key: str = ""
        self.or_high: float = 0.0
        self.or_low: float = 0.0
        self.or_vol: float = 0.0
        self.or_imb_num: float = 0.0
        self.or_bars: int = 0
        self.armed: bool = False
        self.triggered: bool = False
        self.last_bar_ts: int = 0

    def reset(self, new_day: str) -> None:
        self.day_key = new_day
        self.or_high = 0.0
        self.or_low = 0.0
        self.or_vol = 0.0
        self.or_imb_num = 0.0
        self.or_bars = 0
        self.armed = False
        self.triggered = False


class S6ORBScanner:
    """London & New York 30-min Opening Range Breakout + Limit-Zone Retest (15m)."""

    STRAT_ID = "S6-ORB"
    VERSION = "1.0"
    TTL_S = 3600  # 60m retest window
    MAX_HOLD_H = 12
    __slots__ = ("_confluence", "_sessions", "_tz_day_cache")

    def __init__(self) -> None:
        self._sessions: dict[tuple[str, str, str], _SessionORState] = {}
        self._tz_day_cache: dict[str, tuple[int, int]] = {}
        self._confluence = CoreAnchoredConfluence(anchor_t1_z=1.2, anchor_t2_z=1.0)

    def _get_state(self, norm_key: str, session_name: str, venue: str = "") -> _SessionORState:
        v = venue.strip().lower()
        key = (v, norm_key, session_name)
        st = self._sessions.get(key)
        if st is not None:
            return st
        if not v:
            bin_st = self._sessions.get(("binance", norm_key, session_name))
            if bin_st is not None:
                return bin_st
        st = _SessionORState()
        self._sessions[key] = st
        return st

    def _get_utc_session_minutes(self, utc_dt: datetime) -> dict[str, tuple[str, int]]:
        """Cache daily London/NY session open UTC-minute offsets using DST-aware ZoneInfo."""
        utc_date = utc_dt.strftime("%Y-%m-%d")
        cached = self._tz_day_cache.get(utc_date)
        if cached is None:
            # Resolve session open DST offset on utc_dt.date() so 00:00-04:59 UTC on
            # US DST transition Sunday does not cache yesterday's EST/EDT offset.
            sess_date = utc_dt.date()
            lon_open_local = datetime.combine(sess_date, dt_time(8, 0), tzinfo=_TZ_LONDON)
            lon_open_utc = lon_open_local.astimezone(UTC)
            lon_start_min = lon_open_utc.hour * 60 + lon_open_utc.minute

            ny_open_local = datetime.combine(sess_date, dt_time(9, 30), tzinfo=_TZ_NEW_YORK)
            ny_open_utc = ny_open_local.astimezone(UTC)
            ny_start_min = ny_open_utc.hour * 60 + ny_open_utc.minute

            cached = (lon_start_min, ny_start_min)
            if len(self._tz_day_cache) >= 8:
                self._tz_day_cache.clear()
            self._tz_day_cache[utc_date] = cached

        lon_min, ny_min = cached
        now_min = utc_dt.hour * 60 + utc_dt.minute
        return {
            "LONDON": (utc_date, now_min - lon_min),
            "NY": (utc_date, now_min - ny_min),
        }

    def on_bar_15m(
        self,
        *,
        pair: str,
        bar: Bar,
        atr_15: float,
        slope_4h: float = 0.0,
        risk_cfg: object = None,
    ) -> Candidate | None:
        """Update session OR state on closed 15m bar and emit Limit-Zone Retest Candidate."""
        if (
            not (
                math.isfinite(bar.high)
                and math.isfinite(bar.low)
                and math.isfinite(bar.close)
                and math.isfinite(bar.volume)
            )
            or bar.close <= 0.0
            or bar.high < bar.low
            or bar.volume < 0.0
        ):
            return None

        # Use bar open timestamp so a 08:00-08:15 bar falls inside 08:00-08:30 OR
        ts_open_s = (
            (bar.open_ts / 1000.0)
            if bar.open_ts > 1_000_000_000_000
            else (float(bar.open_ts) if bar.open_ts > 0 else time.time())
        )
        utc_dt = datetime.fromtimestamp(ts_open_s, tz=UTC)
        sessions_rel = self._get_utc_session_minutes(utc_dt)
        norm_key = pair.upper().replace("/", "").replace(":", "_").replace("-", "_")
        venue_key = (getattr(bar, "venue", "") or "").strip().lower()
        bar_ts = int(bar.close_ts or bar.open_ts or 0)

        vol = max(0.0, bar.volume)
        raw_buy = getattr(bar, "taker_buy_vol", 0.0) or 0.0
        if vol > 0.0 and math.isfinite(raw_buy) and raw_buy > 0.0:
            buy_vol = max(0.0, min(vol, raw_buy))
            imb = max(-1.0, min(1.0, (2.0 * buy_vol / vol) - 1.0))
        else:
            imb = 0.0

        emitted: Candidate | None = None
        for sess_name, (day_key, mins_since_open) in sessions_rel.items():
            st = self._get_state(norm_key, sess_name, venue=venue_key)
            if bar_ts > 0 and bar_ts <= st.last_bar_ts:
                continue
            if bar_ts > 0:
                st.last_bar_ts = bar_ts
            if st.day_key != day_key:
                st.reset(day_key)

            # 1. Opening Range formation (0 <= mins < 30: first two 15m bars)
            if 0 <= mins_since_open < 30:
                if st.or_bars == 0:
                    st.or_high = bar.high
                    st.or_low = bar.low
                else:
                    st.or_high = max(st.or_high, bar.high)
                    st.or_low = min(st.or_low, bar.low)
                st.or_vol += vol
                st.or_imb_num += imb * vol
                st.or_bars += 1
                st.armed = True
                continue

            # 2. Breakout evaluation in the 3 hours post-OR (30 <= mins < 210)
            if not (30 <= mins_since_open < 210):
                continue
            if not st.armed or st.triggered or st.or_bars == 0:
                continue
            if not math.isfinite(atr_15) or atr_15 <= 0.0:
                continue

            or_width = st.or_high - st.or_low
            if or_width > (2.5 * atr_15) or or_width < (0.4 * atr_15):
                # Skip excessively wide or compressed dead OR sessions
                st.armed = False
                continue

            or_imb = (st.or_imb_num / st.or_vol) if st.or_vol > 0.0 else 0.0
            or_mid = (st.or_high + st.or_low) / 2.0

            direction = ""
            if (
                bar.close > (st.or_high + 0.15 * atr_15)
                and or_imb > 0.08
                and slope_4h >= -0.0001
            ):
                direction = "LONG"
                entry_lo = st.or_high - (0.05 * atr_15)
                entry_hi = st.or_high + (0.15 * atr_15)
                entry_mid = (entry_lo + entry_hi) / 2.0
                sl = or_mid
                risk_dist = entry_mid - sl
                if risk_dist <= 0.0:
                    continue
                tp1 = entry_mid + (1.8 * risk_dist)
                tp2 = entry_mid + (2.2 * risk_dist)
                max_chase = entry_mid + (0.25 * atr_15)
                breakout_atr = (bar.close - st.or_high) / atr_15
            elif (
                bar.close < (st.or_low - 0.15 * atr_15)
                and or_imb < -0.08
                and slope_4h <= 0.0001
            ):
                direction = "SHORT"
                entry_lo = st.or_low - (0.15 * atr_15)
                entry_hi = st.or_low + (0.05 * atr_15)
                entry_mid = (entry_lo + entry_hi) / 2.0
                sl = or_mid
                risk_dist = sl - entry_mid
                if risk_dist <= 0.0:
                    continue
                tp1 = entry_mid - (1.8 * risk_dist)
                tp2 = entry_mid - (2.2 * risk_dist)
                max_chase = entry_mid - (0.25 * atr_15)
                breakout_atr = (st.or_low - bar.close) / atr_15
            else:
                continue

            z_core = max(1.0, breakout_atr / 0.15)
            z_imb = clip_z(abs(or_imb) / 0.08)
            z_width = clip_z(1.5 - abs((or_width / atr_15) - 1.2))
            passed, conf_raw, tier = self._confluence.evaluate(
                z_core=z_core,
                weighted_features=[
                    (0.50, clip_z(breakout_atr * 3.0)),
                    (0.30, z_imb),
                    (0.20, z_width),
                ],
            )
            if not passed:
                continue

            st.triggered = True
            now_ms = int(time.time() * 1000)
            emitted = Candidate(
                sig_id=f"S6-{sess_name}-{direction}-{norm_key}-{now_ms}",
                ts=now_ms,
                venue=venue_key or "coindcx",
                pair=pair,
                dir=direction,
                strat=self.STRAT_ID,
                ver=self.VERSION,
                entry_lo=float(entry_lo),
                entry_hi=float(entry_hi),
                sl=float(sl),
                tp=[float(tp1), float(tp2), 0.0],
                tp_pct=[0.60, 0.40, 0.0],
                risk_pct=float(getattr(risk_cfg, "default_risk_pct", 0.005) or 0.005),
                notional_inr=5000.0,
                conf_raw=conf_raw,
                sub_scores=SubScores(
                    setup=min(1.0, round(0.76 + 0.10 * breakout_atr, 3)),
                    align=min(1.0, round(0.74 + abs(or_imb), 3)),
                    regime=0.88,
                    rail=0.86,
                    news=0.95,
                ),
                ttl_s=self.TTL_S,
                max_hold_h=self.MAX_HOLD_H,
                reason=(
                    f"S6 {sess_name} ORB Retest: width={or_width/atr_15:.2f} ATR15, "
                    f"or_imb={or_imb:+.2f}, breakout={breakout_atr:.2f} ATR15"
                ),
                inval=[f"Close back inside OR mid {or_mid:.4f}", "TTL 60m retest expiry"],
                feature_vector=[or_width, or_imb, breakout_atr, atr_15],
                tier=tier,
                is_futures=True,
                atr_15=float(atr_15),
                max_chase_px=float(max_chase),
            )
            break

        return emitted
