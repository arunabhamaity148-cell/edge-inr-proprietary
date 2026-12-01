"""EDGE/INR Scoring and Probability Calibration Subsystem.

Blueprint §3.6:
- C_raw formula: 0.30*setup + 0.20*align + 0.20*regime + 0.15*rail + 0.15*news.
- Isotonic regression calibration: Monotonic mapping from C_raw -> C_cal.
- Expected Calibration Error (ECE <= 0.05 gate).
- Penalty ladder integration: C_final = C_cal * product(1 - penalty_i).
"""

import math
from dataclasses import dataclass

import numpy as np

from edge.bus.schemas import SubScores


def isotonic_regression_pava(
    y: np.ndarray,
    sample_weights: np.ndarray | None = None,
) -> np.ndarray:
    """Monotonic non-decreasing isotonic regression via Pool Adjacent Violators Algorithm (PAVA).

    Pure NumPy implementation (zero sklearn, zero pandas).
    Minimizes sum(w_i * (y_i - y_hat_i)^2) subject to y_hat_1 <= y_hat_2 <= ... <= y_hat_n.
    """
    n = len(y)
    if n <= 1:
        return np.array(y, dtype=np.float64, copy=True)

    weights = np.ones(n, dtype=np.float64) if sample_weights is None else np.array(sample_weights, dtype=np.float64)
    # Block representation: [weight, sum_weighted_val, count]
    stack: list[list[float]] = []
    for i in range(n):
        w_i = float(weights[i])
        val_i = float(y[i])
        cur_block = [w_i, w_i * val_i, 1.0]

        while stack:
            prev_block = stack[-1]
            prev_mean = prev_block[1] / prev_block[0]
            cur_mean = cur_block[1] / cur_block[0]

            if prev_mean <= cur_mean:
                break
            # Violator detected: pool current block with previous block
            stack.pop()
            cur_block[0] += prev_block[0]
            cur_block[1] += prev_block[1]
            cur_block[2] += prev_block[2]

        stack.append(cur_block)

    # Unpack fitted values
    y_hat = np.empty(n, dtype=np.float64)
    idx = 0
    for block in stack:
        block_mean = block[1] / block[0]
        cnt = int(block[2])
        y_hat[idx : idx + cnt] = block_mean
        idx += cnt

    return y_hat


