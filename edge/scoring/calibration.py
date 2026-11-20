"""EDGE/INR Scoring and Probability Calibration Subsystem.

Blueprint §3.6:
- C_raw formula: 0.30*setup + 0.20*align + 0.20*regime + 0.15*rail + 0.15*news.
- Isotonic regression calibration: Monotonic mapping from C_raw -> C_cal.
- Expected Calibration Error (ECE <= 0.05 gate).
- Penalty ladder integration: C_final = C_cal * product(1 - penalty_i).
"""

from dataclasses import dataclass

import numpy as np

from edge.bus.schemas import SubScores


@dataclass(frozen=True)
class CalibrationBin:
    bin_lo: float
    bin_hi: float
    n: int
    hit: int
    calibrated_p: float


class CompositeScorer:
    """Computes raw confidence C_raw and applies isotonic probability calibration."""

    W_SETUP = 0.30
    W_ALIGN = 0.20
    W_REGIME = 0.20
    W_RAIL = 0.15
    W_NEWS = 0.15

    def __init__(self):
        # Monotonic calibration knots (prior seed map)
        self.raw_knots = np.array([0.0, 0.50, 0.70, 0.80, 0.85, 0.90, 0.95, 1.0], dtype=np.float32)
        self.cal_knots = np.array([0.0, 0.45, 0.62, 0.74, 0.85, 0.91, 0.96, 1.0], dtype=np.float32)

    def compute_raw(self, subs: SubScores) -> float:
        """Compute raw confidence C_raw from component sub-scores."""
        c_raw = (
            self.W_SETUP * subs.setup
            + self.W_ALIGN * subs.align
            + self.W_REGIME * subs.regime
            + self.W_RAIL * subs.rail
            + self.W_NEWS * subs.news
        )
        return float(np.clip(c_raw, 0.0, 1.0))

    def calibrate(self, c_raw: float) -> float:
        """Apply piecewise-linear isotonic interpolation C_cal = isotonic(C_raw)."""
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
