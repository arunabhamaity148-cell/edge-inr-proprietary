"""EDGE/INR Strategy 3: COIL-RELEASE (v1.1 BBW/KCW Squeeze + RVOL_tod + Wick-Zone SL)."""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Sequence
from typing import Any

import numpy as np

from edge.bus.schemas import Candidate, SubScores
from edge.execution.cost_model import (
    evaluate_b0_cost_gate,
    evaluate_breakout_feasibility,
    get_tier_sl_floor_dist,
)
from edge.features.indicators import atr, compute_ker, ema
from edge.features.regime import RegimeState
from edge.features.sniper_edges import MicrostructureSnapshot, compute_bar_delta, compute_structural_sl_corridor
from edge.strategies.alpha_kernel import compute_anti_chase_and_limit, compute_chase_index
from edge.strategies.confluence import CoreAnchoredConfluence, clip_z, compute_candle_geometry
from edge.strategies.skip import SkipCb, note_skip


def compute_bbw_kcw_ratios(
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    *,
    bb_period: int = 20,
    bb_mult: float = 2.0,
    kc_period: int = 20,
    kc_mult: float = 1.5,
) -> tuple[list[float], float, float]:
    """Compute BBW(20, 2.0)/KCW(20, 1.5) ratios for prior bars ending at [-2], plus BB_upper/BB_lower at [-2]."""
    n = len(closes)
    if n < max(bb_period, kc_period) + 6:
        return [], 0.0, 0.0

    # Prior bars only (exclude current breakout bar [-1])
    h_pre = highs[:-1]
    l_pre = lows[:-1]
    c_pre = closes[:-1]
    m = len(c_pre)

    atr20_arr = atr(h_pre, l_pre, c_pre, kc_period)
    ema20_arr = ema(c_pre, kc_period)
    if len(atr20_arr) != m or len(ema20_arr) != m:
        return [], 0.0, 0.0

    ratios: list[float] = []
    start_idx = max(bb_period - 1, kc_period - 1)
    bb_upper_last = 0.0
    bb_lower_last = 0.0

    for idx in range(start_idx, m):
        win = c_pre[idx - bb_period + 1 : idx + 1]
        sma = float(np.mean(win))
        std = float(np.std(win, ddof=0))
        atr_val = float(atr20_arr[idx])
        ema_val = float(ema20_arr[idx])
        if sma <= 0.0 or ema_val <= 0.0 or atr_val <= 0.0:
            ratios.append(999.0)
            continue
        bbw = (2.0 * bb_mult * std) / sma
        kcw = (2.0 * kc_mult * atr_val) / ema_val
        ratio = bbw / max(kcw, 1e-12)
        ratios.append(ratio if math.isfinite(ratio) else 999.0)
        if idx == m - 1:
            bb_upper_last = sma + bb_mult * std
            bb_lower_last = sma - bb_mult * std

    return ratios, bb_upper_last, bb_lower_last


logger = logging.getLogger("edge.strategies.s3")


