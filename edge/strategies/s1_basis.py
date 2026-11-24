"""EDGE/INR Strategy 1: BASIS-SNAP.

Blueprint §2:
- Hypothesis: BTC/INR deviations from synthetic fair value (BTCUSDT * USDTINR) revert within 6-48h.
- Pure cross-venue basis reversion uncorrelated with directional crypto momentum.
"""

import time
from typing import Any

import numpy as np

from edge.bus.schemas import Candidate, SubScores
from edge.features.indicators import atr, robust_zscore
from edge.features.regime import RegimeState
from edge.strategies.confluence import CoreAnchoredConfluence, EWMAStandardizer, clip_z


class BasisSnapScanner:
    """Scans for statistical arbitrage discount/premium deviations in CoinDCX vs Binance USDT-M Futures."""

    STRAT_ID = "S1-BASIS"
    VERSION = "2.1"
    MAX_HOLD_H = 36
    TTL_S = 900  # 15m - 1H horizon
    _CONFLUENCE = CoreAnchoredConfluence(anchor_t1_z=1.2, anchor_t2_z=1.0)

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
        inr_mid: float | None = None,
        confluence_cfg: Any = None,
    ) -> Candidate | None:
        """Scan CoinDCX Futures vs Binance Futures for S1 Basis-Snap using Core-Anchored Soft-Confluence."""
        mid = coindcx_mid if coindcx_mid > 0 else (inr_mid or 0.0)
        if mid <= 0 or binance_mid <= 0:
            return None
        if is_dead_zone:
            return None
        if regime is None:
            regime = RegimeState("CHOP", "VOL_MED", mid, mid, 0.0, 0.5)

        is_inr_spot = pair.upper().endswith("INR") and not pair.upper().startswith("B-")
        if is_inr_spot and usdt_inr_mid > 1.0:
            fair_value = binance_mid * usdt_inr_mid
        else:
            fair_value = binance_mid

        current_premium = (mid / fair_value) - 1.0

        # Warm-up guard: zero synthetic fallback (P1-20)
        if premium_history is None or len(premium_history) < 5:
            return None
        premium_z = robust_zscore(current_premium, premium_history)

        if highs_1h is not None and lows_1h is not None and closes_1h is not None and len(highs_1h) >= 14:
            atr_series = atr(highs_1h, lows_1h, closes_1h, 14)
            atr_1h = float(atr_series[-1]) if len(atr_series) > 0 else (mid * 0.015)
        else:
            atr_1h = mid * 0.015

        ret_1h = 0.0
        if closes_1h is not None and len(closes_1h) >= 2 and float(closes_1h[-2]) > 0:
            ret_1h = (float(closes_1h[-1]) - float(closes_1h[-2])) / float(closes_1h[-2])

        min_real_basis = 0.0010
        if abs(current_premium) < min_real_basis or abs(premium_z) > 3.5:
            return None

        # Core anchor: |premium_z| / 1.5 -> >= 1.5 sigma clears T2 (1.0), >= 1.8 sigma clears T1 (1.2)
        direction = "LONG" if premium_z < 0.0 else "SHORT"
        if direction == "LONG" and ret_1h <= -0.015:
            return None
        if direction == "SHORT" and ret_1h >= 0.015:
            return None

        z_core = abs(premium_z) / 1.5
        z_ewma = EWMAStandardizer.zscore_latest(
            [float(x) for x in premium_history],
            current_premium,
            window=int(getattr(confluence_cfg, "ewma_window", 100) or 100),
            sigma_min=0.0005,
            directional_sign=-1.0 if direction == "LONG" else 1.0,
        )
        z_mom = clip_z(1.0 - abs(ret_1h) / 0.012)
        if direction == "LONG":
            z_regime = 1.5 if regime.trend == "TREND_UP" else (0.3 if regime.trend == "CHOP" else -0.8)
        else:
            z_regime = 1.5 if regime.trend == "TREND_DOWN" else (0.3 if regime.trend == "CHOP" else -0.8)

        scorer = cls._CONFLUENCE
        if confluence_cfg is not None:
            scorer = CoreAnchoredConfluence(
                anchor_t1_z=float(getattr(confluence_cfg, "anchor_t1_z", 1.2) or 1.2),
                anchor_t2_z=float(getattr(confluence_cfg, "anchor_t2_z", 1.0) or 1.0),
                logistic_k=float(getattr(confluence_cfg, "logistic_k", 1.8) or 1.8),
                logistic_mid=float(getattr(confluence_cfg, "logistic_mid", 0.35) or 0.35),
            )

        passed, conf_raw, tier = scorer.evaluate(
            z_core=z_core,
            weighted_features=[
                (0.45, clip_z(abs(premium_z))),
                (0.25, z_ewma),
                (0.15, z_mom),
                (0.15, z_regime),
            ],
        )
        if not passed:
            return None

        now_ms = int(time.time() * 1000)
        norm_pair = pair.replace("/", "").replace(":", "_").replace("-", "_")
        sig_id = f"S1-{norm_pair}-{now_ms}"

        if direction == "LONG":
            entry_lo = mid * 0.9985
            entry_hi = mid
            sl = mid - (1.5 * atr_1h)
            r_dist = mid - sl
            tp1 = mid + (1.5 * r_dist)
            tp2 = mid + (3.0 * r_dist)
            reason = f"Futures basis snap discount: premium_z={premium_z:.2f} (basis={current_premium*100:+.2f}%) [{regime.trend}]"
            inval = ["premium_z < -3.5", "price adverse > 1.5x ATR"]
        else:
            entry_lo = mid
            entry_hi = mid * 1.0015
            sl = mid + (1.5 * atr_1h)
            r_dist = sl - mid
            tp1 = mid - (1.5 * r_dist)
            tp2 = mid - (3.0 * r_dist)
            reason = f"Futures basis snap premium: premium_z={premium_z:.2f} (basis={current_premium*100:+.2f}%) [{regime.trend}]"
            inval = ["premium_z > 3.5", "price adverse > 1.5x ATR"]

        sub_scores = SubScores(
            setup=min(1.0, round(0.70 + abs(premium_z) * 0.1, 3)),
            align=0.88 if ((direction == "LONG" and regime.trend == "TREND_UP") or (direction == "SHORT" and regime.trend == "TREND_DOWN")) else 0.65,
            regime=0.90 if regime.vol != "VOL_HIGH" else 0.60,
            rail=0.85,
            news=0.95,
        )

        return Candidate(
            sig_id=sig_id,
            ts=now_ms,
            venue="coindcx",
            pair=pair,
            dir=direction,
            strat=cls.STRAT_ID,
            ver=cls.VERSION,
            entry_lo=float(entry_lo),
            entry_hi=float(entry_hi),
            sl=float(sl),
            tp=[float(tp1), float(tp2), 0.0],
            tp_pct=[0.70, 0.30, 0.0],
            risk_pct=0.005,
            notional_inr=5000.0,
            conf_raw=conf_raw,
            sub_scores=sub_scores,
            ttl_s=cls.TTL_S,
            max_hold_h=cls.MAX_HOLD_H,
            reason=reason,
            inval=inval,
            feature_vector=[premium_z, current_premium, atr_1h],
            tier=tier,
            is_futures=True,
        )
