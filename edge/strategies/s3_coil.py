"""EDGE/INR Strategy 3: COIL-RELEASE.

Blueprint §2:
- Hypothesis: Realized volatility clusters; sustained low-vol contraction precedes directional expansion.
- High manual fidelity because entry trigger is timestamped on confirmed closed 1H bars (A1).
"""

import time
from typing import Any

import numpy as np

from edge.bus.schemas import Candidate, SubScores
from edge.features.indicators import atr, bollinger_bandwidth, bollinger_bandwidth_percentile, rvol
from edge.features.regime import RegimeState
from edge.strategies.confluence import CoreAnchoredConfluence, EWMAStandardizer, clip_z


class CoilReleaseScanner:
    """Scans for volatility compression coils followed by directional expansion releases (15m + MTF)."""

    STRAT_ID = "S3-COIL"
    VERSION = "2.1"
    MAX_HOLD_H = 48
    TTL_S = 900
    _CONFLUENCE = CoreAnchoredConfluence(anchor_t1_z=1.2, anchor_t2_z=1.0)

    @classmethod
    def evaluate(
        cls,
        pair: str,
        highs_1h: np.ndarray | None = None,
        lows_1h: np.ndarray | None = None,
        opens_1h: np.ndarray | None = None,
        closes_1h: np.ndarray | None = None,
        volumes_1h: np.ndarray | None = None,
        regime: RegimeState | None = None,
        funding_rate: float = 0.0,
        highs_15m: np.ndarray | None = None,
        lows_15m: np.ndarray | None = None,
        opens_15m: np.ndarray | None = None,
        closes_15m: np.ndarray | None = None,
        volumes_15m: np.ndarray | None = None,
        regime_1h: RegimeState | None = None,
        confluence_cfg: Any = None,
    ) -> Candidate | None:
        """Scan 15m (or 1H legacy) bars for compression coil breakdown or breakout via Soft-Confluence."""
        highs = highs_15m if highs_15m is not None else highs_1h
        lows = lows_15m if lows_15m is not None else lows_1h
        opens = opens_15m if opens_15m is not None else opens_1h
        closes = closes_15m if closes_15m is not None else closes_1h
        volumes = volumes_15m if volumes_15m is not None else volumes_1h
        if highs is None or lows is None or opens is None or closes is None or volumes is None:
            return None
        if len(closes) < 50:
            return None
        if regime is None:
            regime = RegimeState("CHOP", "VOL_MED", float(closes[-1]), float(closes[-1]), 0.0, 0.5)

        if abs(funding_rate) > 0.0005:
            return None

        atr_series = atr(highs, lows, closes, 14)
        atr_curr = float(atr_series[-1]) if len(atr_series) > 0 else 0.0
        if atr_curr <= 0.0:
            return None

        coil_high = float(np.max(highs[-21:-1]))
        coil_low = float(np.min(lows[-21:-1]))
        coil_height = coil_high - coil_low
        if coil_height <= 0.0:
            return None

        # Compression criteria: BB bandwidth tight (P1-19, R41)
        bw = bollinger_bandwidth(closes[:-1], 20)
        if len(closes) >= 200:
            bw_pctl = bollinger_bandwidth_percentile(closes[:-1], 200, 20)
            if bw_pctl > 0.35 or bw > 0.08:
                return None
        elif bw > 0.10:
            return None

        rvol_val = rvol(volumes, 20)
        ewma_win = int(getattr(confluence_cfg, "ewma_window", 100) or 100)
        z_vol = EWMAStandardizer.zscore_latest(
            [float(v) for v in volumes[:-1]],
            float(volumes[-1]),
            window=ewma_win,
            sigma_min=1.0,
        )

        last_o = float(opens[-1])
        last_c = float(closes[-1])
        last_body = abs(last_c - last_o)

        if last_c > coil_high:
            direction = "LONG"
            entry_lo = last_c * 0.9985
            entry_hi = last_c * 1.0025
            sl = max(coil_low, last_c - (1.2 * atr_curr))
            r_dist = last_c - sl
            tp1 = last_c + (1.5 * r_dist)
            tp2 = last_c + (3.0 * r_dist)
            inval = [f"Close < {coil_high:.4f}", "RVOL < 1.2 on close"]
            reason_prefix = "Coil release upward"
        elif last_c < coil_low:
            direction = "SHORT"
            entry_lo = last_c * 0.9975
            entry_hi = last_c * 1.0015
            sl = min(coil_high, last_c + (1.2 * atr_curr))
            r_dist = sl - last_c
            tp1 = last_c - (1.5 * r_dist)
            tp2 = last_c - (3.0 * r_dist)
            inval = [f"Close > {coil_low:.4f}", "RVOL < 1.2 on close"]
            reason_prefix = "Coil breakdown downward"
        else:
            return None

        if r_dist <= 0.0 or last_body < (0.85 * atr_curr):
            return None

        z_core = (last_body / atr_curr) / 0.85
        z_comp = clip_z((0.10 - bw) * 30.0)
        struct_trend = regime_1h.trend if regime_1h is not None else regime.trend
        if direction == "LONG":
            z_mtf = 1.5 if (regime.trend == "CHOP" or struct_trend == "TREND_UP") else -0.5
        else:
            z_mtf = 1.5 if (regime.trend == "CHOP" or struct_trend == "TREND_DOWN") else -0.5
        z_fund = clip_z(1.0 - (abs(funding_rate) / 0.0003))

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
                (0.40, clip_z(last_body / atr_curr)),
                (0.25, max(z_vol, clip_z(rvol_val - 1.0))),
                (0.15, z_comp),
                (0.10, z_mtf),
                (0.10, z_fund),
            ],
        )
        if not passed:
            return None

        now_ms = int(time.time() * 1000)
        norm_pair = pair.replace("/", "").replace(":", "_")
        max_chase = (last_c + 0.25 * atr_curr) if direction == "LONG" else (last_c - 0.25 * atr_curr)
        return Candidate(
            sig_id=f"S3-{direction}-{norm_pair}-{now_ms}",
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
            tp_pct=[0.40, 0.30, 0.30],
            risk_pct=0.005,
            notional_inr=5000.0,
            conf_raw=conf_raw,
            sub_scores=SubScores(
                setup=0.92,
                align=0.85,
                regime=0.95 if regime.trend == "CHOP" else 0.78,
                rail=0.88,
                news=0.92,
            ),
            ttl_s=cls.TTL_S,
            max_hold_h=cls.MAX_HOLD_H,
            reason=f"{reason_prefix}: body={last_body/atr_curr:.1f}x ATR, RVOL={rvol_val:.1f}, bw={bw:.4f}",
            inval=inval,
            feature_vector=[bw, rvol_val, coil_height, atr_curr],
            tier=tier,
            is_futures=True,
            atr_15=float(atr_curr),
            max_chase_px=float(max_chase),
        )
