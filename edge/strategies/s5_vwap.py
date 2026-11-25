"""S5: Regime-Gated VWAP Extension + Taker-Flow Exhaustion (15m, O(1) Pure Python).

Pure Python (`__slots__`, `collections.deque`, `math`, zero `pandas`/`numpy`).
"""

from __future__ import annotations

import math
import time
from collections import deque
from datetime import UTC, datetime

from edge.bus.schemas import Bar, Candidate, SubScores
from edge.execution.cost_model import compute_hybrid_atr_hurdle
from edge.strategies.confluence import CoreAnchoredConfluence, clip_z


class _VWAPSymbolState:
    """O(1) per-symbol intraday VWAP & taker-imbalance accumulator."""

    __slots__ = (
        "atr_15",
        "bar_count",
        "date_utc",
        "imb_hist",
        "last_bar_ts",
        "p2v_sum",
        "prev_close",
        "pv_sum",
        "tr_count",
        "v_sum",
    )

    def __init__(self) -> None:
        self.date_utc: str = ""
        self.bar_count: int = 0
        self.pv_sum: float = 0.0
        self.v_sum: float = 0.0
        self.p2v_sum: float = 0.0
        self.imb_hist: deque[float] = deque(maxlen=20)
        self.prev_close: float = 0.0
        self.atr_15: float = 0.0
        self.tr_count: int = 0
        self.last_bar_ts: int = 0

    def reset_day(self, new_date: str) -> None:
        self.date_utc = new_date
        self.bar_count = 0
        self.pv_sum = 0.0
        self.v_sum = 0.0
        self.p2v_sum = 0.0


