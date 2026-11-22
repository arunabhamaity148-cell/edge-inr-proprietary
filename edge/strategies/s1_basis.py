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
    """Scans for statistical arbitrage discount/premium deviations in CoinDCX vs Binance USDT-M Futures."""

    STRAT_ID = "S1-BASIS"
    VERSION = "2.0"
    MAX_HOLD_H = 36
    TTL_S = 900  # 15m - 1H horizon

    @classmethod
    def evaluate(
        cls,
        pair: str,
        coindcx_mid: float = 0.0,
        binance_mid: float = 0.0,
        usdt_inr_mid: float = 1.0,
        premium_history: np.ndarray | None = None,
        highs_1h: np.ndarray | None = None,
        lows_1h: np.ndarray | None = None,
        closes_1h: np.ndarray | None = None,
        regime: RegimeState | None = None,
        is_dead_zone: bool = False,
        inr_mid: float | None = None,  # Backward compatibility alias
    ) -> Candidate | None:
        """Scan CoinDCX Futures vs Binance Futures for S1 Basis-Snap entry trigger."""
        mid = coindcx_mid if coindcx_mid > 0 else (inr_mid or 0.0)
        if mid <= 0 or binance_mid <= 0:
            return None
        if is_dead_zone:
            return None
        if regime is None:
            regime = RegimeState("CHOP", "VOL_MED", mid, mid, 0.0, 0.5)

        # Pure USDT-M Futures Basis Comparison (CoinDCX Futures vs Binance Futures)
        # Instrument contract quote resolution (P1-21)
        is_inr_spot = pair.upper().endswith("INR") and not pair.upper().startswith("B-")
        if is_inr_spot and usdt_inr_mid > 1.0:
            fair_value = binance_mid * usdt_inr_mid
        else:
            fair_value = binance_mid

        current_premium = (mid / fair_value) - 1.0

        # Calculate robust z-score over rolling history (P1-20 warm-up guard: zero synthetic fallback)
        if premium_history is None or len(premium_history) < 5:
            return None
        premium_z = robust_zscore(current_premium, premium_history)

        if highs_1h is not None and lows_1h is not None and closes_1h is not None and len(highs_1h) >= 14:
            atr_series = atr(highs_1h, lows_1h, closes_1h, 14)
            atr_1h = float(atr_series[-1]) if len(atr_series) > 0 else (mid * 0.015)
        else:
            atr_1h = mid * 0.015

        now_ms = int(time.time() * 1000)
        norm_pair = pair.replace("/", "").replace(":", "_").replace("-", "_")
        sig_id = f"S1-{norm_pair}-{now_ms}"
        conf_raw = round(min(0.95, 0.76 + 0.05 * min(3.0, abs(premium_z))), 3)

        # 1H momentum guard (avoid fading sharp >=1.2% breakout/dump candles) + min 10bps real basis
        ret_1h = 0.0
        if closes_1h is not None and len(closes_1h) >= 2 and float(closes_1h[-2]) > 0:
            ret_1h = (float(closes_1h[-1]) - float(closes_1h[-2])) / float(closes_1h[-2])
        min_real_basis = 0.0010

        # LONG TRIGGER: CoinDCX discount in [-3.2, -2.0] sigma + TREND_UP (no self-invalidation or dump-catching)
        if -3.2 <= premium_z <= -2.0 and abs(current_premium) >= min_real_basis and ret_1h > -0.012 and regime.trend == "TREND_UP":
            entry_lo = mid * 0.9985
            entry_hi = mid
            sl = mid - (1.5 * atr_1h)

            r_dist = mid - sl
            tp1 = mid + (1.5 * r_dist)
            tp2 = mid + (3.0 * r_dist)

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
                conf_raw=conf_raw,
                sub_scores=sub_scores,
                ttl_s=cls.TTL_S,
                max_hold_h=cls.MAX_HOLD_H,
                reason=f"Futures basis snap discount: premium_z={premium_z:.2f} (basis={current_premium*100:+.2f}%) with 4H TREND_UP",
                inval=["premium_z < -3.2", "price adverse > 1.5x ATR"],
                feature_vector=[premium_z, current_premium, atr_1h],
                is_futures=True,
            )

        # SHORT TRIGGER: CoinDCX premium in [+2.0, +3.2] sigma + TREND_DOWN (no self-invalidation or pump-fading)
        if 2.0 <= premium_z <= 3.2 and abs(current_premium) >= min_real_basis and ret_1h < 0.012 and regime.trend == "TREND_DOWN":
            entry_lo = mid
            entry_hi = mid * 1.0015
            sl = mid + (1.5 * atr_1h)

            r_dist = sl - mid
            tp1 = mid - (1.5 * r_dist)
            tp2 = mid - (3.0 * r_dist)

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
                conf_raw=conf_raw,
                sub_scores=sub_scores,
                ttl_s=cls.TTL_S,
                max_hold_h=cls.MAX_HOLD_H,
                reason=f"Futures basis snap premium: premium_z={premium_z:.2f} (basis={current_premium*100:+.2f}%) with 4H TREND_DOWN",
                inval=["premium_z > 3.2", "price adverse > 1.5x ATR"],
                feature_vector=[premium_z, current_premium, atr_1h],
                is_futures=True,
            )

        return None
