"""S6: Institutional Session-Open Range Breakout (v1.1 Asia/London/NY Compression Band)."""

from __future__ import annotations

import logging
import math
import time
from collections import deque
from datetime import UTC, datetime

from edge.bus.schemas import Bar, Candidate, SubScores
from edge.execution.cost_model import (
    evaluate_b0_cost_gate,
    evaluate_breakout_feasibility,
    get_tier_sl_floor_dist,
)
from edge.features.indicators import compute_ker
from edge.features.sniper_edges import (
    MicrostructureSnapshot,
    SymbolMicrostructureState,
    compute_structural_sl_corridor,
)
from edge.strategies.alpha_kernel import compute_anti_chase_and_limit, compute_chase_index
from edge.strategies.confluence import CoreAnchoredConfluence, clip_z
from edge.strategies.skip import SkipCb, note_skip

# Session schedule in UTC: name -> (open_minutes_utc, k_min, s_cap)
logger = logging.getLogger("edge.strategies.s6")

_SESSION_SPECS: dict[str, tuple[int, float, float]] = {
    "ASIA": (0, 0.90, 1.20),
    "LONDON": (7 * 60, 1.10, 1.35),
    "NY": (13 * 60 + 30, 1.25, 1.45),
}


class _SessionORState:
    """O(1) Opening Range tracker for a single (venue, symbol, session) key."""

    __slots__ = (
        "armed",
        "day_key",
        "last_bar_ts",
        "or_bars",
        "or_high",
        "or_low",
        "triggered",
    )

    def __init__(self) -> None:
        self.day_key: str = ""
        self.or_high: float = 0.0
        self.or_low: float = 0.0
        self.or_bars: int = 0
        self.armed: bool = False
        self.triggered: bool = False
        self.last_bar_ts: int = 0

    def reset(self, new_day: str) -> None:
        self.day_key = new_day
        self.or_high = 0.0
        self.or_low = 0.0
        self.or_bars = 0
        self.armed = False
        self.triggered = False


class _DailyVWAPTracker:
    """O(1) daily UTC VWAP accumulator fallback for standalone S6 evaluations."""

    __slots__ = ("day_key", "last_ts", "pv_sum", "v_sum")

    def __init__(self) -> None:
        self.day_key: str = ""
        self.pv_sum: float = 0.0
        self.v_sum: float = 0.0
        self.last_ts: int = 0

    def update(self, bar: Bar, day_key: str) -> float:
        bar_ts = int(bar.close_ts or bar.open_ts or 0)
        if self.day_key != day_key:
            self.day_key = day_key
            self.pv_sum = 0.0
            self.v_sum = 0.0
        if bar_ts == 0 or bar_ts > self.last_ts:
            self.last_ts = bar_ts
            vol = max(0.0, bar.volume)
            if vol > 0.0:
                tp = (bar.high + bar.low + bar.close) / 3.0
                self.pv_sum += tp * vol
                self.v_sum += vol
        return (self.pv_sum / self.v_sum) if self.v_sum > 0.0 else bar.close