class S5VWAPScanner:
    """Regime-gated VWAP extension fade confirmed by taker-flow exhaustion (15m)."""

    STRAT_ID = "S5-VWAP"
    VERSION = "1.0"
    TTL_S = 600
    MAX_HOLD_H = 12
    __slots__ = ("_confluence", "_states")

    def __init__(self) -> None:
        self._states: dict[tuple[str, str], _VWAPSymbolState] = {}
        self._confluence = CoreAnchoredConfluence(anchor_t1_z=1.2, anchor_t2_z=1.0)

    def _get_state(self, norm_sym: str, venue: str = "") -> _VWAPSymbolState:
        v = venue.strip().lower()
        key = (v, norm_sym)
        st = self._states.get(key)
        if st is not None:
            return st
        if not v:
            bin_st = self._states.get(("binance", norm_sym))
            if bin_st is not None:
                return bin_st
        st = _VWAPSymbolState()
        self._states[key] = st
        return st

    def on_bar_15m(
        self,
        *,
        pair: str,
        bar: Bar,
        adx_1h: float,
        atr_15: float | None = None,
        risk_cfg: object = None,
    ) -> Candidate | None:
        """Update O(1) VWAP state on closed 15m bar and return Candidate if fade triggers."""
        if (
            not (
                math.isfinite(bar.high)
                and math.isfinite(bar.low)
                and math.isfinite(bar.close)
                and math.isfinite(bar.volume)
            )
            or bar.close <= 0.0
            or bar.high < bar.low
            or bar.volume < 0.0
        ):
            return None

        ts_s = (bar.close_ts / 1000.0) if bar.close_ts > 1_000_000_000_000 else float(bar.close_ts or time.time())
        day_utc = datetime.fromtimestamp(ts_s, tz=UTC).strftime("%Y-%m-%d")
        norm_key = pair.upper().replace("/", "").replace(":", "_").replace("-", "_")
        venue_key = (getattr(bar, "venue", "") or "").strip().lower()
        st = self._get_state(norm_key, venue=venue_key)

        bar_ts = int(bar.close_ts or bar.open_ts or 0)
        if bar_ts > 0 and bar_ts <= st.last_bar_ts:
            return None
        if bar_ts > 0:
            st.last_bar_ts = bar_ts

        if st.date_utc != day_utc:
            st.reset_day(day_utc)

        # Rolling Wilder ATR(14) in O(1)
        tr = max(
            bar.high - bar.low,
            abs(bar.high - st.prev_close) if st.prev_close > 0.0 else 0.0,
            abs(bar.low - st.prev_close) if st.prev_close > 0.0 else 0.0,
        )
        st.prev_close = bar.close
        if st.tr_count == 0:
            st.atr_15 = tr
        else:
            alpha = 1.0 / 14.0
            st.atr_15 = alpha * tr + (1.0 - alpha) * st.atr_15
        st.tr_count += 1
        eff_atr = float(atr_15) if (atr_15 is not None and math.isfinite(atr_15) and atr_15 > 0.0) else st.atr_15

        # Update daily UTC VWAP accumulators
        typical_px = (bar.high + bar.low + bar.close) / 3.0
        vol = max(0.0, bar.volume)
        if vol > 0.0:
            st.pv_sum += typical_px * vol
            st.v_sum += vol
            st.p2v_sum += (typical_px * typical_px) * vol
        st.bar_count += 1

        # Update 20-bar taker imbalance deque
        if vol > 0.0:
            buy_vol = max(0.0, min(vol, getattr(bar, "taker_buy_vol", 0.0) or 0.0))
            imb = max(-1.0, min(1.0, (2.0 * buy_vol / vol) - 1.0))
        else:
            imb = 0.0

        # Compute z_imb against prior history before appending current observation
        if len(st.imb_hist) >= 5:
            mean_imb = sum(st.imb_hist) / len(st.imb_hist)
            var_imb = sum((x - mean_imb) ** 2 for x in st.imb_hist) / len(st.imb_hist)
            std_imb = max(0.05, math.sqrt(max(0.0, var_imb)))
            z_imb = (imb - mean_imb) / std_imb
        else:
            z_imb = 0.0
        st.imb_hist.append(imb)

        # Regime and warm-up gates: >= 8 bars since 00:00 UTC and ADX_1h < 25.0
        if st.bar_count < 8 or st.v_sum <= 0.0 or not math.isfinite(adx_1h) or adx_1h >= 25.0:
            return None
        if eff_atr <= 0.0:
            return None

        vwap = st.pv_sum / st.v_sum
        var_vwap = max(1e-12, (st.p2v_sum / st.v_sum) - (vwap * vwap))
        sigma_vwap = math.sqrt(var_vwap)
        if sigma_vwap <= 1e-9:
            return None

        z_vwap = (bar.close - vwap) / sigma_vwap
        if abs(z_vwap) < 2.0:
            return None

        vwap_sign = 1.0 if z_vwap > 0.0 else -1.0
        if (vwap_sign * z_imb) < 1.4:
            return None

        direction = "SHORT" if z_vwap > 0.0 else "LONG"
        stop_dist = min(3.0 * sigma_vwap, 1.2 * eff_atr)
        if stop_dist < (0.002 * bar.close):
            return None

        entry_px = bar.close
        if direction == "SHORT":
            sl = entry_px + stop_dist
            tp1 = vwap
            tp2 = vwap - (0.5 * sigma_vwap)
            reward_dist = entry_px - tp1
        else:
            sl = entry_px - stop_dist
            tp1 = vwap
            tp2 = vwap + (0.5 * sigma_vwap)
            reward_dist = tp1 - entry_px

        if reward_dist <= 0.0 or (reward_dist / stop_dist) < 1.6:
            return None

        # Clear Hybrid ATR hurdle
        hurdle_pct = compute_hybrid_atr_hurdle(
            symbol=pair,
            timeframe="15m",
            atr_val=eff_atr,
            entry_price=entry_px,
            risk_cfg=risk_cfg,
        )
        if (reward_dist / entry_px) < hurdle_pct:
            return None

        # Core-anchored soft-confluence confidence
        z_core = abs(z_vwap) / 1.5  # 2.0 sigma -> 1.33 (T1)
        z_flow = clip_z(vwap_sign * z_imb)
        z_adx = clip_z((25.0 - adx_1h) / 5.0)
        passed, conf_raw, tier = self._confluence.evaluate(
            z_core=z_core,
            weighted_features=[
                (0.45, clip_z(z_core)),
                (0.35, z_flow),
                (0.20, z_adx),
            ],
        )
        if not passed:
            return None

        now_ms = int(time.time() * 1000)
        max_chase = (entry_px - 0.25 * eff_atr) if direction == "SHORT" else (entry_px + 0.25 * eff_atr)
        return Candidate(
            sig_id=f"S5-{direction}-{norm_key}-{now_ms}",
            ts=now_ms,
            venue=venue_key or "coindcx",
            pair=pair,
            dir=direction,
            strat=self.STRAT_ID,
            ver=self.VERSION,
            entry_lo=float(entry_px * 0.9995),
            entry_hi=float(entry_px * 1.0005),
            sl=float(sl),
            tp=[float(tp1), float(tp2), 0.0],
            tp_pct=[0.70, 0.30, 0.0],
            risk_pct=float(getattr(risk_cfg, "default_risk_pct", 0.005) or 0.005),
            notional_inr=5000.0,
            conf_raw=conf_raw,
            sub_scores=SubScores(
                setup=min(1.0, round(0.75 + 0.08 * abs(z_vwap), 3)),
                align=min(1.0, round(0.72 + 0.08 * (vwap_sign * z_imb), 3)),
                regime=min(1.0, round(0.80 + (25.0 - adx_1h) / 100.0, 3)),
                rail=0.88,
                news=0.95,
            ),
            ttl_s=self.TTL_S,
            max_hold_h=self.MAX_HOLD_H,
            reason=(
                f"S5 VWAP exhaustion fade: z_vwap={z_vwap:+.2f}, z_imb={z_imb:+.2f}, "
                f"ADX_1h={adx_1h:.1f} < 25, R:R={reward_dist/stop_dist:.2f}"
            ),
            inval=[f"15m close beyond {sl:.4f}", "ADX_1h >= 25.0"],
            feature_vector=[z_vwap, z_imb, adx_1h, eff_atr],
            tier=tier,
            is_futures=True,
            atr_15=float(eff_atr),
            max_chase_px=float(max_chase),
        )
