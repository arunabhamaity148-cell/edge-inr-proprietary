"""S5: Rotational VWAP Extension Reclaim + Absorption/Delta (v1.1 O(1) Pure Python)."""

from __future__ import annotations

import math
import time
from array import array
from collections import deque
from datetime import UTC, datetime

from edge.bus.schemas import Bar, Candidate, SubScores
from edge.execution.cost_model import evaluate_b0_cost_gate, get_tier_sl_floor_dist
from edge.features.indicators import compute_ker, compute_wick_and_clv
from edge.features.sniper_edges import (
    MicrostructureSnapshot,
    SymbolMicrostructureState,
    compute_kaufman_er,
    compute_sniper_absorption,
    compute_structural_sl_corridor,
)
from edge.strategies.alpha_kernel import compute_anti_chase_and_limit, compute_chase_index
from edge.strategies.confluence import CoreAnchoredConfluence, clip_z
from edge.strategies.skip import SkipCb, note_skip


class _VWAPSymbolState:
    """O(1) per-symbol intraday VWAP, closes ring, and microstructure accumulator."""

    __slots__ = (
        "atr_15",
        "bar_count",
        "closes_17",
        "date_utc",
        "last_bar_ts",
        "micro",
        "p2v_sum",
        "prev_close",
        "prev_z_vwap",
        "pv_sum",
        "tr_count",
        "v_sum",
        "vwap_hist",
    )

    def __init__(self) -> None:
        self.date_utc: str = ""
        self.bar_count: int = 0
        self.pv_sum: float = 0.0
        self.v_sum: float = 0.0
        self.p2v_sum: float = 0.0
        self.vwap_hist: deque[float] = deque(maxlen=9)
        self.closes_17: deque[float] = deque(maxlen=17)
        self.prev_close: float = 0.0
        self.prev_z_vwap: float = 0.0
        self.atr_15: float = 0.0
        self.tr_count: int = 0
        self.last_bar_ts: int = 0
        self.micro: SymbolMicrostructureState = SymbolMicrostructureState()

    def reset_day(self, new_date: str) -> None:
        self.date_utc = new_date
        self.bar_count = 0
        self.pv_sum = 0.0
        self.v_sum = 0.0
        self.p2v_sum = 0.0
        self.prev_z_vwap = 0.0
        self.vwap_hist.clear()


