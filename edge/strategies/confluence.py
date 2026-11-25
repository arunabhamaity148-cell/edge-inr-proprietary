"""O(1) Core-Anchored Soft-Confluence Scoring & EWMA Standardization (Phase 2).

Pure Python (`__slots__`, `math`, zero `pandas`/`numpy` runtime bloat).
"""

from __future__ import annotations

import math
from collections.abc import Sequence


def clip_z(val: float, lo: float = -1.0, hi: float = 3.0) -> float:
    """Clip z-score safely to [lo, hi], returning 0.0 for non-finite inputs."""
    if not math.isfinite(val):
        return 0.0
    if val < lo:
        return lo
    if val > hi:
        return hi
    return val


class EWMAStandardizer:
    """O(1)-memory rolling 100-bar EWMA mean/std feature standardizer."""

    __slots__ = ("alpha", "count", "mean", "sigma_min", "var")

    def __init__(self, window: int = 100, sigma_min: float = 1e-4) -> None:
        w = max(2, int(window))
        self.alpha: float = 2.0 / (w + 1.0)
        self.sigma_min: float = max(1e-9, float(sigma_min))
        self.mean: float = 0.0
        self.var: float = self.sigma_min * self.sigma_min
        self.count: int = 0

    def update(self, x: float, directional_sign: float = 1.0) -> float:
        """Update EWMA mean/variance in O(1) and return clipped directional z-score in [-1.0, +3.0]."""
        if not math.isfinite(x):
            return 0.0
        if self.count == 0:
            self.mean = x
            self.var = self.sigma_min * self.sigma_min
            self.count = 1
            return 0.0
        diff = x - self.mean
        self.mean += self.alpha * diff
        self.var = max(0.0, (1.0 - self.alpha) * (self.var + self.alpha * diff * diff))
        self.count += 1
        std = max(self.sigma_min, math.sqrt(self.var))
        return clip_z((directional_sign * (x - self.mean)) / std)

    def zscore(self, x: float, directional_sign: float = 1.0) -> float:
        """Compute clipped directional z-score against current EWMA stats without mutating state."""
        if not math.isfinite(x) or self.count == 0:
            return 0.0
        std = max(self.sigma_min, math.sqrt(max(0.0, self.var)))
        return clip_z((directional_sign * (x - self.mean)) / std)

    @classmethod
    def zscore_latest(
        cls,
        series: Sequence[float],
        target: float,
        *,
        window: int = 100,
        sigma_min: float = 1e-4,
        directional_sign: float = 1.0,
    ) -> float:
        """Compute EWMA z-score of `target` over a history sequence in O(1) auxiliary memory."""
        if not math.isfinite(target):
            return 0.0
        stdzr = cls(window=window, sigma_min=sigma_min)
        for v in series:
            fv = float(v)
            if math.isfinite(fv):
                stdzr.update(fv)
        if stdzr.count < 2:
            return 0.0
        return stdzr.zscore(target, directional_sign=directional_sign)


