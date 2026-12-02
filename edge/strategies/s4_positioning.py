"""EDGE/INR Strategy 4: POSN-FADE (v1.1 Squeeze Guard + Schmitt Trigger + Sweep Confirmation)."""

from __future__ import annotations

import math
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from edge.strategies.alpha_kernel import compute_chase_index, compute_cts
from edge.bus.schemas import Candidate, SubScores
from edge.execution.cost_model import evaluate_b0_cost_gate, extract_base_coin, get_tier_sl_floor_dist
from edge.features.indicators import atr
from edge.features.regime import RegimeState
from edge.features.sniper_edges import (
    MicrostructureSnapshot,
    compute_absorption_ratio,
    compute_bar_delta,
    compute_kaufman_er,
    compute_structural_sl_corridor,
)
from edge.strategies.confluence import CoreAnchoredConfluence, clip_z, detect_sweep_reclaim


@dataclass(slots=True)
class SchmittEpisodeState:
    """Per-(symbol, side) Schmitt Trigger state: ARMED <-> CONSUMED."""

    status: str = "ARMED"
    below_one_streak: int = 0
    last_bar_ts: int = 0


def is_near_funding_settlement(ts_val: int | float, symbol: str, window_s: float = 1800.0) -> bool:
    """Return True if timestamp lies within +/- window_s (default 30m) of funding settlement."""
    if not math.isfinite(float(ts_val)) or ts_val <= 0:
        return False
    ts_s = float(ts_val) / 1000.0 if ts_val > 1e11 else float(ts_val)
    coin = extract_base_coin(symbol)
    interval_s = 14400.0 if coin == "XAU" else 28800.0  # 4h XAUUSDT, 8h default
    rem = ts_s % interval_s
    dist_s = min(rem, interval_s - rem)
    return dist_s <= window_s


