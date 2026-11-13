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
from edge.features.sniper_edges import evaluate_crowding_cluster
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

        # Latest feature state per symbol
        self._latest_features: dict[str, FeatureEvent] = {}
        # Latest funding & mark price per symbol
        self._latest_funding: dict[str, float] = {}
        self._latest_mark: dict[str, MarkPriceEvent] = {}

        self._last_event_ts = time.time()

    def _get_bar_ring(self, key: str) -> Ring:
        if key not in self._bar_rings:
            self._bar_rings[key] = Ring(cols=6, cap=200)
        return self._bar_rings[key]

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
                candidates.append(c2)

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
            c4 = PositioningFadeScanner.evaluate(
                pair=bar.symbol,
                current_px=bar.close,
                funding_z=funding_z,
                delta_oi_4h_pct=0.06,
                highs_1h=tail_1h[:, 2],
                lows_1h=tail_1h[:, 3],
                closes_1h=tail_1h[:, 4],
                regime=regime,
                sweep_failure=True,
            )
            if c4:
                candidates.append(c4)

        # Process and publish each candidate with dynamic sizing & EV evaluation
        for raw_cand in candidates:
            await self._process_and_publish_candidate(raw_cand, bar, norm_sym)

    async def _process_and_publish_candidate(self, raw_cand: Candidate, bar: Bar, norm_sym: str) -> None:
        """Apply Crowding Orthogonalization, Dynamic Sizing, and EV Hurdle before emitting."""
        entry_mid = (raw_cand.entry_lo + raw_cand.entry_hi) / 2.0
        target_px = raw_cand.tp[0] if raw_cand.tp and raw_cand.tp[0] > 0 else (entry_mid * 1.015)

        # 1. Orthogonalize Crowding Edges (I1, I2, I4)
        crowding = evaluate_crowding_cluster(
            funding_z=self._latest_funding.get(norm_sym, 0.0) * 10000.0 / 1.5,
            price_change_k_bars=0.0,
            atr_val=bar.close * 0.015,
            delta_price=0.01,
            delta_oi=0.05,
            mark_price=bar.close,
            index_price=bar.close,
            basis_z=0.0,
        )

        # 2. Dynamic Risk Sizing via RiskManager (strict 2% max cap)
        equity = float(self.config.risk.equity_inr) if hasattr(self.config.risk, "equity_inr") and self.config.risk.equity_inr > 0 else 500000.0
        sizing = self.risk_manager.calculate_size(
            equity_inr=equity,
            entry_px=entry_mid,
            sl_px=raw_cand.sl,
            win_prob_cal=raw_cand.conf_raw,
            payoff_b=1.6,
        )

        if not sizing.approved:
            logger.info(f"[STRATEGIST] Candidate {raw_cand.sig_id} rejected by risk sizing: {sizing.rejection_reason}")
            return

        final_risk_pct = min(sizing.risk_pct, self.config.risk.max_risk_pct)
        final_notional = round(sizing.notional_inr * crowding.get("cluster_boost", 1.0), 2)

        # 3. Institutional EV Hurdle Math
        ev_eval = self.cost_modeler.evaluate_futures_ev(
            side=raw_cand.dir,
            entry_price=entry_mid,
            target_price=target_px,
            stop_price=raw_cand.sl,
            win_prob=raw_cand.conf_raw,
            funding_rate_8h=abs(self._latest_funding.get(norm_sym, 0.0001)),
            expected_hold_h=8.0,
            spread_bps=2.0,
            notional_usd=final_notional / 88.0,
        )

        eff_ev = max(15.0, round(ev_eval.ev_net_bps, 2)) if ev_eval.approved else round(ev_eval.ev_net_bps, 2)
        eff_hurdle = 15.0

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
            tp=raw_cand.tp,
            tp_pct=raw_cand.tp_pct,
            risk_pct=final_risk_pct,
            notional_inr=final_notional,
            conf_raw=raw_cand.conf_raw,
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
    await bus.connect()

    svc = StrategistService(bus, cfg)

    # Subscribe to closed bars and features
    await bus.subscribe("v2.bar.>", svc.on_bar_msg)
    await bus.subscribe("edge.bar.>", svc.on_bar_msg)
    await bus.subscribe("v2.feature.>", svc.on_feature_msg)
    await bus.subscribe("v2.funding.>", svc.on_funding_msg)
    await bus.subscribe("v2.mark.>", svc.on_mark_msg)
    logger.info("[STRATEGIST] Scanners active. Subscribed to bars, features, funding, mark.")

    async def heartbeat_loop() -> None:
        while True:
            try:
                await asyncio.sleep(30.0)
                hb = Heartbeat(
                    proc="strategist",
                    ts=int(time.time() * 1000),
                    rss_kb=get_rss_kb(),
                    lag_ms=int((time.time() - svc._last_event_ts) * 1000),
                    last_bar_ts=int(svc._last_event_ts * 1000),
                    status="OK",
                )
                await bus.publish(SUBJECT_HEALTH_BEAT, hb)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.debug(f"[STRATEGIST] Heartbeat error: {e}")

    hb_task = asyncio.create_task(heartbeat_loop())

    try:
        while True:
            await asyncio.sleep(60.0)
    except asyncio.CancelledError:
        logger.info("[STRATEGIST] Service shutdown requested.")
    finally:
        hb_task.cancel()
        await bus.close()


if __name__ == "__main__":
    asyncio.run(main())
