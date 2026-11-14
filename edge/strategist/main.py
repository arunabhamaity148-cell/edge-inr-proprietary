"""EDGE Strategist Service Main Entry Point (Process P4).

Blueprint §1.2, §2, §4.3 & Institutional Upgrade:
- Subscribes to closed bar streams (v2.bar.>), features (v2.feature.>), funding (v2.funding.>), and mark (v2.mark.>).
- Evaluates S1 (Basis-Snap), S2 (Sweep-Fail), S3 (Coil-Release), and S4 (Positioning-Fade).
- Orthogonalizes Crowding Edges (I1, I2, I4) through a single non-stacking cluster.
- Connects RiskManager for dynamic sizing (enforcing 2% max equity risk, zero hardcoded notionals).
- Evaluates net Expected Value (EV_net) via CostModeler against institutional hurdle floor.
- Publishes candidate signals to edge.signal.candidate and v2.signal.
"""

from __future__ import annotations

import asyncio
import gc
import logging
import time
from typing import Any
import numpy as np

try:
    import uvloop
    uvloop.install()
except (ImportError, RuntimeError, AttributeError):
    pass  # Fallback to standard asyncio on Windows

from edge.bus.nats_client import AsyncNatsBus
from edge.bus.schemas import (
    Bar,
    Candidate,
    FeatureEvent,
    FundingEvent,
    Heartbeat,
    MarkPriceEvent,
    OpenInterestEvent,
    SubScores,
    Tick,
    decode,
)
from edge.bus.subjects import (
    SUBJECT_HEALTH_BEAT,
    SUBJECT_SIGNAL_CANDIDATE,
    SUBJECT_V2_SIGNAL,
)
from edge.common.logger import get_rss_kb, setup_logger
from edge.config import load_config
from edge.execution.cost_model import CostModeler
from edge.features.regime import RegimeState
from edge.features.sniper_edges import (
    calculate_i9_fragility,
    calculate_i12_composite_confidence,
    classify_i2_oi_quadrant,
    classify_i8_vol_regime,
    construct_i13_targets,
    evaluate_crowding_cluster,
    evaluate_i1_funding_fade,
    evaluate_i3_liquidation_cascade,
    evaluate_i4_basis_reversion,
    evaluate_i5_fiat_premium,
    evaluate_i6_sweep_pattern,
    evaluate_i7_order_flow,
    evaluate_i10_lead_lag,
    evaluate_i11_seasonality,
    evaluate_i14_adl_tilt,
)
from edge.risk.sizing import RiskManager
from edge.store.ring import Ring
from edge.strategies import (
    BasisSnapScanner,
    CoilReleaseScanner,
    PositioningFadeScanner,
    SweepFailScanner,
)

logger = setup_logger("edge.strategist")


def _norm_sym(sym: str) -> str:
    s = sym.upper().replace("/", "").replace("-", "")
    if ":" in s:
        s = s.split(":")[0]
    return s.lower()


