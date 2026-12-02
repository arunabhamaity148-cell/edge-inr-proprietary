"""EDGE/INR Strategy 1: BASIS-SNAP (v1.1 Recursive OU 1m Log-Basis Model)."""

from __future__ import annotations

import math
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from edge.strategies.alpha_kernel import compute_chase_index, compute_cts
from edge.bus.schemas import Candidate, SubScores
from edge.execution.cost_model import evaluate_b0_cost_gate, get_rt_cost_bps, get_tier_sl_floor_dist
from edge.features.indicators import atr
from edge.features.regime import RegimeState
from edge.strategies.confluence import CoreAnchoredConfluence, clip_z

_ALPHA_OU_120M: float = 1.0 - math.exp(-math.log(2.0) / 120.0)


@dataclass(frozen=True, slots=True)
class OUFitSnapshot:
    """Snapshot from recursive O(1) Ornstein-Uhlenbeck fit on 1m log-basis (bps)."""

    b_t: float
    mu_b: float
    beta: float
    t_half_s: float
    sigma_eq: float
    z_b: float
    e_ret: float
    expected_capture_bps: float
    valid: bool


class RecursiveOUState:
    """O(1) recursive EWMA AR(1) / OU estimator (HL=120m) on 1m log-basis bps."""

    __slots__ = (
        "_alpha",
        "_beta",
        "_count",
        "_last_b",
        "_last_ts_ms",
        "_mean_x",
        "_mean_y",
        "_mu_b",
        "_s_res",
        "_s_xx",
        "_s_xy",
        "_sigma_eq",
        "_t_half_s",
    )

    def __init__(self, hl_bars: float = 120.0) -> None:
        self._alpha: float = 1.0 - math.exp(-math.log(2.0) / max(2.0, hl_bars))
        self._count: int = 0
        self._last_b: float = 0.0
        self._last_ts_ms: int = 0
        self._mean_x: float = 0.0
        self._mean_y: float = 0.0
        self._s_xx: float = 0.0
        self._s_xy: float = 0.0
        self._s_res: float = 0.0
        self._beta: float = 0.0
        self._mu_b: float = 0.0
        self._t_half_s: float = 0.0
        self._sigma_eq: float = 0.0

    def _score_point(self, b_t: float) -> OUFitSnapshot:
        invalid = OUFitSnapshot(
            b_t=b_t if math.isfinite(b_t) else 0.0,
            mu_b=0.0,
            beta=0.0,
            t_half_s=0.0,
            sigma_eq=0.0,
            z_b=0.0,
            e_ret=0.0,
            expected_capture_bps=0.0,
            valid=False,
        )
        if (
            self._count < 12
            or not math.isfinite(self._beta)
            or self._beta >= -1e-6
            or self._beta <= -0.99
            or self._t_half_s <= 0.0
            or self._sigma_eq <= 0.0
        ):
            return invalid
        z_b = (b_t - self._mu_b) / max(self._sigma_eq, 1e-6)
        e_ret = math.exp(-math.log(2.0) * 25.0 / max(self._t_half_s, 1e-6))
        expected_capture = abs(b_t - self._mu_b) * 0.70 * e_ret
        if not all(math.isfinite(v) for v in (self._t_half_s, self._mu_b, self._sigma_eq, z_b, e_ret, expected_capture)):
            return invalid
        return OUFitSnapshot(
            b_t=b_t,
            mu_b=self._mu_b,
            beta=self._beta,
            t_half_s=self._t_half_s,
            sigma_eq=self._sigma_eq,
            z_b=z_b,
            e_ret=e_ret,
            expected_capture_bps=expected_capture,
            valid=True,
        )

    def update(self, b_t: float, ts_ms: int = 0, dt_s: float = 60.0) -> OUFitSnapshot:
        """Score b_t against fitted OU parameters in O(1), then update recursive moments."""
        if not math.isfinite(b_t):
            return self._score_point(0.0)
        if ts_ms > 0 and ts_ms <= self._last_ts_ms:
            return self._score_point(0.0)
        if ts_ms > 0:
            self._last_ts_ms = ts_ms

        if self._count == 0:
            self._last_b = b_t
            self._mean_x = b_t
            self._count = 1
            return self._score_point(b_t)

        # Score current b_t out-of-sample against pre-update OU model first
        snap = self._score_point(b_t)

        x = self._last_b
        y = b_t - self._last_b
        self._last_b = b_t

        a_eff = max(self._alpha, 1.0 / max(1, self._count))
        if self._count == 1:
            self._mean_x = x
            self._mean_y = y
            self._s_xx = 0.0
            self._s_xy = 0.0
            self._s_res = max(y * y, 1e-9)
            self._count = 2
            return snap

        prev_mx = self._mean_x
        prev_my = self._mean_y
        new_mx = (1.0 - a_eff) * prev_mx + a_eff * x
        new_my = (1.0 - a_eff) * prev_my + a_eff * y
        self._mean_x = new_mx
        self._mean_y = new_my

        self._s_xx = (1.0 - a_eff) * self._s_xx + a_eff * (x - prev_mx) * (x - new_mx)
        self._s_xy = (1.0 - a_eff) * self._s_xy + a_eff * (x - prev_mx) * (y - new_my)
        self._count += 1

        if self._s_xx > 1e-9:
            beta = self._s_xy / self._s_xx
            alpha_ou = new_my - beta * new_mx
            res = y - (alpha_ou + beta * x)
            self._s_res = max(1e-9, (1.0 - a_eff) * self._s_res + a_eff * (res * res))
            if -0.99 < beta < -1e-6:
                rho = 1.0 + beta
                t_half_s = (-math.log(2.0) / math.log(rho)) * max(1.0, dt_s)
                self._beta = beta
                self._mu_b = -alpha_ou / beta
                self._t_half_s = t_half_s
                self._sigma_eq = math.sqrt(max(1e-9, self._s_res / max(1.0 - rho * rho, 1e-6)))
            else:
                self._beta = beta
                self._t_half_s = 0.0
                self._sigma_eq = 0.0
        else:
            self._beta = 0.0
            self._t_half_s = 0.0
            self._sigma_eq = 0.0

        return snap


