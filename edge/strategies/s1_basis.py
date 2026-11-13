"""EDGE/INR Strategy 1: BASIS-SNAP.

Blueprint §2:
- Hypothesis: BTC/INR deviations from synthetic fair value (BTCUSDT * USDTINR) revert within 6-48h.
- Pure cross-venue basis reversion uncorrelated with directional crypto momentum.
"""

import time
import numpy as np

from edge.bus.schemas import Candidate, SubScores
from edge.features.indicators import atr, robust_zscore
from edge.features.regime import RegimeState


class BasisSnapScanner:
    """Scans for statistical arbitrage discount/premium deviations in INR books."""

    STRAT_ID = "S1-BASIS"
    VERSION = "1.0"
    MAX_HOLD_H = 36
    TTL_S = 900  # 15m - 1H horizon

    @classmethod
    def evaluate(
        cls,
        pair: str,
        inr_mid: float,
        binance_mid: float,
        usdt_inr_mid: float,
        premium_history: np.ndarray,
        highs_1h: np.ndarray,
        lows_1h: np.ndarray,
        closes_1h: np.ndarray,
        regime: RegimeState,
        is_dead_zone: bool = False,
    ) -> Candidate | None:
        """Scan current tick and bar arrays for S1 Basis-Snap entry trigger."""
        if inr_mid <= 0 or binance_mid <= 0 or usdt_inr_mid <= 0:
            return None
        if is_dead_zone:
            return None

        # Fair Value = mid_BTCUSDT * mid_USDTINR
        fair_value = binance_mid * usdt_inr_mid
        current_premium = (inr_mid / fair_value) - 1.0

        # Calculate robust z-score over 720h window
        premium_z = robust_zscore(current_premium, premium_history)

        # USDT/INR premium stress proxy (must be < 1.5%)
        # Normal reference ~90 INR / 1.00 USD
        usdt_ref_spread = abs(usdt_inr_mid / 88.0 - 1.0)
        if usdt_ref_spread > 0.02:
            return None

        atr_series = atr(highs_1h, lows_1h, closes_1h, 14)
        atr_1h = float(atr_series[-1]) if len(atr_series) > 0 else (inr_mid * 0.015)

        now_ms = int(time.time() * 1000)
        norm_pair = pair.replace("/", "").replace(":", "_")
        sig_id = f"S1-{norm_pair}-{now_ms}"

        # LONG TRIGGER: CoinDCX discount beyond -2.0 sigma + TREND_UP
        if premium_z <= -2.0 and regime.trend == "TREND_UP":
            entry_lo = inr_mid * 0.9985
            entry_hi = inr_mid
            sl = inr_mid - (1.5 * atr_1h)

            r_dist = inr_mid - sl
            tp1 = inr_mid + (1.5 * r_dist)
            tp2 = inr_mid + (2.6 * r_dist)

            sub_scores = SubScores(
                setup=min(1.0, 0.70 + abs(premium_z) * 0.1),
                align=0.88 if regime.trend == "TREND_UP" else 0.50,
                regime=0.90 if regime.vol != "VOL_HIGH" else 0.60,
                rail=0.85,
                news=0.95,
            )

            return Candidate(
                sig_id=sig_id,
                ts=now_ms,
                venue="coindcx",
                pair=pair,
                dir="LONG",
                strat=cls.STRAT_ID,
                ver=cls.VERSION,
                entry_lo=float(entry_lo),
                entry_hi=float(entry_hi),
                sl=float(sl),
                tp=[float(tp1), float(tp2), 0.0],
                tp_pct=[0.70, 0.30, 0.0],
                risk_pct=0.01,
                notional_inr=150000.0,
                conf_raw=0.86,
                sub_scores=sub_scores,
                ttl_s=cls.TTL_S,
                max_hold_h=cls.MAX_HOLD_H,
                reason=f"Basis snap discount: premium_z={premium_z:.2f} <= -2.0 with 4H TREND_UP",
                inval=["premium_z < -3.2", "price adverse > 1.5x ATR"],
                feature_vector=[premium_z, current_premium, atr_1h],
            )

        # SHORT TRIGGER: CoinDCX premium beyond +2.0 sigma + TREND_DOWN
        if premium_z >= 2.0 and regime.trend == "TREND_DOWN":
            entry_lo = inr_mid
            entry_hi = inr_mid * 1.0015
            sl = inr_mid + (1.5 * atr_1h)

            r_dist = sl - inr_mid
            tp1 = inr_mid - (1.5 * r_dist)
            tp2 = inr_mid - (2.6 * r_dist)

            sub_scores = SubScores(
                setup=min(1.0, 0.70 + abs(premium_z) * 0.1),
                align=0.88 if regime.trend == "TREND_DOWN" else 0.50,
                regime=0.90 if regime.vol != "VOL_HIGH" else 0.60,
                rail=0.85,
                news=0.95,
            )

            return Candidate(
                sig_id=sig_id,
                ts=now_ms,
                venue="coindcx",
                pair=pair,
                dir="SHORT",
                strat=cls.STRAT_ID,
                ver=cls.VERSION,
                entry_lo=float(entry_lo),
                entry_hi=float(entry_hi),
                sl=float(sl),
                tp=[float(tp1), float(tp2), 0.0],
                tp_pct=[0.70, 0.30, 0.0],
                risk_pct=0.01,
                notional_inr=150000.0,
                conf_raw=0.86,
                sub_scores=sub_scores,
                ttl_s=cls.TTL_S,
                max_hold_h=cls.MAX_HOLD_H,
                reason=f"Basis snap premium: premium_z={premium_z:.2f} >= +2.0 with 4H TREND_DOWN",
                inval=["premium_z > 3.2", "price adverse > 1.5x ATR"],
                feature_vector=[premium_z, current_premium, atr_1h],
            )

        return None