class PositioningFadeScanner:
    """v1.1 Positioning Fade with Squeeze/Trend Veto, Schmitt Episode Lock & Sweep Confirmation."""

    STRAT_ID = "S4-POSN"
    VERSION = "2.0"
    MAX_HOLD_H = 24
    TTL_S = 600
    _CONFLUENCE = CoreAnchoredConfluence(anchor_t1_z=1.2, anchor_t2_z=1.0)
    _DEFAULT_SCHMITT: dict[tuple[str, str], SchmittEpisodeState] = {}

    @classmethod
    def reset_default_state(cls) -> None:
        cls._DEFAULT_SCHMITT.clear()

    @classmethod
    def _update_schmitt_rearm(
        cls,
        registry: dict[tuple[str, str], SchmittEpisodeState],
        norm_sym: str,
        side: str,
        abs_fz: float,
        bar_ts: int = 0,
    ) -> SchmittEpisodeState:
        key = (norm_sym, side)
        st = registry.get(key)
        if st is None:
            st = SchmittEpisodeState()
            registry[key] = st
        if bar_ts > 0 and bar_ts <= st.last_bar_ts:
            return st
        if bar_ts > 0:
            st.last_bar_ts = bar_ts

        if st.status == "CONSUMED":
            if abs_fz < 1.0:
                st.below_one_streak += 1
                if st.below_one_streak >= 2:
                    st.status = "ARMED"
                    st.below_one_streak = 0
            else:
                st.below_one_streak = 0
        return st

    @classmethod
    def evaluate(
        cls,
        pair: str,
        current_px: float,
        funding_z: float,
        delta_oi_4h_pct: float = 0.0,
        highs_1h: np.ndarray | None = None,
        lows_1h: np.ndarray | None = None,
        closes_1h: np.ndarray | None = None,
        regime: RegimeState | None = None,
        sweep_failure: bool = True,
        highs_15m: np.ndarray | Sequence[float] | None = None,
        lows_15m: np.ndarray | Sequence[float] | None = None,
        closes_15m: np.ndarray | Sequence[float] | None = None,
        regime_1h: RegimeState | None = None,
        confluence_cfg: Any = None,
        *,
        opens_15m: np.ndarray | Sequence[float] | None = None,
        volumes_15m: np.ndarray | Sequence[float] | None = None,
        taker_buy_vols_15m: np.ndarray | Sequence[float] | None = None,
        micro_snapshot: MicrostructureSnapshot | None = None,
        absorption_ratio: float | None = None,
        dr: float | None = None,
        z_cvd_div: float | None = None,
        doi_15m: float | None = None,
        doi_45m: float | None = None,
        oi_valid: bool | None = None,
        er_16: float | None = None,
        ts_ms: int | float | None = None,
        schmitt_registry: dict[tuple[str, str], SchmittEpisodeState] | None = None,
        risk_cfg: Any = None,
        sniper_cfg: Any = None,
    ) -> Candidate | None:
        """Scan S4 Positioning Fade with Hard Veto, Schmitt Trigger, Settlement Suppression, and Sweep_d."""
        highs = highs_15m if highs_15m is not None else highs_1h
        lows = lows_15m if lows_15m is not None else lows_1h
        closes = closes_15m if closes_15m is not None else closes_1h
        if (
            not (math.isfinite(current_px) and math.isfinite(funding_z))
            or current_px <= 0.0
            or highs is None
            or lows is None
            or closes is None
            or opens_15m is None
        ):
            return None

        n = min(len(opens_15m), len(highs), len(lows), len(closes))
        if n < 21:
            return None

        if not math.isfinite(funding_z) or funding_z == 0.0:
            return None

        c_sign = 1 if funding_z > 0.0 else -1
        d = -c_sign
        direction = "LONG" if d == 1 else "SHORT"
        norm_sym = extract_base_coin(pair) or pair.upper()
        reg_store = schmitt_registry if schmitt_registry is not None else cls._DEFAULT_SCHMITT
        bar_ts_int = int(ts_ms) if ts_ms is not None else 0

        # Always advance Schmitt re-arm logic on each bar for both sides when funding_z < 1.0
        opp_side = "SHORT" if direction == "LONG" else "LONG"
        cls._update_schmitt_rearm(reg_store, norm_sym, opp_side, abs(funding_z), bar_ts=bar_ts_int)
        st = cls._update_schmitt_rearm(reg_store, norm_sym, direction, abs(funding_z), bar_ts=bar_ts_int)

        # Suppress within 30m of funding settlement (4h XAUUSDT, 8h default)
        if ts_ms is not None and is_near_funding_settlement(ts_ms, pair, window_s=1800.0):
            return None

        if st.status != "ARMED" or abs(funding_z) < 1.85:
            return None

        h_arr = np.asarray(highs, dtype=np.float64)
        l_arr = np.asarray(lows, dtype=np.float64)
        c_arr = np.asarray(closes, dtype=np.float64)
        atr_series = atr(h_arr, l_arr, c_arr, 14)
        atr15 = float(atr_series[-1]) if len(atr_series) > 0 else 0.0
        if not math.isfinite(atr15) or atr15 <= 0.0:
            return None

        # Resolve microstructure
        if dr is not None:
            eff_dr = float(dr)
        elif micro_snapshot is not None:
            eff_dr = micro_snapshot.dr
        elif taker_buy_vols_15m is not None and volumes_15m is not None and len(volumes_15m) == n:
            _, eff_dr = compute_bar_delta(float(taker_buy_vols_15m[-1]), float(volumes_15m[-1]))
        else:
            return None

        if absorption_ratio is not None:
            eff_at = float(absorption_ratio)
        elif micro_snapshot is not None:
            eff_at = micro_snapshot.absorption_ratio
        elif taker_buy_vols_15m is not None and volumes_15m is not None and len(volumes_15m) == n:
            win_v = volumes_15m[max(0, n - 49) : n - 1]
            v_base = float(np.mean(win_v)) if len(win_v) > 0 else float(volumes_15m[-1])
            b_delta, _ = compute_bar_delta(float(taker_buy_vols_15m[-1]), float(volumes_15m[-1]))
            eff_at = compute_absorption_ratio(b_delta, v_base, float(closes[-1]), float(opens_15m[-1]), atr15)
        else:
            return None

        eff_z_div = float(z_cvd_div) if z_cvd_div is not None else (micro_snapshot.z_cvd_div if micro_snapshot else 0.0)
        eff_doi_15m = float(doi_15m) if doi_15m is not None else (micro_snapshot.doi_15m if micro_snapshot else 0.0)
        eff_doi_45m = float(doi_45m) if doi_45m is not None else (micro_snapshot.doi_45m if micro_snapshot else 0.0)
        eff_oi_valid = bool(oi_valid) if oi_valid is not None else (micro_snapshot.oi_valid if micro_snapshot else False)
        eff_er16 = (
            float(er_16)
            if er_16 is not None
            else (micro_snapshot.er_16 if micro_snapshot is not None else compute_kaufman_er(closes, 16))
        )

        if not all(math.isfinite(x) for x in (eff_dr, eff_at, eff_z_div, eff_doi_15m, eff_doi_45m, eff_er16)):
            return None

        # Hard Veto (Squeeze / Trend)
        if eff_oi_valid and (eff_doi_15m > 0.0035 or eff_doi_45m > 0.0080) and ((c_sign * eff_dr) > 0.18):
            return None
        if eff_er16 >= 0.45 and len(closes) >= 17:
            c_diff = float(closes[-1]) - float(closes[-17])
            trend_sign = 1 if c_diff > 0.0 else (-1 if c_diff < 0.0 else 0)
            if trend_sign == c_sign:
                return None

        # Confirmation: Sweep_d(t or t-1) OR extreme funding (|fz| >= 2.5) + price stall
        swept, wick_extreme = detect_sweep_reclaim(d, opens_15m, highs, lows, closes, atr15)
        if not swept and n >= 22:
            swept_prev, wick_prev = detect_sweep_reclaim(
                d, opens_15m[:-1], highs[:-1], lows[:-1], closes[:-1], atr15
            )
            if swept_prev:
                swept = True
                wick_extreme = wick_prev
        if not swept:
            o_last = float(opens_15m[-1])
            c_last = float(closes[-1])
            if abs(funding_z) >= 2.5 and abs(c_last - o_last) < (0.35 * atr15) and (d * eff_dr) >= 0.05:
                swept = True
                wick_extreme = float(lows[-1]) if d == 1 else float(highs[-1])
        if not swept:
            return None

        oi_confirm = (not eff_oi_valid) or (eff_doi_15m <= -0.0025) or (eff_doi_15m <= 0.0015 and eff_at >= 1.30)
        if not oi_confirm:
            return None

        flow_confirm = ((c_sign * eff_dr) <= 0.05) or ((c_sign * eff_z_div) >= 1.50)
        if not flow_confirm:
            return None

        rt_map = getattr(risk_cfg, "rt_cost_bps", None) if risk_cfg is not None else None
        floor_map = getattr(risk_cfg, "tier_sl_floor_bps", None) if risk_cfg is not None else None
        max_cr = float(getattr(risk_cfg, "max_cost_ratio", 0.20) or 0.20)
        sniper_on = bool(getattr(sniper_cfg, "enabled", False)) if sniper_cfg is not None else False
        tier_floor_dist = get_tier_sl_floor_dist(pair, current_px, tier_sl_floor_bps=floor_map)
        if sniper_on and getattr(sniper_cfg, "sl_corridor_enabled", True):
            sl_res = compute_structural_sl_corridor(
                pair=pair,
                direction=direction,
                entry_px=current_px,
                atr15=atr15,
                highs_5=highs[-5:],
                lows_5=lows[-5:],
                sl_bounds_pct=getattr(sniper_cfg, "sl_bounds_pct", None),
            )
            if not sl_res.passed:
                return None
            sl_dist = max(tier_floor_dist, current_px * sl_res.sl_pct)
        else:
            sl_dist = max(tier_floor_dist, abs(wick_extreme - current_px) + (0.25 * atr15))
        sl = current_px - (d * sl_dist)

        b0 = evaluate_b0_cost_gate(pair, current_px, sl, max_cost_ratio=max_cr, rt_cost_bps_map=rt_map)
        if not b0.passed:
            return None

        brk_tp1_r = float(getattr(sniper_cfg, "brk_tp1_r", 1.5) or 1.5) if sniper_on else 1.5
        brk_tp2_r = float(getattr(sniper_cfg, "brk_tp2_r", 2.5) or 2.5) if sniper_on else 3.0
        tp1 = current_px + d * (brk_tp1_r * sl_dist)
        tp2 = current_px + d * (brk_tp2_r * sl_dist)

        scorer = cls._CONFLUENCE
        if confluence_cfg is not None:
            scorer = CoreAnchoredConfluence(
                anchor_t1_z=float(getattr(confluence_cfg, "anchor_t1_z", 1.2) or 1.2),
                anchor_t2_z=float(getattr(confluence_cfg, "anchor_t2_z", 1.0) or 1.0),
                logistic_k=float(getattr(confluence_cfg, "logistic_k", 1.8) or 1.8),
                logistic_mid=float(getattr(confluence_cfg, "logistic_mid", 0.35) or 0.35),
            )

        z_core = abs(funding_z) / 1.6
        z_sweep = 1.6
        z_flow = clip_z(max(-c_sign * eff_dr * 3.0, c_sign * eff_z_div))
        z_oi = clip_z((-eff_doi_15m * 200.0) if eff_oi_valid else 0.5)
        passed, conf_raw, tier = scorer.evaluate(
            z_core=z_core,
            weighted_features=[(0.40, clip_z(abs(funding_z))), (0.25, z_sweep), (0.20, z_flow), (0.15, z_oi)],
        )
        if not passed:
            return None

        # Consume Schmitt trigger episode only when trade fires
        st.status = "CONSUMED"
        st.below_one_streak = 0

        now_ms_out = int(ts_ms) if (ts_ms is not None and ts_ms > 0) else int(time.time() * 1000)
        norm_pair = pair.replace("/", "").replace(":", "_").replace("-", "_")
        entry_lo = current_px * 0.998 if d == 1 else current_px * 0.999
        entry_hi = current_px * 1.001 if d == 1 else current_px * 1.002
        max_chase = current_px + (d * 0.25 * atr15)

        # _ak_patched v1.4.0-p3
        _d_num = 1 if direction == "LONG" else -1
        _px_ref = float(locals().get("current_px", locals().get("mid", 0.0)) or 0.0)
        _atr_ref = max(float(locals().get("atr15", _px_ref * 0.005) or (_px_ref * 0.005)), 1e-9)
        _z_f_real = float(locals().get("funding_z", 0.0) or 0.0)
        _z_oi_real = float(locals().get("eff_doi_15m", 0.0) or 0.0) * 100.0
        _z_dr_real = float(locals().get("eff_dr", 0.0) or 0.0) * 2.0
        _cts_l, _cts_s = compute_cts(z_oi_1h=_z_oi_real, z_fund=_z_f_real, z_basis=_z_dr_real, ret_1h_atr=0.2)
        _cts_dir = _cts_l if _d_num == 1 else _cts_s
        if _cts_dir >= 2.2:
            return None
        if _cts_dir >= 1.8 and "conf_raw" in locals():
            conf_raw = min(1.0, round(float(conf_raw) + 0.05, 3))
        return Candidate(
            sig_id=f"S4-{direction}-{norm_pair}-{now_ms_out}",
            ts=now_ms_out,
            venue="coindcx",
            pair=pair,
            dir=direction,
            strat=cls.STRAT_ID,
            ver=cls.VERSION,
            entry_lo=float(entry_lo),
            entry_hi=float(entry_hi),
            sl=float(sl),
            tp=[float(tp1), float(tp2), 0.0],
            tp_pct=[0.50, 0.50, 0.0],
            risk_pct=float(getattr(risk_cfg, "default_risk_pct", 0.005) or 0.005),
            notional_inr=5000.0,
            conf_raw=conf_raw,
            sub_scores=SubScores(setup=0.92, align=0.88, regime=0.86, rail=0.90, news=0.95),
            ttl_s=cls.TTL_S,
            max_hold_h=cls.MAX_HOLD_H,
            reason=(
                f"S4 Schmitt fade {direction}: fz={funding_z:+.2f}, A_t={eff_at:.2f}, "
                f"dr={eff_dr:+.2f}, ER_16={eff_er16:.2f}"
            ),
            inval=[f"15m close beyond {sl:.4f}"],
            feature_vector=[funding_z, eff_at, eff_dr, eff_z_div, eff_doi_15m, eff_er16, atr15],
            tier=tier,
            is_futures=True,
            atr_15=float(atr15),
            max_chase_px=float(max_chase),
        )
