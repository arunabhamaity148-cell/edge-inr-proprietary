"""EDGE/INR Strategy 4: POSN-FADE.

Blueprint §2:
- Hypothesis: Extreme funding + rising Open Interest (OI) with stalling price signals stacked leverage.
- Forced liquidations and unwinds trigger sharp mean reversion.
"""

import time

import numpy as np

from edge.bus.schemas import Candidate, SubScores
from edge.features.indicators import atr
from edge.features.regime import RegimeState


class PositioningFadeScanner:
    """Scans for extreme leverage crowding divergences to fade overextended positions."""

    STRAT_ID = "S4-POSN"
    VERSION = "1.5"
    MAX_HOLD_H = 24
    TTL_S = 600

    @classmethod
    def evaluate(
        cls,
        pair: str,
        current_px: float,
        funding_z: float,
        delta_oi_4h_pct: float,
        highs_1h: np.ndarray,
        lows_1h: np.ndarray,
        closes_1h: np.ndarray,
        regime: RegimeState,
        sweep_failure: bool = True,
    ) -> Candidate | None:
        """Scan positioning parameters for crowding exhaustion fade."""
        if current_px <= 0.0:
            return None

        atr_series = atr(highs_1h, lows_1h, closes_1h, 14)
        atr_1h = float(atr_series[-1]) if len(atr_series) > 0 else (current_px * 0.02)
        now_ms = int(time.time() * 1000)

        # SHORT FADE: Longs are hyper-crowded (funding_z >= +2.0, OI rising >= 5%, price sweeping high and stalling)
        if funding_z >= 2.0 and delta_oi_4h_pct >= 0.05 and sweep_failure:
            entry_px = current_px
            sl = entry_px + (1.5 * atr_1h)
            r_dist = sl - entry_px

            tp1 = entry_px - (1.5 * r_dist)
            tp2 = entry_px - (3.0 * r_dist)

            sub_scores = SubScores(
                setup=0.91,
                align=0.88,
                regime=0.85,
                rail=0.90,
                news=0.95,
            )

            norm_pair = pair.replace("/", "").replace(":", "_")
            return Candidate(
                sig_id=f"S4-SHORT-{norm_pair}-{now_ms}",
                ts=now_ms,
                venue="coindcx",
                pair=pair,
                dir="SHORT",
                strat=cls.STRAT_ID,
                ver=cls.VERSION,
                entry_lo=float(entry_px * 0.999),
                entry_hi=float(entry_px * 1.002),
                sl=float(sl),
                tp=[float(tp1), float(tp2), 0.0],
                tp_pct=[0.50, 0.30, 0.20],
                risk_pct=0.01,
                notional_inr=140000.0,
                conf_raw=0.88,
                sub_scores=sub_scores,
                ttl_s=cls.TTL_S,
                max_hold_h=cls.MAX_HOLD_H,
                reason=(
                    f"Positioning fade short: funding_z={funding_z:.2f} >= 2.0, "
                    f"delta_OI_4h={delta_oi_4h_pct*100:.1f}%, sweep absorption"
                ),
                inval=["funding_z < 0.5", f"1H close > {sl:.0f}"],
                feature_vector=[funding_z, delta_oi_4h_pct, atr_1h],
                is_futures=True,
            )

        # LONG FADE: Shorts are hyper-crowded (funding_z <= -2.0, OI rising, price sweeping low and bouncing)
        if funding_z <= -2.0 and delta_oi_4h_pct >= 0.05 and sweep_failure:
            entry_px = current_px
            sl = entry_px - (1.5 * atr_1h)
            r_dist = entry_px - sl

            tp1 = entry_px + (1.5 * r_dist)
            tp2 = entry_px + (3.0 * r_dist)

            sub_scores = SubScores(
                setup=0.91,
                align=0.88,
                regime=0.85,
                rail=0.90,
                news=0.95,
            )

            norm_pair = pair.replace("/", "").replace(":", "_")
            return Candidate(
                sig_id=f"S4-LONG-{norm_pair}-{now_ms}",
                ts=now_ms,
                venue="coindcx",
                pair=pair,
                dir="LONG",
                strat=cls.STRAT_ID,
                ver=cls.VERSION,
                entry_lo=float(entry_px * 0.998),
                entry_hi=float(entry_px * 1.001),
                sl=float(sl),
                tp=[float(tp1), float(tp2), 0.0],
                tp_pct=[0.50, 0.30, 0.20],
                risk_pct=0.01,
                notional_inr=140000.0,
                conf_raw=0.88,
                sub_scores=sub_scores,
                ttl_s=cls.TTL_S,
                max_hold_h=cls.MAX_HOLD_H,
                reason=(
                    f"Positioning fade long: funding_z={funding_z:.2f} <= -2.0, "
                    f"delta_OI_4h={delta_oi_4h_pct*100:.1f}%, sweep absorption"
                ),
                inval=["funding_z > -0.5", f"1H close < {sl:.0f}"],
                feature_vector=[funding_z, delta_oi_4h_pct, atr_1h],
                is_futures=True,
            )

        return None