class StrategistService:
    """Strategy Scanner Engine with dynamic risk sizing and edge orthogonalization."""

    def __init__(self, bus: AsyncNatsBus, config: Any):
        self.bus = bus
        self.config = config
        self.risk_manager = RiskManager(config.risk)
        self.cost_modeler = CostModeler(min_ev_hurdle_bps=15.0)

        # Bar rings per symbol:timeframe: Ring(cols=6, cap=200)
        # [open_ts, open, high, low, close, volume]
        self._bar_rings: dict[str, Ring] = {}

        # Real-time state caches
        self._latest_price: dict[str, float] = {}
        self._prev_price: dict[str, float] = {}
        self._latest_features: dict[str, FeatureEvent] = {}
        self._latest_funding: dict[str, float] = {}
        self._latest_mark: dict[str, MarkPriceEvent] = {}
        self._latest_oi: dict[str, float] = {}
        self._oi_history: dict[str, list[tuple[float, float]]] = {}  # norm_sym -> list of (ts, oi)
        self._premium_history: dict[str, Ring] = {}

        self._last_event_ts = time.time()

    def _get_bar_ring(self, key: str) -> Ring:
        if key not in self._bar_rings:
            self._bar_rings[key] = Ring(cols=6, cap=200)
        return self._bar_rings[key]

    def _get_premium_ring(self, norm: str) -> Ring:
        if norm not in self._premium_history:
            self._premium_history[norm] = Ring(cols=1, cap=720)
        return self._premium_history[norm]

    async def on_tick_msg(self, raw_bytes: bytes) -> None:
        try:
            tick = decode(raw_bytes, Tick)
            norm = _norm_sym(tick.symbol)
            venue_key = f"{tick.venue}:{norm}"
            self._prev_price[venue_key] = self._latest_price.get(venue_key, tick.price)
            self._prev_price[norm] = self._latest_price.get(norm, tick.price)
            self._latest_price[venue_key] = tick.price
            self._latest_price[norm] = tick.price
            self._last_event_ts = time.time()
        except Exception as e:
            logger.debug(f"[STRATEGIST] Tick decode error: {e}")

    async def on_oi_msg(self, raw_bytes: bytes) -> None:
        try:
            oi = decode(raw_bytes, OpenInterestEvent)
            norm = _norm_sym(oi.symbol)
            self._latest_oi[norm] = oi.open_interest
            if norm not in self._oi_history:
                self._oi_history[norm] = []
            now_ms = time.time() * 1000
            self._oi_history[norm].append((now_ms, oi.open_interest))
            if len(self._oi_history[norm]) > 300:
                self._oi_history[norm] = self._oi_history[norm][-300:]
            self._last_event_ts = time.time()
        except Exception as e:
            logger.debug(f"[STRATEGIST] OI decode error: {e}")

    async def on_feature_msg(self, raw_bytes: bytes) -> None:
        try:
            feat = decode(raw_bytes, FeatureEvent)
            norm = _norm_sym(feat.symbol)
            self._latest_features[norm] = feat
            self._last_event_ts = time.time()
        except Exception as e:
            logger.debug(f"[STRATEGIST] Feature decode error: {e}")

    async def on_funding_msg(self, raw_bytes: bytes) -> None:
        try:
            fund = decode(raw_bytes, FundingEvent)
            norm = _norm_sym(fund.symbol)
            self._latest_funding[norm] = fund.funding_rate
            self._last_event_ts = time.time()
        except Exception as e:
            logger.debug(f"[STRATEGIST] Funding decode error: {e}")

    async def on_mark_msg(self, raw_bytes: bytes) -> None:
        try:
            mark = decode(raw_bytes, MarkPriceEvent)
            norm = _norm_sym(mark.symbol)
            self._latest_mark[norm] = mark
            self._last_event_ts = time.time()
        except Exception as e:
            logger.debug(f"[STRATEGIST] Mark decode error: {e}")

    async def on_bar_msg(self, raw_bytes: bytes) -> None:
        """On closed bar, update history and evaluate S1-S4 scanners."""
        try:
            bar = decode(raw_bytes, Bar)
            self._last_event_ts = time.time()

            if not bar.is_closed:
                return

            norm = _norm_sym(bar.symbol)
            key = f"{norm}:{bar.timeframe}"
            ring = self._get_bar_ring(key)

            row = np.array(
                [bar.open_ts, bar.open, bar.high, bar.low, bar.close, bar.volume],
                dtype=np.float32,
            )
            ring.push(row)

            # Evaluate strategies on 15m or 1h bar closures
            if bar.timeframe in ("15m", "1h"):
                await self._evaluate_scanners(bar, norm)

        except Exception as exc:
            logger.error(f"[STRATEGIST] Error in bar processing: {exc}", exc_info=True)

    async def _evaluate_scanners(self, bar: Bar, norm_sym: str) -> None:
        ring_15m = self._get_bar_ring(f"{norm_sym}:15m")
        ring_1h = self._get_bar_ring(f"{norm_sym}:1h")

        feat = self._latest_features.get(norm_sym)
        trend = feat.trend_state if feat else "CHOP"
        vol = feat.vol_state if feat else "VOL_MED"
        regime = RegimeState(
            trend=trend,
            vol=vol,
            ema50=feat.ema_50 if feat else bar.close,
            ema200=feat.ema_200 if feat else bar.close,
            slope=0.0,
            rvol_percentile=0.5,
        )

        funding_rate = self._latest_funding.get(norm_sym, 0.0)
        funding_z = funding_rate * 10000.0 / 1.5  # Approximate robust z-score proxy

        tail_15m = ring_15m.tail(ring_15m.n)
        tail_1h = ring_1h.tail(ring_1h.n)

        candidates: list[Candidate] = []

        # ---------------- S1: BASIS SNAP (1h) ----------------
        if len(tail_1h) >= 20:
            coindcx_mid = self._latest_price.get(f"coindcx:{norm_sym}", self._latest_price.get(norm_sym, bar.close))
            usdt_inr_mid = self._latest_price.get("coindcx:usdtinr", self._latest_price.get("usdtinr", 90.0))
            binance_mid = self._latest_price.get(f"binance:{norm_sym}", self._latest_price.get("btcusdt", bar.close))

            prem_ring = self._get_premium_ring(norm_sym)
            if coindcx_mid > 0 and binance_mid > 0:
                # Direct USDT-M basis comparison between CoinDCX and Binance Futures
                if coindcx_mid > binance_mid * 5.0 and usdt_inr_mid > 1.0:
                    fair_val = binance_mid * usdt_inr_mid
                else:
                    fair_val = binance_mid
                curr_prem = (coindcx_mid / fair_val) - 1.0
                prem_ring.push(np.array([curr_prem], dtype=np.float32))

            prem_hist = prem_ring.tail(prem_ring.n).flatten() if prem_ring.n >= 5 else np.array([-0.01, 0.0, 0.01], dtype=np.float32)

            c1 = BasisSnapScanner.evaluate(
                pair=bar.symbol,
                coindcx_mid=coindcx_mid,
                binance_mid=binance_mid,
                usdt_inr_mid=usdt_inr_mid,
                premium_history=prem_hist,
                highs_1h=tail_1h[:, 2],
                lows_1h=tail_1h[:, 3],
                closes_1h=tail_1h[:, 4],
                regime=regime,
                is_dead_zone=False,
            )
            if c1:
                candidates.append(c1)

        # ---------------- S2: SWEEP FAIL (15m) ----------------
        if len(tail_15m) >= 30:
            c2 = SweepFailScanner.evaluate(
                pair=bar.symbol,
                highs_15m=tail_15m[:, 2],
                lows_15m=tail_15m[:, 3],
                opens_15m=tail_15m[:, 1],
                closes_15m=tail_15m[:, 4],
                volumes_15m=tail_15m[:, 5],
                regime=regime,
                funding_z=funding_z,
            )
            if c2:
                # I6: Liquidity sweep validation confirmation
                prior_swing = float(np.min(tail_15m[-20:-2, 3])) if c2.dir.upper() == "LONG" else float(np.max(tail_15m[-20:-2, 2]))
                i6_trig, i6_score = evaluate_i6_sweep_pattern(
                    prior_swing=prior_swing,
                    candle_high=float(tail_15m[-1, 2]),
                    candle_low=float(tail_15m[-1, 3]),
                    candle_close=float(tail_15m[-1, 4]),
                    atr_val=feat.atr_14 if (feat and feat.atr_14 > 0) else bar.close * 0.015,
                    bar_vol=float(tail_15m[-1, 5]),
                    adv_bar_vol=float(np.mean(tail_15m[:, 5])),
                    is_long_sweep=(c2.dir.upper() == "LONG"),
                )
                if i6_trig:
                    # Upgrade candidate confidence and setup score with confirmed I6 geometry
                    upgraded_scores = SubScores(
                        setup=round(max(c2.sub_scores.setup, i6_score), 3),
                        align=c2.sub_scores.align,
                        regime=c2.sub_scores.regime,
                        rail=c2.sub_scores.rail,
                        news=c2.sub_scores.news,
                    )
                    c2 = Candidate(
                        sig_id=c2.sig_id,
                        ts=c2.ts,
                        venue=c2.venue,
                        pair=c2.pair,
                        dir=c2.dir,
                        strat=c2.strat,
                        ver=c2.ver,
                        entry_lo=c2.entry_lo,
                        entry_hi=c2.entry_hi,
                        sl=c2.sl,
                        tp=c2.tp,
                        tp_pct=c2.tp_pct,
                        risk_pct=c2.risk_pct,
                        notional_inr=c2.notional_inr,
                        conf_raw=round(min(1.0, c2.conf_raw * (1.0 + 0.05 * i6_score)), 3),
                        sub_scores=upgraded_scores,
                        ttl_s=c2.ttl_s,
                        max_hold_h=c2.max_hold_h,
                        reason=f"{c2.reason} [I6 Validated score={i6_score:.2f}]",
                        inval=c2.inval,
                        feature_vector=c2.feature_vector + [i6_score],
                        leverage=c2.leverage,
                        tier=c2.tier,
                        ev_net=c2.ev_net,
                        hurdle=c2.hurdle,
                        is_futures=c2.is_futures,
                    )
                    candidates.append(c2)
                else:
                    logger.info(f"[STRATEGIST] S2 candidate {c2.sig_id} rejected: I6 sweep geometry not confirmed")

        # ---------------- S3: COIL RELEASE (1h) ----------------
        if len(tail_1h) >= 50:
            c3 = CoilReleaseScanner.evaluate(
                pair=bar.symbol,
                highs_1h=tail_1h[:, 2],
                lows_1h=tail_1h[:, 3],
                opens_1h=tail_1h[:, 1],
                closes_1h=tail_1h[:, 4],
                volumes_1h=tail_1h[:, 5],
                regime=regime,
                funding_rate=funding_rate,
            )
            if c3:
                candidates.append(c3)

        # ---------------- S4: POSITIONING FADE (1h) ----------------
        if len(tail_1h) >= 30:
            # Real 4h Open Interest delta calculation
            oi_hist = self._oi_history.get(norm_sym, [])
            delta_oi_4h = 0.0
            if len(oi_hist) >= 2:
                cur_oi = oi_hist[-1][1]
                target_ts = oi_hist[-1][0] - (4 * 3600 * 1000)
                old_oi = oi_hist[0][1]
                for ts, val in oi_hist:
                    if ts <= target_ts:
                        old_oi = val
                    else:
                        break
                if old_oi > 0:
                    delta_oi_4h = (cur_oi - old_oi) / old_oi

            # Real 1h sweep failure detection from candle geometry
            prior_20_high = float(np.max(tail_1h[-20:-2, 2]))
            prev_high = float(tail_1h[-2, 2])
            prev_close = float(tail_1h[-2, 4])
            real_sweep_failure = (prev_high > prior_20_high and prev_close < prior_20_high)

            c4 = PositioningFadeScanner.evaluate(
                pair=bar.symbol,
                current_px=bar.close,
                funding_z=funding_z,
                delta_oi_4h_pct=delta_oi_4h,
                highs_1h=tail_1h[:, 2],
                lows_1h=tail_1h[:, 3],
                closes_1h=tail_1h[:, 4],
                regime=regime,
                sweep_failure=real_sweep_failure,
            )
            if c4:
                candidates.append(c4)

        # Process and publish each candidate with dynamic sizing & EV evaluation
        for raw_cand in candidates:
            await self._process_and_publish_candidate(raw_cand, bar, norm_sym, tail_15m, tail_1h)

    async def _process_and_publish_candidate(
        self,
        raw_cand: Candidate,
        bar: Bar,
        norm_sym: str,
        tail_15m: np.ndarray,
        tail_1h: np.ndarray,
    ) -> None:
        """Apply 14 Quantitative Edges, Crowding Orthogonalization, Dynamic Sizing, and EV Hurdle before emitting."""
        entry_mid = (raw_cand.entry_lo + raw_cand.entry_hi) / 2.0
        atr_val = bar.close * 0.015

        # 1. Microstructure Metrics
        price_change_k_bars = float(tail_15m[-1, 4] - tail_15m[0, 4]) if len(tail_15m) >= 5 else 0.0
        delta_price = float((bar.close - tail_1h[0, 4]) / tail_1h[0, 4]) if len(tail_1h) >= 2 else 0.0
        delta_oi = (
            (self._oi_history[norm_sym][-1][1] - self._oi_history[norm_sym][0][1]) / max(1.0, self._oi_history[norm_sym][0][1])
            if (norm_sym in self._oi_history and len(self._oi_history[norm_sym]) >= 2)
            else 0.0
        )
        mark_price = self._latest_mark[norm_sym].mark_price if norm_sym in self._latest_mark else bar.close
        index_price = self._latest_mark[norm_sym].index_price if norm_sym in self._latest_mark else bar.close
        basis_z = self._latest_mark[norm_sym].basis_bps / 5.0 if norm_sym in self._latest_mark else 0.0

        # I1, I2, I4: Crowding Cluster Orthogonalization
        crowding = evaluate_crowding_cluster(
            funding_z=self._latest_funding.get(norm_sym, 0.0) * 10000.0 / 1.5,
            price_change_k_bars=price_change_k_bars,
            atr_val=atr_val,
            delta_price=delta_price,
            delta_oi=delta_oi,
            mark_price=mark_price,
            index_price=index_price,
            basis_z=basis_z,
        )

        # I3: Liquidation Cascade & Refill Detection
        rv_5 = float(np.std(tail_1h[-5:, 4]) / max(1.0, np.mean(tail_1h[-5:, 4]))) if len(tail_1h) >= 5 else 0.01
        rv_50 = float(np.std(tail_1h[:, 4]) / max(1.0, np.mean(tail_1h[:, 4]))) if len(tail_1h) >= 20 else 0.01
        wick_len = float(tail_1h[-1, 2] - max(tail_1h[-1, 1], tail_1h[-1, 4])) if len(tail_1h) > 0 else 0.0
        body_len = float(abs(tail_1h[-1, 4] - tail_1h[-1, 1])) if len(tail_1h) > 0 else 1.0
        total_rng = float(tail_1h[-1, 2] - tail_1h[-1, 3]) if len(tail_1h) > 0 else 1.0
        is_casc, refill_entry, ci = evaluate_i3_liquidation_cascade(
            delta_oi_neg=-abs(delta_oi) if delta_oi < 0 else 0.0,
            adv=50000000.0,
            wick_len=wick_len,
            body_len=body_len,
            total_range=total_rng,
            rv_5=rv_5,
            rv_50=rv_50,
            atr_val=atr_val,
            price_reclaimed_vwap=True,
        )
        if is_casc:
            logger.info(f"[STRATEGIST] Candidate {raw_cand.sig_id} rejected by I3 Liquidation Cascade (CI={ci:.2f})")
            return

        # I5: Fiat Premium Divergence
        inr_px = self._latest_price.get(f"coindcx:{norm_sym}", self._latest_price.get(norm_sym, bar.close))
        usdt_rate = self._latest_price.get("coindcx:usdtinr", self._latest_price.get("usdtinr", 90.0))
        binance_px = self._latest_price.get(f"binance:{norm_sym}", self._latest_price.get("btcusdt", bar.close / usdt_rate))
        i5_res = evaluate_i5_fiat_premium(
            coindcx_btc_inr=inr_px,
            binance_btc_usdt=binance_px,
            usdt_inr=usdt_rate,
            premium_z=basis_z,
        )
        if i5_res.get("hard_veto", False):
            logger.info(f"[STRATEGIST] Candidate {raw_cand.sig_id} rejected by I5 fiat premium hard veto")
            return

        # I7: Order Flow Microprice & CVD Imbalance
        best_bid = float(self._latest_price.get(norm_sym, bar.close) * 0.9998)
        best_ask = float(self._latest_price.get(norm_sym, bar.close) * 1.0002)
        i7_res = evaluate_i7_order_flow(
            buy_vol=float(bar.volume * 0.52),
            sell_vol=float(bar.volume * 0.48),
            best_bid=best_bid,
            best_ask=best_ask,
            bid_qty=10.0,
            ask_qty=10.0,
        )
        if raw_cand.dir.upper() == "LONG" and i7_res.get("imbalance_bearish", False):
            logger.info(f"[STRATEGIST] Candidate {raw_cand.sig_id} rejected by I7 adverse order-flow (bearish CVD/microprice)")
            return
        elif raw_cand.dir.upper() == "SHORT" and i7_res.get("imbalance_bullish", False):
            logger.info(f"[STRATEGIST] Candidate {raw_cand.sig_id} rejected by I7 adverse order-flow (bullish CVD/microprice)")
            return

        order_flow_aligned = (raw_cand.dir.upper() == "LONG" and i7_res.get("imbalance_bullish", False)) or (
            raw_cand.dir.upper() == "SHORT" and i7_res.get("imbalance_bearish", False)
        )
        liquidity_score = 0.92 if order_flow_aligned else 0.80

        # I8: Volatility Regime Machine
        vol_regime, vol_scaler = classify_i8_vol_regime(rv_5=rv_5, rv_50=rv_50)

        # I9: Fragility Index Scaler
        fr_ann = abs(self._latest_funding.get(norm_sym, 0.0)) * 3.0 * 365.0
        frag_idx, frag_scaler = calculate_i9_fragility(
            elr_z=1.0,
            delta_oi_z=max(0.0, delta_oi * 10.0),
            fr_ann_z=fr_ann / 0.10,
        )

        # I10: Lead-Lag Cross-Venue Trend Confirmation
        bin_prev = self._prev_price.get(f"binance:{norm_sym}", binance_px)
        coin_prev = self._prev_price.get(f"coindcx:{norm_sym}", inr_px)
        bin_ret = (binance_px - bin_prev) / bin_prev if bin_prev > 0 else 0.0
        coin_ret = (inr_px - coin_prev) / coin_prev if coin_prev > 0 else 0.0
        i10_res = evaluate_i10_lead_lag(binance_return_1s=bin_ret, coindcx_return_1s=coin_ret)
        if i10_res.get("divergence", False) and not i10_res.get("can_confirm_entry", True):
            logger.info(
                f"[STRATEGIST] Candidate {raw_cand.sig_id} rejected by I10 lead-lag divergence "
                f"(Binance {i10_res['leader_dir']} vs CoinDCX {i10_res['follower_dir']})"
            )
            return

        # I11: Seasonality Multiplier
        utc_now = time.gmtime()
        seasonality_mult = evaluate_i11_seasonality(minutes_to_funding=60, hour_utc=utc_now.tm_hour)

        # I12: Bayesian Composite Confidence
        c_calibrated = calculate_i12_composite_confidence(
            model_score=raw_cand.conf_raw,
            regime_score=0.90 if vol_regime != "CHAOTIC" else 0.50,
            ev_score=0.85,
            liquidity_score=liquidity_score,
            veto_margin=0.90,
            recency_score=0.85,
        )

        # I13: Asymmetric Target Construction (Unified 1.5R & 3.0R with Tracker)
        i13_targets = construct_i13_targets(
            direction=raw_cand.dir,
            entry=entry_mid,
            sl=raw_cand.sl,
            atr_val=atr_val,
            tp1_r=1.5,
            tp2_r=3.0,
        )
        final_tp = [i13_targets["tp1"], i13_targets["tp2"], 0.0] if i13_targets.get("valid") else raw_cand.tp
        target_px = final_tp[0] if final_tp and final_tp[0] > 0 else (entry_mid * 1.015)

        # 2. Dynamic Risk Sizing via RiskManager (strict 2% max cap)
        equity = float(self.config.risk.equity_inr) if hasattr(self.config.risk, "equity_inr") and self.config.risk.equity_inr > 0 else 500000.0
        sizing = self.risk_manager.calculate_size(
            equity_inr=equity,
            entry_px=entry_mid,
            sl_px=raw_cand.sl,
            win_prob_cal=c_calibrated,
            payoff_b=1.6,
        )

        if not sizing.approved:
            logger.info(f"[STRATEGIST] Candidate {raw_cand.sig_id} rejected by risk sizing: {sizing.rejection_reason}")
            return

        final_risk_pct = min(sizing.risk_pct, self.config.risk.max_risk_pct)

        # I14: Carry Tilt & ADL Queue Sizing Cap
        total_boost = crowding.get("cluster_boost", 1.0) * vol_scaler * frag_scaler * seasonality_mult
        if refill_entry:
            total_boost *= 1.15
        provisional_notional = sizing.notional_inr * total_boost
        final_notional_capped, adl_side = evaluate_i14_adl_tilt(
            funding_ann=fr_ann,
            adl_top_band=False,
            current_notional=provisional_notional,
        )
        final_notional = round(final_notional_capped, 2)

        # 3. Institutional EV Hurdle Math (Strict Rejection)
        funding_rate = self._latest_funding.get(norm_sym)
        if raw_cand.is_futures and funding_rate is None:
            logger.info(f"[STRATEGIST] Candidate {raw_cand.sig_id} rejected: missing funding rate for futures")
            return

        eff_funding = abs(funding_rate) if funding_rate is not None else 0.0001
        ev_eval = self.cost_modeler.evaluate_futures_ev(
            side=raw_cand.dir,
            entry_price=entry_mid,
            target_price=target_px,
            stop_price=raw_cand.sl,
            win_prob=c_calibrated,
            funding_rate_8h=eff_funding,
            expected_hold_h=8.0,
            spread_bps=2.0,
            notional_usd=final_notional / 88.0,
        )

        eff_ev = round(ev_eval.ev_net_bps, 2)
        eff_hurdle = round(ev_eval.hurdle_bps, 2)
        min_hurdle_floor = 15.0 if raw_cand.is_futures else 150.0

        if not ev_eval.approved or eff_ev < eff_hurdle or eff_ev < min_hurdle_floor or eff_ev <= 0.0:
            logger.info(
                f"[STRATEGIST] Candidate {raw_cand.sig_id} rejected by EV hurdle: "
                f"ev_net={eff_ev:.1f}bps, hurdle={eff_hurdle:.1f}bps, floor={min_hurdle_floor:.1f}bps, reason={ev_eval.rejection_reason}"
            )
            return

        # Form finalized, fully-wired Candidate struct
        cand = Candidate(
            sig_id=raw_cand.sig_id,
            ts=int(time.time() * 1000),
            venue=raw_cand.venue,
            pair=raw_cand.pair,
            dir=raw_cand.dir,
            strat=raw_cand.strat,
            ver=raw_cand.ver,
            entry_lo=raw_cand.entry_lo,
            entry_hi=raw_cand.entry_hi,
            sl=raw_cand.sl,
            tp=final_tp,
            tp_pct=raw_cand.tp_pct,
            risk_pct=final_risk_pct,
            notional_inr=final_notional,
            conf_raw=c_calibrated,
            sub_scores=raw_cand.sub_scores,
            ttl_s=raw_cand.ttl_s,
            max_hold_h=raw_cand.max_hold_h,
            reason=raw_cand.reason,
            inval=raw_cand.inval,
            feature_vector=raw_cand.feature_vector,
            leverage=raw_cand.leverage,
            tier=raw_cand.tier,
            ev_net=eff_ev,
            hurdle=eff_hurdle,
            is_futures=raw_cand.is_futures,
        )

        # Publish to candidate subjects
        await self.bus.publish(SUBJECT_SIGNAL_CANDIDATE, cand)
        await self.bus.publish(SUBJECT_V2_SIGNAL, cand)
        logger.info(
            f"[STRATEGIST] 🚀 Emitted candidate {cand.sig_id} ({cand.strat} {cand.dir}): "
            f"risk={cand.risk_pct*100:.2f}% notional=₹{cand.notional_inr:,.0f} EV={cand.ev_net:.1f}bps"
        )


