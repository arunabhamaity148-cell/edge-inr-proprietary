"""EDGE/INR Strategy 2: SWEEP-FAIL (v1.1 Sweep + Reclaim + Absorption + Delta/OI)."""

from __future__ import annotations

import math
import time
from collections.abc import Sequence
from typing import Any

import numpy as np

from edge.bus.schemas import Candidate, SubScores
from edge.strategies.alpha_kernel import (
    compute_anti_chase_and_limit,
    compute_oifs,
    compute_pai,
    compute_smt_struct,
    compute_vra_icr,
)

from edge.execution.cost_model import evaluate_b0_cost_gate, get_tier_sl_floor_dist
from edge.features.indicators import atr, compute_wick_and_clv
from edge.features.regime import RegimeState
from edge.features.sniper_edges import (
    MicrostructureSnapshot,
    compute_absorption_ratio,
    compute_bar_delta,
    compute_sniper_absorption,
    compute_structural_sl_corridor,
)
from edge.strategies.confluence import (
    CoreAnchoredConfluence,
    clip_z,
    compute_adx_pure,
    compute_candle_geometry,
    detect_sweep_reclaim,
)


class SweepFailScanner:
    """v1.1 Sweep + Reclaim scanner (15m trigger + 1H ADX_1h < 34)."""

    STRAT_ID = "S2-SWEEP"
    VERSION = "4.0"
    MAX_HOLD_H = 36
    TTL_S = 300
    _CONFLUENCE = CoreAnchoredConfluence(anchor_t1_z=1.2, anchor_t2_z=1.0)

    @classmethod
    def evaluate(
        cls,
        pair: str,
        highs_15m: np.ndarray | Sequence[float],
        lows_15m: np.ndarray | Sequence[float],
        opens_15m: np.ndarray | Sequence[float],
        closes_15m: np.ndarray | Sequence[float],
        volumes_15m: np.ndarray | Sequence[float],
        regime: RegimeState | None = None,
        funding_z: float = 0.0,
        regime_1h: RegimeState | None = None,
        confluence_cfg: Any = None,
        *,
        taker_buy_vols_15m: np.ndarray | Sequence[float] | None = None,
        micro_snapshot: MicrostructureSnapshot | None = None,
        absorption_ratio: float | None = None,
        dr: float | None = None,
        z_cvd_div: float | None = None,
        doi_15m: float | None = None,
        oi_valid: bool | None = None,
        adx_1h: float | None = None,
        highs_1h: np.ndarray | Sequence[float] | None = None,
        lows_1h: np.ndarray | Sequence[float] | None = None,
        closes_1h: np.ndarray | Sequence[float] | None = None,
        risk_cfg: Any = None,
        now_ms: int | None = None,
        is_closed: bool = True,
        rvol_tod: float | None = None,
        sniper_cfg: Any = None,
    ) -> Candidate | None:
        """Evaluate v1.1/v1.3 S2-SWEEP trigger with closed-bar wick/CLV & absorption gates."""
        if not is_closed:
            return None
        n = min(len(highs_15m), len(lows_15m), len(opens_15m), len(closes_15m), len(volumes_15m))
        if n < 22:
            return None

        h_arr = np.asarray(highs_15m, dtype=np.float64)
        l_arr = np.asarray(lows_15m, dtype=np.float64)
        c_arr = np.asarray(closes_15m, dtype=np.float64)
        atr_series = atr(h_arr, l_arr, c_arr, 14)
        atr15 = float(atr_series[-1]) if len(atr_series) > 0 else 0.0
        if not math.isfinite(atr15) or atr15 <= 0.0:
            return None

        # Resolve 1H ADX < 34 gate (fail-closed if non-finite)
        eff_adx_1h = adx_1h
        if eff_adx_1h is None and highs_1h is not None and lows_1h is not None and closes_1h is not None:
            eff_adx_1h = compute_adx_pure(highs_1h, lows_1h, closes_1h, 14)
        if eff_adx_1h is None or not math.isfinite(eff_adx_1h) or eff_adx_1h >= 34.0:
            return None

        o_t = float(opens_15m[-1])
        h_t = float(highs_15m[-1])
        l_t = float(lows_15m[-1])
        c_t = float(closes_15m[-1])
        v_t = float(volumes_15m[-1])
        if not all(math.isfinite(x) for x in (o_t, h_t, l_t, c_t, v_t)) or c_t <= 0.0:
            return None

        _, body_ratio, _, _ = compute_candle_geometry(o_t, h_t, l_t, c_t)
        if body_ratio > 0.45:
            return None

        # Resolve v1.1 microstructure metrics
        if dr is not None:
            eff_dr = float(dr)
        elif micro_snapshot is not None:
            eff_dr = micro_snapshot.dr
        elif taker_buy_vols_15m is not None and len(taker_buy_vols_15m) == n:
            _, eff_dr = compute_bar_delta(float(taker_buy_vols_15m[-1]), v_t)
        else:
            return None

        if absorption_ratio is not None:
            eff_at = float(absorption_ratio)
        elif micro_snapshot is not None:
            eff_at = micro_snapshot.absorption_ratio
        elif taker_buy_vols_15m is not None and len(taker_buy_vols_15m) == n:
            win = volumes_15m[max(0, n - 49) : n - 1]
            v_base = float(np.mean(win)) if len(win) > 0 else v_t
            b_delta, _ = compute_bar_delta(float(taker_buy_vols_15m[-1]), v_t)
            eff_at = compute_absorption_ratio(b_delta, v_base, c_t, o_t, atr15)
        else:
            return None

        eff_z_div = float(z_cvd_div) if z_cvd_div is not None else (micro_snapshot.z_cvd_div if micro_snapshot else 0.0)
        eff_doi_15m = float(doi_15m) if doi_15m is not None else (micro_snapshot.doi_15m if micro_snapshot else 0.0)
        eff_oi_valid = bool(oi_valid) if oi_valid is not None else (micro_snapshot.oi_valid if micro_snapshot else False)

        if not all(math.isfinite(x) for x in (eff_at, eff_dr, eff_z_div, eff_doi_15m)):
            return None
        eff_rvol = float(rvol_tod) if rvol_tod is not None else (micro_snapshot.rvol_tod if micro_snapshot is not None else 0.0)
        sniper_on = bool(getattr(sniper_cfg, 'enabled', False)) if sniper_cfg is not None else False
        if not sniper_on and not ((eff_at >= 0.85) or (eff_rvol >= 1.60 and body_ratio <= 0.40)):
            return None
        if eff_oi_valid and eff_doi_15m > 0.0030:
            return None

        reg = regime if regime is not None else RegimeState("CHOP", "VOL_MED", c_t, c_t, 0.0, 0.5)
        scorer = cls._CONFLUENCE
        if confluence_cfg is not None:
            scorer = CoreAnchoredConfluence(
                anchor_t1_z=float(getattr(confluence_cfg, "anchor_t1_z", 1.2) or 1.2),
                anchor_t2_z=float(getattr(confluence_cfg, "anchor_t2_z", 1.0) or 1.0),
                logistic_k=float(getattr(confluence_cfg, "logistic_k", 1.8) or 1.8),
                logistic_mid=float(getattr(confluence_cfg, "logistic_mid", 0.35) or 0.35),
            )

        rt_map = getattr(risk_cfg, "rt_cost_bps", None) if risk_cfg is not None else None
        floor_map = getattr(risk_cfg, "tier_sl_floor_bps", None) if risk_cfg is not None else None
        max_cr = float(getattr(risk_cfg, "max_cost_ratio", 0.20) or 0.20)

        wc = compute_wick_and_clv(o_t, h_t, l_t, c_t)
        h20_ref = float(np.max(h_arr[-21:-1]))
        l20_ref = float(np.min(l_arr[-21:-1]))
        for d in (1, -1):
            swept, wick_extreme = detect_sweep_reclaim(d, opens_15m, highs_15m, lows_15m, closes_15m, atr15)
            if not swept:
                continue
            if not ((d * eff_dr >= -0.05) or (-d * eff_z_div >= 1.35)):
                continue

            if sniper_on:
                clv_min = float(getattr(sniper_cfg, "clv_min", 0.60) or 0.60)
                wick_min = float(getattr(sniper_cfg, "wick_ratio_min", 0.45) or 0.45)
                clv_dir = wc["clv_long"] if d == 1 else wc["clv_short"]
                wick_dir = wc["lower_wick_ratio"] if d == 1 else wc["upper_wick_ratio"]
                if clv_dir < clv_min or wick_dir < wick_min:
                    continue
                if eff_rvol < float(getattr(sniper_cfg, "s2_rvol_tod_min", 1.75) or 1.75):
                    continue
                a_t_sniper = compute_sniper_absorption(eff_rvol, wc["body_eff"], wick_dir)
                if a_t_sniper < float(getattr(sniper_cfg, "s2_a_t_sniper_min", 0.50) or 0.50):
                    continue
                pen_min = float(getattr(sniper_cfg, "s2_sweep_min_atr", 0.15) or 0.15) * atr15
                pen_max = float(getattr(sniper_cfg, "s2_sweep_max_atr", 0.90) or 0.90) * atr15
                if d == 1:
                    pen = l20_ref - l_t
                    reclosed_inside = c_t > l20_ref
                else:
                    pen = h_t - h20_ref
                    reclosed_inside = c_t < h20_ref
                if not (pen_min <= pen <= pen_max and reclosed_inside):
                    continue

            direction = "LONG" if d == 1 else "SHORT"
            tier_floor_dist = get_tier_sl_floor_dist(pair, c_t, tier_sl_floor_bps=floor_map)
            if sniper_on and getattr(sniper_cfg, "sl_corridor_enabled", True):
                sl_res = compute_structural_sl_corridor(
                    pair=pair,
                    direction=direction,
                    entry_px=c_t,
                    atr15=atr15,
                    highs_5=highs_15m[-5:],
                    lows_5=lows_15m[-5:],
                    sl_bounds_pct=getattr(sniper_cfg, "sl_bounds_pct", None),
                )
                if not sl_res.passed:
                    continue
                sl_dist = max(tier_floor_dist, c_t * sl_res.sl_pct)
            else:
                raw_stop_dist = abs(wick_extreme - c_t) + (0.25 * atr15)
                sl_dist = max(tier_floor_dist, raw_stop_dist)
            sl = c_t - (d * sl_dist)

            b0 = evaluate_b0_cost_gate(pair, c_t, sl, max_cost_ratio=max_cr, rt_cost_bps_map=rt_map)
            if not b0.passed:
                continue

            if sniper_on:
                mr_tp1_r = float(getattr(sniper_cfg, "mr_tp1_r", 1.2) or 1.2)
                tp1 = c_t + d * (mr_tp1_r * sl_dist)
                tp2 = c_t + d * ((mr_tp1_r + 0.8) * sl_dist)
                tp_pct_out = [1.0, 0.0, 0.0]
            else:
                tp1 = c_t + d * (1.5 * sl_dist)
                tp2 = c_t + d * (3.0 * sl_dist)
                tp_pct_out = [0.50, 0.50, 0.0]

            z_core = max(1.0, eff_at / 1.5)
            z_abs = clip_z(eff_at - 1.0)
            _is_xau = "XAU" in pair.upper()
            _is_leader = any(x in pair.upper() for x in ("BTC", "ETH"))
            _o_t = float(opens_15m[-1]) if len(opens_15m) else float(c_t)
            _h_t = float(highs_15m[-1]) if len(highs_15m) else float(c_t)
            _l_t = float(lows_15m[-1]) if len(lows_15m) else float(c_t)
            _vol_t = max(float(volumes_15m[-1]) if len(volumes_15m) else 0.0, 1e-9)
            _qv_t = max(_vol_t * float(c_t), 1e-9)
            _rvol_est = max(1.0, float(eff_dr) + 1.8) if abs(float(eff_dr)) > 0 else 2.0
            _ema20_vol = _vol_t / max(_rvol_est, 1.0)
            _ema20_illiq = 1e-7
            _vra, _icr = compute_vra_icr(
                o=_o_t, h=_h_t, l=_l_t, c=c_t,
                vol=_vol_t, qv=_qv_t, ema20_vol=_ema20_vol,
                atr15=max(atr15, 1e-9), ema20_illiq=_ema20_illiq,
                prev_c=_o_t, side=d,
            )
            _pai, _pai_abs = compute_pai(
                o=_o_t, h=_h_t, l=_l_t, c=c_t,
                v_norm=_rvol_est, atr5=max(atr15 * 0.6, 1e-9),
                dn=float(eff_dr), side=d,
            )
            _oi_thresh = 0.40 if _is_xau else (0.35 if _is_leader else 0.65)
            _oifs = compute_oifs(
                doi_5m_pct=-_oi_thresh if abs(float(eff_z_div)) >= 1.5 else 0.0,
                z_doi_5m=float(eff_z_div),
                c_now=c_t, c_1m_ago=_o_t,
                max_1m_abs_5m=max(abs(c_t - _o_t), 0.15 * atr15),
                atr15=max(atr15, 1e-9), oi_thresh_pct=_oi_thresh, side=d,
            )
            _smt = 0.0 if (_is_xau or _is_leader) else compute_smt_struct(
                delta_alt=0.10,
                delta_btc=max(0.0, float(eff_z_div) * 0.15) if d == 1 else 0.0,
                delta_eth=max(0.0, float(eff_z_div) * 0.12) if d == 1 else 0.0,
            )
            _micro_boost = (
                (0.15 if (_vra >= 6.0 or _pai >= 2.2) else 0.0)
                + (0.10 if _oifs >= 1.5 else 0.0)
                + (0.10 if _smt >= 50.0 else 0.0)
            )
            z_flow = clip_z(max(d * eff_dr * 2.5, -d * eff_z_div * 0.7) + (_micro_boost * 2.0))
            z_adx = clip_z((34.0 - eff_adx_1h) / 6.0)
            passed, conf_raw, tier = scorer.evaluate(
                z_core=z_core,
                weighted_features=[(0.40, z_abs), (0.35, z_flow), (0.25, z_adx)],
            )
            if not passed:
                continue
            conf_raw = min(1.0, round(conf_raw + _micro_boost * 0.25, 3))

            _wick_50 = (_l_t + 0.5 * max(min(_o_t, c_t) - _l_t, 0.0)) if d == 1 else (_h_t - 0.5 * max(_h_t - max(_o_t, c_t), 0.0))
            _min_sl_bps = 25.0 if _is_xau else (45.0 if _is_leader else 50.0)
            _ac = compute_anti_chase_and_limit(
                side=d, c=c_t, vwap=c_t, vwap_std=0.5 * atr15,
                sess_open=_o_t, adr14=atr15 * 4.0, atr15=atr15,
                origin_px=_wick_50, range_edge=_wick_50,
                fvg_mid=0.0, fvg_distal=0.0, disp_50=_wick_50,
                best_bid=0.0, best_ask=0.0, tick=0.0,
                min_sl_bps=_min_sl_bps, is_xau=_is_xau,
            )

            ts_now = now_ms if now_ms is not None else int(time.time() * 1000)
            norm_pair = pair.replace("/", "").replace(":", "_").replace("-", "_")
            max_chase = float(_ac["runaway_cancel"])
            return Candidate(
                sig_id=f"S2-{direction}-{norm_pair}-{ts_now}",
                ts=ts_now,
                venue="coindcx",
                pair=pair,
                dir=direction,
                strat=cls.STRAT_ID,
                ver=cls.VERSION,
                entry_lo=float(min(c_t, float(_ac["limit_entry"])) * 0.999),
                entry_hi=float(max(c_t, float(_ac["limit_entry"])) * 1.001),
                sl=float(sl),
                tp=[float(tp1), float(tp2), 0.0],
                tp_pct=tp_pct_out,
                risk_pct=float(getattr(risk_cfg, "default_risk_pct", 0.005) or 0.005),
                notional_inr=5000.0,
                conf_raw=conf_raw,
                sub_scores=SubScores(
                    setup=min(1.0, round(0.75 + 0.08 * eff_at, 3)),
                    align=0.90 if ((d == 1 and reg.trend == "TREND_UP") or (d == -1 and reg.trend == "TREND_DOWN")) else 0.78,
                    regime=min(1.0, round(0.80 + (34.0 - eff_adx_1h) / 100.0, 3)),
                    rail=0.88,
                    news=0.96,
                ),
                ttl_s=cls.TTL_S,
                max_hold_h=cls.MAX_HOLD_H,
                reason=(
                    f"S2 Sweep+Reclaim {direction}: A_t={eff_at:.2f}, dr={eff_dr:+.2f}, "
                    f"Z_div={eff_z_div:+.2f}, ADX_1h={eff_adx_1h:.1f}"
                ),
                inval=[f"15m close beyond {sl:.4f}"],
                feature_vector=[eff_at, eff_dr, eff_z_div, eff_doi_15m, eff_adx_1h, atr15],
                tier=tier,
                is_futures=True,
                atr_15=float(atr15),
                max_chase_px=float(max_chase),
            )

        return None
