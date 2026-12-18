"""Canonical funding z-score shared by the veto (G01) and the strategist (I1).

Before: three definitions (veto robust-MAD over 500 samples eps 5e-5; strategist robust-MAD 1440 eps 1e-5,
min 5 samples; strategist S4 EWMA z). Now one: robust MAD z (median / 1.4826*MAD, winsorized +/-4),
last 1440 one-minute samples (24h), min 30 samples, eps 5e-5. Enabled by sniper_v13.ab_funding_z_unify.
(S4's EWMA trigger z is a different, deliberate feature and is not changed here.)
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np

from edge.features.indicators import robust_zscore

CANON_WINDOW = 1440
CANON_MIN_SAMPLES = 30
CANON_EPS = 5e-5


def canonical_funding_z(
    rate: float | None,
    history: Sequence[float] | None,
    window: int = CANON_WINDOW,
    min_samples: int = CANON_MIN_SAMPLES,
    eps: float = CANON_EPS,
) -> float:
    """Robust funding z; 0.0 when data is insufficient or non-finite. Never raises."""
    try:
        if rate is None or history is None or not math.isfinite(float(rate)):
            return 0.0
        h = list(history)[-window:]
        if len(h) < min_samples:
            return 0.0
        return round(float(robust_zscore(float(rate), np.asarray(h, dtype=np.float64), eps=eps)), 3)
    except Exception:
        return 0.0


def funding_bucket(z: float, penalty: float = 2.0, hard: float = 3.0) -> str:
    """G01 severity bucket for |z| (used only for shadow comparison)."""
    a = abs(z)
    return "HARD" if a > hard else ("PENALTY" if a > penalty else "OK")
