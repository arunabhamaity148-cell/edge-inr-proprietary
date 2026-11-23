"""EDGE Veto Engine Service Main Entry Point (Process P7).

Blueprint §1.6, §3.1, §3.6 & Institutional Fail-Closed Upgrade:
- Subscribes to Candidate signals (edge.signal.candidate and v2.signal).
- Subscribes to market state feeds (v2.tick.>, v2.funding.>, v2.mark.>, edge.news.event).
- Constructs real GateContext from live market context cache.
- Enforces strict Fail-Closed doctrine: uninitialized or missing market data triggers instant VETO.
- Records decisions in VetoLedger SQLite DB.
- Publishes VetoDecision to edge.veto.decision and v2.veto.
"""

from __future__ import annotations

import asyncio
import gc
import hashlib
import time
from collections import deque
from datetime import datetime, timedelta, timezone

import numpy as np

try:
    import uvloop
    uvloop.install()
except (ImportError, RuntimeError, AttributeError) as exc:
    _ = exc  # Fallback to standard asyncio on Windows

from edge.bus.nats_client import AsyncNatsBus
from edge.bus.schemas import (
    Candidate,
    DepthEvent,
    FeatureEvent,
    FundingEvent,
    Heartbeat,
    Kill,
    LiquidationEvent,
    MarkPriceEvent,
    NewsEvent,
    OpenInterestEvent,
    Tick,
    VetoDecision,
    decode,
)
from edge.bus.subjects import (
    SUBJECT_CMD_KILLSWITCH,
    SUBJECT_HEALTH_BEAT,
    SUBJECT_NEWS_EVENT,
    SUBJECT_SIGNAL_CANDIDATE,
    SUBJECT_V2_SIGNAL,
    SUBJECT_V2_VETO,
    SUBJECT_VETO_DECISION,
)
from edge.common.instruments import InstrumentRegistry
from edge.common.logger import MemoryBreaker, get_rss_kb, setup_logger
from edge.config import load_config
from edge.risk.pnl_ledger import PnLLedger
from edge.veto.gates import GateContext, VetoEngine
from edge.veto.ledger import VetoLedger

logger = setup_logger("edge.veto")


def _norm_sym(sym: str, venue: str | None = None) -> str:
    return InstrumentRegistry.to_canonical(sym, venue=venue).lower()


