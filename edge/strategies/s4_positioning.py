"""EDGE/INR Strategy 4: POSN-FADE.

Blueprint §2:
- Hypothesis: Extreme funding + rising Open Interest (OI) with stalling price signals stacked leverage.
- Forced liquidations and unwinds trigger sharp mean reversion.
"""

import time
from typing import Any

import numpy as np

from edge.bus.schemas import Candidate, SubScores
from edge.features.indicators import atr
from edge.features.regime import RegimeState
from edge.strategies.confluence import CoreAnchoredConfluence, EWMAStandardizer, clip_z


class PositioningFadeScanner:
    """Scans for extreme leverage crowding divergences to fade overextended positions (15m + MTF)."""

    STRAT_ID = "S4-POSN"
    VERSION = "1.6"
    MAX_HOLD_H = 24
    TTL_S = 600
    _CONFLUENCE = CoreAnchoredConfluence(anchor_t1_z=1.2, anchor_t2_z=1.0)

    @classmethod
    def evaluate(
        cls,
        pair: str,
        current_px: float,
        funding_z: float,
        delta_oi_4h_pct: float,
        highs_1h: np.ndarray | None = None,
        lows_1h: np.ndarray | None = None,
        closes_1h: np.ndarray | None = None,
        regime: RegimeState | None = None,
        sweep_failure: bool = True,
        highs_15m: np.ndarray | None = None,
        lows_15m: np.ndarray | None = None,
        closes_15m: np.ndarray | None = None,
        regime_1h: RegimeState | None = None,
        confluence_cfg: Any = None,
    ) -> Candidate | None:
        """Scan positioning parameters for crowding exhaustion fade via Soft-Confluence."""
        highs = highs_15m if highs_15m is not None else highs_1h
        lows = lows_15m if lows_15m is not None else lows_1h
        closes = closes_15m if closes_15m is not None else closes_1h
        if current_px <= 0.0 or highs is None or lows is None or closes is None or len(closes) < 5:
            return None
        if regime is None:
            regime = RegimeState("CHOP", "VOL_MED", current_px, current_px, 0.0, 0.5)

        atr_series = atr(highs, lows, closes, 14)
        atr_curr = float(atr_series[-1]) if len(atr_series) > 0 else (current_px * 0.01)
        if atr_curr <= 0.0:
            atr_curr = current_px * 0.01

        short_sweep_failure = sweep_failure
        long_sweep_failure = sweep_failure
        if len(closes) >= 22:
            prior_20_high = float(np.max(highs[-22:-2]))
            prev_high = float(highs[-2])
            prev_close = float(closes[-2])
            short_sweep_failure = (prev_high > prior_20_high and prev_close < prior_20_high)

            prior_20_low = float(np.min(lows[-22:-2]))
            prev_low = float(lows[-2])
            long_sweep_failure = (prev_low < prior_20_low and prev_close > prior_20_low)

        # Core anchor: |funding_z| / 1.5 (>= 1.5 sigma -> 1.0 T2, >= 1.8 sigma -> 1.2 T1)
        if abs(funding_z) < 1.5:
            return None
        direction = "SHORT" if funding_z > 0.0 else "LONG"
        has_sweep = short_sweep_failure if direction == "SHORT" else long_sweep_failure

        z_core = abs(funding_z) / 1.5
        z_oi = clip_z(delta_oi_4h_pct * 25.0)
        z_sweep = 2.0 if has_sweep else -0.3
        ewma_win = int(getattr(confluence_cfg, "ewma_window", 100) or 100)
        z_px = EWMAStandardizer.zscore_latest(
            [float(c) for c in closes[:-1]],
            float(current_px),
            window=ewma_win,
            sigma_min=max(1e-6, atr_curr * 0.25),
            directional_sign=1.0 if direction == "SHORT" else -1.0,
        )
        struct_trend = regime_1h.trend if regime_1h is not None else regime.trend
        z_mtf = 1.2 if struct_trend == "CHOP" else 0.5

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
                (0.40, clip_z(abs(funding_z))),
                (0.25, z_oi),
                (0.20, z_sweep),
                (0.15, (z_px + z_mtf) * 0.5),
            ],
        )
        if not passed:
            return None

        now_ms = int(time.time() * 1000)
        norm_pair = pair.replace("/", "").replace(":", "_")
        entry_px = current_px
        if direction == "SHORT":
            entry_lo, entry_hi = entry_px * 0.999, entry_px * 1.002
            sl = entry_px + (1.5 * atr_curr)
            r_dist = sl - entry_px
            tp1 = entry_px - (1.5 * r_dist)
            tp2 = entry_px - (3.0 * r_dist)
            reason = (
                f"Positioning fade short: funding_z={funding_z:.2f}, "
                f"delta_OI_4h={delta_oi_4h_pct*100:.1f}%, high sweep failure={has_sweep}"
            )
            inval = ["funding_z < 0.5", f"1H close > {sl:.4f}"]
            max_chase = entry_px - (0.25 * atr_curr)
        else:
            entry_lo, entry_hi = entry_px * 0.998, entry_px * 1.001
            sl = entry_px - (1.5 * atr_curr)
            r_dist = entry_px - sl
            tp1 = entry_px + (1.5 * r_dist)
            tp2 = entry_px + (3.0 * r_dist)
            reason = (
                f"Positioning fade long: funding_z={funding_z:.2f}, "
                f"delta_OI_4h={delta_oi_4h_pct*100:.1f}%, low sweep reclaim={has_sweep}"
            )
            inval = ["funding_z > -0.5", f"1H close < {sl:.4f}"]
            max_chase = entry_px + (0.25 * atr_curr)

        return Candidate(
            sig_id=f"S4-{direction}-{norm_pair}-{now_ms}",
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
            tp_pct=[0.50, 0.30, 0.20],
            risk_pct=0.005,
            notional_inr=5000.0,
            conf_raw=conf_raw,
            sub_scores=SubScores(setup=0.91, align=0.88, regime=0.85, rail=0.90, news=0.95),
            ttl_s=cls.TTL_S,
            max_hold_h=cls.MAX_HOLD_H,
            reason=reason,
            inval=inval,
            feature_vector=[funding_z, delta_oi_4h_pct, atr_curr],
            tier=tier,
            is_futures=True,
            atr_15=float(atr_curr),
            max_chase_px=float(max_chase),
        )