class CoreAnchoredConfluence:
    """Two-Layer Core-Anchored Soft-Confluence Scorer.

    Layer 1: Mandatory structural Core Anchor (`z_core >= 1.2` for T1, `>= 1.0` for T2).
    Layer 2: Weighted confluence sum `S = sum(w_i * z_i)` mapped to [0, 1] via logistic transform.
    """

    __slots__ = ("anchor_t1_z", "anchor_t2_z", "logistic_k", "logistic_mid")

    def __init__(
        self,
        anchor_t1_z: float = 1.2,
        anchor_t2_z: float = 1.0,
        logistic_k: float = 1.8,
        logistic_mid: float = 0.35,
    ) -> None:
        self.anchor_t1_z = float(anchor_t1_z)
        self.anchor_t2_z = float(anchor_t2_z)
        self.logistic_k = float(logistic_k)
        self.logistic_mid = float(logistic_mid)

    def evaluate(
        self,
        z_core: float,
        weighted_features: Sequence[tuple[float, float]],
    ) -> tuple[bool, float, str]:
        """Score a candidate setup from its Core Anchor and clipped weighted supporting features.

        Returns `(passed, confidence, tier)` where tier is `"T1"`, `"T2"`, or `"REJECT"`.
        """
        if not math.isfinite(z_core) or z_core < self.anchor_t2_z:
            return False, 0.0, "REJECT"

        tier = "T1" if z_core >= self.anchor_t1_z else "T2"

        weighted_sum = 0.0
        weight_total = 0.0
        for weight, z_val in weighted_features:
            if not math.isfinite(weight) or weight <= 0.0:
                continue
            weighted_sum += weight * clip_z(float(z_val))
            weight_total += weight

        s_val = (weighted_sum / weight_total) if weight_total > 0.0 else clip_z(z_core)
        exponent = -self.logistic_k * (s_val - self.logistic_mid)
        exponent = max(-40.0, min(40.0, exponent))
        conf = 1.0 / (1.0 + math.exp(exponent))
        conf = min(0.95, max(0.0, conf))
        return True, round(conf, 3), tier


def compute_adx_pure(
    highs: Sequence[float],
    lows: Sequence[float],
    closes: Sequence[float],
    period: int = 14,
) -> float:
    """Compute Wilder ADX(period) in pure Python O(1) extra memory (no pandas/numpy).

    Returns NaN (fail-closed) when history has < (2 * period + 1) bars or contains non-finite values.
    """
    n = min(len(highs), len(lows), len(closes))
    if n < (2 * period) + 1:
        return float("nan")

    if not math.isfinite(float(closes[0])):
        return float("nan")

    tr_sum = 0.0
    plus_dm_sum = 0.0
    minus_dm_sum = 0.0
    dx_vals: list[float] = []

    for i in range(1, n):
        hi = float(highs[i])
        lo = float(lows[i])
        c_cur = float(closes[i])
        prev_hi = float(highs[i - 1])
        prev_lo = float(lows[i - 1])
        prev_c = float(closes[i - 1])
        if not (
            math.isfinite(hi)
            and math.isfinite(lo)
            and math.isfinite(c_cur)
            and math.isfinite(prev_hi)
            and math.isfinite(prev_lo)
            and math.isfinite(prev_c)
        ):
            return float("nan")

        tr = max(hi - lo, abs(hi - prev_c), abs(lo - prev_c))
        up_move = hi - prev_hi
        down_move = prev_lo - lo
        plus_dm = up_move if (up_move > down_move and up_move > 0.0) else 0.0
        minus_dm = down_move if (down_move > up_move and down_move > 0.0) else 0.0

        if i <= period:
            tr_sum += tr
            plus_dm_sum += plus_dm
            minus_dm_sum += minus_dm
            if i == period and tr_sum > 0.0:
                pdi = 100.0 * (plus_dm_sum / tr_sum)
                mdi = 100.0 * (minus_dm_sum / tr_sum)
                denom = pdi + mdi
                dx_vals.append(100.0 * abs(pdi - mdi) / denom if denom > 0.0 else 0.0)
        else:
            tr_sum = tr_sum - (tr_sum / period) + tr
            plus_dm_sum = plus_dm_sum - (plus_dm_sum / period) + plus_dm
            minus_dm_sum = minus_dm_sum - (minus_dm_sum / period) + minus_dm
            if tr_sum > 0.0:
                pdi = 100.0 * (plus_dm_sum / tr_sum)
                mdi = 100.0 * (minus_dm_sum / tr_sum)
                denom = pdi + mdi
                dx_vals.append(100.0 * abs(pdi - mdi) / denom if denom > 0.0 else 0.0)

    if len(dx_vals) < period:
        return float("nan")

    adx = sum(dx_vals[:period]) / period
    for dx in dx_vals[period:]:
        adx = ((adx * (period - 1)) + dx) / period
    return round(adx, 2)
