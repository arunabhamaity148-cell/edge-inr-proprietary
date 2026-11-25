"""EDGE/INR Deterministic 3-State Regime Classifier.

Blueprint §2:
- Trend State: TREND_UP, TREND_DOWN, CHOP from EMA50 vs EMA200 + slope on 4H horizon.
- Volatility State: VOL_LOW, VOL_MED, VOL_HIGH from RVOL percentiles.
- Strategies declare admissible regimes; mismatch halts scanning.
"""

import math
from dataclasses import dataclass
from typing import Final, Literal

import numpy as np

from edge.features.indicators import ema

TrendState = Literal["TREND_UP", "TREND_DOWN", "CHOP"]
VolState = Literal["VOL_LOW", "VOL_MED", "VOL_HIGH"]


@dataclass(frozen=True)
class RegimeState:
    """Current evaluated market regime state."""

    trend: TrendState
    vol: VolState
    ema50: float
    ema200: float
    slope: float
    rvol_percentile: float
    is_ready: bool = True

    @property
    def is_trending(self) -> bool:
        return self.trend in ("TREND_UP", "TREND_DOWN")

    @property
    def is_extreme_vol(self) -> bool:
        return self.vol == "VOL_HIGH" and self.rvol_percentile >= 0.95


class RegimeClassifier:
    """Classifies market dynamics deterministically into discrete regimes."""

    SLOPE_THRESHOLD: Final[float] = 0.0001  # Minimum EMA slope required to confirm trend (P2-1)

    @classmethod
    def classify(cls, closes_4h: np.ndarray, rvol_history_20d: np.ndarray) -> RegimeState:
        """Evaluate trend and volatility regimes from closed 4H bars."""
        if len(closes_4h) < 200 or not bool(np.all(np.isfinite(closes_4h[-200:]))):
            # Insufficient history default (fail-closed: is_ready=False)
            return RegimeState(
                trend="CHOP",
                vol="VOL_MED",
                ema50=0.0,
                ema200=0.0,
                slope=0.0,
                rvol_percentile=0.5,
                is_ready=False,
            )

        ema50_series = ema(closes_4h, 50)
        ema200_series = ema(closes_4h, 200)

        ema50 = float(ema50_series[-1])
        ema200 = float(ema200_series[-1])
        if not (math.isfinite(ema50) and math.isfinite(ema200) and ema200 > 0.0):
            return RegimeState(
                trend="CHOP",
                vol="VOL_MED",
                ema50=0.0,
                ema200=0.0,
                slope=0.0,
                rvol_percentile=0.5,
                is_ready=False,
            )

        # 4-interval slope of EMA50 normalized by price (P2-1)
        if len(ema50_series) >= 5 and ema50 > 0:
            slope = float((ema50_series[-1] - ema50_series[-5]) / (4.0 * ema50))
        else:
            slope = 0.0

        # Trend logic
        if ema50 > ema200 and slope > cls.SLOPE_THRESHOLD:
            trend: TrendState = "TREND_UP"
        elif ema50 < ema200 and slope < -cls.SLOPE_THRESHOLD:
            trend = "TREND_DOWN"
        else:
            trend = "CHOP"

        # Volatility logic based on RVOL percentile
        if len(rvol_history_20d) > 0:
            current_rvol = float(rvol_history_20d[-1])
            pctl = float(np.mean(rvol_history_20d <= current_rvol))
        else:
            pctl = 0.5

        if pctl < 0.33:
            vol: VolState = "VOL_LOW"
        elif pctl > 0.80:
            vol = "VOL_HIGH"
        else:
            vol = "VOL_MED"

        return RegimeState(
            trend=trend,
            vol=vol,
            ema50=ema50,
            ema200=ema200,
            slope=slope,
            rvol_percentile=pctl,
        )
