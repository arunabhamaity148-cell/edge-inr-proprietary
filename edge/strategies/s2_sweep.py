"""EDGE/INR Strategy 2: SWEEP-FAIL (v1.1 Sweep + Reclaim + Absorption + Delta/OI)."""

from __future__ import annotations

import math
import time
from collections.abc import Sequence
from typing import Any

import numpy as np

from edge.bus.schemas import Candidate, SubScores
from edge.execution.cost_model import evaluate_b0_cost_gate, get_tier_sl_floor_dist
from edge.features.indicators import atr
from edge.features.regime import RegimeState
from edge.features.sniper_edges import MicrostructureSnapshot, compute_absorption_ratio, compute_bar_delta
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
    ) -> Candidate | None:
        """Evaluate v1.1 S2-SWEEP trigger with Sweep_d(t), A_t >= 1.25, body_ratio <= 0.45, ADX_1h < 34."""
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
        eff_rvol = micro_snapshot.rvol_tod if micro_snapshot is not None else 0.0
        if not ((eff_at >= 0.85) or (eff_rvol >= 1.60 and body_ratio <= 0.40)):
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

        for d in (1, -1):
            swept, wick_extreme = detect_sweep_reclaim(d, opens_15m, highs_15m, lows_15m, closes_15m, atr15)
            if not swept:
                continue
            if not ((d * eff_dr >= -0.05) or (-d * eff_z_div >= 1.35)):
                continue

            direction = "LONG" if d == 1 else "SHORT"
            tier_floor_dist = get_tier_sl_floor_dist(pair, c_t, tier_sl_floor_bps=floor_map)
            raw_stop_dist = abs(wick_extreme - c_t) + (0.25 * atr15)
            sl_dist = max(tier_floor_dist, raw_stop_dist)
            sl = c_t - (d * sl_dist)

            b0 = evaluate_b0_cost_gate(pair, c_t, sl, max_cost_ratio=max_cr, rt_cost_bps_map=rt_map)
            if not b0.passed:
                continue

            tp1 = c_t + d * (1.5 * sl_dist)
            tp2 = c_t + d * (3.0 * sl_dist)

            z_core = max(1.0, eff_at / 1.5)
            z_abs = clip_z(eff_at - 1.0)
            z_flow = clip_z(max(d * eff_dr * 2.5, -d * eff_z_div * 0.7))
            z_adx = clip_z((34.0 - eff_adx_1h) / 6.0)
            passed, conf_raw, tier = scorer.evaluate(
                z_core=z_core,
                weighted_features=[(0.40, z_abs), (0.35, z_flow), (0.25, z_adx)],
            )
            if not passed:
                continue

            ts_now = now_ms if now_ms is not None else int(time.time() * 1000)
            norm_pair = pair.replace("/", "").replace(":", "_").replace("-", "_")
            max_chase = c_t + (d * 0.25 * atr15)
            return Candidate(
                sig_id=f"S2-{direction}-{norm_pair}-{ts_now}",
                ts=ts_now,
                venue="coindcx",
                pair=pair,
                dir=direction,
                strat=cls.STRAT_ID,
                ver=cls.VERSION,
                entry_lo=float(c_t * 0.999),
                entry_hi=float(c_t * 1.001),
                sl=float(sl),
                tp=[float(tp1), float(tp2), 0.0],
                tp_pct=[0.50, 0.50, 0.0],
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
