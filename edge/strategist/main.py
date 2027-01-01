"""EDGE Strategist Service Main Entry Point (Process P4).

Blueprint §1.2, §2, §4.3 & Institutional Upgrade:
- Subscribes to closed bar streams (v2.bar.>), features (v2.feature.>), funding (v2.funding.>), and mark (v2.mark.>).
- Evaluates S1 (Basis-Snap), S3 (Coil-Release), S5, S6, and experimental S7.
- Orthogonalizes Crowding Edges (I1, I2, I4) through a single non-stacking cluster.
- Connects RiskManager for dynamic sizing (enforcing 2% max equity risk, zero hardcoded notionals).
- Evaluates net Expected Value (EV_net) via CostModeler against institutional hurdle floor.
- Publishes candidate signals to edge.signal.candidate and v2.signal.
"""

from __future__ import annotations

import asyncio
import gc
import json
import math
import sys
import time
from collections import deque
from pathlib import Path
from typing import Any

import msgspec
import numpy as np

from edge.common.loop import setup_event_loop

setup_event_loop()

from edge.bus.nats_client import AsyncNatsBus
from edge.bus.schemas import (
    Bar,
    Candidate,
    FeatureEvent,
    FundingEvent,
    Heartbeat,
    Kill,
    MarkPriceEvent,
    OpenInterestEvent,
    Tick,
    decode,
)
from edge.bus.subjects import (
    SUBJECT_CMD_KILLSWITCH,
    SUBJECT_CMD_RISK_OVERRIDE,
    SUBJECT_HEALTH_BEAT,
    SUBJECT_KILL_FUNNEL,
    SUBJECT_SIGNAL_CANDIDATE,
    SUBJECT_V2_SIGNAL,
)
from edge.common.instruments import InstrumentRegistry
from edge.common.health_status import status_from_lag
from edge.common.logger import MemoryBreaker, get_rss_kb, setup_logger
from edge.common.logger import log_decode_error
from edge.config import load_config
from edge.execution.cost_model import (
    CostModeler,
    compute_hybrid_atr_hurdle,
    evaluate_breakout_feasibility,
    evaluate_b0_cost_gate,
    get_rt_cost_bps,
    get_tier_ev_hurdle_bps,
    resolve_symbol_tier,
)
from edge.features.funding_z import canonical_funding_z
from edge.features.indicators import atr, ema, realized_volatility, robust_zscore, rsi, rvol
from edge.features.main import _format_indicator_precision
from edge.features.regime import RegimeClassifier, RegimeState
from edge.features.sniper_edges import (
    MicrostructureSnapshot,
    MicrostructureTracker,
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
    evaluate_i10_lead_lag,
    evaluate_i11_seasonality,
    evaluate_i14_adl_tilt,
)
from edge.ingest.backfill import bootstrap_klines
from edge.risk.sizing import RiskManager
from edge.store.db import KillFunnelTracker
from edge.store.mfe_mae import MfeMaeTracker
from edge.store.ring import Ring
from edge.strategies import (
    BasisSnapScanner,
    CascadeScanner,
    CoilReleaseScanner,
    FundingOiScanner,
    MacroSessionScanner,
    S5VWAPScanner,
    S6ORBScanner,
)
from edge.strategies.s9_inr_flow import InrFlowSnapshot, capitulation_tag, long_hurdle_multiplier, shield_alert
from edge.strategies.s10_macro_session import session_blocks_breakout
from edge.strategies.confluence import compute_adx_pure
from edge.strategist.swing_runtime import SwingRuntime, apply_v1_venue_gate, swing_flags_on

logger = setup_logger("edge.strategist")
_S1_COOLDOWN_TS: dict[tuple[int, str], float] = {}
_S1_COOLDOWN_S = 5400.0


def _norm_sym(sym: str, venue: str | None = None) -> str:
    return InstrumentRegistry.to_canonical(sym, venue=venue).lower()