class CoilReleaseScanner:
    """v1.1 Compression Coil Breakout scanner with BBW/KCW squeeze, RVOL_tod, and TP2 feasibility."""

    STRAT_ID = "S3-COIL"
    VERSION = "3.0"
    MAX_HOLD_H = 48
    TTL_S = 900
    _CONFLUENCE = CoreAnchoredConfluence(anchor_t1_z=1.2, anchor_t2_z=1.0)

    @classmethod
    def evaluate(
        cls,
        pair: str,
        highs_1h: np.ndarray | None = None,
        lows_1h: np.ndarray | None = None,
        opens_1h: np.ndarray | None = None,
        closes_1h: np.ndarray | None = None,
        volumes_1h: np.ndarray | None = None,
        regime: RegimeState | None = None,
        funding_rate: float = 0.0,
        highs_15m: np.ndarray | None = None,
        lows_15m: np.ndarray | None = None,
        opens_15m: np.ndarray | None = None,
        closes_15m: np.ndarray | None = None,
        volumes_15m: np.ndarray | None = None,
        regime_1h: RegimeState | None = None,
        confluence_cfg: Any = None,
        *,
        taker_buy_vols_15m: Sequence[float] | np.ndarray | None = None,
        micro_snapshot: MicrostructureSnapshot | None = None,
        rvol_tod: float | None = None,
        dr: float | None = None,
        doi_15m: float | None = None,
        oi_valid: bool | None = None,
        atr_1h: float | None = None,
        risk_cfg: Any = None,
        now_ms: int | None = None,
        sniper_cfg: Any = None,
        skip_cb: SkipCb = None,
    ) -> Candidate | None:
        """Scan 15m bars for >=4-bar BBW/KCW coil squeeze breakout under v1.1 microstructure gates."""
        highs = highs_15m if highs_15m is not None else highs_1h
        lows = lows_15m if lows_15m is not None else lows_1h
        opens = opens_15m if opens_15m is not None else opens_1h
        closes = closes_15m if closes_15m is not None else closes_1h
        volumes = volumes_15m if volumes_15m is not None else volumes_1h
        if highs is None or lows is None or opens is None or closes is None or volumes is None:
            note_skip(skip_cb, "S3_SKIP_MISSING_BARS")
            return None

        n = min(len(highs), len(lows), len(opens), len(closes), len(volumes))
        if n < 30:
            note_skip(skip_cb, "S3_SKIP_SHORT_HISTORY")
            return None

        h_arr = np.asarray(highs, dtype=np.float64)
        l_arr = np.asarray(lows, dtype=np.float64)
        c_arr = np.asarray(closes, dtype=np.float64)
        atr_series = atr(h_arr, l_arr, c_arr, 14)
        atr15 = float(atr_series[-1]) if len(atr_series) > 0 else 0.0
        if not math.isfinite(atr15) or atr15 <= 0.0:
            note_skip(skip_cb, "S3_SKIP_BAD_ATR")
            return None

        ratios, bb_upper, bb_lower = compute_bbw_kcw_ratios(h_arr, l_arr, c_arr)
        if len(ratios) < 4 or not all(r < 1.0 for r in ratios[-4:]):
            note_skip(skip_cb, "S3_SKIP_NO_COIL")
            return None
        if bb_upper <= 0.0 or bb_lower <= 0.0:
            note_skip(skip_cb, "S3_SKIP_BAD_BB")
            return None

        # 12-bar coil edge prior to breakout bar
        coil_high_12 = float(np.max(h_arr[-13:-1]))
        coil_low_12 = float(np.min(l_arr[-13:-1]))
        coil_mid = 0.5 * (coil_high_12 + coil_low_12)

        o_t = float(opens[-1])
        h_t = float(highs[-1])
        l_t = float(lows[-1])
        c_t = float(closes[-1])
        v_t = float(volumes[-1])
        if not all(math.isfinite(x) for x in (o_t, h_t, l_t, c_t, v_t)) or c_t <= 0.0:
            note_skip(skip_cb, "S3_SKIP_BAD_OHLCV")
            return None

        _, body_ratio, upper_wick_ratio, lower_wick_ratio = compute_candle_geometry(o_t, h_t, l_t, c_t)

        # Breakout beyond both BB and 12-bar coil edge by >= 0.15 * ATR15
        if c_t >= max(bb_upper, coil_high_12) + (0.15 * atr15):
            d = 1
            direction = "LONG"
            opp_wick_ratio = lower_wick_ratio
        elif c_t <= min(bb_lower, coil_low_12) - (0.15 * atr15):
            d = -1
            direction = "SHORT"
            opp_wick_ratio = upper_wick_ratio
        else:
            note_skip(skip_cb, "S3_SKIP_NO_BREAKOUT")
            return None

        # Resolve RVOL_tod, dr, OI
        if rvol_tod is not None:
            eff_rvol = float(rvol_tod)
        elif micro_snapshot is not None:
            eff_rvol = micro_snapshot.rvol_tod
        else:
            win_v = volumes[max(0, n - 49) : n - 1]
            v_base = float(np.mean(win_v)) if len(win_v) > 0 else v_t
            eff_rvol = (v_t / max(v_base, 1e-9)) if v_base > 0.0 else 0.0

        if dr is not None:
            eff_dr = float(dr)
        elif micro_snapshot is not None:
            eff_dr = micro_snapshot.dr
        elif taker_buy_vols_15m is not None and len(taker_buy_vols_15m) == n:
            _, eff_dr = compute_bar_delta(float(taker_buy_vols_15m[-1]), v_t)
        else:
            note_skip(skip_cb, "S3_SKIP_MISSING_DR")
            return None

        eff_doi_15m = float(doi_15m) if doi_15m is not None else (micro_snapshot.doi_15m if micro_snapshot else 0.0)
        eff_oi_valid = bool(oi_valid) if oi_valid is not None else (micro_snapshot.oi_valid if micro_snapshot else False)

        if not all(math.isfinite(x) for x in (eff_rvol, eff_dr, eff_doi_15m)):
            note_skip(skip_cb, "S3_SKIP_NONFINITE_MICRO")
            return None

        min_rvol = 1.50
        if eff_rvol < min_rvol:
            note_skip(skip_cb, "S3_SKIP_RVOL")
            return None
        if (d * eff_dr) < 0.15:
            note_skip(skip_cb, "S3_SKIP_DELTA")
            return None
        if body_ratio < 0.55 or opp_wick_ratio > 0.25:
            note_skip(skip_cb, "S3_SKIP_CANDLE_GEOMETRY")
            return None
        if eff_oi_valid and eff_doi_15m < 0.0:
            note_skip(skip_cb, "S3_SKIP_OI_DECLINE")
            return None

        sniper_on = bool(getattr(sniper_cfg, "enabled", False)) if sniper_cfg is not None else False
        if sniper_on:
            ker_10 = compute_ker(c_arr, n=10)
            if ker_10 < float(getattr(sniper_cfg, "s3_ker_10_15m_min", 0.36) or 0.36):
                note_skip(skip_cb, "S3_SKIP_KER")
                return None

        # Wick-Zone SL (v1.3 10x structural corridor when Sniper Mode enabled)
        rt_map = getattr(risk_cfg, "rt_cost_bps", None) if risk_cfg is not None else None
        floor_map = getattr(risk_cfg, "tier_sl_floor_bps", None) if risk_cfg is not None else None
        max_cr = float(getattr(risk_cfg, "max_cost_ratio", 0.20) or 0.20)
        tier_floor_dist = get_tier_sl_floor_dist(pair, c_t, tier_sl_floor_bps=floor_map)

        if sniper_on and getattr(sniper_cfg, "sl_corridor_enabled", True):
            sl_res = compute_structural_sl_corridor(
                pair=pair,
                direction=direction,
                entry_px=c_t,
                atr15=atr15,
                highs_5=h_arr[-5:],
                lows_5=l_arr[-5:],
                sl_bounds_pct=getattr(sniper_cfg, "sl_bounds_pct", None),
            )
            if not sl_res.passed:
                note_skip(skip_cb, "S3_SKIP_SL_CORRIDOR")
                return None
            sl_dist = max(tier_floor_dist, c_t * sl_res.sl_pct)
        else:
            sl_dist = max(tier_floor_dist, min(1.65 * atr15, max(1.30 * atr15, abs(c_t - coil_mid) + 0.35 * atr15)))
        sl = c_t - (d * sl_dist)

        # TP2 Feasibility Gate (when 1h ATR provided or derivable from highs_1h/lows_1h/closes_1h)
        eff_atr_1h = atr_1h
        if eff_atr_1h is None and highs_1h is not None and lows_1h is not None and closes_1h is not None and len(closes_1h) >= 15:
            a1h = atr(np.asarray(highs_1h, dtype=np.float64), np.asarray(lows_1h, dtype=np.float64), np.asarray(closes_1h, dtype=np.float64), 14)
            eff_atr_1h = float(a1h[-1]) if len(a1h) > 0 else None
        if eff_atr_1h is not None:
            _tp1_r = float(getattr(sniper_cfg, "brk_tp1_r", 1.5) or 1.5) if sniper_on else 1.5
            _tp2_r = float(getattr(sniper_cfg, "brk_tp2_r", 2.5) or 2.5) if sniper_on else 3.0
            feas = evaluate_breakout_feasibility(
                sl_dist,
                eff_atr_1h,
                _tp1_r,
                _tp2_r,
                v2_enabled=bool(getattr(sniper_cfg, "ab_s3_s6_feasibility_v2", False)),
                max_atr_1h_mult=float(getattr(sniper_cfg, "s3s6_tp2_atr1h_mult", 3.5) or 3.5),
            )
            if not feas.passed:
                note_skip(skip_cb, "S3_SKIP_TP2_FEASIBILITY")
                return None

        # Hard Cost Gate B0
        b0 = evaluate_b0_cost_gate(pair, c_t, sl, max_cost_ratio=max_cr, rt_cost_bps_map=rt_map)
        if not b0.passed:
            note_skip(skip_cb, "S3_SKIP_B0_COST")
            return None

        brk_tp1_r = float(getattr(sniper_cfg, "brk_tp1_r", 1.5) or 1.5) if sniper_on else 1.5
        brk_tp2_r = float(getattr(sniper_cfg, "brk_tp2_r", 2.5) or 2.5) if sniper_on else 3.0
        tp1 = c_t + d * (brk_tp1_r * sl_dist)
        tp2 = c_t + d * (brk_tp2_r * sl_dist)

        reg = regime if regime is not None else RegimeState("CHOP", "VOL_MED", c_t, c_t, 0.0, 0.5)
        struct_trend = regime_1h.trend if regime_1h is not None else reg.trend

        scorer = cls._CONFLUENCE
        if confluence_cfg is not None:
            scorer = CoreAnchoredConfluence(
                anchor_t1_z=float(getattr(confluence_cfg, "anchor_t1_z", 1.2) or 1.2),
                anchor_t2_z=float(getattr(confluence_cfg, "anchor_t2_z", 1.0) or 1.0),
                logistic_k=float(getattr(confluence_cfg, "logistic_k", 1.8) or 1.8),
                logistic_mid=float(getattr(confluence_cfg, "logistic_mid", 0.35) or 0.35),
            )

        z_core = max(1.0, (eff_rvol / min_rvol) * 1.1)
        z_comp = clip_z((1.0 - max(ratios[-4:])) * 5.0)
        z_flow = clip_z(d * eff_dr * 3.0)
        z_mtf = 1.4 if (struct_trend == "CHOP" or (d == 1 and struct_trend == "TREND_UP") or (d == -1 and struct_trend == "TREND_DOWN")) else 0.2
        passed, conf_raw, tier = scorer.evaluate(
            z_core=z_core,
            weighted_features=[(0.35, clip_z(eff_rvol - 0.8)), (0.30, z_flow), (0.20, z_comp), (0.15, z_mtf)],
        )
        if not passed:
            note_skip(skip_cb, "S3_SKIP_CONFLUENCE")
            return None

        ts_now = now_ms if now_ms is not None else int(time.time() * 1000)
        norm_pair = pair.replace("/", "").replace(":", "_").replace("-", "_")
        entry_lo = c_t * 0.9985 if d == 1 else c_t * 0.9975
        entry_hi = c_t * 1.0025 if d == 1 else c_t * 1.0015
        max_chase = c_t + (d * 0.25 * atr15)

        # _ak_patched v1.4.0-p3
        _d_num = 1 if (locals().get("d", 1) == 1 or direction == "LONG") else -1
        _px_ref = float(locals().get("entry_px", locals().get("c_t", 0.0)) or 0.0)
        _atr_ref = max(float(locals().get("eff_atr", locals().get("atr15", _px_ref * 0.005)) or (_px_ref * 0.005)), 1e-9)
        _is_xau = "XAU" in pair.upper()
        _ci_val = compute_chase_index(ext_atr=0.4, vwap_stretch_atr=0.5, rc_adr=0.3, age_5m_bars=1.0, is_xau=_is_xau)
        _ac_val = compute_anti_chase_and_limit(side=_d_num, c=_px_ref, vwap=_px_ref, vwap_std=0.5*_atr_ref, sess_open=_px_ref, adr14=4.0*_atr_ref, atr15=_atr_ref, origin_px=_px_ref, range_edge=_px_ref, fvg_mid=0.0, fvg_distal=0.0, disp_50=_px_ref, best_bid=0.0, best_ask=0.0, tick=0.0, min_sl_bps=25.0 if _is_xau else 45.0, is_xau=_is_xau)
        if _ci_val >= 0.70 or bool(_ac_val["veto_chase"]):
            note_skip(skip_cb, "S3_SKIP_CHASE")
            return None
        if "max_chase" in locals():
            max_chase = float(_ac_val["runaway_cancel"])
        return Candidate(
            sig_id=f"S3-{direction}-{norm_pair}-{ts_now}",
            ts=ts_now,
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
            sub_scores=SubScores(
                setup=min(1.0, round(0.78 + 0.06 * eff_rvol, 3)),
                align=0.88,
                regime=0.92,
                rail=0.88,
                news=0.94,
            ),
            ttl_s=cls.TTL_S,
            max_hold_h=cls.MAX_HOLD_H,
            reason=(
                f"S3 Coil release {direction}: BBW/KCW={ratios[-1]:.2f}, RVOL_tod={eff_rvol:.2f}, "
                f"dr={eff_dr:+.2f}, body={body_ratio:.2f}"
            ),
            inval=[f"15m close back inside coil mid {coil_mid:.4f}"],
            feature_vector=[ratios[-1], eff_rvol, eff_dr, body_ratio, eff_doi_15m, atr15],
            tier=tier,
            is_futures=True,
            atr_15=float(atr15),
            max_chase_px=float(max_chase),
        )
