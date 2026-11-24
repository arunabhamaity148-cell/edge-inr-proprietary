"""EDGE/INR Strategy 2: SWEEP-FAIL.

Blueprint §2:
- Hypothesis: Failed sweep of liquidity pool + displacement candle leaving Fair Value Gap (FVG).
- Retest entry on 50% of FVG.
- Decays in 1-6h, highly suitable for manual Telegram notification (A1).
"""

import time
from typing import Any

import numpy as np

from edge.bus.schemas import Candidate, SubScores
from edge.features.indicators import atr, rvol
from edge.features.regime import RegimeState
from edge.strategies.confluence import CoreAnchoredConfluence, EWMAStandardizer, clip_z


class SweepFailScanner:
    """Scans for liquidity grab sweeps followed by displacement and FVG retests (15m + MTF)."""

    STRAT_ID = "S2-SWEEP"
    VERSION = "3.2"
    MAX_HOLD_H = 36
    TTL_S = 300  # 15m strategy horizon
    _CONFLUENCE = CoreAnchoredConfluence(anchor_t1_z=1.2, anchor_t2_z=1.0)

    @classmethod
    def evaluate(
        cls,
        pair: str,
        highs_15m: np.ndarray,
        lows_15m: np.ndarray,
        opens_15m: np.ndarray,
        closes_15m: np.ndarray,
        volumes_15m: np.ndarray,
        regime: RegimeState,
        funding_z: float = 0.0,
        regime_1h: RegimeState | None = None,
        confluence_cfg: Any = None,
    ) -> Candidate | None:
        """Scan 15m candles for sweep rejection and displacement FVG using Soft-Confluence."""
        if len(closes_15m) < 30:
            return None

        atr_series = atr(highs_15m, lows_15m, closes_15m, 14)
        atr_curr = float(atr_series[-1]) if len(atr_series) > 0 else 0.0
        if atr_curr <= 0.0:
            return None

        sweep_h, sweep_l = float(highs_15m[-2]), float(lows_15m[-2])
        sweep_o, sweep_c = float(opens_15m[-2]), float(closes_15m[-2])
        sweep_range = sweep_h - sweep_l
        if sweep_range <= 0.0:
            return None

        sweep_body = abs(sweep_c - sweep_o)
        body_range_ratio = sweep_body / sweep_range

        disp_o, disp_c = float(opens_15m[-1]), float(closes_15m[-1])
        disp_body = abs(disp_c - disp_o)
        rvol_val = rvol(volumes_15m, 20)
        ewma_win = int(getattr(confluence_cfg, "ewma_window", 100) or 100)
        z_vol = EWMAStandardizer.zscore_latest(
            [float(v) for v in volumes_15m[:-1]],
            float(volumes_15m[-1]),
            window=ewma_win,
            sigma_min=1.0,
        )

        scorer = cls._CONFLUENCE
        if confluence_cfg is not None:
            scorer = CoreAnchoredConfluence(
                anchor_t1_z=float(getattr(confluence_cfg, "anchor_t1_z", 1.2) or 1.2),
                anchor_t2_z=float(getattr(confluence_cfg, "anchor_t2_z", 1.0) or 1.0),
                logistic_k=float(getattr(confluence_cfg, "logistic_k", 1.8) or 1.8),
                logistic_mid=float(getattr(confluence_cfg, "logistic_mid", 0.35) or 0.35),
            )

        now_ms = int(time.time() * 1000)
        norm_pair = pair.replace("/", "").replace(":", "_")
        struct_trend = regime_1h.trend if regime_1h is not None else regime.trend

        # BULLISH SWEEP (Sweep of equal lows / prior support)
        prior_pool_low = float(np.min(lows_15m[-20:-2]))
        if sweep_l < prior_pool_low and sweep_c > prior_pool_low and disp_c > sweep_h and regime.trend != "TREND_DOWN":
            fvg_size = disp_c - sweep_h
            if fvg_size >= 0.20 * atr_curr and disp_body >= 0.85 * atr_curr:
                z_core = disp_body / atr_curr
                z_wick = clip_z((0.50 - body_range_ratio) * 4.0)
                z_fvg = clip_z((fvg_size / atr_curr) * 2.0)
                z_mtf = 1.5 if (regime.trend == "TREND_UP" or struct_trend == "TREND_UP") else 0.4
                z_fund = clip_z(-funding_z * 0.5)  # Contrarian/neutral funding helps
                passed, conf_raw, tier = scorer.evaluate(
                    z_core=z_core,
                    weighted_features=[
                        (0.35, clip_z(z_core)),
                        (0.20, max(z_vol, clip_z(rvol_val - 1.0))),
                        (0.15, z_wick),
                        (0.15, z_fvg),
                        (0.15, (z_mtf + z_fund) * 0.5),
                    ],
                )
                if passed:
                    entry_target = sweep_h + (0.5 * fvg_size)
                    sl = max(sweep_l - (0.25 * atr_curr), entry_target * (1.0 - 0.018))
                    r_dist = entry_target - sl
                    tp1 = entry_target + (1.5 * r_dist)
                    tp2 = entry_target + (3.0 * r_dist)
                    return Candidate(
                        sig_id=f"S2-LONG-{norm_pair}-{now_ms}",
                        ts=now_ms,
                        venue="coindcx",
                        pair=pair,
                        dir="LONG",
                        strat=cls.STRAT_ID,
                        ver=cls.VERSION,
                        entry_lo=float(entry_target * 0.999),
                        entry_hi=float(entry_target * 1.001),
                        sl=float(sl),
                        tp=[float(tp1), float(tp2), 0.0],
                        tp_pct=[0.50, 0.30, 0.20],
                        risk_pct=0.005,
                        notional_inr=5000.0,
                        conf_raw=conf_raw,
                        sub_scores=SubScores(
                            setup=0.92,
                            align=0.90 if regime.trend == "TREND_UP" else 0.75,
                            regime=0.88,
                            rail=0.86,
                            news=0.97,
                        ),
                        ttl_s=cls.TTL_S,
                        max_hold_h=cls.MAX_HOLD_H,
                        reason=(
                            f"15m sweep of lows failed (RVOL={rvol_val:.1f}) + displacement "
                            f"FVG {fvg_size/atr_curr:.2f} ATR"
                        ),
                        inval=[f"1H close < {sl * 0.995:.4f}", "funding_z > 3.0 same dir"],
                        feature_vector=[rvol_val, body_range_ratio, fvg_size, atr_curr],
                        tier=tier,
                        is_futures=True,
                        atr_15=float(atr_curr),
                        max_chase_px=float(entry_target + 0.25 * atr_curr),
                    )

        # BEARISH SWEEP (Sweep of equal highs / prior resistance)
        prior_pool_high = float(np.max(highs_15m[-20:-2]))
        if sweep_h > prior_pool_high and sweep_c < prior_pool_high and disp_c < sweep_l and regime.trend != "TREND_UP":
            fvg_size = sweep_l - disp_c
            if fvg_size >= 0.20 * atr_curr and disp_body >= 0.85 * atr_curr:
                z_core = disp_body / atr_curr
                z_wick = clip_z((0.50 - body_range_ratio) * 4.0)
                z_fvg = clip_z((fvg_size / atr_curr) * 2.0)
                z_mtf = 1.5 if (regime.trend == "TREND_DOWN" or struct_trend == "TREND_DOWN") else 0.4
                z_fund = clip_z(funding_z * 0.5)
                passed, conf_raw, tier = scorer.evaluate(
                    z_core=z_core,
                    weighted_features=[
                        (0.35, clip_z(z_core)),
                        (0.20, max(z_vol, clip_z(rvol_val - 1.0))),
                        (0.15, z_wick),
                        (0.15, z_fvg),
                        (0.15, (z_mtf + z_fund) * 0.5),
                    ],
                )
                if passed:
                    entry_target = sweep_l - (0.5 * fvg_size)
                    sl = min(sweep_h + (0.25 * atr_curr), entry_target * (1.0 + 0.018))
                    r_dist = sl - entry_target
                    tp1 = entry_target - (1.5 * r_dist)
                    tp2 = entry_target - (3.0 * r_dist)
                    return Candidate(
                        sig_id=f"S2-SHORT-{norm_pair}-{now_ms}",
                        ts=now_ms,
                        venue="coindcx",
                        pair=pair,
                        dir="SHORT",
                        strat=cls.STRAT_ID,
                        ver=cls.VERSION,
                        entry_lo=float(entry_target * 0.999),
                        entry_hi=float(entry_target * 1.001),
                        sl=float(sl),
                        tp=[float(tp1), float(tp2), 0.0],
                        tp_pct=[0.50, 0.30, 0.20],
                        risk_pct=0.005,
                        notional_inr=5000.0,
                        conf_raw=conf_raw,
                        sub_scores=SubScores(
                            setup=0.92,
                            align=0.90 if regime.trend == "TREND_DOWN" else 0.75,
                            regime=0.88,
                            rail=0.86,
                            news=0.97,
                        ),
                        ttl_s=cls.TTL_S,
                        max_hold_h=cls.MAX_HOLD_H,
                        reason=(
                            f"15m sweep of highs failed (RVOL={rvol_val:.1f}) + displacement "
                            f"FVG {fvg_size/atr_curr:.2f} ATR"
                        ),
                        inval=[f"1H close > {sl * 1.005:.4f}", "funding_z < -3.0 same dir"],
                        feature_vector=[rvol_val, body_range_ratio, fvg_size, atr_curr],
                        tier=tier,
                        is_futures=True,
                        atr_15=float(atr_curr),
                        max_chase_px=float(entry_target - 0.25 * atr_curr),
                    )

        return None