class S6ORBScanner:
    """v1.1 Asia (00:00), London (07:00), and NY (13:30 UTC) 30-min ORB Breakout Scanner."""

    STRAT_ID = "S6-ORB"
    VERSION = "2.0"
    TTL_S = 3600
    MAX_HOLD_H = 12
    __slots__ = ("_closes_15m", "_confluence", "_micro", "_sessions", "_vwap")

    def __init__(self) -> None:
        self._sessions: dict[tuple[str, str, str], _SessionORState] = {}
        self._micro: dict[tuple[str, str], SymbolMicrostructureState] = {}
        self._vwap: dict[tuple[str, str], _DailyVWAPTracker] = {}
        self._closes_15m: dict[tuple[str, str], deque[float]] = {}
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

    def on_bar_15m(
        self,
        *,
        pair: str,
        bar: Bar,
        atr_15: float,
        slope_4h: float = 0.0,
        risk_cfg: object = None,
        micro_snapshot: MicrostructureSnapshot | None = None,
        rvol_tod: float | None = None,
        dr: float | None = None,
        vwap_px: float | None = None,
        atr_1h: float | None = None,
        adx_1h: float | None = None,
        regime_4h: object = None,
        closes_15m: object = None,
        sniper_cfg: object = None,
        skip_cb: SkipCb = None,
    ) -> Candidate | None:
        """Update Asia/London/NY 30m OR state on closed 15m bar and emit v1.1 ORB Candidate."""
        if (
            not (
                math.isfinite(bar.open)
                and math.isfinite(bar.high)
                and math.isfinite(bar.low)
                and math.isfinite(bar.close)
                and math.isfinite(bar.volume)
                and math.isfinite(atr_15)
            )
            or bar.close <= 0.0
            or bar.open <= 0.0
            or bar.high < bar.low
            or bar.volume < 0.0
            or atr_15 <= 0.0
        ):
            note_skip(skip_cb, "S6_SKIP_BAD_BAR")
            return None

        ts_open_s = (
            (bar.open_ts / 1000.0)
            if bar.open_ts > 1_000_000_000_000
            else (float(bar.open_ts) if bar.open_ts > 0 else time.time())
        )
        utc_dt = datetime.fromtimestamp(ts_open_s, tz=UTC)
        day_key = utc_dt.strftime("%Y-%m-%d")
        now_min = utc_dt.hour * 60 + utc_dt.minute
        norm_key = pair.upper().replace("/", "").replace(":", "_").replace("-", "_")
        venue_key = (getattr(bar, "venue", "") or "").strip().lower()
        bar_ts = int(bar.close_ts or bar.open_ts or 0)

        c15_ring = self._closes_15m.setdefault((venue_key, norm_key), deque(maxlen=15))
        c15_ring.append(bar.close)
        sniper_on = bool(getattr(sniper_cfg, 'enabled', False)) if sniper_cfg is not None else False
        vwap_trk = self._vwap.setdefault((venue_key, norm_key), _DailyVWAPTracker())
        cur_vwap = float(vwap_px) if (vwap_px is not None and math.isfinite(vwap_px) and vwap_px > 0.0) else vwap_trk.update(bar, day_key)

        micro_state = self._micro.setdefault((venue_key, norm_key), SymbolMicrostructureState())
        snap_fallback = micro_state.on_bar_15m(
            open_ts=bar.open_ts if bar.open_ts > 0 else int(ts_open_s * 1000),
            open_px=bar.open,
            close_px=bar.close,
            volume=bar.volume,
            taker_buy_vol=getattr(bar, "taker_buy_vol", 0.0) or 0.0,
            atr15=atr_15,
        )

        eff_rvol = float(rvol_tod) if rvol_tod is not None else (micro_snapshot.rvol_tod if micro_snapshot else snap_fallback.rvol_tod)
        if dr is not None:
            eff_dr = float(dr)
        elif micro_snapshot is not None:
            eff_dr = micro_snapshot.dr
        else:
            raw_buy = getattr(bar, "taker_buy_vol", 0.0) or 0.0
            eff_dr = snap_fallback.dr if (math.isfinite(raw_buy) and raw_buy > 0.0) else 0.0
        if not (math.isfinite(eff_rvol) and math.isfinite(eff_dr)):
            note_skip(skip_cb, "S6_SKIP_NONFINITE_MICRO")
            return None

        rt_map = getattr(risk_cfg, "rt_cost_bps", None) if risk_cfg is not None else None
        floor_map = getattr(risk_cfg, "tier_sl_floor_bps", None) if risk_cfg is not None else None
        max_cr = float(getattr(risk_cfg, "max_cost_ratio", 0.20) or 0.20)

        reg_trend = str(getattr(regime_4h, "trend", "") or "").upper() if regime_4h is not None else ""
        eff_adx = float(adx_1h) if (adx_1h is not None and math.isfinite(adx_1h)) else float("nan")
        eff_er16 = (
            float(micro_snapshot.er_16)
            if (micro_snapshot is not None and math.isfinite(micro_snapshot.er_16))
            else float("nan")
        )
        is_flat_slope = math.isfinite(slope_4h) and abs(slope_4h) < 0.0001
        is_range_chop = (
            (reg_trend == "CHOP" or (regime_4h is None and is_flat_slope))
            and (math.isfinite(eff_adx) and eff_adx < 22.0)
            and (math.isfinite(eff_er16) and eff_er16 < 0.30)
        )

        emitted: Candidate | None = None
        for sess_name, (open_min, k_min, s_cap) in _SESSION_SPECS.items():
            mins_since_open = now_min - open_min
            st = self._get_state(norm_key, sess_name, venue=venue_key)
            if bar_ts > 0 and bar_ts <= st.last_bar_ts:
                continue
            if bar_ts > 0:
                st.last_bar_ts = bar_ts
            if st.day_key != day_key:
                st.reset(day_key)

            # 1. Opening Range formation (first two 15m bars: 0 <= mins < 30)
            if 0 <= mins_since_open < 30:
                if st.or_bars == 0:
                    st.or_high = bar.high
                    st.or_low = bar.low
                else:
                    st.or_high = max(st.or_high, bar.high)
                    st.or_low = min(st.or_low, bar.low)
                st.or_bars += 1
                st.armed = True
                continue

            # 2. Breakout window (within 3h post-OR: 30 <= mins < 210)
            if not (30 <= mins_since_open < 210):
                continue
            if not st.armed or st.triggered or st.or_bars == 0:
                continue

            or_30m = st.or_high - st.or_low
            if or_30m < (k_min * atr_15) or or_30m > (2.30 * atr_15):
                st.armed = False
                note_skip(skip_cb, "S6_SKIP_OR_WIDTH")
                continue

            min_rvol_req = 2.00 if is_range_chop else 1.50
            min_disp_mult = 0.40 if is_range_chop else 0.25
            if eff_rvol < min_rvol_req:
                note_skip(skip_cb, "S6_SKIP_RVOL")
                continue

            long_disp = bar.close - st.or_high
            short_disp = st.or_low - bar.close

            d = 0
            close_disp = 0.0
            if long_disp >= (min_disp_mult * atr_15) and eff_dr >= 0.15 and bar.close >= cur_vwap:
                d = 1
                close_disp = long_disp
            elif short_disp >= (min_disp_mult * atr_15) and (-eff_dr) >= 0.15 and bar.close <= cur_vwap:
                d = -1
                close_disp = short_disp
            else:
                note_skip(skip_cb, "S6_SKIP_NO_BREAKOUT")
                continue

            if sniper_on:
                ker_src = closes_15m if (closes_15m is not None and len(closes_15m) >= 11) else list(c15_ring)
                ker_10 = compute_ker(ker_src, n=10)
                if ker_10 < float(getattr(sniper_cfg, "s6_ker_10_15m_min", 0.38) or 0.38):
                    note_skip(skip_cb, "S6_SKIP_KER")
                    continue
                body = abs(bar.close - bar.open)
                if body <= 1e-12:
                    note_skip(skip_cb, "S6_SKIP_BODY")
                    continue
                if d == 1:
                    outside_body = max(0.0, bar.close - max(bar.open, st.or_high))
                else:
                    outside_body = max(0.0, min(bar.open, st.or_low) - bar.close)
                if (outside_body / body) < float(getattr(sniper_cfg, "s6_body_outside_orb_min", 0.65) or 0.65):
                    note_skip(skip_cb, "S6_SKIP_BODY")
                    continue

            direction = "LONG" if d == 1 else "SHORT"
            _is_xau = "XAU" in pair.upper()
            _range_edge = st.or_high if d == 1 else st.or_low
            _bar_open = float(getattr(bar, "open", bar.close) or bar.close)
            _disp_50 = 0.5 * (_bar_open + bar.close)
            _vwap_ref = cur_vwap if cur_vwap > 0 else bar.close
            _vwap_stretch = (bar.close - _vwap_ref) / max(atr_15, 1e-9)
            _min_sl_bps = 25.0 if _is_xau else (45.0 if any(x in pair.upper() for x in ("BTC", "ETH")) else 50.0)
            _ci = compute_chase_index(
                ext_atr=close_disp / max(atr_15, 1e-9),
                vwap_stretch_atr=_vwap_stretch,
                rc_adr=min(1.0, abs(bar.close - _vwap_ref) / max(atr_15 * 4.0, 1e-9)),
                age_5m_bars=1.0,
                is_xau=_is_xau,
            )
            _ac = compute_anti_chase_and_limit(
                side=d, c=bar.close, vwap=_vwap_ref, vwap_std=0.5 * atr_15,
                sess_open=_range_edge, adr14=atr_15 * 4.0, atr15=atr_15,
                origin_px=_range_edge, range_edge=_range_edge,
                fvg_mid=0.0, fvg_distal=0.0, disp_50=_disp_50,
                best_bid=0.0, best_ask=0.0, tick=0.0,
                min_sl_bps=_min_sl_bps, is_xau=_is_xau,
            )
            if _ci >= 0.70 or bool(_ac["veto_chase"]):
                note_skip(skip_cb, "S6_SKIP_CHASE")
                continue
            entry_px = float(_ac["limit_entry"]) if _ci >= 0.40 else bar.close
            tier_floor_dist = get_tier_sl_floor_dist(pair, entry_px, tier_sl_floor_bps=floor_map)
            if sniper_on and getattr(sniper_cfg, "sl_corridor_enabled", True):
                swing_dist = max(0.0, (entry_px - st.or_low) if d == 1 else (st.or_high - entry_px))
                sl_res = compute_structural_sl_corridor(
                    pair=pair,
                    direction=direction,
                    entry_px=entry_px,
                    atr15=atr_15,
                    d_swing_5bar_pct=(swing_dist / entry_px) if entry_px > 0 else 0.0,
                    sl_bounds_pct=getattr(sniper_cfg, "sl_bounds_pct", None),
                )
                if not sl_res.passed:
                    note_skip(skip_cb, "S6_SKIP_SL_CORRIDOR")
                    continue
                sl_dist = max(tier_floor_dist, entry_px * sl_res.sl_pct)
            else:
                sl_dist = max(tier_floor_dist, 1.15 * atr_15, min(s_cap * atr_15, or_30m + (0.20 * atr_15)))
            sl = entry_px - (d * sl_dist)

            if atr_1h is not None:
                _tp1_r = float(getattr(sniper_cfg, "brk_tp1_r", 1.5) or 1.5) if sniper_on else 1.5
                _tp2_r = float(getattr(sniper_cfg, "brk_tp2_r", 2.5) or 2.5) if sniper_on else 3.0
                feas = evaluate_breakout_feasibility(
                    sl_dist,
                    atr_1h,
                    _tp1_r,
                    _tp2_r,
                    v2_enabled=bool(getattr(sniper_cfg, "ab_s3_s6_feasibility_v2", False)),
                    max_atr_1h_mult=float(getattr(sniper_cfg, "s3s6_tp2_atr1h_mult", 3.5) or 3.5),
                )
                if not feas.passed:
                    note_skip(skip_cb, "S6_SKIP_TP2_FEASIBILITY")
                    continue

            b0 = evaluate_b0_cost_gate(pair, entry_px, sl, max_cost_ratio=max_cr, rt_cost_bps_map=rt_map)
            if not b0.passed:
                note_skip(skip_cb, "S6_SKIP_B0_COST")
                continue

            brk_tp1_r = float(getattr(sniper_cfg, "brk_tp1_r", 1.5) or 1.5) if sniper_on else 1.5
            brk_tp2_r = float(getattr(sniper_cfg, "brk_tp2_r", 2.5) or 2.5) if sniper_on else 3.0
            tp1 = entry_px + d * (brk_tp1_r * sl_dist)
            tp2 = entry_px + d * (brk_tp2_r * sl_dist)
            breakout_atr = close_disp / atr_15

            z_core = max(1.0, breakout_atr / 0.25)
            z_flow = clip_z(d * eff_dr * 3.0)
            z_vol = clip_z(eff_rvol - 1.0)
            passed, conf_raw, tier = self._confluence.evaluate(
                z_core=z_core,
                weighted_features=[(0.40, clip_z(breakout_atr * 2.0)), (0.35, z_flow), (0.25, z_vol)],
            )
            if not passed:
                note_skip(skip_cb, "S6_SKIP_CONFLUENCE")
                continue
            if is_range_chop:
                conf_raw = round(max(0.0, conf_raw - 0.10), 3)

            st.triggered = True
            now_ms = int(bar.close_ts) if bar.close_ts > 0 else int(time.time() * 1000)
            max_chase = float(_ac["runaway_cancel"])
            emitted = Candidate(
                sig_id=f"S6-{sess_name}-{direction}-{norm_key}-{now_ms}",
                ts=now_ms,
                venue=venue_key or "coindcx",
                pair=pair,
                dir=direction,
                strat=self.STRAT_ID,
                ver=self.VERSION,
                entry_lo=float(entry_px * 0.999),
                entry_hi=float(entry_px * 1.001),
                sl=float(sl),
                tp=[float(tp1), float(tp2), 0.0],
                tp_pct=[0.50, 0.50, 0.0],
                risk_pct=float(getattr(risk_cfg, "default_risk_pct", 0.005) or 0.005),
                notional_inr=5000.0,
                conf_raw=conf_raw,
                sub_scores=SubScores(
                    setup=min(1.0, round(0.78 + 0.08 * breakout_atr, 3)),
                    align=0.88,
                    regime=0.88,
                    rail=0.86,
                    news=0.95,
                ),
                ttl_s=int(_ac["ttl_minutes"]) * 60,
                max_hold_h=self.MAX_HOLD_H,
                reason=(
                    f"S6 {sess_name} ORB {direction}: OR={or_30m/atr_15:.2f} ATR15, "
                    f"RVOL_tod={eff_rvol:.2f}, dr={eff_dr:+.2f}, VWAP={cur_vwap:.2f}, CI={_ci:.2f}, HR={_ac['headroom_score']:.0f}"
                ),
                inval=[f"15m close beyond SL {sl:.4f}"],
                feature_vector=[or_30m, eff_rvol, eff_dr, breakout_atr, cur_vwap, atr_15],
                tier=tier,
                is_futures=True,
                atr_15=float(atr_15),
                max_chase_px=float(max_chase),
            )
            break

        return emitted