def fit_isotonic(
    preds: np.ndarray,
    labels: np.ndarray,
    sample_weights: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Fit isotonic calibration mapping from raw model predictions to calibrated probabilities.

    Returns (raw_knots, cal_knots) suitable for piecewise-linear interpolation via np.interp.
    """
    if len(preds) < 2:
        return np.array([0.0, 1.0], dtype=np.float32), np.array([0.0, 1.0], dtype=np.float32)

    sort_idx = np.argsort(preds)
    sorted_p = np.asarray(preds[sort_idx], dtype=np.float64)
    sorted_y = np.asarray(labels[sort_idx], dtype=np.float64)
    weights = sample_weights[sort_idx] if sample_weights is not None else None

    calibrated_y = isotonic_regression_pava(sorted_y, sample_weights=weights)

    # Deduplicate raw predictions to form strictly increasing knots
    unique_p, unq_indices = np.unique(sorted_p, return_index=True)
    unique_cal = calibrated_y[unq_indices]

    raw_knots: list[float] = []
    cal_knots: list[float] = []
    if unique_p[0] > 0.0:
        raw_knots.append(0.0)
        cal_knots.append(max(0.0, min(float(unique_cal[0]), 0.0)))
    for p, c in zip(unique_p, unique_cal, strict=False):
        raw_knots.append(float(p))
        cal_knots.append(float(c))
    if unique_p[-1] < 1.0:
        raw_knots.append(1.0)
        cal_knots.append(min(1.0, max(float(unique_cal[-1]), 1.0)))

    # Ensure monotonic cal_knots
    cal_arr = np.clip(np.array(cal_knots, dtype=np.float32), 0.0, 1.0)
    for i in range(1, len(cal_arr)):
        if cal_arr[i] < cal_arr[i - 1]:
            cal_arr[i] = cal_arr[i - 1]

    return np.array(raw_knots, dtype=np.float32), cal_arr


def brier_score(preds: np.ndarray, labels: np.ndarray) -> float:
    """Compute Brier Score = (1/N) * sum((p_i - y_i)^2)."""
    if len(preds) == 0:
        return 0.0
    return float(np.mean((preds - labels) ** 2))


def log_loss(preds: np.ndarray, labels: np.ndarray, eps: float = 1e-15) -> float:
    """Compute Binary Cross-Entropy / Log-Loss."""
    if len(preds) == 0:
        return 0.0
    p = np.clip(preds, eps, 1.0 - eps)
    return float(-np.mean(labels * np.log(p) + (1.0 - labels) * np.log(1.0 - p)))


@dataclass(frozen=True)
class CalibrationBin:
    bin_lo: float
    bin_hi: float
    n: int
    hit: int
    calibrated_p: float


class CompositeScorer:
    """Computes raw confidence C_raw and applies isotonic probability calibration."""

    # v1.3 Anti-Weak-Link Weighted Geometric Mean weights (sum = 1.0)
    W_SETUP = 0.35
    W_ALIGN = 0.30
    W_REGIME = 0.20
    W_RAIL = 0.15
    W_NEWS = 0.00

    def __init__(self, is_fitted: bool = False):
        self.is_fitted = is_fitted
        # Monotonic calibration knots (prior seed map)
        self.raw_knots = np.array([0.0, 0.50, 0.70, 0.80, 0.85, 0.90, 0.95, 1.0], dtype=np.float32)
        self.cal_knots = np.array([0.0, 0.45, 0.62, 0.74, 0.85, 0.91, 0.96, 1.0], dtype=np.float32)

    def fit(self, preds: np.ndarray, labels: np.ndarray) -> None:
        """Fit empirical isotonic calibration curve from observation history (P0-12, R43)."""
        raw_k, cal_k = fit_isotonic(preds, labels)
        self.raw_knots = raw_k
        self.cal_knots = cal_k
        self.is_fitted = True

    @staticmethod
    def _to_100(val: float) -> float:
        if not math.isfinite(val) or val <= 0.0:
            return 1e-6
        return float(min(100.0, val * 100.0 if val <= 1.0 else val))

    def compute_geometric_score(self, subs: SubScores) -> float:
        """Compute v1.3 Anti-Weak-Link Weighted Geometric Mean scaled to [0, 100].

        score_geom = exp(0.35*ln(setup) + 0.30*ln(align) + 0.20*ln(regime) + 0.15*ln(rail)).
        """
        s = self._to_100(subs.setup)
        a = self._to_100(subs.align)
        g = self._to_100(subs.regime)
        r = self._to_100(subs.rail)
        score = math.exp(
            self.W_SETUP * math.log(s)
            + self.W_ALIGN * math.log(a)
            + self.W_REGIME * math.log(g)
            + self.W_RAIL * math.log(r)
        )
        return round(float(max(0.0, min(100.0, score))), 2)

    def check_subscore_floors(
        self,
        subs: SubScores,
        *,
        setup_min: float = 82.0,
        align_min: float = 78.0,
        regime_min: float = 75.0,
        rail_min: float = 80.0,
    ) -> tuple[bool, list[str]]:
        """Verify hard v1.3 sub-score floors (0-100 scale)."""
        failures: list[str] = []
        s = self._to_100(subs.setup)
        a = self._to_100(subs.align)
        g = self._to_100(subs.regime)
        r = self._to_100(subs.rail)
        if s < setup_min:
            failures.append(f"VETO_SUBSCORE_FLOOR_SETUP_{s:.1f}_LT_{setup_min:.0f}")
        if a < align_min:
            failures.append(f"VETO_SUBSCORE_FLOOR_ALIGN_{a:.1f}_LT_{align_min:.0f}")
        if g < regime_min:
            failures.append(f"VETO_SUBSCORE_FLOOR_REGIME_{g:.1f}_LT_{regime_min:.0f}")
        if r < rail_min:
            failures.append(f"VETO_SUBSCORE_FLOOR_RAIL_{r:.1f}_LT_{rail_min:.0f}")
        return len(failures) == 0, failures

    def compute_raw(self, subs: SubScores) -> float:
        """Compute raw confidence C_raw in [0, 1] via v1.3 Weighted Geometric Mean."""
        return float(np.clip(self.compute_geometric_score(subs) / 100.0, 0.0, 1.0))

    def calibrate(self, c_raw: float) -> float:
        """Apply piecewise-linear isotonic interpolation C_cal = isotonic(C_raw) if fitted."""
        if not self.is_fitted:
            return float(np.clip(c_raw, 0.0, 1.0))
        c_cal = np.interp(c_raw, self.raw_knots, self.cal_knots)
        return float(np.clip(c_cal, 0.0, 1.0))

    def compute_final(self, c_cal: float, penalties: dict[str, float]) -> float:
        """Apply gate penalties to calibrated score: C_final = C_cal * prod(1 - penalty_i)."""
        mult = 1.0
        for p in penalties.values():
            mult *= (1.0 - p)
        return float(np.clip(c_cal * mult, 0.0, 1.0))

    @staticmethod
    def calculate_ece(preds: np.ndarray, labels: np.ndarray, n_bins: int = 10) -> float:
        """Calculate Expected Calibration Error (ECE). Blueprint §6.3 requires ECE <= 0.05."""
        if len(preds) == 0:
            return 0.0
        bin_edges = np.linspace(0.0, 1.0, n_bins + 1)
        ece = 0.0
        total_samples = len(preds)

        for i in range(n_bins):
            lo, hi = bin_edges[i], bin_edges[i + 1]
            mask = (preds >= lo) & (preds < hi) if i < n_bins - 1 else (preds >= lo) & (preds <= hi)
            count = int(np.sum(mask))
            if count > 0:
                bin_acc = float(np.mean(labels[mask]))
                bin_conf = float(np.mean(preds[mask]))
                ece += (count / total_samples) * abs(bin_acc - bin_conf)

        return float(ece)