class S5VWAPScanner:
    """v1.1 Rotational VWAP Reclaim scanner (suppresses bars 1-12 / 00:00-03:00 UTC)."""

    STRAT_ID = "S5-VWAP"
    VERSION = "2.0"
    TTL_S = 600
    MAX_HOLD_H = 12
    __slots__ = ("_confluence", "_states")

    def __init__(self) -> None:
        self._states: dict[tuple[str, str], _VWAPSymbolState] = {}
        self._confluence = CoreAnchoredConfluence(anchor_t1_z=1.2, anchor_t2_z=1.0)

    def _get_state(self, norm_sym: str, venue: str = "") -> _VWAPSymbolState:
        v = venue.strip().lower()
        key = (v, norm_sym)
        st = self._states.get(key)
        if st is not None:
            return st
        if not v:
            bin_st = self._states.get(("binance", norm_sym))
            if bin_st is not None:
                return bin_st
        st = _VWAPSymbolState()
        self._states[key] = st
        return st

    def on_bar_15m(
        self,
        *,
        pair: str,
        bar: Bar,
        adx_1h: float = 0.0,
        atr_15: float | None = None,
        risk_cfg: object = None,
        micro_snapshot: MicrostructureSnapshot | None = None,
        absorption_ratio: float | None = None,
        dr: float | None = None,
        er_16: float | None = None,
        rvol_tod: float | None = None,
        z_cvd_div: float | None = None,
        closes_1h: object = None,
        ker_1h: float | None = None,
        adx_1h_prev: float | None = None,
        sniper_cfg: object = None,
        skip_cb: SkipCb = None,
    ) -> Candidate | None:
        """Update O(1) VWAP state on closed 15m bar and return Candidate under v1.1/v1.3 triggers."""
        if not getattr(bar, "is_closed", True):
            note_skip(skip_cb, "S5_SKIP_UNCLOSED")
            return None
        if (
            not (
                math.isfinite(bar.open)
                and math.isfinite(bar.high)
                and math.isfinite(bar.low)
                and math.isfinite(bar.close)
                and math.isfinite(bar.volume)
            )
            or bar.close <= 0.0
            or bar.open <= 0.0
            or bar.high < bar.low
            or bar.volume < 0.0
        ):
            note_skip(skip_cb, "S5_SKIP_BAD_BAR")
            return None

        close_ts_s = (bar.close_ts / 1000.0) if bar.close_ts > 1_000_000_000_000 else float(bar.close_ts or time.time())
        open_ts_s = (
            (bar.open_ts / 1000.0)
            if bar.open_ts > 1_000_000_000_000
            else (float(bar.open_ts) if bar.open_ts > 0 else (close_ts_s - 900.0))
        )
        open_dt = datetime.fromtimestamp(open_ts_s, tz=UTC)
        day_utc = open_dt.strftime("%Y-%m-%d")

        norm_key = pair.upper().replace("/", "").replace(":", "_").replace("-", "_")
        venue_key = (getattr(bar, "venue", "") or "").strip().lower()
        st = self._get_state(norm_key, venue=venue_key)

        bar_ts = int(bar.close_ts or bar.open_ts or 0)
        if bar_ts > 0 and bar_ts <= st.last_bar_ts:
            note_skip(skip_cb, "S5_SKIP_DUPLICATE_BAR")
            return None
        if bar_ts > 0:
            st.last_bar_ts = bar_ts

        if st.date_utc != day_utc:
            st.reset_day(day_utc)

        # Rolling Wilder ATR(14) in O(1)
        tr = max(
            bar.high - bar.low,
            abs(bar.high - st.prev_close) if st.prev_close > 0.0 else 0.0,
            abs(bar.low - st.prev_close) if st.prev_close > 0.0 else 0.0,
        )
        st.prev_close = bar.close
        if st.tr_count == 0:
            st.atr_15 = tr
        else:
            alpha = 1.0 / 14.0
            st.atr_15 = alpha * tr + (1.0 - alpha) * st.atr_15
        st.tr_count += 1
        eff_atr = float(atr_15) if (atr_15 is not None and math.isfinite(atr_15) and atr_15 > 0.0) else st.atr_15

        st.closes_17.append(bar.close)

        # Internal O(1) microstructure fallback when caller doesn't pass MicrostructureSnapshot
        snap_fallback = st.micro.on_bar_15m(
            open_ts=bar.open_ts if bar.open_ts > 0 else int(open_ts_s * 1000),
            open_px=bar.open,
            close_px=bar.close,
            volume=bar.volume,
            taker_buy_vol=getattr(bar, "taker_buy_vol", 0.0) or 0.0,
            atr15=eff_atr,
        )

        # Daily UTC VWAP accumulators
        typical_px = (bar.high + bar.low + bar.close) / 3.0
        vol = max(0.0, bar.volume)
        if vol > 0.0:
            st.pv_sum += typical_px * vol
            st.v_sum += vol
            st.p2v_sum += (typical_px * typical_px) * vol
        st.bar_count += 1

        if st.v_sum <= 0.0 or eff_atr <= 0.0:
            note_skip(skip_cb, "S5_SKIP_NO_VOLUME_OR_ATR")
            return None

        vwap = st.pv_sum / st.v_sum
        var_vwap = max(1e-12, (st.p2v_sum / st.v_sum) - (vwap * vwap))
        sigma_vwap = math.sqrt(var_vwap)
        if sigma_vwap <= 1e-9:
            note_skip(skip_cb, "S5_SKIP_ZERO_SIGMA")
            return None

        z_vwap_t = (bar.close - vwap) / sigma_vwap
        prev_z_vwap = st.prev_z_vwap
        st.prev_z_vwap = z_vwap_t
        st.vwap_hist.append(vwap)

        # Suppress bars 1-12 after 00:00 UTC reset (00:00-03:00 UTC)
        if open_dt.hour < 3 or st.bar_count <= 12 or len(st.vwap_hist) < 9:
            note_skip(skip_cb, "S5_SKIP_UTC_OPEN_WINDOW")
            return None

        eff_er16 = (
            float(er_16)
            if er_16 is not None
            else (
                micro_snapshot.er_16
                if micro_snapshot is not None
                else compute_kaufman_er(array("d", st.closes_17), period=16)
            )
        )
        eff_at = (
            float(absorption_ratio)
            if absorption_ratio is not None
            else (micro_snapshot.absorption_ratio if micro_snapshot is not None else snap_fallback.absorption_ratio)
        )
        eff_dr = (
            float(dr)
            if dr is not None
            else (micro_snapshot.dr if micro_snapshot is not None else snap_fallback.dr)
        )
        if not all(math.isfinite(x) for x in (eff_er16, eff_at, eff_dr)):
            note_skip(skip_cb, "S5_SKIP_NONFINITE_MICRO")
            return None

        # Rotational gate: ER_16 <= 0.35 and abs(VWAP_t - VWAP_{t-8}) / ATR15 <= 0.45
        vwap_drift = abs(vwap - st.vwap_hist[-9]) / max(eff_atr, 1e-9)
        if eff_er16 > 0.35 or vwap_drift > 0.45:
            note_skip(skip_cb, "S5_SKIP_NOT_ROTATIONAL")
            return None

        # Trigger: |z_vwap_{t-1}| >= 2.20 AND reclaim |z_vwap_t| < 2.00 AND (A_t >= 0.80 or d*dr >= 0.12)
        if abs(prev_z_vwap) < 2.20 or abs(z_vwap_t) >= 2.00:
            note_skip(skip_cb, "S5_SKIP_NO_RECLAIM")
            return None

        d = -1 if prev_z_vwap > 0.0 else 1
        direction = "SHORT" if d == -1 else "LONG"
        sniper_on = bool(getattr(sniper_cfg, "enabled", False)) if sniper_cfg is not None else False
        eff_rvol = (
            float(rvol_tod)
            if rvol_tod is not None
            else (micro_snapshot.rvol_tod if micro_snapshot is not None else snap_fallback.rvol_tod)
        )
        eff_z_div = (
            float(z_cvd_div)
            if z_cvd_div is not None
            else (micro_snapshot.z_cvd_div if micro_snapshot is not None else snap_fallback.z_cvd_div)
        )

        if sniper_on:
            wc = compute_wick_and_clv(bar.open, bar.high, bar.low, bar.close)
            clv_min = float(getattr(sniper_cfg, "clv_min", 0.60) or 0.60)
            wick_min = float(getattr(sniper_cfg, "wick_ratio_min", 0.45) or 0.45)
            clv_dir = wc["clv_short"] if d == -1 else wc["clv_long"]
            wick_dir = wc["upper_wick_ratio"] if d == -1 else wc["lower_wick_ratio"]
            if clv_dir < clv_min or wick_dir < wick_min:
                note_skip(skip_cb, "S5_SKIP_SNIPER_CLV_WICK")
                return None
            a_t_sniper = compute_sniper_absorption(eff_rvol, wc["body_eff"], wick_dir)
            if a_t_sniper < float(getattr(sniper_cfg, "s5_a_t_sniper_min", 0.45) or 0.45):
                note_skip(skip_cb, "S5_SKIP_SNIPER_ABSORPTION")
                return None
            if eff_rvol < float(getattr(sniper_cfg, "s5_rvol_tod_min", 1.50) or 1.50):
                note_skip(skip_cb, "S5_SKIP_SNIPER_RVOL")
                return None
            min_dr = float(getattr(sniper_cfg, "s5_dr_min", 0.22) or 0.22)
            if not ((d * eff_dr) >= min_dr or (-d * eff_z_div) >= 1.35):
                note_skip(skip_cb, "S5_SKIP_SNIPER_DELTA")
                return None

            # 1H HTF Shield: block counter-trend fade when 1H is in strong expansion
            eff_ker_1h = (
                float(ker_1h)
                if (ker_1h is not None and math.isfinite(ker_1h))
                else (compute_ker(closes_1h, n=10) if (closes_1h is not None and len(closes_1h) >= 11) else 0.0)
            )
            htf_trend = 0
            if closes_1h is not None and len(closes_1h) >= 11:
                c1h_diff = float(closes_1h[-1]) - float(closes_1h[-11])
                htf_trend = 1 if c1h_diff > 0.0 else (-1 if c1h_diff < 0.0 else 0)
            ker_block = float(getattr(sniper_cfg, "s5_htf_ker_1h_block", 0.35) or 0.35)
            adx_block = float(getattr(sniper_cfg, "s5_htf_adx_1h_block", 25.0) or 25.0)
            adx_rising = (
                math.isfinite(adx_1h)
                and adx_1h >= adx_block
                and (adx_1h_prev is None or (math.isfinite(adx_1h_prev) and adx_1h > adx_1h_prev))
            )
            htf_expanding = (eff_ker_1h >= ker_block) or adx_rising
            if htf_expanding and (htf_trend == -d or (htf_trend == 0 and adx_rising)):
                note_skip(skip_cb, "S5_SKIP_HTF_SHIELD")
                return None
        else:
            if (d * eff_dr) < 0.0:
                note_skip(skip_cb, "S5_SKIP_DELTA_SIGN")
                return None
            if not (eff_at >= 0.80 or (d * eff_dr) >= 0.12):
                note_skip(skip_cb, "S5_SKIP_ABSORPTION_OR_DELTA")
                return None

        entry_px = bar.close
        rt_map = getattr(risk_cfg, "rt_cost_bps", None) if risk_cfg is not None else None
        floor_map = getattr(risk_cfg, "tier_sl_floor_bps", None) if risk_cfg is not None else None
        max_cr = float(getattr(risk_cfg, "max_cost_ratio", 0.20) or 0.20)
        tier_floor_dist = get_tier_sl_floor_dist(pair, entry_px, tier_sl_floor_bps=floor_map)

        if sniper_on and getattr(sniper_cfg, "sl_corridor_enabled", True):
            swing_dist = max(0.0, (bar.high - entry_px) if d == -1 else (entry_px - bar.low))
            sl_res = compute_structural_sl_corridor(
                pair=pair,
                direction=direction,
                entry_px=entry_px,
                atr15=eff_atr,
                d_swing_5bar_pct=(swing_dist / entry_px) if entry_px > 0 else 0.0,
                sl_bounds_pct=getattr(sniper_cfg, "sl_bounds_pct", None),
            )
            if not sl_res.passed:
                note_skip(skip_cb, "S5_SKIP_SL_CORRIDOR")
                return None
            sl_dist = max(tier_floor_dist, entry_px * sl_res.sl_pct)
            sl = entry_px - (d * sl_dist)
            mr_tp1_r = float(getattr(sniper_cfg, "mr_tp1_r", 1.2) or 1.2)
            tp1 = entry_px + d * (mr_tp1_r * sl_dist)
            tp2 = entry_px + d * ((mr_tp1_r + 0.8) * sl_dist)
            tp_pct_out = [1.0, 0.0, 0.0]
        else:
            if d == -1:
                bar_ext_dist = max(0.0, bar.high - entry_px) + (0.35 * eff_atr)
                sl_dist = max(tier_floor_dist, bar_ext_dist)
                sl = entry_px + sl_dist
                tp1 = vwap
                tp2 = vwap - (0.75 * sigma_vwap)
                reward_tp1 = entry_px - tp1
                reward_tp2 = entry_px - tp2
            else:
                bar_ext_dist = max(0.0, entry_px - bar.low) + (0.35 * eff_atr)
                sl_dist = max(tier_floor_dist, bar_ext_dist)
                sl = entry_px - sl_dist
                tp1 = vwap
                tp2 = vwap + (0.75 * sigma_vwap)
                reward_tp1 = tp1 - entry_px
                reward_tp2 = tp2 - entry_px

            # Require TP1 >= 0.75R and TP2 >= 1.50R (beyond TP1 in trade direction)
            if reward_tp1 < (0.75 * sl_dist) or reward_tp2 < (1.50 * sl_dist) or reward_tp2 <= reward_tp1:
                note_skip(skip_cb, "S5_SKIP_TP_R_MULTIPLE")
                return None
            tp_pct_out = [0.50, 0.50, 0.0]

        # Hard Cost Gate B0
        b0 = evaluate_b0_cost_gate(pair, entry_px, sl, max_cost_ratio=max_cr, rt_cost_bps_map=rt_map)
        if not b0.passed:
            note_skip(skip_cb, "S5_SKIP_B0_COST")
            return None

        z_core = abs(prev_z_vwap) / 1.8
        z_abs = clip_z(eff_at - 0.8)
        z_rot = clip_z((0.35 - eff_er16) * 4.0)
        passed, conf_raw, tier = self._confluence.evaluate(
            z_core=z_core,
            weighted_features=[(0.45, clip_z(abs(prev_z_vwap))), (0.35, z_abs), (0.20, z_rot)],
        )
        if not passed:
            note_skip(skip_cb, "S5_SKIP_CONFLUENCE")
            return None

        now_ms = int(bar.close_ts) if bar.close_ts > 0 else int(time.time() * 1000)
        max_chase = entry_px + (d * 0.25 * eff_atr)
        # _ak_patched v1.4.0-p3
        _d_num = 1 if (locals().get("d", 1) == 1 or direction == "LONG") else -1
        _px_ref = float(locals().get("entry_px", locals().get("c_t", 0.0)) or 0.0)
        _atr_ref = max(float(locals().get("eff_atr", locals().get("atr15", _px_ref * 0.005)) or (_px_ref * 0.005)), 1e-9)
        _is_xau = "XAU" in pair.upper()
        _ci_val = compute_chase_index(ext_atr=0.4, vwap_stretch_atr=0.5, rc_adr=0.3, age_5m_bars=1.0, is_xau=_is_xau)
        _ac_val = compute_anti_chase_and_limit(side=_d_num, c=_px_ref, vwap=_px_ref, vwap_std=0.5*_atr_ref, sess_open=_px_ref, adr14=4.0*_atr_ref, atr15=_atr_ref, origin_px=_px_ref, range_edge=_px_ref, fvg_mid=0.0, fvg_distal=0.0, disp_50=_px_ref, best_bid=0.0, best_ask=0.0, tick=0.0, min_sl_bps=25.0 if _is_xau else 45.0, is_xau=_is_xau)
        if _ci_val >= 0.70 or bool(_ac_val["veto_chase"]):
            note_skip(skip_cb, "S5_SKIP_CHASE")
            return None
        if "max_chase" in locals():
            max_chase = float(_ac_val["runaway_cancel"])
        return Candidate(
            sig_id=f"S5-{direction}-{norm_key}-{now_ms}",
            ts=now_ms,
            venue=venue_key or "coindcx",
            pair=pair,
            dir=direction,
            strat=self.STRAT_ID,
            ver=self.VERSION,
            entry_lo=float(entry_px * 0.9995),
            entry_hi=float(entry_px * 1.0005),
            sl=float(sl),
            tp=[float(tp1), float(tp2), 0.0],
            tp_pct=tp_pct_out,
            risk_pct=float(getattr(risk_cfg, "default_risk_pct", 0.005) or 0.005),
            notional_inr=5000.0,
            conf_raw=conf_raw,
            sub_scores=SubScores(
                setup=min(1.0, round(0.75 + 0.08 * abs(prev_z_vwap), 3)),
                align=0.84,
                regime=min(1.0, round(0.82 + max(0.0, 0.35 - eff_er16), 3)),
                rail=0.88,
                news=0.95,
            ),
            ttl_s=self.TTL_S,
            max_hold_h=self.MAX_HOLD_H,
            reason=(
                f"S5 VWAP reclaim {direction}: prev_z={prev_z_vwap:+.2f}->z={z_vwap_t:+.2f}, "
                f"A_t={eff_at:.2f}, dr={eff_dr:+.2f}, ER_16={eff_er16:.2f}"
            ),
            inval=[f"15m close beyond {sl:.4f}", "ER_16 > 0.35"],
            feature_vector=[prev_z_vwap, z_vwap_t, eff_at, eff_dr, eff_er16, vwap_drift, eff_atr],
            tier=tier,
            is_futures=True,
            atr_15=float(eff_atr),
            max_chase_px=float(max_chase),
        )