def compute_log_basis_bps(coindcx_mid: float, binance_fair_mid: float) -> float:
    """Compute v1.1 log-basis b_t = 1e4 * ln(P_cdx / P_bin)."""
    if (
        not (math.isfinite(coindcx_mid) and math.isfinite(binance_fair_mid))
        or coindcx_mid <= 0.0
        or binance_fair_mid <= 0.0
    ):
        return float("nan")
    return 10000.0 * math.log(coindcx_mid / binance_fair_mid)


class BasisSnapScanner:
    """Scans CoinDCX vs Binance Futures using v1.1 1m OU log-basis mean-reversion model."""

    STRAT_ID = "S1-BASIS"
    VERSION = "3.0"
    MAX_HOLD_H = 12
    TTL_S = 300
    _CONFLUENCE = CoreAnchoredConfluence(anchor_t1_z=1.2, anchor_t2_z=1.0)
    __slots__ = ("_ou_states",)

    def __init__(self) -> None:
        self._ou_states: dict[str, RecursiveOUState] = {}

    def _get_ou_state(self, pair: str) -> RecursiveOUState:
        key = (pair or "").upper().replace("/", "").replace("-", "").replace(":", "").replace("_", "")
        if key not in self._ou_states:
            self._ou_states[key] = RecursiveOUState(hl_bars=120.0)
        return self._ou_states[key]

    @classmethod
    def _build_candidate(
        cls,
        *,
        pair: str,
        mid: float,
        ou: OUFitSnapshot,
        atr_1h: float,
        regime: RegimeState,
        risk_cfg: Any = None,
        confluence_cfg: Any = None,
        now_ms: int | None = None,
    ) -> Candidate | None:
        if not ou.valid:
            return None
        if not (ou.beta < 0.0 and 120.0 <= ou.t_half_s <= 1800.0 and abs(ou.z_b) >= 2.40):
            return None

        rt_map = getattr(risk_cfg, "rt_cost_bps", None) if risk_cfg is not None else None
        floor_map = getattr(risk_cfg, "tier_sl_floor_bps", None) if risk_cfg is not None else None
        max_cr = float(getattr(risk_cfg, "max_cost_ratio", 0.20) or 0.20)
        rt_bps = get_rt_cost_bps(pair, rt_cost_bps=rt_map)

        if ou.expected_capture_bps < (1.60 * rt_bps):
            return None

        direction = "LONG" if ou.z_b < 0.0 else "SHORT"
        d_sign = 1 if direction == "LONG" else -1
        tier_floor_dist = get_tier_sl_floor_dist(pair, mid, tier_sl_floor_bps=floor_map)
        sl_dist = max(tier_floor_dist, 1.5 * atr_1h)
        sl = mid - (d_sign * sl_dist)

        b0 = evaluate_b0_cost_gate(
            pair,
            mid,
            sl,
            max_cost_ratio=max_cr,
            rt_cost_bps_map=rt_map,
        )
        if not b0.passed:
            return None

        tp1 = mid + d_sign * (1.5 * sl_dist)
        tp2 = mid + d_sign * (3.0 * sl_dist)

        scorer = cls._CONFLUENCE
        if confluence_cfg is not None:
            scorer = CoreAnchoredConfluence(
                anchor_t1_z=float(getattr(confluence_cfg, "anchor_t1_z", 1.2) or 1.2),
                anchor_t2_z=float(getattr(confluence_cfg, "anchor_t2_z", 1.0) or 1.0),
                logistic_k=float(getattr(confluence_cfg, "logistic_k", 1.8) or 1.8),
                logistic_mid=float(getattr(confluence_cfg, "logistic_mid", 0.35) or 0.35),
            )

        z_core = abs(ou.z_b) / 2.0
        z_ou = clip_z(abs(ou.z_b))
        z_edge = clip_z((ou.expected_capture_bps / max(rt_bps, 1e-6)) - 1.60 + 1.0)
        z_hl = clip_z(1.2 - abs(ou.t_half_s - 600.0) / 1200.0)
        passed, conf_raw, tier = scorer.evaluate(
            z_core=z_core,
            weighted_features=[(0.50, z_ou), (0.30, z_edge), (0.20, z_hl)],
        )
        if not passed:
            return None

        ts_now = now_ms if now_ms is not None else int(time.time() * 1000)
        norm_pair = pair.replace("/", "").replace(":", "_").replace("-", "_")
        entry_lo = mid * 0.999 if direction == "LONG" else mid
        entry_hi = mid if direction == "LONG" else mid * 1.001

        # _ak_patched v1.4.0-p3
        _d_num = 1 if direction == "LONG" else -1
        _px_ref = float(locals().get("current_px", locals().get("mid", 0.0)) or 0.0)
        _atr_ref = max(float(locals().get("atr15", _px_ref * 0.005) or (_px_ref * 0.005)), 1e-9)
        _zb_real = float(getattr(locals().get("ou", None), "z_b", 0.0) or 0.0)
        _cts_l, _cts_s = compute_cts(z_oi_1h=_zb_real * 0.6, z_fund=_zb_real * 0.5, z_basis=_zb_real, ret_1h_atr=0.2)
        _cts_dir = _cts_l if _d_num == 1 else _cts_s
        if _cts_dir >= 2.2:
            return None
        if _cts_dir >= 1.8 and "conf_raw" in locals():
            conf_raw = min(1.0, round(float(conf_raw) + 0.05, 3))
        return Candidate(
            sig_id=f"S1-{norm_pair}-{ts_now}",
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
                setup=min(1.0, round(0.75 + abs(ou.z_b) * 0.06, 3)),
                align=0.85,
                regime=0.90 if regime.vol != "VOL_HIGH" else 0.65,
                rail=0.88,
                news=0.95,
            ),
            ttl_s=cls.TTL_S,
            max_hold_h=cls.MAX_HOLD_H,
            reason=(
                f"S1 OU log-basis {direction.lower()}: b_t={ou.b_t:.1f}bps, mu={ou.mu_b:.1f}bps, "
                f"z_b={ou.z_b:.2f}, t_half={ou.t_half_s:.0f}s, E_cap={ou.expected_capture_bps:.1f}bps"
            ),
            inval=[f"b_t diverges further, SL={sl:.4f}"],
            feature_vector=[ou.b_t, ou.mu_b, ou.beta, ou.t_half_s, ou.z_b, ou.e_ret],
            tier=tier,
            is_futures=True,
            atr_15=float(atr_1h),
        )

    def on_bar_1m(
        self,
        *,
        pair: str,
        coindcx_mid: float,
        binance_mid: float,
        usdt_inr_mid: float = 1.0,
        ts_ms: int = 0,
        atr_1h: float | None = None,
        regime: RegimeState | None = None,
        is_dead_zone: bool = False,
        risk_cfg: Any = None,
        confluence_cfg: Any = None,
    ) -> Candidate | None:
        """Update O(1) 1m OU estimator and emit S1 Candidate when all OU/cost gates clear."""
        if (
            is_dead_zone
            or not (math.isfinite(coindcx_mid) and math.isfinite(binance_mid))
            or coindcx_mid <= 0.0
            or binance_mid <= 0.0
        ):
            return None
        is_inr_spot = pair.upper().endswith("INR") and not pair.upper().startswith("B-")
        fair_bin = (binance_mid * usdt_inr_mid) if (is_inr_spot and usdt_inr_mid > 1.0) else binance_mid
        b_t = compute_log_basis_bps(coindcx_mid, fair_bin)
        if not math.isfinite(b_t):
            return None
        ou = self._get_ou_state(pair).update(b_t, ts_ms=ts_ms, dt_s=60.0)
        eff_atr = float(atr_1h) if (atr_1h is not None and math.isfinite(atr_1h) and atr_1h > 0.0) else (coindcx_mid * 0.015)
        reg = regime if regime is not None else RegimeState("CHOP", "VOL_MED", coindcx_mid, coindcx_mid, 0.0, 0.5)
        return self._build_candidate(
            pair=pair,
            mid=coindcx_mid,
            ou=ou,
            atr_1h=eff_atr,
            regime=reg,
            risk_cfg=risk_cfg,
            confluence_cfg=confluence_cfg,
            now_ms=ts_ms if ts_ms > 0 else None,
        )

    @classmethod
    def evaluate(
        cls,
        pair: str,
        coindcx_mid: float = 0.0,
        binance_mid: float = 0.0,
        usdt_inr_mid: float = 1.0,
        premium_history: Sequence[float] | np.ndarray | None = None,
        highs_1h: np.ndarray | None = None,
        lows_1h: np.ndarray | None = None,
        closes_1h: np.ndarray | None = None,
        regime: RegimeState | None = None,
        is_dead_zone: bool = False,
        inr_mid: float | None = None,
        confluence_cfg: Any = None,
        *,
        basis_bps_history: Sequence[float] | None = None,
        risk_cfg: Any = None,
        now_ms: int | None = None,
        dt_s: float = 60.0,
    ) -> Candidate | None:
        """Evaluate S1 Basis-Snap from 1m log-basis bps or premium history using recursive OU fit."""
        mid = coindcx_mid if coindcx_mid > 0 else (inr_mid or 0.0)
        if is_dead_zone or not (math.isfinite(mid) and math.isfinite(binance_mid)) or mid <= 0.0 or binance_mid <= 0.0:
            return None

        is_inr_spot = pair.upper().endswith("INR") and not pair.upper().startswith("B-")
        fair_value = (binance_mid * usdt_inr_mid) if (is_inr_spot and usdt_inr_mid > 1.0) else binance_mid
        b_cur = compute_log_basis_bps(mid, fair_value)
        if not math.isfinite(b_cur):
            return None

        b_series: list[float] = []
        if basis_bps_history is not None and len(basis_bps_history) > 0:
            for val in basis_bps_history:
                fv = float(val)
                if math.isfinite(fv):
                    b_series.append(fv)
        elif premium_history is not None and len(premium_history) > 0:
            for p_val in premium_history:
                fv = float(p_val)
                if math.isfinite(fv) and (1.0 + fv) > 0.0:
                    b_series.append(10000.0 * math.log(1.0 + fv))

        if len(b_series) < 12:
            return None

        eff_dt_s = float(dt_s) if (math.isfinite(dt_s) and dt_s > 0.0) else 60.0
        state = RecursiveOUState(hl_bars=120.0)
        for hist_b in b_series:
            state.update(hist_b, dt_s=eff_dt_s)
        ou = state.update(b_cur, dt_s=eff_dt_s)

        if highs_1h is not None and lows_1h is not None and closes_1h is not None and len(highs_1h) >= 14:
            atr_series = atr(highs_1h, lows_1h, closes_1h, 14)
            atr_1h = float(atr_series[-1]) if len(atr_series) > 0 and math.isfinite(float(atr_series[-1])) else (mid * 0.015)
        else:
            atr_1h = mid * 0.015
        if atr_1h <= 0.0:
            atr_1h = mid * 0.015

        reg = regime if regime is not None else RegimeState("CHOP", "VOL_MED", mid, mid, 0.0, 0.5)
        return cls._build_candidate(
            pair=pair,
            mid=mid,
            ou=ou,
            atr_1h=atr_1h,
            regime=reg,
            risk_cfg=risk_cfg,
            confluence_cfg=confluence_cfg,
            now_ms=now_ms,
        )