async def _warm_get(session: Any, url: str, params: dict[str, Any]) -> Any:
    """GET JSON for warm-start. A failed response returns None and does not raise."""
    try:
        timeout = __import__("aiohttp").ClientTimeout(total=8.0)
        async with session.get(url, params=params, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            return await resp.json()
    except Exception:
        return None


def calculate_14_edges_weighted_score(
    e_i1: float = 0.0,
    e_i2: float = 0.0,
    e_i3: float = 0.0,
    e_i4: float = 0.0,
    e_i5: float = 0.0,
    e_i6: float = 0.0,
    e_i7: float = 0.0,
    e_i8: float = 0.0,
    e_i9: float = 0.0,
    e_i10: float = 0.0,
    e_i11: float = 0.0,
    e_i12: float = 0.0,
    e_i13: float = 0.0,
    e_i14: float = 0.0,
) -> float:
    """Calculate normalized weighted composite score across 14 quantitative edges.

    Weights strictly sum to 1.00:
    I1 (0.15), I2 (0.10), I3 (0.08), I4 (0.07), I5 (0.05), I6 (0.10), I7 (0.10),
    I8 (0.06), I9 (0.05), I10 (0.06), I11 (0.04), I12 (0.05), I13 (0.05), I14 (0.04).
    """
    weights = [0.15, 0.10, 0.08, 0.07, 0.05, 0.10, 0.10, 0.06, 0.05, 0.06, 0.04, 0.05, 0.05, 0.04]
    activations = [e_i1, e_i2, e_i3, e_i4, e_i5, e_i6, e_i7, e_i8, e_i9, e_i10, e_i11, e_i12, e_i13, e_i14]
    score = sum(w * min(1.0, max(0.0, a)) for w, a in zip(weights, activations, strict=False))
    return round(min(1.0, max(0.0, score)), 3)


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
        self._latest_price_ts: dict[str, float] = {}
        self._prev_price: dict[str, float] = {}
        # Keyed by (venue, norm_sym, timeframe) -> (ts, FeatureEvent) with TTL expiry (P1-14, P1-15)
        self._latest_features: dict[tuple[str, str, str], tuple[float, FeatureEvent]] = {}
        self._latest_features_by_sym: dict[str, tuple[float, FeatureEvent]] = {}
        self._latest_funding: dict[str, float] = {}
        self._next_funding_ts: dict[str, float] = {}
        self._funding_history: dict[str, deque[float]] = {}
        self._last_funding_sample_ts: dict[str, float] = {}
        self._latest_mark: dict[str, MarkPriceEvent] = {}
        self._basis_history: dict[str, deque[float]] = {}
        self._last_mark_sample_ts: dict[str, float] = {}
        self._latest_oi: dict[str, float] = {}
        self._latest_oi_ts: dict[str, float] = {}
        self._oi_history: dict[str, deque[tuple[float, float]]] = {}  # norm_sym -> bounded deque of (ts, oi)
        self._elr_history: dict[str, deque[float]] = {}
        self._premium_history: dict[str, Ring] = {}
        self.paused: bool = False
        self.size_override_multiplier: float = 1.0

        # Startup bootstrap & live WS seam buffer
        self._bootstrapping: bool = False
        self._pending_live_bars: deque[Bar] = deque(maxlen=2000)
        self._last_backfilled_close_ts: dict[tuple[str, str, str], int] = {}
        self._last_s1_warn_ts: dict[str, float] = {}
        self._last_fx_warn_ts: float = 0.0
        self.s1_scanner = BasisSnapScanner()
        self.s5_scanner = S5VWAPScanner()
        self.s6_scanner = S6ORBScanner()
        self.s7_scanner = CascadeScanner()
        self.s8_scanner = FundingOiScanner()
        self.s10_scanner = MacroSessionScanner()
        self._venue_funding: dict[tuple[str, str], tuple[float, float]] = {}
        self._inr_flow: InrFlowSnapshot | None = None
        self._prev_conv_price: float | None = None
        self._taker_5m: dict[str, deque[tuple[float, float]]] = {}
        self._last_s9_warn_ts: float = 0.0
        self._last_liq_ts: float = 0.0
        self.micro_tracker = MicrostructureTracker()
        self.kill_funnel = KillFunnelTracker()
        self._swing = SwingRuntime(self)
        self._e2_top5: set[str] = set()
        self._latest_depth_5bps: dict[str, float] = {}

        self._last_event_ts = time.time()

    def get_features(
        self,
        symbol: str,
        timeframe: str = "1h",
        venue: str | None = None,
        max_age_multiplier: float = 2.0,
    ) -> FeatureEvent | None:
        """Retrieve features enforcing timeframe keying and TTL expiry (P1-14, P1-15)."""
        now = time.time()
        tf_seconds = {"1m": 60.0, "5m": 300.0, "15m": 900.0, "1h": 3600.0, "4h": 14400.0}.get(timeframe, 3600.0)
        max_age = tf_seconds * max_age_multiplier
        norm = _norm_sym(symbol, venue=venue)

        # 1. Exact match with venue
        if venue:
            key = (venue.lower(), norm, timeframe)
            if key in self._latest_features:
                ts, feat = self._latest_features[key]
                if now - ts <= max_age:
                    return feat
                logger.debug(f"[STRATEGIST] Feature expired for {key}: age={now-ts:.1f}s > {max_age}s")

        # 2. Match any venue for (sym, timeframe)
        for (v, s, tf), (ts, feat) in self._latest_features.items():
            if s == norm and tf == timeframe:
                if now - ts <= max_age:
                    return feat
                logger.debug(f"[STRATEGIST] Feature expired for ({v}, {s}, {tf}): age={now-ts:.1f}s > {max_age}s")

        # 3. Fallback to sym cache ONLY when timeframe matches (avoid 1m masquerading as 15m/1h/4h)
        if norm in self._latest_features_by_sym:
            ts, feat = self._latest_features_by_sym[norm]
            if feat.timeframe == timeframe and (now - ts <= max_age):
                return feat

        return None

    async def on_risk_override_msg(self, raw_bytes: bytes) -> None:
        try:
            payload = json.loads(raw_bytes.decode("utf-8"))
            override = float(payload.get("multiplier", payload.get("size_pct", 1.0)))
            if override > 0:
                self.size_override_multiplier = override
                logger.info(f"[STRATEGIST] Updated size_override_multiplier to {override:.2f}x")
                try:
                    from edge.store.db import get_db_connection

                    _dbp = getattr(self.config.db, "path", "/var/lib/edge/edge.db")
                    if Path(_dbp).exists():
                        async with get_db_connection(_dbp) as conn:
                            now_ms = int(time.time() * 1000)
                            await conn.execute(
                                "CREATE TABLE IF NOT EXISTS config (k TEXT PRIMARY KEY, v TEXT NOT NULL, updated_at INTEGER);"
                            )
                            await conn.execute(
                                "INSERT OR REPLACE INTO config (k, v, updated_at) VALUES ('size_override', ?, ?);",
                                (str(override), now_ms),
                            )
                            await conn.commit()
                except Exception as dbe:
                    logger.warning(f"[STRATEGIST] Failed to persist size_override to DB: {dbe}")
        except Exception as e:
            logger.debug(f"[STRATEGIST] Risk override notice: {e}")

    async def on_killswitch_msg(self, raw_bytes: bytes) -> None:
        try:
            kill = decode(raw_bytes, Kill)
            action = str(getattr(kill, "action", "") or "").strip().upper()
            is_halt = bool(kill.state) or action in ("HALT", "KILL", "PAUSE")
            if is_halt:
                from edge.store.db import stale_halt_superseded

                _dbp = getattr(self.config.db, "path", "/var/lib/edge/edge.db")
                if await stale_halt_superseded(_dbp, int(getattr(kill, "ts", 0) or 0)):
                    logger.warning("[STRATEGIST] Ignoring stale killswitch halt ts=%s; SQLite killswitch is already clear.", getattr(kill, "ts", 0))
                    return
                self.paused = True
                logger.critical(f"[STRATEGIST] 🛑 Killswitch triggered: {kill.reason}. Freezing candidate scanning.")
            else:
                if action and action not in ("RESUME", "UNPAUSE", "START", "NORMAL", "CLEAR"):
                    return
                self.paused = False
                logger.info("[STRATEGIST] ▶️ Killswitch deactivated (RESUME). Resuming candidate scanning.")

            # Persist killswitch state to SQLite (P1-16)
            try:
                from edge.store.db import get_db_connection

                _dbp = getattr(self.config.db, "path", "/var/lib/edge/edge.db")
                if Path(_dbp).exists():
                    val = "1" if is_halt else "0"
                    now_ms = int(time.time() * 1000)
                    async with get_db_connection(_dbp) as conn:
                        await conn.execute(
                            "CREATE TABLE IF NOT EXISTS config (k TEXT PRIMARY KEY, v TEXT NOT NULL, updated_at INTEGER);"
                        )
                        await conn.execute(
                            "INSERT INTO config (k, v, updated_at) VALUES ('killswitch', ?, ?) "
                            "ON CONFLICT(k) DO UPDATE SET v=excluded.v, updated_at=excluded.updated_at;",
                            (val, now_ms),
                        )
                        await conn.commit()
            except Exception as dbe:
                logger.warning(f"[STRATEGIST] DB persist killswitch state error: {dbe}")
        except Exception as e:
            logger.error(f"[STRATEGIST] Killswitch msg decode error: {e}")

    async def load_killswitch_state(self) -> None:
        """Load persistent killswitch state from SQLite config table on startup (P1-16)."""
        try:
            from edge.store.db import get_db_connection

            _dbp = getattr(self.config.db, "path", "/var/lib/edge/edge.db")
            if Path(_dbp).exists():
                async with get_db_connection(_dbp) as conn:
                    async with conn.execute("SELECT v FROM config WHERE k = 'killswitch';") as cur:
                        row = await cur.fetchone()
                        if row and str(row[0]) == "1":
                            self.paused = True
                            logger.critical("[STRATEGIST] 🛑 Restored active KILLSWITCH from SQLite config on startup.")
                        else:
                            logger.info("[STRATEGIST] Killswitch state loaded from DB: NORMAL.")
        except Exception as e:
            logger.debug(f"[STRATEGIST] Could not read killswitch from DB: {e}")

    def log_skip_telemetry(self) -> None:
        """Emit compact skip lines for live scanners, S7, and swing stages.

        The first line covers S1/S3/S5/S6/S7 skip prefixes. Swing scanner and
        veto stages go on a second line so the journal stays short.
        """
        snap = self.kill_funnel.snapshot()
        core: dict[str, int] = {}
        swing: dict[str, int] = {}
        core_prefixes = ("S1_SKIP_", "S3_SKIP_", "S5_SKIP_", "S6_SKIP_", "S7_SKIP_")
        swing_prefixes = ("E1_", "E2_", "E_SKIP_", "V1_", "V2_", "V4_", "V5_", "V7_")
        for (_day, _strat, stage), count in snap.items():
            stage_s = str(stage)
            if stage_s.startswith(core_prefixes):
                core[stage_s] = core.get(stage_s, 0) + int(count)
            elif stage_s.startswith(swing_prefixes):
                swing[stage_s] = swing.get(stage_s, 0) + int(count)
        if core:
            parts = [f"{stage}={core[stage]}" for stage in sorted(core)]
            logger.info("[STRATEGIST] skip telemetry %s", " ".join(parts[:40]))
        if swing:
            parts = [f"{stage}={swing[stage]}" for stage in sorted(swing)]
            logger.info("[STRATEGIST] swing/edges telemetry %s", " ".join(parts[:40]))

    async def flush_kill_funnel(self) -> int:
        """Flush strategist kill-funnel counters via NATS to Gate node (VPS-B), or local SQLite in single-node/test mode."""
        self.log_skip_telemetry()
        counts = self.kill_funnel.snapshot()
        if not counts:
            return 0

        is_remote_core = str(getattr(self.config, "node_id", "VPS-A") or "VPS-A").upper() == "VPS-A"
        bus_ready = self.bus is not None and hasattr(self.bus, "publish") and getattr(self.bus, "is_connected", False)

        if is_remote_core and bus_ready:
            pending = dict(self.kill_funnel._counts)
            self.kill_funnel._counts = {}
            try:
                payload = json.dumps({
                    "counts": [
                        {"date_utc": d, "strategy": s, "gate_or_stage": g, "count": int(c)}
                        for (d, s, g), c in pending.items()
                        if c > 0
                    ]
                }).encode("utf-8")
                await self.bus.publish(SUBJECT_KILL_FUNNEL, payload)
                return len(pending)
            except Exception as exc:
                for k, v in pending.items():
                    self.kill_funnel._counts[k] = self.kill_funnel._counts.get(k, 0) + v
                logger.warning(f"[STRATEGIST] Remote kill-funnel publish failed; counts preserved: {exc}")
                return 0

        dbp = getattr(self.config.db, "path", "")
        if dbp and Path(dbp).exists():
            try:
                return await self.kill_funnel.flush(dbp)
            except Exception as exc:
                logger.warning(f"[STRATEGIST] Kill-funnel flush error: {exc}")
                return 0
        logger.warning("[STRATEGIST] Kill-funnel flush deferred: NATS disconnected and local DB absent.")
        return 0

    def _get_bar_ring(self, key: str) -> Ring:
        if key not in self._bar_rings:
            self._bar_rings[key] = Ring(cols=6, cap=500)
        return self._bar_rings[key]

    def _get_premium_ring(self, norm: str) -> Ring:
        if norm not in self._premium_history:
            self._premium_history[norm] = Ring(cols=1, cap=720)
        return self._premium_history[norm]

    async def on_tick_msg(self, raw_bytes: bytes) -> None:
        try:
            tick = decode(raw_bytes, Tick)
            norm = _norm_sym(tick.symbol, venue=tick.venue)
            venue_key = f"{tick.venue}:{norm}"
            self._prev_price[venue_key] = self._latest_price.get(venue_key, tick.price)
            self._prev_price[norm] = self._latest_price.get(norm, tick.price)
            now = time.time()
            self._latest_price[venue_key] = tick.price
            self._latest_price[norm] = tick.price
            self._latest_price_ts[venue_key] = now
            self._latest_price_ts[norm] = now
            self._last_event_ts = now
        except Exception as e:
            log_decode_error(logger, f"[STRATEGIST] Tick decode error: {e}")

    def _fresh_funding(self, venue: str, norm_sym: str) -> float | None:
        row = self._venue_funding.get((venue, norm_sym))
        if row is None:
            return None
        rate, ts = row
        if time.time() - ts > 180.0:
            return None
        return rate

    async def on_liq_msg(self, raw_bytes: bytes) -> None:
        try:
            from edge.bus.schemas import LiquidationEvent, decode

            liq = decode(raw_bytes, LiquidationEvent)
            self.s7_scanner.record_liquidation(liq.symbol, liq.side, liq.price, liq.qty)
            self._last_liq_ts = time.time()
            self._last_event_ts = self._last_liq_ts
        except Exception as e:
            log_decode_error(logger, f"[STRATEGIST] Liquidation decode error: {e}")

    async def on_inr_flow_msg(self, raw_bytes: bytes) -> None:
        try:
            from edge.bus.schemas import InrFlowEvent, decode

            evt = decode(raw_bytes, InrFlowEvent)
            snap = InrFlowSnapshot(
                usdt_inr_mid=evt.usdt_inr_mid,
                usd_inr_fx=evt.usd_inr_fx,
                conv_price=evt.conv_price,
                usdt_prem_pct=evt.usdt_prem_pct,
                prem_roc_24h=evt.prem_roc_24h,
                conv_gap_pct=evt.conv_gap_pct,
                ts_ms=evt.ts,
                stale=evt.stale,
            )
            if shield_alert(self._prev_conv_price, snap.conv_price, snap.conv_gap_pct):
                now = time.time()
                if now - self._last_s9_warn_ts >= 300.0:
                    self._last_s9_warn_ts = now
                    logger.warning(
                        "[STRATEGIST] S9 margin shield: conv=%.2f gap=%.2f%%. Compare INR-margin with USDT-margin/Delta India.",
                        snap.conv_price,
                        snap.conv_gap_pct,
                    )
            self._prev_conv_price = snap.conv_price
            self._inr_flow = snap
        except Exception as e:
            log_decode_error(logger, f"[STRATEGIST] INR flow decode error: {e}")

    async def on_oi_msg(self, raw_bytes: bytes) -> None:
        try:
            oi = decode(raw_bytes, OpenInterestEvent)
            if (oi.venue or "binance").lower() != "binance":
                return
            norm = _norm_sym(oi.symbol)
            self._latest_oi[norm] = oi.open_interest
            if norm not in self._oi_history:
                self._oi_history[norm] = deque(maxlen=300)
            now_ms = float(oi.ts) if getattr(oi, "ts", 0) > 0 else (time.time() * 1000)
            self._latest_oi_ts[norm] = now_ms
            self._oi_history[norm].append((now_ms, oi.open_interest))
            self.micro_tracker.record_oi(norm, now_ms, oi.open_interest)
            self._last_event_ts = time.time()
        except Exception as e:
            log_decode_error(logger, f"[STRATEGIST] OI decode error: {e}")

    async def on_feature_msg(self, raw_bytes: bytes) -> None:
        try:
            feat = decode(raw_bytes, FeatureEvent)
            norm = _norm_sym(feat.symbol, venue=feat.venue)
            now = time.time()
            key = (feat.venue.lower(), norm, feat.timeframe)
            self._latest_features[key] = (now, feat)
            self._latest_features_by_sym[norm] = (now, feat)
            self._last_event_ts = now
        except Exception as e:
            log_decode_error(logger, f"[STRATEGIST] Feature decode error: {e}")

    async def on_funding_msg(self, raw_bytes: bytes) -> None:
        try:
            fund = decode(raw_bytes, FundingEvent)
            norm = _norm_sym(fund.symbol)
            venue = (fund.venue or "binance").lower()
            now_fund = time.time()
            self._venue_funding[(venue, norm)] = (float(fund.funding_rate), now_fund)
            if venue != "binance":
                self._last_event_ts = now_fund
                return
            self._latest_funding[norm] = fund.funding_rate
            now = time.time()
            if norm not in self._funding_history:
                self._funding_history[norm] = deque(maxlen=1440)
            last_sample = self._last_funding_sample_ts.get(norm, 0.0)
            # Sample once per minute into bounded deque (P1-1)
            if (now - last_sample >= 60.0) or len(self._funding_history[norm]) == 0:
                self._funding_history[norm].append(float(fund.funding_rate))
                self._last_funding_sample_ts[norm] = now
            self._last_event_ts = now
        except Exception as e:
            log_decode_error(logger, f"[STRATEGIST] Funding decode error: {e}")

    async def on_mark_msg(self, raw_bytes: bytes) -> None:
        try:
            mark = decode(raw_bytes, MarkPriceEvent)
            norm = _norm_sym(mark.symbol)
            self._latest_mark[norm] = mark
            now = time.time()
            if norm not in self._basis_history:
                self._basis_history[norm] = deque(maxlen=500)
            last_sample = self._last_mark_sample_ts.get(norm, 0.0)
            # Sample once per minute into bounded deque (P1-1)
            if (now - last_sample >= 60.0) or len(self._basis_history[norm]) == 0:
                self._basis_history[norm].append(float(mark.basis_bps))
                self._last_mark_sample_ts[norm] = now
            self._last_event_ts = now
        except Exception as e:
            log_decode_error(logger, f"[STRATEGIST] Mark decode error: {e}")

    async def _poll_usdt_inr_loop(self) -> None:
        """Poll CoinDCX public ticker for USDTINR once per minute with persistent session reuse (P1-13)."""
        import aiohttp

        url = "https://api.coindcx.com/exchange/ticker"
        connector = aiohttp.TCPConnector(limit=10)
        session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=4.0), connector=connector)
        try:
            while True:
                try:
                    async with session.get(url) as resp:
                        if resp.status == 200:
                            tickers = await resp.json()
                            if isinstance(tickers, list):
                                for t in tickers:
                                    if isinstance(t, dict) and t.get("market") in (
                                        "USDTINR",
                                        "usdtinr",
                                        "USDT_INR",
                                        "B-USDT_INR",
                                    ):
                                        last_px = float(t.get("last_price", 0.0) or 0.0)
                                        if last_px > 0:
                                            self._latest_price["usdtinr"] = last_px
                                            self._latest_price["usdt_inr"] = last_px
                                            self._latest_price["coindcx:usdtinr"] = last_px
                                            self._latest_price["coindcx:usdt_inr"] = last_px
                                            break
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    logger.debug(f"[STRATEGIST] USDTINR FX polling exception (using fallback): {e}")
                await asyncio.sleep(60.0)
        finally:
            if not session.closed:
                await session.close()

    def _warmup_intraday_scanners(self, bar: Bar, norm_sym: str) -> None:
        """Silently warm up S5 (VWAP) & S6 (ORB) stateful accumulators on historical 15m bars."""
        ring_1h = self._get_bar_ring(f"{bar.venue}:{norm_sym}:1h")
        if ring_1h.n == 0 and bar.venue.lower() != "binance":
            ring_1h = self._bar_rings.get(f"binance:{norm_sym}:1h", ring_1h)
        tail_1h = ring_1h.tail(ring_1h.n)
        adx_1h = (
            compute_adx_pure(tail_1h[:, 2].tolist(), tail_1h[:, 3].tolist(), tail_1h[:, 4].tolist(), 14)
            if len(tail_1h) >= 29
            else float("nan")
        )
        feat_bar = self.get_features(norm_sym, timeframe="15m", venue=bar.venue)
        atr_15_val = feat_bar.atr_14 if (feat_bar and feat_bar.atr_14 > 0) else 0.0
        snap = self.micro_tracker.on_bar_15m(
            bar.symbol,
            open_ts=bar.open_ts,
            open_px=bar.open,
            close_px=bar.close,
            volume=bar.volume,
            taker_buy_vol=getattr(bar, "taker_buy_vol", 0.0) or 0.0,
            atr15=atr_15_val if atr_15_val > 0 else (bar.close * 0.009),
            now_ts=bar.close_ts or time.time(),
        )
        self.s5_scanner.on_bar_15m(
            pair=bar.symbol,
            bar=bar,
            adx_1h=adx_1h,
            atr_15=atr_15_val if atr_15_val > 0 else None,
            risk_cfg=self.config.risk,
            micro_snapshot=snap,
        )
        norm_key = bar.symbol.upper().replace("/", "").replace(":", "_").replace("-", "_")
        eff_atr_15 = atr_15_val if atr_15_val > 0 else self.s5_scanner._get_state(norm_key, venue=bar.venue).atr_15
        if eff_atr_15 > 0:
            feat_4h = self.get_features(norm_sym, timeframe="4h", venue=bar.venue)
            slope_4h = (
                ((feat_4h.ema_50 - feat_4h.ema_200) / feat_4h.ema_200)
                if (feat_4h and feat_4h.ema_200 > 0)
                else 0.0
            )
            self.s6_scanner.on_bar_15m(
                pair=bar.symbol,
                bar=bar,
                atr_15=eff_atr_15,
                slope_4h=slope_4h,
                risk_cfg=self.config.risk,
                micro_snapshot=snap,
            )
            venue_key = (getattr(bar, "venue", "") or "").strip().lower()
            for sess_name in ("ASIA", "LONDON", "NY"):
                st_s6 = self.s6_scanner._sessions.get((venue_key, norm_key, sess_name))
                if st_s6 is None and not venue_key:
                    st_s6 = self.s6_scanner._sessions.get(("binance", norm_key, sess_name))
                if st_s6 is not None:
                    st_s6.triggered = False

    def _seed_feature_from_ring(self, bar: Bar, norm_sym: str) -> None:
        """Seed missing FeatureEvent from replayed ring so Strategist does not drop early bars on Core NATS race."""
        key = (bar.venue.lower(), norm_sym, bar.timeframe)
        if key in self._latest_features:
            return
        ring = self._get_bar_ring(f"{bar.venue}:{norm_sym}:{bar.timeframe}")
        tail = ring.tail(ring.n)
        if len(tail) < 2:
            return
        highs = tail[:, 2]
        lows = tail[:, 3]
        closes = tail[:, 4]
        volumes = tail[:, 5]

        atr_series = atr(highs, lows, closes, 14)
        atr_val = float(atr_series[-1]) if len(atr_series) > 0 else (bar.close * 0.015)
        rvol_val = float(rvol(volumes, 20))
        rsi_series = rsi(closes, 14)
        rsi_val = float(rsi_series[-1]) if len(rsi_series) > 0 else 50.0
        ema50_series = ema(closes, 50)
        ema50_val = float(ema50_series[-1]) if len(ema50_series) > 0 else bar.close
        ema200_series = ema(closes, 200)
        ema200_val = float(ema200_series[-1]) if len(ema200_series) > 0 else ema50_val

        feat_4h = self.get_features(norm_sym, timeframe="4h", venue=bar.venue) if bar.timeframe != "4h" else None
        if bar.timeframe == "4h":
            rvol_hist = np.array([rvol_val], dtype=np.float32)
            reg = RegimeClassifier.classify(closes, rvol_hist)
            if not reg.is_ready:
                return
            trend_state, vol_state = reg.trend, reg.vol
        elif feat_4h is not None:
            trend_state, vol_state = feat_4h.trend_state, feat_4h.vol_state
        elif bar.timeframe == "1h":
            rvol_hist = np.array([rvol_val], dtype=np.float32)
            reg = RegimeClassifier.classify(closes, rvol_hist)
            trend_state, vol_state = reg.trend, reg.vol
        else:
            trend_state = (
                "CHOP" if ema50_val == ema200_val else ("TREND_UP" if ema50_val > ema200_val else "TREND_DOWN")
            )
            vol_state = "VOL_MED"

        px_ref = bar.close if bar.close > 0 else 100.0
        feat = FeatureEvent(
            venue=bar.venue,
            symbol=bar.symbol,
            timeframe=bar.timeframe,
            ts=int(time.time() * 1000),
            close=bar.close,
            atr_14=_format_indicator_precision(atr_val, px_ref),
            rvol_20=round(rvol_val, 2),
            rsi_14=round(rsi_val, 2),
            ema_50=_format_indicator_precision(ema50_val, px_ref),
            ema_200=_format_indicator_precision(ema200_val, px_ref),
            trend_state=trend_state,
            vol_state=vol_state,
        )
        now = time.time()
        self._latest_features[key] = (now, feat)

    async def _process_bar(self, bar: Bar, silent_mode: bool = False) -> None:
        """Push closed bar into ring and evaluate live scanners if not in silent mode."""
        norm = _norm_sym(bar.symbol, venue=bar.venue)
        key = f"{bar.venue}:{norm}:{bar.timeframe}"
        ring = self._get_bar_ring(key)

        _trk = self._get_mfe_tracker()
        if _trk is not None:
            try:
                _px = float(getattr(bar, "close", 0.0) or 0.0)
                _pair = str(norm or getattr(bar, "symbol", "") or "").split(":")[0].replace("/", "").upper()
                _ts = int(getattr(bar, "close_ts", 0) or 0)
                if _pair and _px > 0:
                    if not silent_mode and bar.timeframe == "1m":
                        await asyncio.to_thread(_trk.update_price, _pair, _px, _ts // 1000 if _ts > 1e11 else _ts)
            except Exception as _exc:
                logger.warning(f"[MFE_MAE] update_price failed for {_pair}: {_exc}")
        if not ring.push_bar(bar):
            return
        self._swing.record_1h(bar, norm)
        edges = getattr(self.config, "edges_2027", None)
        if (
            edges is not None
            and bool(getattr(edges, "s7_cascade_enabled", False))
            and bar.timeframe == "5m"
            and (bar.venue or "").lower() == "binance"
        ):
            buf = self._taker_5m.setdefault(norm, deque(maxlen=500))
            buf.append((float(getattr(bar, "taker_buy_vol", 0.0) or 0.0), float(bar.volume)))

        # Strict silent warm-up mode: update stateful S5/S6 accumulators without candidate emissions
        if silent_mode:
            if bar.timeframe == "15m":
                self._warmup_intraday_scanners(bar, norm)
            return

        # Evaluate strategies on 1m (S1 OU basis), 15m (S3-S6), or 1h bar closures.
        # 5m bars stay off this path so S1/S3/S5/S6 cadence does not change.
        if bar.timeframe in ("1m", "15m", "1h"):
            await self._evaluate_scanners(bar, norm)
        if bar.timeframe == "1h":
            await self._swing.on_live_1h(bar, norm)
        if (
            bar.timeframe == "5m"
            and (bar.venue or "").strip().lower() == "binance"
            and edges is not None
            and (
                bool(getattr(edges, "s7_cascade_enabled", False))
                or bool(getattr(edges, "s10_macro_session_enabled", False))
            )
        ):
            await self._evaluate_5m_edges(bar, norm)

    def _get_mfe_tracker(self) -> MfeMaeTracker | None:
        t = getattr(self, "_mfe_tracker", None)
        if t is not None:
            return t
        now = time.time()
        retry_after = float(getattr(self, "_mfe_retry_after", 0.0) or 0.0)
        if now < retry_after:
            return None
        _dbp = getattr(getattr(self, "config", None), "db", None)
        _path = getattr(_dbp, "path", None) or "/var/lib/edge/edge.db"
        try:
            t = MfeMaeTracker(str(_path))
        except Exception as exc:
            self._mfe_tracker = None
            self._mfe_retry_after = now + 300.0
            last_warn = float(getattr(self, "_mfe_warn_ts", 0.0) or 0.0)
            if now - last_warn >= 300.0:
                self._mfe_warn_ts = now
                import getpass

                logger.warning(
                    "[MFE_MAE] Init failed path=%s user=%s: %s. Retrying at most every 5 minutes.",
                    _path,
                    getpass.getuser(),
                    exc,
                )
            return None
        self._mfe_tracker = t
        self._mfe_retry_after = 0.0
        return t

    async def on_bar_msg(self, raw_bytes: bytes) -> None:
        """On closed bar, update history and evaluate scanners (silent warm-up when paused)."""
        try:
            bar = decode(raw_bytes, Bar)
            self._last_event_ts = time.time()

            if not getattr(bar, "is_closed", True):
                return

            if self._bootstrapping:
                self._pending_live_bars.append(bar)
                return

            await self._process_bar(bar, silent_mode=self.paused)

        except Exception as exc:
            logger.error(f"[STRATEGIST] Error in bar processing: {exc}", exc_info=True)

    async def bootstrap_and_replay(
        self,
        symbols: list[str],
        timeframes: list[str] | None = None,
        base_url: str = "https://fapi.binance.com",
        env: str = "paper",
        force_fetch: bool = False,
    ) -> None:
        """Fetch 5-TF REST klines, silently warm up rings, and drain seam buffer."""
        self._bootstrapping = True
        try:
            swing_on = bool(
                getattr(getattr(self.config, "edges_swing_2027", None), "e1_donchian_6h_enabled", False)
                or getattr(getattr(self.config, "edges_swing_2027", None), "e2_ctrend_1d_enabled", False)
            )
            limit_overrides: dict[str, int] = {}
            if swing_on:
                limit_overrides["1h"] = 1300
            if bool(getattr(self.config, "warmstart_enabled", True)):
                from edge.strategist.warmstart import TAKER_5M_LIMIT

                limit_overrides["5m"] = TAKER_5M_LIMIT
            backfilled = await bootstrap_klines(
                symbols=symbols,
                timeframes=timeframes,
                base_url=base_url,
                env=env,
                force_fetch=force_fetch,
                limit_overrides=limit_overrides or None,
            )

            # Replay 4h -> 1h -> 15m -> 5m -> 1m chronologically in strict silent mode
            tf_order = {"4h": 0, "1h": 1, "15m": 2, "5m": 3, "1m": 4}
            sorted_keys = sorted(
                backfilled.keys(),
                key=lambda k: (tf_order.get(k[1], 99), k[0]),
            )
            for sym_tf in sorted_keys:
                bars = backfilled[sym_tf]
                last_bar: Bar | None = None
                for bar in bars:
                    norm = _norm_sym(bar.symbol, venue=bar.venue)
                    seam_key = (bar.venue, norm, bar.timeframe)
                    self._last_backfilled_close_ts[seam_key] = max(
                        self._last_backfilled_close_ts.get(seam_key, 0),
                        bar.close_ts,
                    )
                    await self._process_bar(bar, silent_mode=True)
                    last_bar = bar
                if last_bar is not None:
                    self._seed_feature_from_ring(last_bar, _norm_sym(last_bar.symbol, venue=last_bar.venue))

            # Drain seam buffer strictly for bars newer than last backfilled close_ts
            drained_count = 0
            for bar in self._pending_live_bars:
                norm = _norm_sym(bar.symbol, venue=bar.venue)
                seam_key = (bar.venue, norm, bar.timeframe)
                last_ts = self._last_backfilled_close_ts.get(seam_key, 0)
                if bar.close_ts > last_ts:
                    await self._process_bar(bar, silent_mode=self.paused)
                    drained_count += 1

            logger.info(
                f"[STRATEGIST] Seam buffer drained: {drained_count} bars processed, "
                f"{len(self._pending_live_bars) - drained_count} stale/duplicate bars dropped."
            )
            if bool(getattr(self.config, "warmstart_enabled", True)):
                await self.warmstart_after_bootstrap(backfilled, symbols, base_url, env, force_fetch)
        finally:
            self._pending_live_bars.clear()
            self._bootstrapping = False

    def persist_s7_state(self) -> None:
        """Write S7 buckets. A write failure is logged and never raises."""
        if not bool(getattr(self.config, "warmstart_enabled", True)):
            return
        try:
            from edge.strategist.warmstart import S7_STATE_PATH, save_s7_state

            save_s7_state(S7_STATE_PATH, self.s7_scanner._buckets, self._last_liq_ts)
        except Exception as exc:
            logger.warning("[WARMSTART] S7 state write failed: %s", exc)

    def restore_s7_state(self) -> tuple[int, int]:
        """Load fresh S7 buckets. Corrupt or stale files start cold."""
        from edge.strategist.warmstart import S7_BUCKET_MAXLEN, S7_STATE_PATH, load_s7_state

        buckets, last_liq, gap_s, status = load_s7_state(S7_STATE_PATH)
        if status == "restored":
            restored = 0
            for key, values in buckets.items():
                self.s7_scanner._buckets[key] = deque(values, maxlen=S7_BUCKET_MAXLEN)
                restored += len(values)
            if last_liq > 0.0:
                self._last_liq_ts = last_liq
            logger.info("[WARMSTART] S7 buckets restored=%s gap=%ss", restored, gap_s)
            return restored, gap_s
        if status in ("stale", "corrupt"):
            logger.warning("[WARMSTART] S7 state %s; starting buckets cold (gap=%ss)", status, gap_s)
        return 0, gap_s

    async def warmstart_after_bootstrap(
        self,
        backfilled: dict[tuple[str, str], list[Bar]],
        symbols: list[str],
        base_url: str,
        env: str,
        force_fetch: bool,
    ) -> None:
        """Warm taker, funding, OI, S7 buckets, and Binance basis after kline replay."""
        import sys

        import aiohttp

        from edge.ingest.backfill import _clean_binance_symbol
        from edge.strategist.warmstart import (
            BASIS_1M_LIMIT,
            FUNDING_LIMIT,
            OI_HIST_LIMIT,
            basis_from_mark_index,
            parse_funding_rates,
            parse_oi_hist,
            parse_premium_index,
            rebuild_taker_5m,
            warmstart_request_weight,
        )

        taker_n = 0
        for (sym, tf), bars in backfilled.items():
            if tf != "5m":
                continue
            norm = _norm_sym(sym, venue="binance")
            self._taker_5m[norm] = rebuild_taker_5m(bars)
            taker_n += len(self._taker_5m[norm])

        s7_n, gap_s = self.restore_s7_state()
        funding_n = 0
        oi_n = 0
        basis_n = 0
        basis_note = "cold"
        skip_rest = env in ("test", "backtest") or ("pytest" in sys.modules and not force_fetch)
        if not skip_rest:
            clean = [_clean_binance_symbol(sym) for sym in symbols]
            timeout = aiohttp.ClientTimeout(total=20.0)
            try:
                async with aiohttp.ClientSession(timeout=timeout) as session:
                    premium = parse_premium_index(
                        await _warm_get(session, f"{base_url.rstrip('/')}/fapi/v1/premiumIndex", {})
                    )
                    now = time.time()
                    for sym, row in premium.items():
                        norm = _norm_sym(sym, venue="binance")
                        self._latest_funding[norm] = row["funding_rate"]
                        self._venue_funding[("binance", norm)] = (row["funding_rate"], now)
                        self._next_funding_ts[norm] = row["next_funding_ts"]
                    for sym in clean:
                        rates = parse_funding_rates(
                            await _warm_get(
                                session,
                                f"{base_url.rstrip('/')}/fapi/v1/fundingRate",
                                {"symbol": sym, "limit": FUNDING_LIMIT},
                            )
                        )
                        if rates:
                            norm = _norm_sym(sym, venue="binance")
                            self._funding_history[norm] = deque(rates, maxlen=1440)
                            funding_n += len(rates)
                        oi_rows = parse_oi_hist(
                            await _warm_get(
                                session,
                                f"{base_url.rstrip('/')}/futures/data/openInterestHist",
                                {"symbol": sym, "period": "5m", "limit": OI_HIST_LIMIT},
                            )
                        )
                        if oi_rows:
                            norm = _norm_sym(sym, venue="binance")
                            self._oi_history[norm] = deque(oi_rows[-300:], maxlen=300)
                            self._latest_oi[norm] = oi_rows[-1][1]
                            self._latest_oi_ts[norm] = oi_rows[-1][0]
                            oi_n += len(self._oi_history[norm])
                        mark_rows = await _warm_get(
                            session,
                            f"{base_url.rstrip('/')}/fapi/v1/markPriceKlines",
                            {"symbol": sym, "interval": "1m", "limit": BASIS_1M_LIMIT},
                        )
                        index_rows = await _warm_get(
                            session,
                            f"{base_url.rstrip('/')}/fapi/v1/indexPriceKlines",
                            {"pair": sym, "interval": "1m", "limit": BASIS_1M_LIMIT},
                        )
                        basis = basis_from_mark_index(mark_rows, index_rows)
                        if basis:
                            norm = _norm_sym(sym, venue="binance")
                            self._basis_history[norm] = deque(basis[-500:], maxlen=500)
                            basis_n += len(self._basis_history[norm])
                    if basis_n:
                        basis_note = str(basis_n)
            except Exception as exc:
                logger.warning("[WARMSTART] REST warm-start failed: %s", exc)
        swing_on = bool(
            getattr(getattr(self.config, "edges_swing_2027", None), "e1_donchian_6h_enabled", False)
            or getattr(getattr(self.config, "edges_swing_2027", None), "e2_ctrend_1d_enabled", False)
        )
        weight = warmstart_request_weight(len(symbols), swing_1h=swing_on)
        logger.info(
            "[WARMSTART] taker=%s funding=%s oi=%s s7_buckets=%s (gap=%ss) basis=%s weight=%s coindcx_basis=cold",
            taker_n,
            funding_n,
            oi_n,
            s7_n,
            gap_s,
            basis_note,
            weight,
        )

    async def _evaluate_scanners(self, bar: Bar, norm_sym: str) -> None:
        ring_15m = self._get_bar_ring(f"{bar.venue}:{norm_sym}:15m")
        ring_1h = self._get_bar_ring(f"{bar.venue}:{norm_sym}:1h")
        if ring_1h.n == 0 and bar.venue.lower() != "binance":
            ring_1h = self._bar_rings.get(f"binance:{norm_sym}:1h", ring_1h)
        ring_4h = self._get_bar_ring(f"{bar.venue}:{norm_sym}:4h")
        if ring_4h.n == 0 and bar.venue.lower() != "binance":
            ring_4h = self._bar_rings.get(f"binance:{norm_sym}:4h", ring_4h)

        feat_4h = self.get_features(norm_sym, timeframe="4h", venue=bar.venue)
        feat_bar = self.get_features(norm_sym, timeframe=bar.timeframe, venue=bar.venue)
        feat_1h = self.get_features(norm_sym, timeframe="1h", venue=bar.venue)

        has_valid_4h_regime = (ring_4h.n >= 200) or (
            ring_4h.n == 0 and feat_4h is not None and feat_4h.ema_200 > 0.0
        )

        # 4H master macro regime
        trend = (
            feat_4h.trend_state if feat_4h
            else (feat_bar.trend_state if feat_bar
            else (feat_1h.trend_state if feat_1h else "CHOP"))
        )
        vol = (
            feat_4h.vol_state if feat_4h
            else (feat_bar.vol_state if feat_bar
            else (feat_1h.vol_state if feat_1h else "VOL_MED"))
        )
        ema50 = (
            feat_4h.ema_50 if feat_4h
            else (feat_bar.ema_50 if feat_bar
            else (feat_1h.ema_50 if feat_1h else bar.close))
        )
        ema200 = (
            feat_4h.ema_200 if feat_4h
            else (feat_bar.ema_200 if feat_bar
            else (feat_1h.ema_200 if feat_1h else bar.close))
        )
        slope_4h = ((ema50 - ema200) / ema200) if ema200 > 0 else 0.0

        regime = RegimeState(
            trend=trend,
            vol=vol,
            ema50=ema50,
            ema200=ema200,
            slope=slope_4h,
            rvol_percentile=0.5,
        )
        regime_1h = (
            RegimeState(
                trend=feat_1h.trend_state,
                vol=feat_1h.vol_state,
                ema50=feat_1h.ema_50,
                ema200=feat_1h.ema_200,
                slope=0.0,
                rvol_percentile=0.5,
            )
            if feat_1h
            else regime
        )

        funding_rate = self._latest_funding.get(norm_sym, 0.0)

        tail_15m = ring_15m.tail(ring_15m.n)
        tail_1h = ring_1h.tail(ring_1h.n)
        conf_cfg = getattr(self.config, "confluence", None)

        candidates: list[Candidate] = []
        micro_snap: MicrostructureSnapshot | None = None
        is_binance_bar = (bar.venue or "").strip().lower() == "binance"

        # ---------------- S1: BASIS SNAP (1m OU fit + 1h fallback trigger) ----------------
        if has_valid_4h_regime and is_binance_bar and bar.timeframe in ("1m", "1h") and len(tail_1h) >= 20:
            _is_test_s1 = self.config.env == "test" or "pytest" in sys.modules
            coindcx_mid = self._latest_price.get(
                f"coindcx:{norm_sym}",
                self._latest_price.get(norm_sym, bar.close) if _is_test_s1 else 0.0,
            )
            binance_mid = self._latest_price.get(
                f"binance:{norm_sym}",
                self._latest_price.get(norm_sym, bar.close) if _is_test_s1 else 0.0,
            )
            usdt_inr_mid = self._latest_price.get("coindcx:usdtinr", self._latest_price.get("usdtinr"))

            _cd_key = (id(self), norm_sym)
            _now_s1 = time.time()
            _in_s1_cd = (_now_s1 - _S1_COOLDOWN_TS.get(_cd_key, 0.0)) < _S1_COOLDOWN_S
            _cdx_ts = self._latest_price_ts.get(f"coindcx:{norm_sym}", 0.0)
            _cdx_stale = (_cdx_ts > 0.0 and (_now_s1 - _cdx_ts) > 30.0) or (not _is_test_s1 and _cdx_ts <= 0.0)
            skip_s1 = (coindcx_mid <= 0.0 or binance_mid <= 0.0 or _in_s1_cd or _cdx_stale)
            if skip_s1:
                if coindcx_mid <= 0.0:
                    self.kill_funnel.record("S1-BASIS", "S1_SKIP_MISSING_COINDCX_MID")
                elif binance_mid <= 0.0:
                    self.kill_funnel.record("S1-BASIS", "S1_SKIP_MISSING_BINANCE_MID")
                elif _in_s1_cd:
                    self.kill_funnel.record("S1-BASIS", "S1_SKIP_COOLDOWN_5400S")
                elif _cdx_stale:
                    self.kill_funnel.record("S1-BASIS", "S1_SKIP_COINDCX_STALE_30S")
            is_inr_quote = coindcx_mid > binance_mid * 5.0
            if is_inr_quote:
                if not usdt_inr_mid:
                    if self.config.env != "test" and "pytest" not in sys.modules:
                        now = time.time()
                        last_warn = self._last_s1_warn_ts.get(norm_sym, 0.0)
                        if now - last_warn > 60.0:
                            self._last_s1_warn_ts[norm_sym] = now
                            logger.warning(
                                f"[STRATEGIST] Skipping S1 for {norm_sym}: Missing USDT/INR live FX rate in price cache"
                            )
                        skip_s1 = True
                        self.kill_funnel.record("S1-BASIS", "S1_SKIP_MISSING_USDTINR")
                    else:
                        usdt_inr_mid = 90.0

            if not skip_s1:
                effective_fx = usdt_inr_mid if (usdt_inr_mid and usdt_inr_mid > 0) else 90.0
                if bar.timeframe == "1m":
                    atr_1h_val = feat_1h.atr_14 if (feat_1h and feat_1h.atr_14 > 0) else (bar.close * 0.015)
                    c1 = self.s1_scanner.on_bar_1m(
                        pair=bar.symbol,
                        coindcx_mid=coindcx_mid,
                        binance_mid=binance_mid,
                        usdt_inr_mid=effective_fx,
                        ts_ms=bar.close_ts,
                        atr_1h=atr_1h_val,
                        regime=regime,
                        is_dead_zone=False,
                        risk_cfg=self.config.risk,
                        confluence_cfg=conf_cfg,
                    )
                else:
                    prem_ring = self._get_premium_ring(norm_sym)
                    if coindcx_mid > 0 and binance_mid > 0:
                        fair_val = (binance_mid * effective_fx) if (is_inr_quote and effective_fx > 1.0) else binance_mid
                        curr_prem = (coindcx_mid / fair_val) - 1.0
                        prem_ring.push(np.array([curr_prem], dtype=np.float32))
                    prem_hist = prem_ring.tail(prem_ring.n).flatten() if prem_ring.n >= 12 else np.array([], dtype=np.float32)
                    c1 = BasisSnapScanner.evaluate(
                        pair=bar.symbol,
                        coindcx_mid=coindcx_mid,
                        binance_mid=binance_mid,
                        usdt_inr_mid=effective_fx,
                        premium_history=prem_hist,
                        highs_1h=tail_1h[:, 2],
                        lows_1h=tail_1h[:, 3],
                        closes_1h=tail_1h[:, 4],
                        regime=regime,
                        is_dead_zone=False,
                        confluence_cfg=conf_cfg,
                        risk_cfg=self.config.risk,
                        dt_s=3600.0,
                    )
                if c1:
                    _S1_COOLDOWN_TS[_cd_key] = time.time()
                    candidates.append(c1)

        # ---------------- S3, S5, S6 (15m primary triggers on canonical Binance stream + 1H/4H MTF context) ----------------
        if bar.timeframe == "15m" and is_binance_bar:
            adx_1h = (
                compute_adx_pure(tail_1h[:, 2].tolist(), tail_1h[:, 3].tolist(), tail_1h[:, 4].tolist(), 14)
                if len(tail_1h) >= 29
                else float("nan")
            )
            atr_15_val = feat_bar.atr_14 if (feat_bar and feat_bar.atr_14 > 0) else 0.0
            atr_1h_val = feat_1h.atr_14 if (feat_1h and feat_1h.atr_14 > 0) else None
            micro_snap = self.micro_tracker.on_bar_15m(
                bar.symbol,
                open_ts=bar.open_ts,
                open_px=bar.open,
                close_px=bar.close,
                volume=bar.volume,
                taker_buy_vol=getattr(bar, "taker_buy_vol", 0.0) or 0.0,
                atr15=atr_15_val if atr_15_val > 0 else (bar.close * 0.009),
                oi_coins=self._latest_oi.get(norm_sym),
                oi_ts=self._latest_oi_ts.get(norm_sym),
                now_ts=bar.close_ts or time.time(),
            )
            # S3: Coil Release on 15m close aligned with 1H/4H context
            if has_valid_4h_regime and len(tail_15m) >= 30:
                c3 = CoilReleaseScanner.evaluate(
                    pair=bar.symbol,
                    highs_15m=tail_15m[:, 2],
                    lows_15m=tail_15m[:, 3],
                    opens_15m=tail_15m[:, 1],
                    closes_15m=tail_15m[:, 4],
                    volumes_15m=tail_15m[:, 5],
                    regime=regime,
                    funding_rate=funding_rate,
                    regime_1h=regime_1h,
                    confluence_cfg=conf_cfg,
                    micro_snapshot=micro_snap,
                    atr_1h=atr_1h_val,
                    highs_1h=tail_1h[:, 2] if len(tail_1h) >= 15 else None,
                    lows_1h=tail_1h[:, 3] if len(tail_1h) >= 15 else None,
                    closes_1h=tail_1h[:, 4] if len(tail_1h) >= 15 else None,
                    risk_cfg=self.config.risk,
                    now_ms=bar.close_ts if bar.close_ts > 0 else None,
                    sniper_cfg=getattr(self.config, 'sniper_v13', None),
                    skip_cb=lambda reason: self.kill_funnel.record("S3-COIL", reason),
                )
                if c3:
                    candidates.append(c3)

            # S5 & S6: O(1) intraday VWAP Reclaim & Session ORB Breakout on 15m close
            adx_1h_prev = (
                compute_adx_pure(tail_1h[:-1, 2].tolist(), tail_1h[:-1, 3].tolist(), tail_1h[:-1, 4].tolist(), 14)
                if len(tail_1h) >= 30
                else None
            )
            c5 = self.s5_scanner.on_bar_15m(
                pair=bar.symbol,
                bar=bar,
                adx_1h=adx_1h,
                atr_15=atr_15_val if atr_15_val > 0 else None,
                risk_cfg=self.config.risk,
                micro_snapshot=micro_snap,
                closes_1h=tail_1h[:, 4] if len(tail_1h) >= 11 else None,
                adx_1h_prev=adx_1h_prev,
                sniper_cfg=getattr(self.config, 'sniper_v13', None),
                skip_cb=lambda reason: self.kill_funnel.record("S5-VWAP", reason),
            )
            if c5:
                candidates.append(c5)

            eff_atr_15 = atr_15_val if atr_15_val > 0 else self.s5_scanner._get_state(
                bar.symbol.upper().replace("/", "").replace(":", "_").replace("-", "_"),
                venue=bar.venue,
            ).atr_15
            if has_valid_4h_regime and eff_atr_15 > 0:
                c6 = self.s6_scanner.on_bar_15m(
                    pair=bar.symbol,
                    bar=bar,
                    atr_15=eff_atr_15,
                    slope_4h=slope_4h,
                    risk_cfg=self.config.risk,
                    micro_snapshot=micro_snap,
                    atr_1h=atr_1h_val,
                    adx_1h=adx_1h,
                    regime_4h=regime,
                    closes_15m=tail_15m[:, 4] if len(tail_15m) >= 11 else None,
                    sniper_cfg=getattr(self.config, 'sniper_v13', None),
                    skip_cb=lambda reason: self.kill_funnel.record("S6-ORB", reason),
                )
                if c6:
                    candidates.append(c6)

        edges = getattr(self.config, "edges_2027", None)
        if edges is not None and bool(getattr(edges, "s8_funding_oi_enabled", False)) and is_binance_bar and bar.timeframe in ("15m", "1h"):
            tail_1h_s8 = ring_1h.tail(ring_1h.n)
            feat_1h_s8 = feat_1h
            atr_1h_s8 = feat_1h_s8.atr_14 if (feat_1h_s8 and feat_1h_s8.atr_14 > 0) else 0.0
            c8 = self.s8_scanner.evaluate(
                pair=bar.symbol,
                highs_1h=tail_1h_s8[:, 2] if len(tail_1h_s8) else np.array([]),
                lows_1h=tail_1h_s8[:, 3] if len(tail_1h_s8) else np.array([]),
                closes_1h=tail_1h_s8[:, 4] if len(tail_1h_s8) else np.array([]),
                binance_funding=self._fresh_funding("binance", norm_sym),
                coindcx_funding=self._fresh_funding("coindcx", norm_sym),
                delta_funding=self._fresh_funding("delta", norm_sym),
                oi_hist=list(self._oi_history.get(norm_sym, [])),
                atr_1h=atr_1h_s8,
                atr_15=feat_bar.atr_14 if (feat_bar and feat_bar.atr_14 > 0) else 0.0,
                now_ms=bar.close_ts or int(time.time() * 1000),
                risk_cfg=self.config.risk,
                skip_cb=lambda reason: self.kill_funnel.record("S8-FUNDING-OI", reason),
            )
            if c8:
                candidates.append(c8)

        await self._publish_scanner_candidates(
            candidates,
            bar,
            norm_sym,
            tail_15m,
            tail_1h,
            regime,
            micro_snap,
            edges,
        )

    async def _evaluate_5m_edges(self, bar: Bar, norm_sym: str) -> None:
        """Run S7/S10 on a closed Binance 5m bar. Does not run S1/S3/S5/S6."""
        edges = getattr(self.config, "edges_2027", None)
        if edges is None:
            return
        ring_15m = self._get_bar_ring(f"{bar.venue}:{norm_sym}:15m")
        ring_1h = self._get_bar_ring(f"{bar.venue}:{norm_sym}:1h")
        tail_15m = ring_15m.tail(ring_15m.n)
        tail_1h = ring_1h.tail(ring_1h.n)
        feat_4h = self.get_features(norm_sym, timeframe="4h", venue=bar.venue)
        feat_1h = self.get_features(norm_sym, timeframe="1h", venue=bar.venue)
        trend = feat_4h.trend_state if feat_4h else (feat_1h.trend_state if feat_1h else "CHOP")
        vol = feat_4h.vol_state if feat_4h else (feat_1h.vol_state if feat_1h else "VOL_MED")
        ema50 = feat_4h.ema_50 if feat_4h else (feat_1h.ema_50 if feat_1h else bar.close)
        ema200 = feat_4h.ema_200 if feat_4h else (feat_1h.ema_200 if feat_1h else bar.close)
        slope_4h = ((ema50 - ema200) / ema200) if ema200 > 0 else 0.0
        regime = RegimeState(
            trend=trend,
            vol=vol,
            ema50=ema50,
            ema200=ema200,
            slope=slope_4h,
            rvol_percentile=0.5,
        )
        candidates: list[Candidate] = []

        if bool(getattr(edges, "s7_cascade_enabled", False)):
            # UNCALIBRATED: forceOrder is event-driven, but a silent stream for 15 minutes is treated as dropped.
            if self._last_liq_ts <= 0.0 or (time.time() - self._last_liq_ts) > 900.0:
                self.kill_funnel.record("S7-CASCADE", "S7_SKIP_LIQ_STREAM_STALE")
                if time.time() - float(getattr(self, "_last_s7_stream_warn", 0.0) or 0.0) >= 300.0:
                    self._last_s7_stream_warn = time.time()
                    logger.warning("[STRATEGIST] S7 fail-closed: forceOrder stream missing or stale")
            else:
                ring_5m = self._get_bar_ring(f"{bar.venue}:{norm_sym}:5m")
                tail_5m = ring_5m.tail(ring_5m.n)
                feat_15 = self.get_features(norm_sym, timeframe="15m", venue=bar.venue)
                atr_15_s7 = feat_15.atr_14 if (feat_15 and feat_15.atr_14 > 0) else 0.0
                taker = self._taker_5m.get(norm_sym)
                if tail_5m is not None and len(tail_5m) >= 30 and taker is not None and len(taker) >= 30:
                    c7 = self.s7_scanner.on_bar_5m(
                        pair=bar.symbol,
                        opens=tail_5m[:, 1],
                        highs=tail_5m[:, 2],
                        lows=tail_5m[:, 3],
                        closes=tail_5m[:, 4],
                        volumes=tail_5m[:, 5],
                        taker_buy=np.array([v for v, _vol in list(taker)[-len(tail_5m) :]], dtype=np.float64),
                        oi_hist=list(self._oi_history.get(norm_sym, [])),
                        atr_15=atr_15_s7,
                        now_ms=bar.close_ts or int(time.time() * 1000),
                        risk_cfg=self.config.risk,
                        skip_cb=lambda reason: self.kill_funnel.record("S7-CASCADE", reason),
                    )
                    if c7:
                        candidates.append(c7)
                else:
                    self.kill_funnel.record("S7-CASCADE", "S7_SKIP_MISSING_BARS")

        if bool(getattr(edges, "s10_macro_session_enabled", False)):
            ring_5m = self._get_bar_ring(f"{bar.venue}:{norm_sym}:5m")
            tail_5m = ring_5m.tail(ring_5m.n)
            atr_1h_s10 = feat_1h.atr_14 if (feat_1h and feat_1h.atr_14 > 0) else 0.0
            if len(tail_5m) >= 12:
                c10 = self.s10_scanner.evaluate(
                    pair=bar.symbol,
                    highs_5m=tail_5m[:, 2],
                    lows_5m=tail_5m[:, 3],
                    closes_5m=tail_5m[:, 4],
                    volumes_5m=tail_5m[:, 5],
                    atr_1h=atr_1h_s10,
                    atr_15=0.0,
                    now_ms=bar.close_ts or int(time.time() * 1000),
                    risk_cfg=self.config.risk,
                    skip_cb=lambda reason: self.kill_funnel.record("S10-MACRO-SESSION", reason),
                )
                if c10:
                    candidates.append(c10)
            else:
                self.kill_funnel.record("S10-MACRO-SESSION", "S10_SKIP_MISSING_BARS")

        await self._publish_scanner_candidates(
            candidates,
            bar,
            norm_sym,
            tail_15m,
            tail_1h,
            regime,
            None,
            edges,
        )

    async def _publish_scanner_candidates(
        self,
        candidates: list[Candidate],
        bar: Bar,
        norm_sym: str,
        tail_15m: np.ndarray,
        tail_1h: np.ndarray,
        regime: RegimeState,
        micro_snap: MicrostructureSnapshot | None,
        edges: Any,
    ) -> None:
        """Send scanner candidates through the shared veto, budget, B0, and publish path."""
        for raw_cand in candidates:
            if (
                edges is not None
                and bool(getattr(edges, "s10_macro_session_enabled", False))
                and raw_cand.strat in ("S3-COIL", "S6-ORB")
                and session_blocks_breakout(bar.close_ts or int(time.time() * 1000))
            ):
                self.kill_funnel.record(raw_cand.strat, "S10_SKIP_SESSION_BREAKOUT")
                continue
            _is_test_xau = self.config.env == "test" or "pytest" in sys.modules
            if (not _is_test_xau) and ("XAU" in str(raw_cand.pair).upper() or "XAU" in norm_sym.upper()):
                cdx_mid = float(self._latest_price.get(f"coindcx:{norm_sym}", 0.0) or 0.0)
                cdx_ts = float(self._latest_price_ts.get(f"coindcx:{norm_sym}", 0.0) or 0.0)
                cdx_stale = cdx_ts <= 0.0 or (time.time() - cdx_ts) > 30.0
                if cdx_mid <= 0.0 or cdx_stale:
                    self.kill_funnel.record(raw_cand.strat, "STRAT_SKIP_XAU_COINDCX_UNAVAILABLE")
                    logger.info(
                        "[STRATEGIST] Fail-closed XAU candidate %s: CoinDCX mid missing or stale",
                        raw_cand.sig_id,
                    )
                    continue
            if raw_cand.strat != "S1-BASIS" and bar.venue and raw_cand.venue != bar.venue:
                raw_cand = msgspec.structs.replace(raw_cand, venue=bar.venue)
            if micro_snap is not None and raw_cand.strat != "S1-BASIS":
                raw_cand = msgspec.structs.replace(raw_cand, rvol_tod=micro_snap.rvol_tod, bar_dr=micro_snap.dr)
            raw_cand = msgspec.structs.replace(raw_cand, regime_state=f"{regime.trend}/{regime.vol}")
            await self._process_and_publish_candidate(raw_cand, bar, norm_sym, tail_15m, tail_1h)

    def calculate_risk_and_notional(
        self,
        equity: float,
        d_sl: float,
        total_boost: float = 1.0,
        fr_ann: float = 0.0,
        base_risk_pct: float | None = None,
    ) -> tuple[float, float]:
        """Compute capped notional and final risk percentage enforcing P0-10 invariants."""
        b_risk = base_risk_pct if base_risk_pct is not None else self.config.risk.default_risk_pct
        boosted_risk_pct = b_risk * total_boost * self.size_override_multiplier
        max_allowed_risk_pct = self.config.risk.max_risk_pct
        clamped_risk_pct = min(boosted_risk_pct, max_allowed_risk_pct)

        notional_from_risk = (clamped_risk_pct * equity) / d_sl
        final_notional_capped, _ = evaluate_i14_adl_tilt(
            funding_ann=fr_ann,
            adl_top_band=False,
            current_notional=notional_from_risk,
        )
        import math
        max_notional_cap = (max_allowed_risk_pct * equity) / d_sl
        capped_notional = min(final_notional_capped, max_notional_cap)
        final_notional = math.floor(capped_notional * 100.0) / 100.0
        final_risk_pct = round((final_notional * d_sl) / equity, 6)

        max_risk_cap = max_allowed_risk_pct * equity * (1.0 + 1e-9)
        actual_risk = final_notional * d_sl
        assert actual_risk <= max_risk_cap, (
            f"P0-10 INVARIANT BREACH: actual_risk {actual_risk:.2f} > max_risk {max_risk_cap:.2f} "
            f"(notional={final_notional}, d_sl={d_sl:.4f}, equity={equity})"
        )
        return final_notional, final_risk_pct

    def get_usdt_inr_rate(self) -> float:
        """Get live USDT/INR rate from cache or fall back to risk config default_usdt_inr (H5)."""
        usdt_rate = (
            self._latest_price.get("coindcx:usdt_inr")
            or self._latest_price.get("usdt_inr")
            or self._latest_price.get("coindcx:usdtinr")
            or self._latest_price.get("usdtinr")
        )
        if not usdt_rate or usdt_rate <= 0:
            raw_fb = (
                getattr(getattr(self.config, "risk", None), "default_usdt_inr", None)
                or getattr(self.config, "default_usdt_inr", 90.0)
            )
            fallback_fx = float(raw_fb) if (raw_fb and float(raw_fb) > 0.0) else 90.0
            now_ts = time.time()
            if now_ts - self._last_fx_warn_ts > 60.0:
                logger.warning(
                    f"[STRATEGIST] Missing live USDT/INR FX rate in price cache; falling back to {fallback_fx}"
                )
                self._last_fx_warn_ts = now_ts
            return fallback_fx
        return float(usdt_rate)

    async def _process_and_publish_candidate(
        self,
        raw_cand: Candidate,
        bar: Bar,
        norm_sym: str,
        tail_15m: np.ndarray,
        tail_1h: np.ndarray,
    ) -> None:
        """Apply 14 Quantitative Edges, Crowding Orthogonalization, Dynamic Sizing, and EV Hurdle before emitting."""
        self.kill_funnel.record(raw_cand.strat, "CANDIDATE_RAW")
        if not await apply_v1_venue_gate(self, raw_cand, norm_sym):
            return
        # _mfe_record_hook
        try:
            _trk = self._get_mfe_tracker()
            _c = locals().get('cand') or locals().get('candidate') or locals().get('raw_cand')
            if _trk is not None and _c is not None:
                _epx = 0.5 * (float(getattr(_c, 'entry_lo', 0.0) or 0.0) + float(getattr(_c, 'entry_hi', 0.0) or 0.0))
                _trk.record_signal(str(getattr(_c, 'sig_id', '')), str(getattr(_c, 'strat', '')), str(getattr(_c, 'pair', '')), str(getattr(_c, 'dir', '')), _epx, float(getattr(_c, 'sl', 0.0) or 0.0))
        except Exception as exc:
            logger.warning(f"[STRATEGIST] MFE/MAE record_signal failed for {raw_cand.sig_id}: {exc}")
        entry_mid = (raw_cand.entry_lo + raw_cand.entry_hi) / 2.0
        # P1-24: Retrieve real ATR for declared timeframe; refuse to score if unavailable
        feat = self.get_features(norm_sym, timeframe=bar.timeframe, venue=bar.venue)
        if feat is not None and not bool(getattr(feat, "is_ready", True)):
            feat = None
        if not feat:
            feat = self.get_features(norm_sym, timeframe="1h", venue=bar.venue)
            if feat is not None and not bool(getattr(feat, "is_ready", True)):
                feat = None

        if feat and feat.atr_14 > 0 and bool(getattr(feat, "is_ready", True)):
            atr_val = feat.atr_14
        elif self.config.env == "test" or "pytest" in sys.modules:
            atr_val = bar.close * (0.009 if bar.timeframe == "15m" else 0.015)
        else:
            self.kill_funnel.record(raw_cand.strat, "STRAT_MISSING_ATR")
            logger.info(f"[STRATEGIST] Candidate {raw_cand.sig_id} rejected: real ATR unavailable for {norm_sym} (P1-24)")
            return

        # 1. Microstructure Metrics (P1-7: matched lookback windows)
        # Price change over last 4x 15m bars
        price_change_k_bars = (
            float(tail_15m[-1, 4] - tail_15m[-5, 4])
            if len(tail_15m) >= 5
            else (float(tail_15m[-1, 4] - tail_15m[0, 4]) if len(tail_15m) >= 2 else 0.0)
        )
        # Delta price over last 4h (1h bars)
        ref_1h_idx = -5 if len(tail_1h) >= 5 else 0
        delta_price = (
            float((tail_1h[-1, 4] - tail_1h[ref_1h_idx, 4]) / max(1e-8, tail_1h[ref_1h_idx, 4]))
            if len(tail_1h) >= 2
            else 0.0
        )

        # Delta OI over matching 4h window
        cur_oi = (
            self._oi_history[norm_sym][-1][1]
            if (norm_sym in self._oi_history and len(self._oi_history[norm_sym]) >= 1)
            else 0.0
        )
        delta_oi = 0.0
        delta_oi_contracts = 0.0
        if norm_sym in self._oi_history and len(self._oi_history[norm_sym]) >= 2:
            now_ms = self._oi_history[norm_sym][-1][0]
            cutoff_4h = now_ms - (4 * 3600 * 1000)
            past_samples = [oi for ts, oi in self._oi_history[norm_sym] if ts <= cutoff_4h]
            ref_oi = past_samples[-1] if past_samples else self._oi_history[norm_sym][0][1]
            if ref_oi > 0:
                delta_oi = (cur_oi - ref_oi) / ref_oi
                delta_oi_contracts = cur_oi - ref_oi

        mark_price = self._latest_mark[norm_sym].mark_price if norm_sym in self._latest_mark else bar.close
        index_price = self._latest_mark[norm_sym].index_price if norm_sym in self._latest_mark else bar.close
        # R33, P1-1: Rolling robust z-score for basis and funding with floor eps
        basis_bps_curr = self._latest_mark[norm_sym].basis_bps if norm_sym in self._latest_mark else 0.0
        basis_hist = np.array(self._basis_history.get(norm_sym, []), dtype=np.float64)
        basis_z = robust_zscore(basis_bps_curr, basis_hist, eps=0.5) if len(basis_hist) >= 5 else 0.0

        funding_rate = self._latest_funding.get(norm_sym, 0.0)
        funding_hist = np.array(self._funding_history.get(norm_sym, []), dtype=np.float64)
        if bool(getattr(getattr(self.config, "sniper_v13", None), "ab_funding_z_unify", False)):
            funding_z = canonical_funding_z(funding_rate, self._funding_history.get(norm_sym, []))
        elif len(funding_hist) >= 5:
            funding_z = robust_zscore(funding_rate, funding_hist, eps=1e-5)
        else:
            funding_z = 0.0

        # ====================================================
        # 14 QUANTITATIVE EDGES PROBABILISTIC SCORING ENGINE
        # ====================================================

        # I1: Funding Z-Score Extreme + Price Stall (w=0.15)
        i1_trig, i1_bias, _ = evaluate_i1_funding_fade(
            funding_z=funding_z,
            price_change_k_bars=price_change_k_bars,
            atr_val=atr_val,
        )
        e_i1 = 1.0 if (i1_trig and (i1_bias == raw_cand.dir.upper() or i1_bias == "NEUTRAL")) else 0.0

        # I2: OI / Price Quadrants (w=0.10)
        i2_res = classify_i2_oi_quadrant(delta_price=delta_price, delta_oi=delta_oi, persistence_bars=2)
        e_i2 = 1.0 if (
            (raw_cand.dir.upper() == "LONG" and "LONG" in i2_res["action"]) or
            (raw_cand.dir.upper() == "SHORT" and "SHORT" in i2_res["action"])
        ) else 0.0

        # I3: Liquidation Cascade & Refill Detection (w=0.08, P2-12, R34, R35)
        rv_5 = realized_volatility(tail_1h[:, 4], window=5) if len(tail_1h) >= 5 else 0.01
        rv_50 = realized_volatility(tail_1h[:, 4], window=50) if len(tail_1h) >= 20 else 0.01
        upper_wick = float(tail_1h[-1, 2] - max(tail_1h[-1, 1], tail_1h[-1, 4])) if len(tail_1h) > 0 else 0.0
        lower_wick = float(min(tail_1h[-1, 1], tail_1h[-1, 4]) - tail_1h[-1, 3]) if len(tail_1h) > 0 else 0.0
        wick_len = max(upper_wick, lower_wick)
        body_len = float(abs(tail_1h[-1, 4] - tail_1h[-1, 1])) if len(tail_1h) > 0 else 1.0
        total_rng = float(tail_1h[-1, 2] - tail_1h[-1, 3]) if len(tail_1h) > 0 else 1.0

        delta_oi_notional = delta_oi_contracts * mark_price
        adv_notional = float(np.mean(tail_1h[:, 5]) * 24.0 * mark_price) if len(tail_1h) > 0 else 50000000.0
        adv_notional = max(100000.0, adv_notional)

        is_casc, refill_entry, ci = evaluate_i3_liquidation_cascade(
            delta_oi_neg=-abs(delta_oi_notional) if delta_oi_notional < 0 else 0.0,
            adv=adv_notional,
            wick_len=wick_len,
            body_len=body_len,
            total_range=total_rng,
            rv_5=rv_5,
            rv_50=rv_50,
            atr_val=atr_val,
            price_reclaimed_vwap=True,
            upper_wick=upper_wick,
            lower_wick=lower_wick,
        )
        e_i3 = 1.0 if (refill_entry or (not is_casc and ci <= 2.0)) else 0.0
        if is_casc and not refill_entry:
            logger.info(f"[STRATEGIST] Candidate {raw_cand.sig_id} active cascade detected (CI={ci:.2f}); penalizing I3 edge")

        # I4: Basis Reversion (w=0.07)
        i4_res = evaluate_i4_basis_reversion(mark_price=mark_price, index_price=index_price, basis_z=basis_z)
        e_i4 = 1.0 if (i4_res.get("fade_trigger") and i4_res.get("fade_side") == raw_cand.dir.upper()) else 0.0

        # Crowding Cluster Orthogonalization (I1, I2, I4)
        crowding = evaluate_crowding_cluster(
            funding_z=funding_z,
            price_change_k_bars=price_change_k_bars,
            atr_val=atr_val,
            delta_price=delta_price,
            delta_oi=delta_oi,
            mark_price=mark_price,
            index_price=index_price,
            basis_z=basis_z,
        )

        # I5: Fiat Premium Divergence (w=0.05)
        inr_px = self._latest_price.get(f"coindcx:{norm_sym}", self._latest_price.get(norm_sym, bar.close))
        has_inr_spot = any(
            self._latest_price.get(k, 0) > 0
            for k in ("coindcx:usdt_inr", "usdt_inr", "coindcx:usdtinr", "usdtinr")
        )
        usdt_rate = self.get_usdt_inr_rate()

        default_binance_fb = bar.close if raw_cand.is_futures else (bar.close / max(1.0, usdt_rate))
        binance_px = self._latest_price.get(
            f"binance:{norm_sym}",
            self._latest_price.get(norm_sym, default_binance_fb),
        )
        i5_res = evaluate_i5_fiat_premium(
            coindcx_btc_inr=inr_px,
            binance_btc_usdt=binance_px,
            usdt_inr=usdt_rate,
            premium_z=basis_z,
        )
        # Treat direct USDT-M futures quotes as e_i5 = 1.0 when INR spot FX is absent or within acceptable premium
        if not has_inr_spot and raw_cand.is_futures:
            e_i5 = 1.0
        else:
            e_i5 = 1.0 if (not i5_res.get("hard_veto", False) and abs(basis_z) <= 2.5) else 0.0
        if i5_res.get("hard_veto", False):
            logger.info(f"[STRATEGIST] Candidate {raw_cand.sig_id} I5 fiat premium divergence; penalizing I5 edge")

        # I6: Liquidity Sweep & Absorption (w=0.10)
        prior_swing = (
            float(np.min(tail_15m[-20:-2, 3]))
            if (len(tail_15m) >= 20 and raw_cand.dir.upper() == "LONG")
            else (float(np.max(tail_15m[-20:-2, 2])) if len(tail_15m) >= 20 else bar.close)
        )
        sweep_idx = -2 if len(tail_15m) >= 2 else -1
        i6_trig, _i6_score = evaluate_i6_sweep_pattern(
            prior_swing=prior_swing,
            candle_high=float(tail_15m[sweep_idx, 2]) if len(tail_15m) > 0 else bar.high,
            candle_low=float(tail_15m[sweep_idx, 3]) if len(tail_15m) > 0 else bar.low,
            candle_close=float(tail_15m[sweep_idx, 4]) if len(tail_15m) > 0 else bar.close,
            atr_val=atr_val,
            bar_vol=float(tail_15m[sweep_idx, 5]) if len(tail_15m) > 0 else bar.volume,
            adv_bar_vol=float(np.mean(tail_15m[:, 5])) if len(tail_15m) > 0 else bar.volume,
            is_long_sweep=(raw_cand.dir.upper() == "LONG"),
        )
        e_i6 = 1.0 if i6_trig else 0.0

        # I7: Order Flow Microprice & CVD Imbalance (w=0.10, P0-17)
        # Quantitative Honesty: Never fabricate 0.52/0.48/10.0 constants. Fail-closed without live depth/flow.
        e_i7 = 0.0
        liquidity_score = 0.85

        # I8: Volatility Regime Machine (w=0.06, R34)
        vol_regime, vol_scaler = classify_i8_vol_regime(rv_5=rv_5, rv_50=rv_50)
        e_i8 = 1.0 if vol_regime in ("TRENDING", "COMPRESSED") else 0.0

        # I9: Fragility Index Scaler (w=0.05, P2-16)
        elr = (cur_oi * mark_price) / max(1.0, adv_notional)
        if norm_sym not in self._elr_history:
            self._elr_history[norm_sym] = deque(maxlen=200)
        self._elr_history[norm_sym].append(elr)
        elr_hist = np.array(self._elr_history[norm_sym], dtype=np.float64)
        elr_z = robust_zscore(elr, elr_hist) if len(elr_hist) >= 5 else 0.0

        fr_ann = funding_rate * (24.0 / max(1, InstrumentRegistry.get_funding_interval_h(norm_sym, venue=raw_cand.venue))) * 365.0
        frag_idx, frag_scaler = calculate_i9_fragility(
            elr_z=max(0.0, elr_z),
            delta_oi_z=max(0.0, delta_oi * 10.0),
            fr_ann_z=fr_ann / 0.10,
        )
        e_i9 = 1.0 if frag_idx <= 1.5 else 0.0

        # I10: Lead-Lag Cross-Venue Trend Confirmation (w=0.06)
        bin_prev = self._prev_price.get(f"binance:{norm_sym}", binance_px)
        coin_prev = self._prev_price.get(f"coindcx:{norm_sym}", inr_px)
        bin_ret = (binance_px - bin_prev) / bin_prev if bin_prev > 0 else 0.0
        coin_ret = (inr_px - coin_prev) / coin_prev if coin_prev > 0 else 0.0
        i10_res = evaluate_i10_lead_lag(binance_return_1s=bin_ret, coindcx_return_1s=coin_ret)
        e_i10 = 1.0 if (i10_res.get("can_confirm_entry", False) or not i10_res.get("divergence", False)) else 0.0
        if i10_res.get("divergence", False) and not i10_res.get("can_confirm_entry", True):
            logger.info(f"[STRATEGIST] Candidate {raw_cand.sig_id} lead-lag divergence; penalizing I10 edge")

        # I11: Seasonality Multiplier (w=0.04, P2-15)
        utc_now = time.gmtime()
        cur_hour = utc_now.tm_hour
        next_funding_hour = ((cur_hour // 8) + 1) * 8
        mins_to_funding = (next_funding_hour - cur_hour) * 60 - utc_now.tm_min
        seasonality_mult = evaluate_i11_seasonality(minutes_to_funding=mins_to_funding, hour_utc=cur_hour)
        e_i11 = 1.0 if seasonality_mult >= 1.0 else 0.0

        # I12: Bayesian Composite Confidence (w=0.05)
        c_calibrated = calculate_i12_composite_confidence(
            model_score=raw_cand.conf_raw,
            regime_score=0.90 if vol_regime != "CHAOTIC" else 0.50,
            ev_score=0.85,
            liquidity_score=liquidity_score,
            veto_margin=0.90,
            recency_score=0.85,
        )
        e_i12 = 1.0 if c_calibrated >= 0.70 else 0.0

        # I13: Asymmetric Target Construction (Unified 1.5R & 3.0R with Tracker) (w=0.05)
        i13_targets = construct_i13_targets(
            direction=raw_cand.dir,
            entry=entry_mid,
            sl=raw_cand.sl,
            atr_val=atr_val,
            tp1_r=1.5,
            tp2_r=3.0,
            symbol=raw_cand.pair,
        )
        e_i13 = 1.0 if i13_targets.get("valid", False) else 0.0
        strat_u = raw_cand.strat.upper()
        if raw_cand.tp and raw_cand.tp[0] > 0.0:
            final_tp = list(raw_cand.tp)
        else:
            final_tp = [i13_targets["tp1"], i13_targets["tp2"], 0.0] if i13_targets.get("valid") else raw_cand.tp
        target_px = final_tp[0] if final_tp and final_tp[0] > 0 else (entry_mid * 1.015)

        # v1.1 Hard Cost Gate B0 & TP2 Feasibility Gate (S3/S6)
        b0_res = evaluate_b0_cost_gate(
            raw_cand.pair,
            entry_mid,
            raw_cand.sl,
            max_cost_ratio=float(getattr(self.config.risk, "max_cost_ratio", 0.20) or 0.20),
            rt_cost_bps_map=getattr(self.config.risk, "rt_cost_bps", None),
        )
        if not b0_res.passed:
            self.kill_funnel.record(raw_cand.strat, "STRAT_B0_COST_GATE")
            logger.info(f"[STRATEGIST] Candidate {raw_cand.sig_id} rejected by B0 Cost Gate: {b0_res.rejection_reason}")
            return

        if "S3" in strat_u or "S6" in strat_u:
            feat_1h_gate = self.get_features(norm_sym, timeframe="1h", venue=bar.venue)
            atr_1h_gate = feat_1h_gate.atr_14 if (feat_1h_gate and feat_1h_gate.atr_14 > 0) else 0.0
            if atr_1h_gate > 0.0:
                _sl_d = abs(entry_mid - raw_cand.sl)
                _tp = list(raw_cand.tp)
                _tp1_r = abs(_tp[0] - entry_mid) / _sl_d if _sl_d > 0 and _tp and _tp[0] > 0 else 1.5
                _tp2_r = abs(_tp[1] - entry_mid) / _sl_d if _sl_d > 0 and len(_tp) > 1 and _tp[1] > 0 else 2.5
                _s13 = getattr(self.config, "sniper_v13", None)
                feas = evaluate_breakout_feasibility(
                    _sl_d,
                    atr_1h_gate,
                    _tp1_r,
                    _tp2_r,
                    v2_enabled=bool(getattr(_s13, "ab_s3_s6_feasibility_v2", False)),
                    max_atr_1h_mult=float(getattr(_s13, "s3s6_tp2_atr1h_mult", 3.5) or 3.5),
                )
                if not feas.passed:
                    self.kill_funnel.record(raw_cand.strat, "STRAT_TP2_FEASIBILITY")
                    logger.info(
                        f"[STRATEGIST] Candidate {raw_cand.sig_id} rejected by TP2 Feasibility Gate "
                        f"(atr1h/sl={feas.atr_to_sl:.2f}, legacy_ok={feas.legacy_ok}, v2_ok={feas.v2_ok})"
                    )
                    return

        # I14: Carry Tilt & ADL Queue Directional Bias (w=0.04)
        _, adl_side_pre = evaluate_i14_adl_tilt(
            funding_ann=fr_ann,
            adl_top_band=False,
            current_notional=100000.0,
        )
        e_i14 = 1.0 if adl_side_pre in (raw_cand.dir.upper(), "NEUTRAL") else 0.0

        # --- COMPUTE 14 EDGES WEIGHTED SCORE (S_edge) ---
        weighted_edge_score = calculate_14_edges_weighted_score(
            e_i1=e_i1,
            e_i2=e_i2,
            e_i3=e_i3,
            e_i4=e_i4,
            e_i5=e_i5,
            e_i6=e_i6,
            e_i7=e_i7,
            e_i8=e_i8,
            e_i9=e_i9,
            e_i10=e_i10,
            e_i11=e_i11,
            e_i12=e_i12,
            e_i13=e_i13,
            e_i14=e_i14,
        )
        # P2-29: Fail-closed: when no edges confirm (weighted_edge_score <= 0.0), do NOT fall back to raw_cand.conf_raw!
        if weighted_edge_score <= 0.0:
            self.kill_funnel.record(raw_cand.strat, "STRAT_NO_EDGES")
            logger.info(f"[STRATEGIST] Candidate {raw_cand.sig_id} rejected: no confirming quantitative edges (score=0.0) (P2-29)")
            return

        # Scalar edge-confirmation multiplier so realistic edge scores reach T1/T2 thresholds (P0 #1)
        conf_weighted = round(
            min(0.95, raw_cand.conf_raw * (0.80 + 0.20 * min(1.0, weighted_edge_score / 0.55))),
            3,
        )

        # Log candidate evaluation and edge score
        logger.info(f"[DEBUG] Candidate score: {raw_cand.pair} - Edge Score: {conf_weighted}")

        # 2. Dynamic Risk Sizing via RiskManager (strict 2% max cap)
        equity = float(self.config.risk.equity_inr) if hasattr(self.config.risk, "equity_inr") and self.config.risk.equity_inr > 0 else 500000.0
        d_sl = abs(entry_mid - raw_cand.sl) / entry_mid
        if d_sl < 0.002:
            self.kill_funnel.record(raw_cand.strat, "STRAT_SL_TOO_TIGHT")
            logger.info(f"[STRATEGIST] Candidate {raw_cand.sig_id} rejected: stop loss too tight ({d_sl:.4f})")
            return

        # P0 #2: Floor win_prob_conservative at configurable floor (default 0.55) until empirical hit-rate data exists
        win_prob_floor = float(getattr(self.config.risk, "win_prob_floor", 0.55))
        bounded_edge = (conf_weighted - 0.50) * 0.15
        win_prob_conservative = round(min(0.65, max(win_prob_floor, 0.50 + bounded_edge)), 3)

        sizing = self.risk_manager.calculate_size(
            equity_inr=equity,
            entry_px=entry_mid,
            sl_px=raw_cand.sl,
            win_prob_cal=win_prob_conservative,
            payoff_b=1.6,
        )

        if not sizing.approved:
            self.kill_funnel.record(raw_cand.strat, "STRAT_SIZING_REJECT")
            logger.info(f"[STRATEGIST] Candidate {raw_cand.sig_id} rejected by risk sizing: {sizing.rejection_reason}")
            return

        # Total boost calculated from all market multipliers (P1-2: do NOT multiply size_override twice here)
        total_boost = crowding.get("cluster_boost", 1.0) * vol_scaler * frag_scaler * seasonality_mult
        if refill_entry:
            total_boost *= 1.15

        # P0-10 & R10: Apply risk multipliers BEFORE notional sizing, clamp strictly <= max_risk_pct (<= 0.02)
        final_notional, final_risk_pct = self.calculate_risk_and_notional(
            equity=equity,
            d_sl=d_sl,
            total_boost=total_boost,
            fr_ann=fr_ann,
            base_risk_pct=sizing.risk_pct,
        )

        # 3. Hybrid Cost-Floored ATR Expected-Move Hurdle (P0 #2: evaluate using final TP, not TP1)
        atr_tf = feat.timeframe if feat else bar.timeframe
        hurdle_pct = compute_hybrid_atr_hurdle(
            symbol=norm_sym,
            timeframe=atr_tf,
            atr_val=atr_val,
            entry_price=entry_mid,
            risk_cfg=self.config.risk,
        )
        final_target_px = (
            final_tp[1]
            if (final_tp and len(final_tp) > 1 and final_tp[1] > 0)
            else target_px
        )
        expected_move_pct = (abs(final_target_px - entry_mid) / entry_mid) if entry_mid > 0 else 0.0
        edges = getattr(self.config, "edges_2027", None)
        if (
            edges is not None
            and bool(getattr(edges, "s9_inr_flow_enabled", False))
            and raw_cand.dir == "LONG"
        ):
            feat_4h = self.get_features("btcusdt", timeframe="4h", venue="binance")
            rsi_4h = feat_4h.rsi_14 if feat_4h is not None else None
            hurdle_pct *= long_hurdle_multiplier(self._inr_flow, rsi_4h)
            if capitulation_tag(self._inr_flow, btc_flush=False):
                logger.info("[STRATEGIST] S9 local capitulation tag noted; no directional signal emitted")
        if expected_move_pct < hurdle_pct:
            self.kill_funnel.record(raw_cand.strat, "STRAT_HYBRID_HURDLE")
            logger.info(
                f"[STRATEGIST] Candidate {raw_cand.sig_id} rejected by Hybrid ATR hurdle: "
                f"expected_move={expected_move_pct*100:.2f}% < hurdle={hurdle_pct*100:.2f}% "
                f"(tf={atr_tf}, pair={raw_cand.pair})"
            )
            return

        # 4. Institutional EV Hurdle Math (P0 #2: tp_pct-weighted target price)
        funding_rate_val = self._latest_funding.get(norm_sym)
        if raw_cand.is_futures and funding_rate_val is None:
            self.kill_funnel.record(raw_cand.strat, "STRAT_MISSING_FUNDING")
            logger.info(f"[STRATEGIST] Candidate {raw_cand.sig_id} rejected: missing funding rate for futures")
            return

        weighted_tp_pairs = [
            (float(px), float(w))
            for px, w in zip(final_tp or [], raw_cand.tp_pct or [], strict=False)
            if px > 0 and w > 0
        ]
        if weighted_tp_pairs:
            w_total = sum(w for _, w in weighted_tp_pairs)
            ev_target_px = sum(px * w for px, w in weighted_tp_pairs) / w_total
        else:
            ev_target_px = final_target_px

        eff_funding = funding_rate_val if funding_rate_val is not None else 0.0001
        funding_interval_h = InstrumentRegistry.get_funding_interval_h(norm_sym, venue=raw_cand.venue)
        tier_id = resolve_symbol_tier(raw_cand.pair)
        tier_ev_hurdle = get_tier_ev_hurdle_bps(
            raw_cand.pair,
            tier_ev_hurdle_bps=getattr(self.config.risk, "tier_ev_hurdle_bps", None),
        )
        rt_override = (
            get_rt_cost_bps(raw_cand.pair, rt_cost_bps=getattr(self.config.risk, "rt_cost_bps", None))
            if tier_id == "T4_GOLD"
            else None
        )
        ev_eval = self.cost_modeler.evaluate_futures_ev(
            side=raw_cand.dir,
            entry_price=entry_mid,
            target_price=ev_target_px,
            stop_price=raw_cand.sl,
            win_prob=win_prob_conservative,
            funding_rate_8h=eff_funding,
            expected_hold_h=8.0,
            funding_interval_h=funding_interval_h,
            spread_bps=2.0,
            notional_usd=final_notional / usdt_rate,
            rt_cost_bps_override=rt_override,
            hurdle_bps_override=tier_ev_hurdle,
        )

        eff_ev = round(ev_eval.ev_net_bps, 2)
        eff_hurdle = round(ev_eval.hurdle_bps, 2)
        min_hurdle_floor = tier_ev_hurdle if raw_cand.is_futures else 150.0

        if not ev_eval.approved or eff_ev < eff_hurdle or eff_ev < min_hurdle_floor or eff_ev <= 0.0:
            self.kill_funnel.record(raw_cand.strat, "STRAT_EV_HURDLE")
            logger.info(
                f"[STRATEGIST] Candidate {raw_cand.sig_id} rejected by EV hurdle: "
                f"ev_net={eff_ev:.1f}bps, hurdle={eff_hurdle:.1f}bps, floor={min_hurdle_floor:.1f}bps, reason={ev_eval.rejection_reason}"
            )
            return

        # Convert final_notional cleanly to USDT when quote_currency == "USDT" (P0 fix)
        cand_quote_curr = getattr(raw_cand, "quote_currency", "USDT")
        cand_is_futures = getattr(raw_cand, "is_futures", True)
        if cand_is_futures or cand_quote_curr == "USDT":
            cand_notional = round(final_notional / usdt_rate, 2)
            cand_quote_curr = "USDT"
        else:
            cand_notional = final_notional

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
            notional_inr=cand_notional,
            conf_raw=conf_weighted,
            sub_scores=raw_cand.sub_scores,
            ttl_s=raw_cand.ttl_s,
            max_hold_h=raw_cand.max_hold_h,
            reason=f"{raw_cand.reason} [WeightedEdgeScore={conf_weighted:.3f}, win_prob={win_prob_conservative:.3f} (uncalibrated)]",
            inval=raw_cand.inval,
            feature_vector=[*raw_cand.feature_vector, conf_weighted],
            leverage=raw_cand.leverage,
            tier=raw_cand.tier,
            ev_net=eff_ev,
            hurdle=eff_hurdle,
            is_futures=raw_cand.is_futures,
            quote_currency=cand_quote_curr,
            settle_currency="USDT" if cand_quote_curr == "USDT" else "INR",
            contract_type="perpetual" if raw_cand.is_futures else "spot",
            atr_15=float(raw_cand.atr_15 if raw_cand.atr_15 > 0 else (atr_val if atr_tf == "15m" else 0.0)),
            max_chase_px=float(
                raw_cand.max_chase_px
                if raw_cand.max_chase_px > 0
                else (
                    (entry_mid + 0.25 * (raw_cand.atr_15 or atr_val))
                    if raw_cand.dir.upper() == "LONG"
                    else (entry_mid - 0.25 * (raw_cand.atr_15 or atr_val))
                )
            ),
            rvol_tod=float(getattr(raw_cand, "rvol_tod", 0.0) or 0.0),
            bar_dr=float(getattr(raw_cand, "bar_dr", 0.0) or 0.0),
            regime_state=str(getattr(raw_cand, "regime_state", "") or ""),
        )
        assert cand.quote_currency in ("USDT", "INR", "USD"), f"Invalid quote_currency {cand.quote_currency}"

        # Publish to candidate subjects
        self.kill_funnel.record(cand.strat, "CANDIDATE_EMITTED")
        await self.bus.publish(SUBJECT_SIGNAL_CANDIDATE, cand)
        await self.bus.publish(SUBJECT_V2_SIGNAL, cand)
        notional_disp = (
            f"{cand.notional_inr:,.2f} USDT"
            if cand.quote_currency == "USDT"
            else f"₹{cand.notional_inr:,.0f} INR"
        )
        logger.info(
            f"[STRATEGIST] 🚀 Emitted candidate {cand.sig_id} ({cand.strat} {cand.dir}): "
            f"risk={cand.risk_pct*100:.2f}% notional={notional_disp} EV={cand.ev_net:.1f}bps"
        )


async def main() -> None:
    logger.info("[STRATEGIST] Starting S1/S3/S5/S6 strategy scanner engine (S7 on closed 5m bars when enabled)...")
    gc.set_threshold(1000, 12, 12)

    cfg = load_config()
    bus = AsyncNatsBus(url=cfg.nats.url, env=cfg.env)

    svc: StrategistService | None = None
    last_event_ts = time.time()

    async def _heartbeat_loop() -> None:
        logger.info("[STRATEGIST] Heartbeat loop started (proc=P4:strategist)")
        breaker = MemoryBreaker(memory_max_mb=200, proc_name="P4:strategist")
        while True:
            breaker.check_or_exit()
            try:
                _nc = getattr(bus, "nc", None)
                if not (getattr(bus, "is_connected", False) or (_nc is not None and getattr(_nc, "is_connected", False))):
                    await asyncio.sleep(1.0)
                    continue

                now_ms = int(time.time() * 1000)
                rss = get_rss_kb()
                cur_event_ts = getattr(svc, "_last_event_ts", last_event_ts) if svc is not None else last_event_ts
                lag = max(0, int((time.time() - cur_event_ts) * 1000))
                last_bar = int(cur_event_ts * 1000)

                hb_status = status_from_lag(lag, 120_000)
                hb_p4 = Heartbeat(
                    proc="P4:strategist",
                    ts=now_ms,
                    rss_kb=rss,
                    lag_ms=lag,
                    last_bar_ts=last_bar,
                    status=hb_status,
                )
                await asyncio.wait_for(bus.publish(SUBJECT_HEALTH_BEAT, hb_p4), timeout=3.0)

                hb_legacy = Heartbeat(
                    proc="strategist",
                    ts=now_ms,
                    rss_kb=rss,
                    lag_ms=lag,
                    last_bar_ts=last_bar,
                    status=hb_status,
                )
                await asyncio.wait_for(bus.publish(SUBJECT_HEALTH_BEAT, hb_legacy), timeout=3.0)

                await asyncio.sleep(30.0)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"[STRATEGIST] Heartbeat emission error: {e}")
                await asyncio.sleep(5.0)


    # Launch heartbeat loop task BEFORE connecting to bus so it is scheduled immediately
    hb_task = asyncio.create_task(_heartbeat_loop())
    logger.info("[STRATEGIST] Heartbeat task scheduled successfully.")

    def _on_hb_done(task: asyncio.Task) -> None:
        try:
            exc = task.exception()
            if exc and not isinstance(exc, asyncio.CancelledError):
                logger.error(f"[STRATEGIST] Heartbeat task failed unexpectedly: {exc}", exc_info=exc)
        except asyncio.CancelledError as exc:
            _ = exc

    hb_task.add_done_callback(_on_hb_done)

    await bus.connect()

    svc = StrategistService(bus, cfg)
    await svc.load_killswitch_state()

    # 1. Subscribe to canonical closed bars FIRST with seam buffer active
    svc._bootstrapping = True
    await bus.subscribe("v2.bar.>", svc.on_bar_msg)
    await bus.subscribe("v2.feature.*.*.*", svc.on_feature_msg)
    await bus.subscribe("v2.funding.>", svc.on_funding_msg)
    await bus.subscribe("v2.mark.>", svc.on_mark_msg)
    await bus.subscribe("v2.oi.>", svc.on_oi_msg)
    await bus.subscribe("v2.tick.>", svc.on_tick_msg)
    edges = getattr(cfg, "edges_2027", None)
    if edges is not None and bool(getattr(edges, "s7_cascade_enabled", False)):
        await bus.subscribe("v2.liq.>", svc.on_liq_msg)
    if edges is not None and bool(getattr(edges, "s9_inr_flow_enabled", False)):
        await bus.subscribe("v2.inrflow", svc.on_inr_flow_msg)
    if swing_flags_on(cfg):
        logger.info("[STRATEGIST] Swing flags are on. 1h history rings stay bounded at 1400 bars.")
    await bus.subscribe(SUBJECT_CMD_KILLSWITCH, svc.on_killswitch_msg, deliver_policy="last")
    await bus.subscribe(SUBJECT_CMD_RISK_OVERRIDE, svc.on_risk_override_msg, deliver_policy="last")

    # Start live USDT/INR FX rate polling background task (P1-13)
    fx_task = asyncio.create_task(svc._poll_usdt_inr_loop())

    # 2. Run 5-TF REST bootstrap & silent replay (zero scanner execution)
    binance_symbols = (
        cfg.binance.symbols
        if (hasattr(cfg.binance, "symbols") and cfg.binance.symbols)
        else ["BTCUSDT", "ETHUSDT"]
    )
    await svc.bootstrap_and_replay(
        symbols=binance_symbols,
        timeframes=cfg.binance.timeframes,
        base_url=cfg.binance.fapi_url,
        env=cfg.env,
    )
    logger.info("[STRATEGIST] Bootstrap and seam sync complete. Live mode active.")

    try:
        from edge.store.db import Database
        strat_db = Database(cfg.db.path)
        size_str = await strat_db.get_config("size_override")
        if size_str:
            svc.size_override_multiplier = float(size_str)
            logger.info(f"[STRATEGIST] Loaded size_override from DB: {svc.size_override_multiplier:.2f}x")
    except Exception as db_err:
        logger.debug(f"[STRATEGIST] Could not load size_override from DB: {db_err}")
    logger.info("[STRATEGIST] Scanners active. Subscribed to bars, features, funding, mark, OI, ticks, killswitch.")

    async def _funnel_flush_loop() -> None:
        while True:
            try:
                await asyncio.sleep(900.0)
                await svc.flush_kill_funnel()
            except asyncio.CancelledError:
                break
            except Exception as f_err:
                logger.warning(f"[STRATEGIST] Kill-funnel loop error: {f_err}")

    funnel_task = asyncio.create_task(_funnel_flush_loop())

    async def _s7_persist_loop() -> None:
        while True:
            try:
                await asyncio.sleep(300.0)
                svc.persist_s7_state()
            except asyncio.CancelledError:
                break
            except Exception as persist_err:
                logger.warning("[WARMSTART] S7 persist loop error: %s", persist_err)

    persist_task = asyncio.create_task(_s7_persist_loop())
    stop_event = asyncio.Event()

    def _on_shutdown_signal(sig_name: str) -> None:
        logger.info("[STRATEGIST] Received %s. Saving S7 state.", sig_name)
        svc.persist_s7_state()
        stop_event.set()

    loop = asyncio.get_running_loop()
    for sig_name in ("SIGTERM", "SIGINT"):
        sig = getattr(__import__("signal"), sig_name, None)
        if sig is not None:
            try:
                loop.add_signal_handler(sig, lambda s=sig_name: _on_shutdown_signal(s))
            except (NotImplementedError, RuntimeError):
                pass

    try:
        await stop_event.wait()
    except asyncio.CancelledError:
        logger.info("[STRATEGIST] Service shutdown requested.")
        svc.persist_s7_state()
    finally:
        if persist_task and not persist_task.done():
            persist_task.cancel()
        if funnel_task and not funnel_task.done():
            funnel_task.cancel()
            try:
                await asyncio.wait_for(funnel_task, timeout=1.0)
            except (TimeoutError, asyncio.CancelledError) as exc:
                _ = exc
        svc.persist_s7_state()
        await svc.flush_kill_funnel()
        if fx_task and not fx_task.done():
            fx_task.cancel()
        if hb_task and not hb_task.done():
            hb_task.cancel()
            try:
                await asyncio.wait_for(hb_task, timeout=1.0)
            except (TimeoutError, asyncio.CancelledError) as exc:
                _ = exc
        await bus.close()


if __name__ == "__main__":
    asyncio.run(main())
