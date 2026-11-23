"""EDGE/INR Strategy 3: COIL-RELEASE.

Blueprint §2:
- Hypothesis: Realized volatility clusters; sustained low-vol contraction precedes directional expansion.
- High manual fidelity because entry trigger is timestamped on confirmed closed 1H bars (A1).
"""

import time

import numpy as np

from edge.bus.schemas import Candidate, SubScores
from edge.features.indicators import atr, bollinger_bandwidth, bollinger_bandwidth_percentile, rvol
from edge.features.regime import RegimeState


class CoilReleaseScanner:
    """Scans for volatility compression coils followed by directional expansion releases."""

    STRAT_ID = "S3-COIL"
    VERSION = "2.0"
    MAX_HOLD_H = 48
    TTL_S = 900  # 1H strategy horizon

    @classmethod
    def evaluate(
        cls,
        pair: str,
        highs_1h: np.ndarray,
        lows_1h: np.ndarray,
        opens_1h: np.ndarray,
        closes_1h: np.ndarray,
        volumes_1h: np.ndarray,
        regime: RegimeState,
        funding_rate: float = 0.0,
    ) -> Candidate | None:
        """Scan 1H bars for compression coil breakdown or breakout."""
        if len(closes_1h) < 50:
            return None

        # Neutral funding required (|funding| <= 0.03% per 8h)
        if abs(funding_rate) > 0.0003:
            return None

        # 4H regime must be CHOP or neutral before coil release
        if regime.trend != "CHOP":
            return None

        atr_series = atr(highs_1h, lows_1h, closes_1h, 14)
        atr_1h = float(atr_series[-1]) if len(atr_series) > 0 else 0.0
        if atr_1h <= 0.0:
            return None

        # Check 20-bar coil range
        coil_high = float(np.max(highs_1h[-21:-1]))
        coil_low = float(np.min(lows_1h[-21:-1]))
        coil_height = coil_high - coil_low

        if coil_height <= 0.0:
            return None

        # Compression criteria: BB bandwidth tight (P1-19, R41)
        bw = bollinger_bandwidth(closes_1h[:-1], 20)
        if len(closes_1h) >= 200:
            bw_pctl = bollinger_bandwidth_percentile(closes_1h[:-1], 200, 20)
            if bw_pctl > 0.35 or bw > 0.08:  # P2-2: strict compression requires both criteria not breached
                return None
        elif bw > 0.10:
            return None

        # RVOL on expansion bar
        rvol_1h = rvol(volumes_1h, 20)

        last_o = float(opens_1h[-1])
        last_c = float(closes_1h[-1])
        last_body = abs(last_c - last_o)

        now_ms = int(time.time() * 1000)

        # BULLISH COIL RELEASE
        # Close outside coil high with strong body (>1.2 ATR) and volume (>1.8 RVOL)
        if (
            last_c > coil_high
            and last_body > (1.2 * atr_1h)
            and rvol_1h > 1.8
        ):
            entry_px = last_c
            sl = max(coil_low, entry_px - (1.2 * atr_1h))
            r_dist = entry_px - sl
            if r_dist <= 0.0:
                return None

            tp1 = entry_px + (1.5 * r_dist)
            tp2 = entry_px + (3.0 * r_dist)

            sub_scores = SubScores(
                setup=0.92,
                align=0.85,
                regime=0.95,
                rail=0.88,
                news=0.92,
            )

            norm_pair = pair.replace("/", "").replace(":", "_")
            conf_raw = round(min(0.95, 0.77 + 0.05 * min(2.0, last_body / atr_1h)), 3)
            return Candidate(
                sig_id=f"S3-LONG-{norm_pair}-{now_ms}",
                ts=now_ms,
                venue="coindcx",
                pair=pair,
                dir="LONG",
                strat=cls.STRAT_ID,
                ver=cls.VERSION,
                entry_lo=float(entry_px * 0.9985),
                entry_hi=float(entry_px * 1.0025),
                sl=float(sl),
                tp=[float(tp1), float(tp2), 0.0],
                tp_pct=[0.40, 0.30, 0.30],
                risk_pct=0.01,
                notional_inr=160000.0,
                conf_raw=conf_raw,
                sub_scores=sub_scores,
                ttl_s=cls.TTL_S,
                max_hold_h=cls.MAX_HOLD_H,
                reason=(
                    f"1H Coil release upward: body={last_body/atr_1h:.1f}x ATR, "
                    f"RVOL={rvol_1h:.1f}, coil height={coil_height:.0f}"
                ),
                inval=[f"1H close < {coil_high:.0f}", "RVOL < 1.8 on close"],
                feature_vector=[bw, rvol_1h, coil_height, atr_1h],
                is_futures=True,
            )

        # BEARISH COIL RELEASE (P1-18, R41)
        # Close outside coil low with strong body (>1.2 ATR) and volume (>1.8 RVOL)
        if (
            last_c < coil_low
            and last_body > (1.2 * atr_1h)
            and rvol_1h > 1.8
        ):
            entry_px = last_c
            sl = min(coil_high, entry_px + (1.2 * atr_1h))
            r_dist = sl - entry_px
            if r_dist <= 0.0:
                return None

            tp1 = entry_px - (1.5 * r_dist)
            tp2 = entry_px - (3.0 * r_dist)

            sub_scores = SubScores(
                setup=0.92,
                align=0.85,
                regime=0.95,
                rail=0.88,
                news=0.92,
            )

            norm_pair = pair.replace("/", "").replace(":", "_")
            conf_raw = round(min(0.95, 0.77 + 0.05 * min(2.0, last_body / atr_1h)), 3)
            return Candidate(
                sig_id=f"S3-SHORT-{norm_pair}-{now_ms}",
                ts=now_ms,
                venue="coindcx",
                pair=pair,
                dir="SHORT",
                strat=cls.STRAT_ID,
                ver=cls.VERSION,
                entry_lo=float(entry_px * 0.9975),
                entry_hi=float(entry_px * 1.0015),
                sl=float(sl),
                tp=[float(tp1), float(tp2), 0.0],
                tp_pct=[0.40, 0.30, 0.30],
                risk_pct=0.01,
                notional_inr=160000.0,
                conf_raw=conf_raw,
                sub_scores=sub_scores,
                ttl_s=cls.TTL_S,
                max_hold_h=cls.MAX_HOLD_H,
                reason=(
                    f"1H Coil breakdown downward: body={last_body/atr_1h:.1f}x ATR, "
                    f"RVOL={rvol_1h:.1f}, coil height={coil_height:.0f}"
                ),
                inval=[f"1H close > {coil_low:.0f}", "RVOL < 1.8 on close"],
                feature_vector=[bw, rvol_1h, coil_height, atr_1h],
                is_futures=True,
            )

        return None