class VetoService:
    """Manages real-time market context aggregation and fail-closed gate evaluation."""

    def __init__(
        self,
        engine: VetoEngine,
        ledger: VetoLedger,
        bus: AsyncNatsBus,
        pnl_ledger: PnLLedger | None = None,
    ):
        self.engine = engine
        self.ledger = ledger
        self.bus = bus
        self.pnl_ledger = pnl_ledger

        # Live market cache
        self._last_tick_ts: dict[str, float] = {}
        self._latest_price: dict[str, float] = {}
        self._latest_funding_ann: dict[str, float] = {}
        self._latest_basis_bps: dict[str, float] = {}
        self._latest_spread_bps: dict[str, float] = {}
        self._latest_depth_mult: dict[str, float] = {}
        self._latest_depth_notional: dict[str, float] = {}
        self._latest_features: dict[tuple[str, str], FeatureEvent] = {}
        self._rvol_history: dict[tuple[str, str], list[float]] = {}
        self._processed_sig_ids: deque[str] = deque(maxlen=500)
        self._processed_sig_set: set[str] = set()
        self._latest_oi: dict[str, float] = {}
        self._oi_history: dict[str, list[tuple[float, float]]] = {}  # norm -> [(ts_s, oi)]
        self._latest_cascade_intensity: dict[str, float] = {}
        self._has_adverse_news: bool = False
        self._news_clearance_ts: float = 0.0
        self._macro_blackout_until: float = 0.0

        # Health & killswitch tracking
        self._agent_heartbeats: dict[str, float] = {}  # proc -> last_beat_ts_s
        self._kill_switch_active: bool = False
        self.paused: bool = False

        self._last_event_ts: float = time.time()
        if not getattr(self.engine.config.veto, "news_guard_enabled", True):
            logger.warning("[VETO] News Guard is DISABLED (A/B Test).")
        else:
            logger.info("[VETO] News Guard is ENABLED.")

    async def on_tick_msg(self, raw_bytes: bytes) -> None:
        try:
            tick = decode(raw_bytes, Tick)
            norm = _norm_sym(tick.symbol)
            now = time.time()
            self._last_tick_ts[norm] = now
            self._latest_price[norm] = tick.price
            self._last_event_ts = now
        except Exception as e:
            logger.debug(f"[VETO] Tick decode error: {e}")

    async def on_depth_msg(self, raw_bytes: bytes) -> None:
        try:
            depth_evt: DepthEvent | None = None
            try:
                depth_evt = decode(raw_bytes, DepthEvent)
            except Exception:
                depth_evt = None

            if depth_evt is not None:
                norm = _norm_sym(depth_evt.sym, venue=depth_evt.venue)
                self._latest_spread_bps[norm] = float(depth_evt.spread_bps)
                self._latest_depth_notional[norm] = float(depth_evt.depth_05pct_notional)
                self._latest_depth_mult[norm] = float(depth_evt.depth_05pct_notional)
                self._last_event_ts = time.time()
                return

            import json
            data = json.loads(raw_bytes.decode("utf-8")) if raw_bytes.startswith(b"{") else {}
            sym = data.get("symbol") or data.get("s") or data.get("sym")
            if sym:
                norm = _norm_sym(sym)
                if "spread_bps" in data:
                    self._latest_spread_bps[norm] = float(data["spread_bps"])
                elif "best_bid" in data and "best_ask" in data:
                    bid = float(data["best_bid"])
                    ask = float(data["best_ask"])
                    mid = (bid + ask) / 2.0
                    if mid > 0:
                        self._latest_spread_bps[norm] = round(((ask - bid) / mid) * 10000.0, 2)

                if "depth_05pct_notional" in data:
                    self._latest_depth_notional[norm] = float(data["depth_05pct_notional"])
                    self._latest_depth_mult[norm] = float(data["depth_05pct_notional"])
                elif "depth_mult_05pct" in data:
                    self._latest_depth_notional[norm] = float(data["depth_mult_05pct"])
                    self._latest_depth_mult[norm] = float(data["depth_mult_05pct"])
                elif "depth_mult" in data:
                    self._latest_depth_mult[norm] = float(data["depth_mult"])
                self._last_event_ts = time.time()
        except Exception as e:
            logger.debug(f"[VETO] Depth decode error: {e}")

    async def on_liq_msg(self, raw_bytes: bytes) -> None:
        try:
            liq = decode(raw_bytes, LiquidationEvent)
            norm = _norm_sym(liq.symbol)
            self._latest_cascade_intensity[norm] = liq.cascade_intensity
            self._last_event_ts = time.time()
        except Exception as e:
            logger.debug(f"[VETO] Liquidation decode error: {e}")

    async def on_oi_msg(self, raw_bytes: bytes) -> None:
        try:
            oi = decode(raw_bytes, OpenInterestEvent)
            norm = _norm_sym(oi.symbol)
            now = time.time()
            evt_ts = (oi.ts / 1000.0) if getattr(oi, "ts", 0) > 0 else now
            self._latest_oi[norm] = oi.open_interest
            if norm not in self._oi_history:
                self._oi_history[norm] = []
            self._oi_history[norm].append((evt_ts, oi.open_interest))
            cutoff = evt_ts - 7200.0
            self._oi_history[norm] = [item for item in self._oi_history[norm] if item[0] >= cutoff]
            self._last_event_ts = now
        except Exception as e:
            logger.debug(f"[VETO] OI decode error: {e}")

    async def on_funding_msg(self, raw_bytes: bytes) -> None:
        try:
            fund = decode(raw_bytes, FundingEvent)
            norm = _norm_sym(fund.symbol)
            self._latest_funding_ann[norm] = fund.funding_rate_ann
            self._last_event_ts = time.time()
        except Exception as e:
            logger.debug(f"[VETO] Funding decode error: {e}")

    async def on_mark_msg(self, raw_bytes: bytes) -> None:
        try:
            mark = decode(raw_bytes, MarkPriceEvent)
            norm = _norm_sym(mark.symbol)
            self._latest_basis_bps[norm] = mark.basis_bps
            self._last_event_ts = time.time()
        except Exception as e:
            logger.debug(f"[VETO] Mark decode error: {e}")

    async def on_feature_msg(self, raw_bytes: bytes) -> None:
        try:
            feat = decode(raw_bytes, FeatureEvent)
            norm = _norm_sym(feat.symbol, venue=feat.venue)
            tf = feat.timeframe
            self._latest_features[(norm, tf)] = feat
            # Maintain rolling RVOL history per (norm_sym, timeframe)
            key = (norm, tf)
            if key not in self._rvol_history:
                self._rvol_history[key] = []
            self._rvol_history[key].append(float(feat.rvol_20))
            if len(self._rvol_history[key]) > 200:
                self._rvol_history[key].pop(0)
            self._last_event_ts = time.time()
        except Exception as e:
            logger.debug(f"[VETO] Feature decode error: {e}")

    async def on_news_msg(self, raw_bytes: bytes) -> None:
        try:
            news = decode(raw_bytes, NewsEvent)
            now = time.time()
            if news.impact == "structural_adverse" or news.pol <= -0.60:
                self._has_adverse_news = True
                self._news_clearance_ts = now + (news.ttl_min * 60.0)
                logger.warning(f"[VETO] Structural adverse news received for {news.asset}: {news.title}")
            if getattr(news, "tier", "") in ("T1", "HIGH", "CRITICAL") or news.impact in ("macro_blackout", "structural_adverse"):
                ttl_s = (news.ttl_min * 60.0) if news.ttl_min > 0 else 1200.0
                self._macro_blackout_until = now + ttl_s
                logger.warning(f"[VETO] Macro blackout armed until +{ttl_s:.0f}s: {news.title}")
            self._last_event_ts = now
        except Exception as e:
            logger.debug(f"[VETO] News decode error: {e}")

    async def on_heartbeat_msg(self, raw_bytes: bytes) -> None:
        try:
            beat = decode(raw_bytes, Heartbeat)
            self._agent_heartbeats[beat.proc] = time.time()
        except Exception as e:
            logger.debug(f"[VETO] Heartbeat decode error: {e}")

    async def on_killswitch_msg(self, raw_bytes: bytes) -> None:
        try:
            kill = decode(raw_bytes, Kill)
            is_halt = kill.state or (getattr(kill, "action", "").upper() in ("HALT", "KILL", "PAUSE"))
            if is_halt:
                self._kill_switch_active = True
                self.paused = True
                logger.critical(f"[VETO] 🛑 Emergency killswitch activated: {kill.reason}")
            else:
                self._kill_switch_active = False
                self.paused = False
                logger.info("[VETO] ▶️ Killswitch deactivated (RESUME). Resuming normal operations.")
        except Exception as e:
            logger.error(f"[VETO] Killswitch decode error: {e}")

    def _build_context(self, candidate: Candidate) -> GateContext:
        """Construct real GateContext from live feeds. Strictly fail-closed if data is missing or stale."""
        now = time.time()
        norm = _norm_sym(candidate.pair, venue=candidate.venue)

        # 1. IST Dead Zone check (23:00 - 04:00 IST)
        IST = timezone(timedelta(hours=5, minutes=30))
        now_ist = datetime.now(IST)
        is_dead_zone = (now_ist.hour >= 23 or now_ist.hour < 4)

        # 2. Macro blackout check (A/B Test bypass if news_guard_enabled is False)
        news_guard_enabled = getattr(self.engine.config.veto, "news_guard_enabled", True)
        if news_guard_enabled:
            is_macro_blackout = (now < self._macro_blackout_until)
            adverse_news_active = self._has_adverse_news and (now < self._news_clearance_ts)
        else:
            is_macro_blackout = False
            adverse_news_active = False

        # 3. Agent heartbeats check (90s threshold for critical processes)
        critical_procs = ["P1:ingest.binance", "P2:ingest.coindcx", "P3:features", "P4:strategist", "P7:veto"]
        dead_agents: list[str] = []
        if self._agent_heartbeats:
            for p in critical_procs:
                last_beat = self._agent_heartbeats.get(p)
                if last_beat is not None and (now - last_beat) > 90.0:
                    dead_agents.append(p)
        agent_heartbeat_dead = len(dead_agents) > 0

        # 4. Open Interest 15m delta Z-score calculation (real 15m pct delta with 1.5% vol floor)
        oi_delta_15m_z = 0.0
        hist = self._oi_history.get(norm, [])
        if len(hist) >= 2 and (hist[-1][0] - hist[0][0]) >= 300.0:
            cur_oi = hist[-1][1]
            cutoff_15m = now - 900.0
            past_samples = [oi for ts, oi in hist if ts <= cutoff_15m]
            ref_oi = past_samples[-1] if past_samples else hist[0][1]
            if ref_oi > 0:
                pct_15m = ((cur_oi - ref_oi) / ref_oi) * 100.0
                pct_15m_hist: list[float] = []
                j = 0
                for i in range(len(hist) - 1):
                    ts_i, oi_i = hist[i]
                    while j + 1 < i and hist[j + 1][0] <= ts_i - 900.0:
                        j += 1
                    if ts_i - hist[j][0] >= 300.0 and hist[j][1] > 0:
                        pct_15m_hist.append(((oi_i - hist[j][1]) / hist[j][1]) * 100.0)
                rolling_std = float(np.std(pct_15m_hist)) if len(pct_15m_hist) >= 4 else 0.0
                oi_delta_15m_z = round(pct_15m / max(1.5, rolling_std), 2)

        last_tick = self._last_tick_ts.get(norm)
        if last_tick is None:
            # No market data ever received for this pair -> FAIL CLOSED
            logger.warning(f"[VETO] Fail-Closed: Missing spread/depth for {candidate.pair} (no tick data)")
            return GateContext(
                is_context_initialized=False,
                missing_data=True,
                feed_age_s=999.0,
                spread_bps=None,
                depth_mult_05pct=None,
                ev_net_bps=0.0,
                is_dead_zone=is_dead_zone,
                is_macro_blackout=is_macro_blackout,
                agent_heartbeat_dead=agent_heartbeat_dead,
                dead_agents=dead_agents,
                kill_switch_active=self._kill_switch_active,
                oi_delta_15m_z=oi_delta_15m_z,
            )

        feed_age = now - last_tick
        funding_ann = self._latest_funding_ann.get(norm)
        basis_bps = self._latest_basis_bps.get(norm)
        spread_bps = self._latest_spread_bps.get(norm)

        # G11 depth ratio calculation: compute true depth ratio against candidate notional USD
        usdt_rate = (
            self._latest_price.get("coindcx:usdt_inr")
            or self._latest_price.get("usdt_inr")
            or self._latest_price.get("coindcx:usdtinr")
            or self._latest_price.get("usdtinr")
            or 90.0
        )
        cand_quote_curr = getattr(candidate, "quote_currency", "USDT")
        if cand_quote_curr == "USDT" or getattr(candidate, "is_futures", True):
            cand_notional_usd = candidate.notional_inr if candidate.notional_inr > 0 else 1000.0
        else:
            cand_notional_usd = candidate.notional_inr / usdt_rate if candidate.notional_inr > 0 else 1000.0
        raw_depth = self._latest_depth_notional.get(norm, self._latest_depth_mult.get(norm))
        if raw_depth is not None:
            if raw_depth > 100.0:
                depth_mult = raw_depth / max(1.0, cand_notional_usd)
            else:
                depth_mult = raw_depth
        else:
            depth_mult = None

        # Calculate real candidate geometry metrics with maintenance margin mm=0.005 (P2-16, R39)
        entry_mid = (candidate.entry_lo + candidate.entry_hi) / 2.0
        if candidate.is_futures:
            lev = max(1.0, candidate.leverage)
            d_sl = abs(entry_mid - candidate.sl)
            d_liq_px = entry_mid * max(0.005, (1.0 / lev) - 0.005)
            liq_distance_sl_mult = (d_liq_px / d_sl) if d_sl > 0 else 0.0
        else:
            liq_distance_sl_mult = 99.0

        adv_inr = float(getattr(self.engine.config.risk, "adv_20d_inr", 50000000.0))
        adv_ratio = (candidate.notional_inr / adv_inr) if adv_inr > 0 else 0.0

        tp1 = (
            candidate.tp[0]
            if (candidate.tp and len(candidate.tp) > 0 and candidate.tp[0] > 0)
            else (entry_mid * 1.015 if candidate.dir.upper() == "LONG" else entry_mid * 0.985)
        )
        gross_edge = (abs(tp1 - entry_mid) / entry_mid) * 10000.0 if entry_mid > 0 else 0.0
        friction = candidate.hurdle if candidate.hurdle > 0 else (15.0 if candidate.is_futures else 150.0)

        # Fail-closed: missing spread or depth data triggers VETO
        if spread_bps is None or depth_mult is None:
            logger.warning(f"[VETO] Fail-Closed: Missing spread/depth for {candidate.pair}")
            return GateContext(
                is_context_initialized=False,
                missing_data=True,
                feed_age_s=round(feed_age, 2),
                funding_rate_ann=round(funding_ann, 4) if funding_ann is not None else 0.0,
                spread_bps=spread_bps,
                depth_mult_05pct=depth_mult,
                ev_net_bps=candidate.ev_net,
                min_ev_hurdle_bps=candidate.hurdle if candidate.hurdle > 0 else 15.0,
                mark_index_dislocation_bps=abs(basis_bps) if basis_bps is not None else 0.0,
                has_structural_adverse_news=adverse_news_active,
                is_dead_zone=is_dead_zone,
                is_macro_blackout=is_macro_blackout,
                agent_heartbeat_dead=agent_heartbeat_dead,
                dead_agents=dead_agents,
                kill_switch_active=self._kill_switch_active,
                oi_delta_15m_z=oi_delta_15m_z,
                liq_distance_sl_mult=round(liq_distance_sl_mult, 2),
                effective_leverage=candidate.leverage,
                adv_participation_ratio=round(adv_ratio, 4),
                gross_edge_bps=round(gross_edge, 2),
                total_friction_bps=round(friction, 2),
            )

        # Fail-closed: futures contract missing funding or mark price basis triggers VETO
        if candidate.is_futures and (funding_ann is None or basis_bps is None):
            missing_parts = []
            if funding_ann is None:
                missing_parts.append("funding_rate")
            if basis_bps is None:
                missing_parts.append("mark_basis")
            logger.warning(
                f"[VETO] Fail-Closed triggered: Missing {', '.join(missing_parts)} for futures {candidate.pair}"
            )
            return GateContext(
                is_context_initialized=False,
                missing_data=True,
                feed_age_s=round(feed_age, 2),
                funding_rate_ann=round(funding_ann, 4) if funding_ann is not None else 0.0,
                spread_bps=round(spread_bps, 2),
                depth_mult_05pct=round(depth_mult, 2),
                ev_net_bps=candidate.ev_net,
                min_ev_hurdle_bps=candidate.hurdle if candidate.hurdle > 0 else 15.0,
                mark_index_dislocation_bps=abs(basis_bps) if basis_bps is not None else 0.0,
                has_structural_adverse_news=adverse_news_active,
                is_dead_zone=is_dead_zone,
                is_macro_blackout=is_macro_blackout,
                agent_heartbeat_dead=agent_heartbeat_dead,
                dead_agents=dead_agents,
                kill_switch_active=self._kill_switch_active,
                oi_delta_15m_z=oi_delta_15m_z,
                liq_distance_sl_mult=round(liq_distance_sl_mult, 2),
                effective_leverage=candidate.leverage,
                adv_participation_ratio=round(adv_ratio, 4),
                gross_edge_bps=round(gross_edge, 2),
                total_friction_bps=round(friction, 2),
            )

        cascade_intensity = self._latest_cascade_intensity.get(norm, 0.0)
        loss_limit_breached = self.pnl_ledger.is_halted if self.pnl_ledger else False
        consecutive_losses = self.pnl_ledger.consecutive_losses if self.pnl_ledger else 0

        feat = (
            self._latest_features.get((norm, "4h"))
            or self._latest_features.get((norm, "1h"))
            or self._latest_features.get((norm, "15m"))
        )
        if not feat:
            for (k_norm, _k_tf), f_val in self._latest_features.items():
                if k_norm == norm:
                    feat = f_val
                    break

        if feat:
            raw_vol = getattr(feat, "vol_state", "TRENDING").upper()
            if raw_vol in ("CHAOTIC", "VOL_HIGH"):
                vol_regime = "CHAOTIC"
            elif raw_vol in ("COMPRESSED", "VOL_LOW"):
                vol_regime = "COMPRESSED"
            else:
                vol_regime = "TRENDING"
        else:
            vol_regime = "TRENDING"

        rvol_pctl = 0.50
        if feat:
            rvol_val = float(feat.rvol_20)
            tf = feat.timeframe
            hist = self._rvol_history.get((norm, tf), [])
            if len(hist) >= 20:
                hist_arr = np.array(hist, dtype=np.float64)
                rvol_pctl = float(np.sum(hist_arr < rvol_val) / len(hist_arr))
            else:
                # Fallback when history < 20 bars: only >= 4.0 triggers >= 95th percentile blowoff
                if rvol_val >= 4.0:
                    rvol_pctl = 0.96
                else:
                    rvol_pctl = min(0.90, max(0.10, rvol_val / 4.0 * 0.85))

        return GateContext(
            is_context_initialized=True,
            missing_data=False,
            kill_switch_active=self._kill_switch_active,
            loss_limit_breached=loss_limit_breached,
            feed_age_s=round(feed_age, 2),
            funding_rate_ann=round(funding_ann, 4) if funding_ann is not None else 0.0,
            spread_bps=round(spread_bps, 2),
            depth_mult_05pct=round(depth_mult, 2),
            ev_net_bps=candidate.ev_net,
            min_ev_hurdle_bps=candidate.hurdle if candidate.hurdle > 0 else 15.0,
            mark_index_dislocation_bps=abs(basis_bps) if basis_bps is not None else 0.0,
            has_structural_adverse_news=adverse_news_active,
            is_dead_zone=is_dead_zone,
            is_macro_blackout=is_macro_blackout,
            agent_heartbeat_dead=agent_heartbeat_dead,
            dead_agents=dead_agents,
            oi_delta_15m_z=oi_delta_15m_z,
            cascade_intensity=cascade_intensity,
            liq_distance_sl_mult=round(liq_distance_sl_mult, 2),
            effective_leverage=candidate.leverage,
            adv_participation_ratio=round(adv_ratio, 4),
            gross_edge_bps=round(gross_edge, 2),
            total_friction_bps=round(friction, 2),
            consecutive_losses=consecutive_losses,
            vol_regime=vol_regime,
            rvol_pctl=rvol_pctl,
        )

    async def on_candidate_msg(self, raw_bytes: bytes) -> None:
        try:
            cand = decode(raw_bytes, Candidate)
            if cand.sig_id in self._processed_sig_set:
                logger.debug(f"[VETO] Duplicate candidate #{cand.sig_id} skipped.")
                return
            self._processed_sig_set.add(cand.sig_id)
            self._processed_sig_ids.append(cand.sig_id)
            if len(self._processed_sig_ids) == self._processed_sig_ids.maxlen:
                self._processed_sig_set = set(self._processed_sig_ids)

            logger.info(f"[DEBUG] Veto received candidate: {cand.pair} #{cand.sig_id} ({cand.strat})")
            if self.paused or self._kill_switch_active:
                logger.warning(f"[VETO] 🛑 Vetoing candidate #{cand.sig_id}: Killswitch active / Service paused.")
                decision = VetoDecision(
                    sig_id=cand.sig_id,
                    ts=int(time.time() * 1000),
                    passed=False,
                    action="VETO",
                    conf_raw=cand.conf_raw,
                    conf_cal=0.0,
                    conf_final=0.0,
                    sub_scores=cand.sub_scores,
                    candidate=cand,
                    veto_reasons=["G18_LOSS_LIMIT_OR_KILLSWITCH_ACTIVE"],
                    veto_hash=hashlib.sha256(f"{cand.sig_id}:KILLSWITCH".encode()).hexdigest(),
                )
                if hasattr(self.ledger, "arecord"):
                    await self.ledger.arecord(decision)
                else:
                    self.ledger.record(decision)
                await self.bus.publish(SUBJECT_VETO_DECISION, decision)
                await self.bus.publish(SUBJECT_V2_VETO, decision)
                return

            if self.pnl_ledger is not None:
                await self.pnl_ledger.refresh()
            ctx = self._build_context(cand)
            decision = self.engine.evaluate(cand, ctx)

            # Record in SQLite audit ledger via arecord / record
            if hasattr(self.ledger, "arecord"):
                await self.ledger.arecord(decision)
            else:
                self.ledger.record(decision)

            # Publish to JetStream subjects
            await self.bus.publish(SUBJECT_VETO_DECISION, decision)
            await self.bus.publish(SUBJECT_V2_VETO, decision)

            if not decision.passed and decision.conf_final < 0.75:
                logger.info(
                    f"[DEBUG] Soft reject: Candidate #{cand.sig_id} score {decision.conf_final:.2f} < 0.75 threshold (LOW_SCORE_REJECT). "
                    f"Penalties: {decision.penalties}"
                )

            log_fn = logger.info if decision.passed else logger.warning
            log_fn(
                f"[VETO] Evaluated {cand.sig_id} ({cand.strat}): "
                f"action={decision.action} passed={decision.passed} "
                f"conf={decision.conf_final:.2f} reasons={decision.veto_reasons}"
            )
        except Exception as e:
            logger.error(f"[VETO] Error processing candidate: {e}", exc_info=True)