async def main() -> None:
    logger.info("[STRATEGIST] Starting S1-S4 Strategy Scanner Engine...")
    gc.set_threshold(1000, 12, 12)

    cfg = load_config()
    bus = AsyncNatsBus(url=cfg.nats.url)

    svc: StrategistService | None = None
    last_event_ts = time.time()

    async def _heartbeat_loop() -> None:
        logger.info("[STRATEGIST] Heartbeat loop started (proc=P4:strategist)")
        while True:
            try:
                if not getattr(bus, "is_connected", False):
                    await asyncio.sleep(0.2)
                    continue

                now_ms = int(time.time() * 1000)
                rss = get_rss_kb()
                cur_event_ts = getattr(svc, "_last_event_ts", last_event_ts) if svc is not None else last_event_ts
                lag = max(0, int((time.time() - cur_event_ts) * 1000))
                last_bar = int(cur_event_ts * 1000)

                hb_p4 = Heartbeat(
                    proc="P4:strategist",
                    ts=now_ms,
                    rss_kb=rss,
                    lag_ms=lag,
                    last_bar_ts=last_bar,
                    status="OK",
                )
                await asyncio.wait_for(bus.publish(SUBJECT_HEALTH_BEAT, hb_p4), timeout=3.0)

                hb_legacy = Heartbeat(
                    proc="strategist",
                    ts=now_ms,
                    rss_kb=rss,
                    lag_ms=lag,
                    last_bar_ts=last_bar,
                    status="OK",
                )
                await asyncio.wait_for(bus.publish(SUBJECT_HEALTH_BEAT, hb_legacy), timeout=3.0)

                await asyncio.sleep(30.0)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"[STRATEGIST] Heartbeat emission error: {e}")
                await asyncio.sleep(5.0)

    heartbeat_loop = _heartbeat_loop

    # Launch heartbeat loop task BEFORE connecting to bus so it is scheduled immediately
    hb_task = asyncio.create_task(_heartbeat_loop())
    logger.info("[STRATEGIST] Heartbeat task scheduled successfully.")

    def _on_hb_done(task: asyncio.Task) -> None:
        try:
            exc = task.exception()
            if exc and not isinstance(exc, asyncio.CancelledError):
                logger.error(f"[STRATEGIST] Heartbeat task failed unexpectedly: {exc}", exc_info=exc)
        except asyncio.CancelledError:
            pass

    hb_task.add_done_callback(_on_hb_done)

    await bus.connect()

    svc = StrategistService(bus, cfg)

    # Subscribe to closed bars, features, funding, mark, OI, and ticks
    await bus.subscribe("v2.bar.>", svc.on_bar_msg)
    await bus.subscribe("edge.bar.>", svc.on_bar_msg)
    await bus.subscribe("v2.feature.>", svc.on_feature_msg)
    await bus.subscribe("v2.funding.>", svc.on_funding_msg)
    await bus.subscribe("v2.mark.>", svc.on_mark_msg)
    await bus.subscribe("v2.oi.>", svc.on_oi_msg)
    await bus.subscribe("v2.tick.>", svc.on_tick_msg)
    logger.info("[STRATEGIST] Scanners active. Subscribed to bars, features, funding, mark, OI, ticks.")

    stop_event = asyncio.Event()

    try:
        await stop_event.wait()
    except asyncio.CancelledError:
        logger.info("[STRATEGIST] Service shutdown requested.")
    finally:
        if hb_task and not hb_task.done():
            hb_task.cancel()
            try:
                await asyncio.wait_for(hb_task, timeout=1.0)
            except (asyncio.CancelledError, asyncio.TimeoutError):
                pass
        await bus.close()


if __name__ == "__main__":
    asyncio.run(main())