async def main() -> None:
    logger.info("[VETO] Starting Veto Engine (G01-G20 Short-Circuit Stack)...")
    gc.set_threshold(1000, 12, 12)

    cfg = load_config()
    if not cfg.veto.news_guard_enabled:
        logger.warning("[VETO] News Guard is DISABLED (A/B Test).")
    else:
        logger.info("[VETO] News Guard is ENABLED.")
    bus = AsyncNatsBus(url=cfg.nats.url, env=cfg.env)
    await bus.connect()

    engine = VetoEngine(cfg)
    ledger = VetoLedger(cfg.db.path)
    pnl_ledger = PnLLedger.from_config(cfg)
    await pnl_ledger.initialize()
    svc = VetoService(engine, ledger, bus, pnl_ledger=pnl_ledger)
    breaker = MemoryBreaker(memory_max_mb=125, proc_name="P7:veto")

    async def heartbeat_loop() -> None:
        logger.info("[VETO] Heartbeat loop started (proc=P7:veto).")
        while True:
            breaker.check_or_exit()
            try:
                now_ms = int(time.time() * 1000)
                rss = get_rss_kb()
                lag = max(0, int((time.time() - svc._last_event_ts) * 1000))
                last_bar = int(svc._last_event_ts * 1000)

                hb_p7 = Heartbeat(
                    proc="P7:veto",
                    ts=now_ms,
                    rss_kb=rss,
                    lag_ms=lag,
                    last_bar_ts=last_bar,
                    status="OK",
                )
                await asyncio.wait_for(bus.publish(SUBJECT_HEALTH_BEAT, hb_p7), timeout=3.0)

                hb_legacy = Heartbeat(
                    proc="veto",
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
                logger.error(f"[VETO] Heartbeat emission error: {e}")
                await asyncio.sleep(5.0)

    hb_task = asyncio.create_task(heartbeat_loop())

    # Subscribe to candidate signal streams
    await bus.subscribe(SUBJECT_SIGNAL_CANDIDATE, svc.on_candidate_msg)
    await bus.subscribe(SUBJECT_V2_SIGNAL, svc.on_candidate_msg)

    # Subscribe to live market context feeds
    await bus.subscribe("v2.tick.>", svc.on_tick_msg)
    await bus.subscribe("v2.depth.>", svc.on_depth_msg)
    await bus.subscribe("v2.funding.>", svc.on_funding_msg)
    await bus.subscribe("v2.mark.>", svc.on_mark_msg)
    await bus.subscribe("v2.oi.>", svc.on_oi_msg)
    await bus.subscribe("v2.liq.>", svc.on_liq_msg)
    await bus.subscribe("v2.feature.*.*.*", svc.on_feature_msg)
    await bus.subscribe(SUBJECT_NEWS_EVENT, svc.on_news_msg)
    await bus.subscribe(SUBJECT_HEALTH_BEAT, svc.on_heartbeat_msg)
    await bus.subscribe(SUBJECT_CMD_KILLSWITCH, svc.on_killswitch_msg)
    logger.info("[VETO] Armed. Subscribed to candidate, market context, features, heartbeat, and killswitch streams.")

    try:
        while True:
            await asyncio.sleep(60.0)
    except asyncio.CancelledError:
        logger.info("[VETO] Service shutdown requested.")
    finally:
        hb_task.cancel()
        await bus.close()


if __name__ == "__main__":
    asyncio.run(main())
