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
import json
import math
import sqlite3
import time
from collections import deque
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np

try:
    import uvloop
    uvloop.install()
except (ImportError, RuntimeError, AttributeError) as exc:
    _ = exc  # Fallback to standard asyncio on Windows

from edge.bus.nats_client import AsyncNatsBus
from edge.bus.schemas import (
    Bar,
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
    TrackerEvent,
    VetoDecision,
    decode,
)
from edge.bus.subjects import (
    SUBJECT_CMD_KILLSWITCH,
    SUBJECT_HEALTH_BEAT,
    SUBJECT_KILL_FUNNEL,
    SUBJECT_NEWS_EVENT,
    SUBJECT_SIGNAL_CANDIDATE,
    SUBJECT_TRACKER_EVENT,
    SUBJECT_V2_SIGNAL,
    SUBJECT_V2_VETO,
    SUBJECT_VETO_DECISION,
)
from edge.common.instruments import InstrumentRegistry
from edge.common.logger import MemoryBreaker, get_rss_kb, setup_logger
from edge.common.logger import log_decode_error
from edge.config import load_config
from edge.features.funding_z import canonical_funding_z, funding_bucket
from edge.features.indicators import robust_zscore
from edge.health.watchdog import normalize_proc_name
from edge.news.harvester import NewsIntensityTracker
from edge.news.macro_calendar import MacroCalendar
from edge.veto.shadow_outcomes import ShadowOutcomeTracker
from edge.risk.pnl_ledger import PnLLedger
from edge.store.db import KillFunnelTracker, get_db_connection
from edge.features.sniper_edges import BTCLeadLagState
from edge.veto.gates import GateContext, VetoEngine
from edge.veto.ledger import VetoLedger
from edge.veto.risk_caps import EWMABetaTracker, OpenPositionRisk

logger = setup_logger("edge.veto")
_UNSET: Any = object()


def _norm_sym(sym: str, venue: str | None = None) -> str:
    return InstrumentRegistry.to_canonical(sym, venue=venue).lower()


def _extract_base_asset(pair: str) -> str:
    """Extract clean base asset e.g. 'BTC' from 'B-BTC_USDT', 'BTCUSDT', or 'BTC/INR'."""
    s = pair.upper().replace("B-", "").replace("/", "").replace("_", "").replace(":", "")
    for quote in ("USDT", "INR", "USD", "BTC", "ETH"):
        while s.endswith(quote) and len(s) > len(quote):
            s = s[:-len(quote)]
    return s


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

        # Multi-venue live market cache: keyed by (venue, norm) and norm fallback (P1-10)
        self._last_tick_ts: dict[Any, float] = {}
        self._latest_price: dict[Any, float] = {}
        self._latest_funding_ann: dict[Any, float] = {}
        self._latest_funding_rate: dict[Any, float] = {}
        self._funding_history: dict[str, deque[float]] = {}
        self._last_funding_sample_ts: dict[str, float] = {}
        self.kill_funnel = KillFunnelTracker()
        self._latest_basis_bps: dict[Any, float] = {}
        self._latest_spread_bps: dict[Any, float] = {}
        self._latest_depth_mult: dict[Any, float] = {}
        self._latest_depth_notional: dict[Any, float] = {}
        self._basis_history: dict[Any, deque[float]] = {}
        self._last_basis_sample_ts: dict[tuple[str, str], float] = {}
        self._latest_features: dict[tuple[str, str], FeatureEvent] = {}
        self._rvol_history: dict[tuple[str, str], deque[float]] = {}
        self._processed_sig_ids: deque[str] = deque(maxlen=500)
        self._processed_sig_set: set[str] = set()
        self._latest_oi: dict[str, float] = {}
        self._oi_history: dict[str, deque[tuple[float, float]]] = {}  # norm -> deque[(ts_s, oi)]
        self._latest_cascade_intensity: dict[str, tuple[float, float] | float] = {}
        self._adverse_news_assets: dict[str, float] = {}  # asset -> clearance_ts (P1-12)
        self._has_adverse_news: bool = False
        self._news_clearance_ts: float = 0.0
        self._macro_blackout_until: float = 0.0
        self._macro_cal: MacroCalendar = MacroCalendar([])
        self._shadow_tracker: ShadowOutcomeTracker | None = None
        self._news_tracker = NewsIntensityTracker()
        self._btc_prices: deque[tuple[float, float]] = deque(maxlen=240)
        self._last_btc_sample_ts: float = 0.0
        self._last_beta_sample_ts: dict[str, float] = {}

        # Health & killswitch tracking
        self._agent_heartbeats: dict[str, float] = {}  # proc -> last_beat_ts_s
        self._start_time: float = time.time()
        self._kill_switch_active: bool = False
        self.paused: bool = False
        self._beta_tracker = EWMABetaTracker()
        _s13_cfg = getattr(self.engine.config, 'sniper_v13', None)
        self._btc_lead_lag = BTCLeadLagState(
            cooldown_s=float(getattr(_s13_cfg, 'btc_reclaim_cooldown_s', 900) or 900),
            breadth_return_15m_pct=float(getattr(_s13_cfg, 'breadth_return_15m_pct', 0.0035) or 0.0035),
        )

        self._last_event_ts: float = time.time()
        if not getattr(self.engine.config.veto, "news_guard_enabled", True):
            logger.warning("[VETO] News Guard is DISABLED (A/B Test).")
        else:
            logger.info("[VETO] News Guard is ENABLED.")

    async def on_kill_funnel_msg(self, raw_bytes: bytes) -> None:
        """Ingest remote kill-funnel telemetry batches from Core node (Strategist)."""
        try:
            payload = json.loads(raw_bytes.decode("utf-8"))
            items = payload.get("counts", []) if isinstance(payload, dict) else []
            for item in items:
                if not isinstance(item, dict):
                    continue
                date_utc = str(item.get("date_utc") or "")
                strat = str(item.get("strategy") or "UNKNOWN")
                stage = str(item.get("gate_or_stage") or "UNKNOWN")
                cnt = int(item.get("count") or 0)
                if cnt > 0:
                    key = (
                        date_utc or time.strftime("%Y-%m-%d", time.gmtime()),
                        strat,
                        stage,
                    )
                    self.kill_funnel._counts[key] = self.kill_funnel._counts.get(key, 0) + cnt
        except Exception as exc:
            logger.warning(f"[VETO] Failed to ingest remote kill-funnel batch: {exc}")

    async def flush_kill_funnel(self) -> int:
        """Flush buffered kill-funnel counts to SQLite kill_funnel table."""
        db_path = getattr(self.ledger, "db_path", None)
        if not isinstance(db_path, (str, Path)):
            return 0
        p = Path(db_path)
        if not p.parent.exists():
            return 0
        try:
            return await self.kill_funnel.flush(p)
        except Exception as exc:
            logger.warning(f"[VETO] Kill-funnel flush error: {exc}")
            return 0

    async def _query_db_risk_metrics_async(self, pair: str, cand_dir: str) -> tuple[int, int, bool, float]:
        """Async non-blocking SQLite query for active positions and risk limits (P0-6)."""
        db_path = getattr(self.ledger, "db_path", None)
        if db_path is None or not isinstance(db_path, (str, Path)):
            return 0, 0, False, 0.0

        p = Path(db_path)
        if not p.exists():
            logger.error(f"[VETO] Database file does not exist: {p}. Failing closed.")
            return 99, 999, True, 1.0

        open_positions = 0
        signals_this_week = 0
        opposite_position_exists = False
        cluster_aggregate_risk = 0.0
        try:
            async with get_db_connection(str(p)) as conn:
                async with conn.execute(
                    "SELECT count(*) FROM signals WHERE state IN ('ACTIVE', 'PENDING', 'TP1_HIT', 'TP2_HIT');"
                ) as cur:
                    row = await cur.fetchone()
                    if row:
                        open_positions = int(row[0])

                now_ms = int(time.time() * 1000)
                week_ago_ms = now_ms - (7 * 86400 * 1000)
                async with conn.execute("SELECT count(*) FROM signals WHERE created_at >= ?;", (week_ago_ms,)) as cur:
                    row = await cur.fetchone()
                    if row:
                        signals_this_week = int(row[0])

                opp_dir = "SHORT" if cand_dir.upper() == "LONG" else "LONG"
                norm = _norm_sym(pair)
                async with conn.execute(
                    "SELECT count(*) FROM signals WHERE (pair = ? OR replace(replace(replace(pair, '/', ''), ':', '_'), '-', '_') = ?) "
                    "AND dir = ? AND state IN ('ACTIVE', 'PENDING', 'TP1_HIT', 'TP2_HIT');",
                    (pair, norm, opp_dir),
                ) as cur:
                    row = await cur.fetchone()
                    if row and int(row[0]) > 0:
                        opposite_position_exists = True

                async with conn.execute(
                    "SELECT coalesce(sum(approved_risk_pct), 0.0) FROM signals WHERE state IN ('ACTIVE', 'PENDING', 'TP1_HIT', 'TP2_HIT');"
                ) as cur:
                    row = await cur.fetchone()
                    if row:
                        cluster_aggregate_risk = float(row[0])

            return open_positions, signals_this_week, opposite_position_exists, cluster_aggregate_risk
        except Exception as e:
            logger.error(f"[VETO] Async DB risk metrics query error: {e}. Failing closed.")
            return 99, 999, True, 1.0

    def _query_db_risk_metrics(self, pair: str, cand_dir: str) -> tuple[int, int, bool, float]:
        """Query live SQLite database for active positions and risk limits (P1-4)."""
        db_path = getattr(self.ledger, "db_path", None)
        if db_path is None or not isinstance(db_path, (str, Path)):
            # Mocked ledger without real db_path in targeted unit tests
            return 0, 0, False, 0.0

        p = Path(db_path)
        if not p.exists():
            logger.error(f"[VETO] Database file does not exist: {p}. Failing closed.")
            return 99, 999, True, 1.0

        open_positions = 0
        signals_this_week = 0
        opposite_position_exists = False
        cluster_aggregate_risk = 0.0
        conn = None
        try:
            conn = sqlite3.connect(str(p), timeout=5.0)
            conn.execute("PRAGMA busy_timeout=5000;")
            conn.execute("PRAGMA cache_size = -8000;")
            conn.execute("PRAGMA mmap_size=0;")
            # 1. Open positions (ACTIVE / PENDING / TP1_HIT / TP2_HIT)
            cur = conn.execute("SELECT count(*) FROM signals WHERE state IN ('ACTIVE', 'PENDING', 'TP1_HIT', 'TP2_HIT');")
            row = cur.fetchone()
            if row:
                open_positions = int(row[0])

            # 2. Signals this week (last 7 days)
            now_ms = int(time.time() * 1000)
            week_ago_ms = now_ms - (7 * 86400 * 1000)
            cur = conn.execute("SELECT count(*) FROM signals WHERE created_at >= ?;", (week_ago_ms,))
            row = cur.fetchone()
            if row:
                signals_this_week = int(row[0])

            # 3. Opposite position exists
            opp_dir = "SHORT" if cand_dir.upper() == "LONG" else "LONG"
            norm = _norm_sym(pair)
            cur = conn.execute(
                "SELECT count(*) FROM signals WHERE (pair = ? OR replace(replace(replace(pair, '/', ''), ':', '_'), '-', '_') = ?) "
                "AND dir = ? AND state IN ('ACTIVE', 'PENDING', 'TP1_HIT', 'TP2_HIT');",
                (pair, norm, opp_dir),
            )
            row = cur.fetchone()
            if row and int(row[0]) > 0:
                opposite_position_exists = True

            # 4. Cluster aggregate risk pct
            cur = conn.execute(
                "SELECT coalesce(sum(approved_risk_pct), 0.0) FROM signals WHERE state IN ('ACTIVE', 'PENDING', 'TP1_HIT', 'TP2_HIT');"
            )
            row = cur.fetchone()
            if row:
                cluster_aggregate_risk = float(row[0])
            return open_positions, signals_this_week, opposite_position_exists, cluster_aggregate_risk
        except Exception as e:
            logger.error(f"[VETO] DB risk metrics query error: {e}. Failing closed.")
            return 99, 999, True, 1.0
        finally:
            if conn:
                conn.close()

    async def _query_open_position_risks(self) -> list[OpenPositionRisk] | None:
        """Query open ACTIVE/PENDING positions asynchronously for Phase 2 cluster & net BTC-beta caps.

        Returns None (fail-closed) when a configured DB file is missing or query fails.
        """
        db_path = getattr(self.ledger, "db_path", None)
        if db_path is None or not isinstance(db_path, (str, Path)):
            return []
        p = Path(db_path)
        if not p.exists():
            logger.error(f"[VETO] Database file does not exist for open position risks: {p}. Failing closed.")
            return None
        try:
            risk_cfg = getattr(self.engine.config, "risk", None)
            base_r = float(getattr(risk_cfg, "base_risk_pct", None) or getattr(risk_cfg, "default_risk_pct", 0.005) or 0.005)
            async with get_db_connection(str(p)) as conn:
                async with conn.execute(
                    "SELECT pair, dir, coalesce(approved_risk_pct, ?) FROM signals WHERE state IN ('ACTIVE', 'PENDING', 'TP1_HIT', 'TP2_HIT');",
                    (base_r,),
                ) as cur:
                    rows = await cur.fetchall()
            return [
                OpenPositionRisk(pair=str(r[0]), direction=str(r[1]).upper(), risk_pct=float(r[2] or base_r))
                for r in rows
            ]
        except Exception as exc:
            logger.error(f"[VETO] Open position risks async query error: {exc}. Failing closed.")
            return None

    def _query_open_position_risks_sync(self) -> list[OpenPositionRisk] | None:
        """Synchronous fallback strictly for legacy sync unit tests calling _build_context directly."""
        db_path = getattr(self.ledger, "db_path", None)
        if db_path is None or not isinstance(db_path, (str, Path)):
            return []
        p = Path(db_path)
        if not p.exists():
            logger.error(f"[VETO] Database file does not exist for open position risks: {p}. Failing closed.")
            return None
        conn = None
        try:
            conn = sqlite3.connect(str(p), timeout=5.0)
            conn.execute("PRAGMA busy_timeout=5000;")
            conn.execute("PRAGMA cache_size = -8000;")
            conn.execute("PRAGMA mmap_size=0;")
            risk_cfg = getattr(self.engine.config, "risk", None)
            base_r = float(getattr(risk_cfg, "base_risk_pct", None) or getattr(risk_cfg, "default_risk_pct", 0.005) or 0.005)
            cur = conn.execute(
                "SELECT pair, dir, coalesce(approved_risk_pct, ?) FROM signals WHERE state IN ('ACTIVE', 'PENDING', 'TP1_HIT', 'TP2_HIT');",
                (base_r,),
            )
            return [
                OpenPositionRisk(pair=str(r[0]), direction=str(r[1]).upper(), risk_pct=float(r[2] or base_r))
                for r in cur.fetchall()
            ]
        except Exception as exc:
            logger.error(f"[VETO] Open position risks query error: {exc}. Failing closed.")
            return None
        finally:
            if conn:
                conn.close()

    def _record_btc_price(self, ts: float, price: float) -> None:
        """Sample BTC price at most once per minute into a 240-entry (4h) deque (H5)."""
        if not (math.isfinite(price) and price > 0.0):
            return
        if not self._btc_prices or (ts - self._last_btc_sample_ts) >= 60.0:
            self._btc_prices.append((ts, price))
            self._last_btc_sample_ts = ts
        else:
            self._btc_prices[-1] = (self._last_btc_sample_ts, price)

    async def load_killswitch_state(self) -> None:
        """Load persistent killswitch state from SQLite config table on startup (P1-16, C7/H4 fail-closed)."""
        _dbp = getattr(self.ledger, "db_path", "/var/lib/edge/edge.db")
        if _dbp is None or not isinstance(_dbp, (str, Path)):
            return

        p = Path(_dbp)
        if not p.exists():
            self._kill_switch_active = True
            self.paused = True
            logger.critical(f"[VETO] 🛑 Database file does not exist on startup: {p}. Failing closed (paused).")
            return

        try:
            from edge.store.db import get_db_connection
            async with get_db_connection(str(p)) as conn:
                await conn.execute("CREATE TABLE IF NOT EXISTS config (k TEXT PRIMARY KEY, v TEXT NOT NULL, updated_at INTEGER);")
                async with conn.execute("SELECT v FROM config WHERE k = 'killswitch';") as cur:
                    row = await cur.fetchone()
                    if row and str(row[0]) == "1":
                        self._kill_switch_active = True
                        self.paused = True
                        logger.critical("[VETO] 🛑 Restored active KILLSWITCH from SQLite config on startup.")
                    else:
                        logger.info("[VETO] Killswitch state loaded from DB: NORMAL.")
        except Exception as e:
            self._kill_switch_active = True
            self.paused = True
            logger.critical(f"[VETO] 🛑 Failed to read killswitch from DB on startup, failing closed (paused): {e}")

    async def on_bar_msg(self, raw_bytes: bytes) -> None:
        self._last_event_ts = time.time()
        try:
            bar = decode(raw_bytes, Bar)
            if (
                (bar.venue or "").strip().lower() == "binance"
                and bar.timeframe in ("1m", "15m")
                and getattr(bar, "is_closed", True)
            ):
                self._btc_lead_lag.on_bar(
                    symbol=bar.symbol,
                    timeframe=bar.timeframe,
                    close=bar.close,
                    volume=bar.volume,
                    taker_buy_vol=getattr(bar, "taker_buy_vol", 0.0) or 0.0,
                    high=bar.high,
                    low=bar.low,
                    close_ts=bar.close_ts,
                    is_closed=bar.is_closed,
                )
        except Exception as exc:
            logger.warning(f"[VETO] Bar decode error: {exc}")

    async def on_tick_msg(self, raw_bytes: bytes) -> None:
        try:
            tick = decode(raw_bytes, Tick)
            if not (math.isfinite(tick.price) and tick.price > 0.0):
                return
            venue = tick.venue.lower()
            norm = _norm_sym(tick.symbol, venue=venue)
            now = time.time()
            evt_ts = (tick.ts / 1000.0) if tick.ts > 0 else now
            self._last_tick_ts[(venue, norm)] = evt_ts
            self._last_tick_ts[norm] = evt_ts
            self._latest_price[(venue, norm)] = tick.price
            self._latest_price[norm] = tick.price
            if "btc" in norm:
                self._record_btc_price(evt_ts, tick.price)
            self._last_event_ts = now
        except Exception as e:
            log_decode_error(logger, f"[VETO] Tick decode error: {e}")

    async def on_depth_msg(self, raw_bytes: bytes) -> None:
        try:
            depth_evt: DepthEvent | None = None
            try:
                depth_evt = decode(raw_bytes, DepthEvent)
            except Exception:
                depth_evt = None

            if depth_evt is not None:
                venue = depth_evt.venue.lower()
                norm = _norm_sym(depth_evt.sym, venue=venue)
                sp = float(depth_evt.spread_bps)
                dn = float(depth_evt.depth_05pct_notional)
                self._latest_spread_bps[(venue, norm)] = sp
                self._latest_depth_notional[(venue, norm)] = dn
                self._latest_depth_mult[(venue, norm)] = dn
                self._last_event_ts = time.time()
                return

            data = json.loads(raw_bytes.decode("utf-8")) if raw_bytes.startswith(b"{") else {}
            sym = data.get("symbol") or data.get("s") or data.get("sym")
            has_explicit_venue = "venue" in data
            venue = str(data.get("venue", "coindcx")).lower()
            if sym:
                norm = _norm_sym(sym, venue=venue)
                if "spread_bps" in data:
                    sp = float(data["spread_bps"])
                    self._latest_spread_bps[(venue, norm)] = sp
                    if not has_explicit_venue:
                        self._latest_spread_bps[norm] = sp
                elif "best_bid" in data and "best_ask" in data:
                    bid = float(data["best_bid"])
                    ask = float(data["best_ask"])
                    mid = (bid + ask) / 2.0
                    if mid > 0:
                        sp = round(((ask - bid) / mid) * 10000.0, 2)
                        self._latest_spread_bps[(venue, norm)] = sp
                        if not has_explicit_venue:
                            self._latest_spread_bps[norm] = sp

                if "depth_05pct_notional" in data:
                    dn = float(data["depth_05pct_notional"])
                    self._latest_depth_notional[(venue, norm)] = dn
                    self._latest_depth_mult[(venue, norm)] = dn
                    if not has_explicit_venue:
                        self._latest_depth_notional[norm] = dn
                        self._latest_depth_mult[norm] = dn
                elif "depth_mult_05pct" in data:
                    dm = float(data["depth_mult_05pct"])
                    self._latest_depth_mult[(venue, norm)] = dm
                    if not has_explicit_venue:
                        self._latest_depth_mult[norm] = dm
                elif "depth_mult" in data:
                    dm = float(data["depth_mult"])
                    self._latest_depth_mult[(venue, norm)] = dm
                    if not has_explicit_venue:
                        self._latest_depth_mult[norm] = dm
                self._last_event_ts = time.time()
        except Exception as e:
            log_decode_error(logger, f"[VETO] Depth decode error: {e}")

    async def on_liq_msg(self, raw_bytes: bytes) -> None:
        try:
            liq = decode(raw_bytes, LiquidationEvent)
            norm = _norm_sym(liq.symbol)
            now = time.time()
            self._latest_cascade_intensity[norm] = (now, float(liq.cascade_intensity))
            self._last_event_ts = now
        except Exception as e:
            log_decode_error(logger, f"[VETO] Liquidation decode error: {e}")

    async def on_tracker_event_msg(self, raw_bytes: bytes) -> None:
        """Feed closed/SL/TP1 tracker outcomes into BudgetController for SL cooldown & 24h directional lock."""
        try:
            evt = decode(raw_bytes, TrackerEvent)
            state_u = str(getattr(evt, "state", "") or "").upper()
            if state_u in ("SL_HIT", "TP1_HIT", "CLOSED"):
                raw_ts = float(getattr(evt, "ts", 0) or 0)
                ts_s = (raw_ts / 1000.0) if raw_ts > 1_000_000_000_000 else (raw_ts if raw_ts > 0 else time.time())
                self.engine.budget_controller.record_outcome(
                    pair=evt.symbol,
                    direction=evt.dir,
                    outcome=state_u,
                    ts_s=ts_s,
                )
                self._last_event_ts = time.time()
        except Exception as e:
            log_decode_error(logger, f"[VETO] TrackerEvent decode error: {e}")

    async def on_oi_msg(self, raw_bytes: bytes) -> None:
        try:
            oi = decode(raw_bytes, OpenInterestEvent)
            norm = _norm_sym(oi.symbol)
            now = time.time()
            evt_ts = (oi.ts / 1000.0) if getattr(oi, "ts", 0) > 0 else now
            self._latest_oi[norm] = oi.open_interest
            if norm not in self._oi_history:
                self._oi_history[norm] = deque(maxlen=300)
            q_oi = self._oi_history[norm]
            q_oi.append((evt_ts, oi.open_interest))
            cutoff = evt_ts - 7200.0
            while q_oi and q_oi[0][0] < cutoff:
                q_oi.popleft()
            self._last_event_ts = now
        except Exception as e:
            log_decode_error(logger, f"[VETO] OI decode error: {e}")

    async def on_funding_msg(self, raw_bytes: bytes) -> None:
        try:
            fund = decode(raw_bytes, FundingEvent)
            venue = fund.venue.lower()
            norm = _norm_sym(fund.symbol, venue=venue)
            now = time.time()
            self._latest_funding_ann[(venue, norm)] = fund.funding_rate_ann
            self._latest_funding_ann[norm] = fund.funding_rate_ann
            self._latest_funding_rate[(venue, norm)] = float(fund.funding_rate)
            self._latest_funding_rate[norm] = float(fund.funding_rate)
            if norm not in self._funding_history:
                self._funding_history[norm] = deque(maxlen=1440)  # 24h; legacy z still uses the last 500
            last_sample = self._last_funding_sample_ts.get(norm, 0.0)
            if (now - last_sample >= 60.0) or len(self._funding_history[norm]) == 0:
                self._funding_history[norm].append(float(fund.funding_rate))
                self._last_funding_sample_ts[norm] = now
            self._last_event_ts = now
        except Exception as e:
            log_decode_error(logger, f"[VETO] Funding decode error: {e}")

    async def on_mark_msg(self, raw_bytes: bytes) -> None:
        try:
            mark = decode(raw_bytes, MarkPriceEvent)
            venue = mark.venue.lower()
            norm = _norm_sym(mark.symbol, venue=venue)
            now = time.time()
            self._latest_basis_bps[(venue, norm)] = mark.basis_bps
            self._latest_basis_bps[norm] = mark.basis_bps
            if (venue, norm) not in self._basis_history:
                self._basis_history[(venue, norm)] = deque(maxlen=500)
            last_sample = self._last_basis_sample_ts.get((venue, norm), 0.0)
            if (now - last_sample >= 60.0) or len(self._basis_history[(venue, norm)]) == 0:
                self._basis_history[(venue, norm)].append(mark.basis_bps)
                self._last_basis_sample_ts[(venue, norm)] = now
            btc_px = self._latest_price.get(("binance", "btc_usdt"), self._latest_price.get("btc_usdt"))
            last_beta_ts = self._last_beta_sample_ts.get(norm, 0.0)
            if (now - last_beta_ts) >= 3600.0:
                self._beta_tracker.update(norm, mark.mark_price, btc_px)
                self._last_beta_sample_ts[norm] = now
            if "btc" in norm:
                self._record_btc_price(now, mark.mark_price)
            if self._shadow_tracker is not None:
                self._shadow_tracker.on_price(norm, float(mark.mark_price), now)
            self._last_event_ts = now
        except Exception as e:
            log_decode_error(logger, f"[VETO] Mark decode error: {e}")

    async def on_feature_msg(self, raw_bytes: bytes) -> None:
        try:
            feat = decode(raw_bytes, FeatureEvent)
            norm = _norm_sym(feat.symbol, venue=feat.venue)
            tf = feat.timeframe
            self._latest_features[(norm, tf)] = feat
            if tf == "1h" and math.isfinite(feat.close) and feat.close > 0.0:
                btc_1h = self._latest_features.get(("btc_usdt", "1h"))
                btc_px = btc_1h.close if btc_1h and btc_1h.close > 0.0 else self._latest_price.get(("binance", "btc_usdt"))
                self._beta_tracker.update(norm, feat.close, btc_px)
                self._last_beta_sample_ts[norm] = time.time()
            # Maintain rolling RVOL history per (norm_sym, timeframe)
            key = (norm, tf)
            if key not in self._rvol_history:
                self._rvol_history[key] = deque(maxlen=200)
            self._rvol_history[key].append(float(feat.rvol_20))
            self._last_event_ts = time.time()
        except Exception as e:
            log_decode_error(logger, f"[VETO] Feature decode error: {e}")

    async def on_news_msg(self, raw_bytes: bytes) -> None:
        try:
            news = decode(raw_bytes, NewsEvent)
            now = time.time()
            self._news_tracker.record_event(news, now_s=now)
            asset = str(getattr(news, "asset", "GLOBAL")).upper()
            if news.impact == "structural_adverse" or news.pol <= -0.60:
                self._has_adverse_news = True
                self._news_clearance_ts = now + (news.ttl_min * 60.0)
                self._adverse_news_assets[asset] = now + (news.ttl_min * 60.0)
                logger.warning(f"[VETO] Structural adverse news received for {asset}: {news.title}")
            # P1-12: Arm macro blackout ONLY for macro-impact class items (not single-asset news)
            if news.impact in ("macro_blackout", "macro_impact", "macro"):
                ttl_s = (news.ttl_min * 60.0) if news.ttl_min > 0 else 1200.0
                self._macro_blackout_until = now + ttl_s
                logger.warning(f"[VETO] Macro blackout armed until +{ttl_s:.0f}s: {news.title}")
            self._last_event_ts = now
        except Exception as e:
            log_decode_error(logger, f"[VETO] News decode error: {e}")

    async def on_heartbeat_msg(self, raw_bytes: bytes) -> None:
        try:
            beat = decode(raw_bytes, Heartbeat)
            self._agent_heartbeats[normalize_proc_name(beat.proc)] = time.time()
        except Exception as e:
            log_decode_error(logger, f"[VETO] Heartbeat decode error: {e}")

    async def on_killswitch_msg(self, raw_bytes: bytes) -> None:
        try:
            kill = decode(raw_bytes, Kill)
            action = getattr(kill, "action", "").upper()
            is_halt = kill.state or (action in ("HALT", "KILL", "PAUSE"))
            if is_halt:
                self._kill_switch_active = True
                self.paused = True
                logger.critical(f"[VETO] 🛑 Emergency killswitch activated: {kill.reason}")
            else:
                # Do not auto-resume on unrecognized Kill actions when state=False (C7/H4)
                if action and action not in ("RESUME", "UNPAUSE", "START", "NORMAL", "CLEAR"):
                    logger.warning(
                        f"[VETO] Ignored unrecognized Kill action '{action}' with state=False. Not resuming."
                    )
                    return
                self._kill_switch_active = False
                self.paused = False
                logger.info("[VETO] ▶️ Killswitch deactivated (RESUME). Resuming normal operations.")

            try:
                from edge.store.db import get_db_connection
                _dbp = getattr(self.ledger, "db_path", "/var/lib/edge/edge.db")
                if _dbp and Path(_dbp).parent.exists():
                    async with get_db_connection(_dbp) as conn:
                        now_ms = int(time.time() * 1000)
                        val = "1" if is_halt else "0"
                        await conn.execute("CREATE TABLE IF NOT EXISTS config (k TEXT PRIMARY KEY, v TEXT NOT NULL, updated_at INTEGER);")
                        await conn.execute("INSERT OR REPLACE INTO config (k, v, updated_at) VALUES ('killswitch', ?, ?);", (val, now_ms))
                        await conn.commit()
            except Exception as dbe:
                logger.error(f"[VETO] Failed to persist killswitch to DB: {dbe}")
        except Exception as e:
            logger.error(f"[VETO] Killswitch decode error: {e}")

    def _build_context(
        self,
        candidate: Candidate,
        open_position_risks: list[OpenPositionRisk] | None = _UNSET,
        db_risk_metrics: tuple[int, int, bool, float] | None = None,
    ) -> GateContext:
        """Construct real GateContext from live feeds. Strictly fail-closed if data is missing or stale."""
        now = time.time()
        exec_venue = candidate.venue.lower()
        norm = _norm_sym(candidate.pair, venue=exec_venue)
        base = _extract_base_asset(candidate.pair)

        # 1. IST Dead Zone (v1.1 default 02:30 - 06:30 IST) & Weekend UTC trough (Sat-Sun)
        IST = timezone(timedelta(hours=5, minutes=30))
        now_ist = datetime.now(IST)
        now_ist_min = now_ist.hour * 60 + now_ist.minute
        dz_start_str = str(getattr(self.engine.config.veto, "dead_zone_start_ist", "02:30") or "02:30")
        dz_end_str = str(getattr(self.engine.config.veto, "dead_zone_end_ist", "06:30") or "06:30")
        try:
            sh, sm = (int(x) for x in dz_start_str.split(":", 1))
            eh, em = (int(x) for x in dz_end_str.split(":", 1))
            s_min, e_min = sh * 60 + sm, eh * 60 + em
        except ValueError:
            s_min, e_min = 2 * 60 + 30, 6 * 60 + 30
        if s_min <= e_min:
            is_dead_zone = s_min <= now_ist_min < e_min
        else:
            is_dead_zone = now_ist_min >= s_min or now_ist_min < e_min
        is_weekend_utc = datetime.now(UTC).weekday() >= 5

        # 2. v1.1 Asset-Scoped Exponential TTL Decay & Legacy News Guard
        news_guard_enabled = getattr(self.engine.config.veto, "news_guard_enabled", True)
        i_news_val: float | None = None
        if news_guard_enabled:
            is_macro_blackout = (now < self._macro_blackout_until)
            pair_u = candidate.pair.upper()
            adverse_assets = {"GLOBAL", "ALL", base}
            if "USDT" in pair_u or getattr(candidate, "is_futures", False):
                adverse_assets.add("USDT")
            if "USDC" in pair_u:
                adverse_assets.add("USDC")
            adverse_news_active = any(
                now < ts for a, ts in self._adverse_news_assets.items() if a in adverse_assets
            )
            tracker_i = self._news_tracker.intensity(candidate.pair, now_s=now)
            if tracker_i > 0.0:
                i_news_val = tracker_i
            elif not (is_macro_blackout or adverse_news_active):
                i_news_val = 0.0
        else:
            is_macro_blackout = False
            adverse_news_active = False
            i_news_val = 0.0

        # 3. Agent heartbeats check (90s threshold for critical processes, fail closed past startup grace)
        hb_timeout = float(getattr(self.engine.config.veto, "heartbeat_timeout_s", 90.0) or 90.0)
        critical_procs = ["P1:ingest.binance", "P2:ingest.coindcx", "P3:features", "P4:strategist", "P7:veto"]
        dead_agents: list[str] = []
        for p in critical_procs:
            last_beat = self._agent_heartbeats.get(p)
            if last_beat is not None:
                if (now - last_beat) > hb_timeout:
                    dead_agents.append(p)
            elif (now - self._start_time) > hb_timeout:
                dead_agents.append(p)
        agent_heartbeat_dead = len(dead_agents) > 0

        # 4. Open Interest 15m delta Z-score + 15m / 1h percentage change
        oi_delta_15m_z = 0.0
        oi_delta_15m_pct = 0.0
        oi_delta_1h_pct = 0.0
        hist = self._oi_history.get(norm, [])
        if len(hist) >= 2 and (hist[-1][0] - hist[0][0]) >= 300.0:
            cur_oi = hist[-1][1]
            cutoff_15m = now - 900.0
            past_samples = [oi for ts, oi in hist if ts <= cutoff_15m]
            ref_oi = past_samples[-1] if past_samples else hist[0][1]
            if ref_oi > 0:
                oi_delta_15m_pct = round((cur_oi - ref_oi) / ref_oi, 6)
                pct_15m = oi_delta_15m_pct * 100.0
                pct_15m_hist: list[float] = []
                j = 0
                for i in range(len(hist) - 1):
                    ts_i, oi_i = hist[i]
                    while j + 1 < i and hist[j + 1][0] <= ts_i - 900.0:
                        j += 1
                    if ts_i - hist[j][0] >= 300.0 and hist[j][1] > 0:
                        pct_15m_hist.append(((oi_i - hist[j][1]) / hist[j][1]) * 100.0)
                rolling_std = float(np.std(pct_15m_hist)) if len(pct_15m_hist) >= 4 else 0.0
                oi_delta_15m_z = round(pct_15m / max(0.65, rolling_std), 2)
            if (hist[-1][0] - hist[0][0]) >= 1800.0:
                cutoff_1h = now - 3600.0
                past_1h = [oi for ts, oi in hist if ts <= cutoff_1h]
                ref_1h = past_1h[-1] if past_1h else hist[0][1]
                if ref_1h > 0:
                    oi_delta_1h_pct = round((cur_oi - ref_1h) / ref_1h, 6)

        fr_raw = self._latest_funding_rate.get(
            (exec_venue, norm),
            self._latest_funding_rate.get(("binance", norm), self._latest_funding_rate.get(norm)),
        )
        f_hist = self._funding_history.get(norm)
        funding_z = (
            round(float(robust_zscore(fr_raw, np.array(list(f_hist)[-500:], dtype=np.float64), eps=5e-5)), 3)
            if (fr_raw is not None and f_hist is not None and len(f_hist) >= 30)
            else 0.0
        )
        _fz_canon = canonical_funding_z(fr_raw, f_hist)
        if bool(getattr(getattr(self.engine.config, "sniper_v13", None), "ab_funding_z_unify", False)):
            funding_z = _fz_canon
        else:
            _vc = getattr(self.engine.config, "veto", None)
            _pen = float(getattr(_vc, "funding_abs_z_penalty", 2.0))
            _hard = float(getattr(_vc, "funding_abs_z_hard", 3.0))
            _b_old, _b_new = funding_bucket(funding_z, _pen, _hard), funding_bucket(_fz_canon, _pen, _hard)
            if _b_old != _b_new:
                logger.info(
                    f"[FUNDING-Z-SHADOW] {norm}: legacy z={funding_z:.2f} ({_b_old}) vs canonical z={_fz_canon:.2f} ({_b_new}); "
                    "ab_funding_z_unify=false"
                )
                self.kill_funnel.record(candidate.strat, f"FUNDING_Z_SHADOW_{_b_old}_TO_{_b_new}")

        # 5. Live SQLite context queries (open_positions, signals_this_week, opposite_position_exists, cluster_aggregate_risk_pct) (P1-4)
        if db_risk_metrics is not None:
            open_positions, signals_this_week, opposite_position_exists, cluster_aggregate_risk = db_risk_metrics
        else:
            open_positions, signals_this_week, opposite_position_exists, cluster_aggregate_risk = self._query_db_risk_metrics(candidate.pair, candidate.dir)
        if open_position_risks is _UNSET:
            resolved_open_risks = self._query_open_position_risks_sync()
        else:
            resolved_open_risks = open_position_risks
        open_risk_query_failed = resolved_open_risks is None
        open_position_risks_list: list[OpenPositionRisk] = resolved_open_risks if resolved_open_risks is not None else []
        if open_risk_query_failed:
            open_positions = max(open_positions, 99)

        # 6. BTC 4H Drawdown calculation (P1-4)
        btc_4h_drawdown = 0.0
        if self._btc_prices:
            window_prices = [p for t, p in self._btc_prices if t >= now - 14400.0]
            if len(window_prices) >= 2:
                max_btc = max(window_prices)
                cur_btc = window_prices[-1]
                if max_btc > 0:
                    btc_4h_drawdown = round(max(0.0, (max_btc - cur_btc) / max_btc), 4)

        # 7. Counter-trend determination (P1-4)
        feat_regime = (
            self._latest_features.get((norm, "4h"))
            or self._latest_features.get((norm, "1h"))
            or self._latest_features.get((norm, "15m"))
        )
        is_counter_trend = False
        if feat_regime:
            t_state = getattr(feat_regime, "trend_state", "CHOP")
            if (candidate.dir.upper() == "LONG" and t_state == "TREND_DOWN") or (candidate.dir.upper() == "SHORT" and t_state == "TREND_UP"):
                is_counter_trend = True

        last_tick = self._last_tick_ts.get((exec_venue, norm), self._last_tick_ts.get(norm))
        # P1-10: For CoinDCX futures depending on Binance reference prices, ensure Binance feed is alive
        if exec_venue != "binance" and getattr(candidate, "is_futures", False):
            binance_tick = self._last_tick_ts.get(("binance", norm))
            if binance_tick is not None and (now - binance_tick) > 60.0:
                logger.warning(f"[VETO] Binance feed is stale ({now - binance_tick:.1f}s) for reference pair {norm}")
                last_tick = binance_tick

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
                funding_z=funding_z,
                is_dead_zone=is_dead_zone,
                is_weekend_utc=is_weekend_utc,
                is_macro_blackout=is_macro_blackout,
                has_structural_adverse_news=adverse_news_active,
                agent_heartbeat_dead=agent_heartbeat_dead,
                dead_agents=dead_agents,
                kill_switch_active=self._kill_switch_active,
                oi_delta_15m_z=oi_delta_15m_z,
                oi_delta_15m_pct=oi_delta_15m_pct,
                oi_delta_1h_pct=oi_delta_1h_pct,
                open_positions=open_positions,
                signals_this_week=signals_this_week,
                opposite_position_exists=opposite_position_exists,
                cluster_aggregate_risk_pct=cluster_aggregate_risk,
                btc_4h_drawdown=btc_4h_drawdown,
                is_counter_trend=is_counter_trend,
            )

        feed_age = now - last_tick
        funding_ann = self._latest_funding_ann.get((exec_venue, norm), self._latest_funding_ann.get(("binance", norm), self._latest_funding_ann.get(norm)))
        basis_bps = self._latest_basis_bps.get((exec_venue, norm), self._latest_basis_bps.get(("binance", norm), self._latest_basis_bps.get(norm)))
        spread_bps = self._latest_spread_bps.get((exec_venue, norm), self._latest_spread_bps.get(norm))

        # P0 #3: basis_ann_z calculation (60s cadence, min 30 samples, eps=0.5)
        basis_ann_z = 0.0
        b_hist = self._basis_history.get((exec_venue, norm), self._basis_history.get(("binance", norm)))
        if b_hist is not None and len(b_hist) >= 30 and basis_bps is not None:
            _b_arr = np.array(b_hist, dtype=np.float32)
            z_old = round(float(robust_zscore(basis_bps, _b_arr, eps=2.5)), 2)
            z_new = round(float(robust_zscore(basis_bps, _b_arr, eps=0.5)), 2)
            if bool(getattr(getattr(self.engine.config, "sniper_v13", None), "ab_basis_eps_v2", False)):
                basis_ann_z = z_new
            else:
                basis_ann_z = z_old
                if abs(z_new) > 2.5 >= abs(z_old):
                    logger.info(
                        f"[BASIS-EPS-SHADOW] {norm}: z(eps=0.5)={z_new:.2f} would trigger G09; live z(eps=2.5)={z_old:.2f}"
                    )
                    self.kill_funnel.record(candidate.strat, "BASIS_EPS_SHADOW_WOULD_TRIGGER")

        # P2-3: Fix adv_ratio unit mismatch and compute real effective_leverage
        usdt_rate = (
            self._latest_price.get(("coindcx", "usdt_inr"))
            or self._latest_price.get(("coindcx", "usdtinr"))
            or self._latest_price.get("usdt_inr")
            or self._latest_price.get("usdtinr")
            or 90.0
        )
        cand_quote_curr = getattr(candidate, "quote_currency", "USDT")
        is_usdt = cand_quote_curr == "USDT" or getattr(candidate, "is_futures", True)
        if is_usdt:
            cand_notional_usd = candidate.notional_inr if candidate.notional_inr > 0 else 1000.0
            cand_notional_inr = cand_notional_usd * usdt_rate
        else:
            cand_notional_inr = candidate.notional_inr if candidate.notional_inr > 0 else (1000.0 * usdt_rate)
            cand_notional_usd = cand_notional_inr / usdt_rate

        notional_depth = self._latest_depth_notional.get(
            (exec_venue, norm),
            self._latest_depth_notional.get(norm),
        )
        if notional_depth is not None:
            depth_mult = notional_depth / max(1.0, cand_notional_usd)
        else:
            raw_depth = self._latest_depth_mult.get((exec_venue, norm), self._latest_depth_mult.get(norm))
            if raw_depth is not None:
                if raw_depth > 100.0:
                    depth_mult = raw_depth / max(1.0, cand_notional_usd)
                else:
                    depth_mult = raw_depth
            else:
                depth_mult = None

        equity_inr = float(getattr(self.engine.config.risk, "equity_inr", 500000.0))
        if self.pnl_ledger:
            live_eq = getattr(self.pnl_ledger, "equity_usd", getattr(self.pnl_ledger, "equity", 0.0))
            if live_eq and live_eq > 0:
                equity_inr = float(live_eq) * usdt_rate
        effective_leverage = round(cand_notional_inr / equity_inr, 2) if equity_inr > 0 else 1.0

        # Calculate real candidate geometry metrics with maintenance margin mm=0.005 (P2-16, R39)
        entry_mid = (candidate.entry_lo + candidate.entry_hi) / 2.0
        if candidate.is_futures:
            cand_lev = candidate.leverage if (math.isfinite(candidate.leverage) and candidate.leverage > 0.0) else 1.0
            eff_lev_for_liq = max(
                1.0,
                cand_lev,
                effective_leverage if (math.isfinite(effective_leverage) and effective_leverage > 0.0) else 1.0,
            )
            d_sl = abs(entry_mid - candidate.sl)
            d_liq_px = entry_mid * max(0.005, (1.0 / eff_lev_for_liq) - 0.005)
            liq_distance_sl_mult = (d_liq_px / d_sl) if d_sl > 0 else 0.0
        else:
            liq_distance_sl_mult = 99.0

        adv_inr = float(getattr(self.engine.config.risk, "adv_20d_inr", 500000000.0))
        adv_ratio = (cand_notional_inr / adv_inr) if adv_inr > 0 else 0.0

        tp1 = (
            candidate.tp[0]
            if (candidate.tp and len(candidate.tp) > 0 and candidate.tp[0] > 0)
            else (entry_mid * 1.015 if candidate.dir.upper() == "LONG" else entry_mid * 0.985)
        )
        gross_edge = (abs(tp1 - entry_mid) / entry_mid) * 10000.0 if entry_mid > 0 else 0.0
        friction = candidate.hurdle if candidate.hurdle > 0 else (15.0 if candidate.is_futures else 150.0)

        # Fail-closed: missing spread or depth data triggers VETO (no silent Binance fallback for unconfigured CoinDCX pairs)
        if spread_bps is None or depth_mult is None:
            if exec_venue == "coindcx":
                coindcx_pairs = getattr(getattr(self.engine.config, "coindcx", None), "pairs", None) or []
                configured_coindcx = {_norm_sym(p, venue="coindcx") for p in coindcx_pairs}
                if norm not in configured_coindcx:
                    logger.warning(
                        f"[VETO] Fail-Closed G11: Unconfigured CoinDCX pair {candidate.pair} ({norm}) "
                        "has no CoinDCX spread/depth; not falling back to Binance."
                    )
                else:
                    logger.warning(f"[VETO] Fail-Closed: Missing CoinDCX spread/depth for {candidate.pair}")
            else:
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
                funding_z=funding_z,
                is_dead_zone=is_dead_zone,
                is_weekend_utc=is_weekend_utc,
                is_macro_blackout=is_macro_blackout,
                agent_heartbeat_dead=agent_heartbeat_dead,
                dead_agents=dead_agents,
                kill_switch_active=self._kill_switch_active,
                oi_delta_15m_z=oi_delta_15m_z,
                oi_delta_15m_pct=oi_delta_15m_pct,
                oi_delta_1h_pct=oi_delta_1h_pct,
                liq_distance_sl_mult=round(liq_distance_sl_mult, 2),
                effective_leverage=effective_leverage,
                adv_participation_ratio=round(adv_ratio, 4),
                gross_edge_bps=round(gross_edge, 2),
                total_friction_bps=round(friction, 2),
                open_positions=open_positions,
                signals_this_week=signals_this_week,
                opposite_position_exists=opposite_position_exists,
                cluster_aggregate_risk_pct=cluster_aggregate_risk,
                btc_4h_drawdown=btc_4h_drawdown,
                basis_ann_z=basis_ann_z,
                is_counter_trend=is_counter_trend,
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
                funding_z=funding_z,
                is_dead_zone=is_dead_zone,
                is_weekend_utc=is_weekend_utc,
                is_macro_blackout=is_macro_blackout,
                agent_heartbeat_dead=agent_heartbeat_dead,
                dead_agents=dead_agents,
                kill_switch_active=self._kill_switch_active,
                oi_delta_15m_z=oi_delta_15m_z,
                oi_delta_15m_pct=oi_delta_15m_pct,
                oi_delta_1h_pct=oi_delta_1h_pct,
                liq_distance_sl_mult=round(liq_distance_sl_mult, 2),
                effective_leverage=effective_leverage,
                adv_participation_ratio=round(adv_ratio, 4),
                gross_edge_bps=round(gross_edge, 2),
                total_friction_bps=round(friction, 2),
                open_positions=open_positions,
                signals_this_week=signals_this_week,
                opposite_position_exists=opposite_position_exists,
                cluster_aggregate_risk_pct=cluster_aggregate_risk,
                btc_4h_drawdown=btc_4h_drawdown,
                basis_ann_z=basis_ann_z,
                is_counter_trend=is_counter_trend,
            )

        raw_ci = self._latest_cascade_intensity.get(norm)
        if isinstance(raw_ci, tuple):
            ci_ts, ci_val = raw_ci
            cascade_intensity = float(ci_val) if (now - float(ci_ts)) <= 2700.0 else 0.0
        elif raw_ci is not None:
            cascade_intensity = float(raw_ci)
        else:
            cascade_intensity = 0.0
        loss_limit_breached = (self.pnl_ledger.is_halted if self.pnl_ledger else False) or (open_positions >= 99) or open_risk_query_failed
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
            is_context_initialized=not open_risk_query_failed,
            missing_data=open_risk_query_failed,
            db_writable=not open_risk_query_failed,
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
            funding_z=funding_z,
            is_dead_zone=is_dead_zone,
            is_weekend_utc=is_weekend_utc,
            is_macro_blackout=is_macro_blackout,
            agent_heartbeat_dead=agent_heartbeat_dead,
            dead_agents=dead_agents,
            oi_delta_15m_z=oi_delta_15m_z,
            oi_delta_15m_pct=oi_delta_15m_pct,
            oi_delta_1h_pct=oi_delta_1h_pct,
            cascade_intensity=cascade_intensity,
            liq_distance_sl_mult=round(liq_distance_sl_mult, 2),
            effective_leverage=effective_leverage,
            adv_participation_ratio=round(adv_ratio, 4),
            gross_edge_bps=round(gross_edge, 2),
            total_friction_bps=round(friction, 2),
            consecutive_losses=consecutive_losses,
            vol_regime=vol_regime,
            rvol_pctl=rvol_pctl,
            open_positions=open_positions,
            signals_this_week=signals_this_week,
            opposite_position_exists=opposite_position_exists,
            cluster_aggregate_risk_pct=cluster_aggregate_risk,
            btc_4h_drawdown=btc_4h_drawdown,
            basis_ann_z=basis_ann_z,
            is_counter_trend=is_counter_trend,
            open_position_risks=open_position_risks_list,
            beta_tracker=self._beta_tracker,
            news_intensity=i_news_val,
            rvol_tod=float(getattr(candidate, "rvol_tod", 0.0) or 0.0),
            directional_delta_ratio=(1.0 if candidate.dir.upper() == "LONG" else -1.0) * float(getattr(candidate, "bar_dr", 0.0) or 0.0),
            now_s=now,
            btc_lead_lag=self._btc_lead_lag.snapshot(now_s=now),
            **self._macro_ctx_kwargs(candidate, now),
            atr_15_pct=(float(getattr(candidate, 'atr_15', 0.0) or 0.0) / max(1e-9, (candidate.entry_lo + candidate.entry_hi) / 2.0))
            if float(getattr(candidate, 'atr_15', 0.0) or 0.0) > 0.0
            else None,
        )

    def _macro_ctx_kwargs(self, candidate: Candidate, now: float) -> dict[str, Any]:
        """Macro phase for this candidate's bar close (fail-soft: empty calendar -> phase NONE)."""
        try:
            ts_ms = float(getattr(candidate, "ts", 0) or 0)
            close_s = ts_ms / 1000.0 if ts_ms > 1e11 else now
            st = self._macro_cal.state_for_bar(close_s - 900.0, close_s)
            return {
                "macro_phase": st.phase,
                "macro_event": st.event,
                "macro_size_mult": st.size_mult,
                "macro_block_mr": st.block_mr,
                "macro_block_breakout": st.block_breakout,
            }
        except Exception:
            return {}

    def _shadow_record(self, cand: Candidate, decision: VetoDecision) -> None:
        """Register every evaluated candidate for hypothetical-outcome tracking. Never raises."""
        try:
            if self._shadow_tracker is not None:
                key = _norm_sym(cand.pair, venue=cand.venue.lower())
                self._shadow_tracker.record(key, cand, decision, decision.ts / 1000.0)
        except Exception as exc:
            log_decode_error(logger, f"[SHADOW] record failed: {exc}")

    def _shadow_score_v2(self, cand: Candidate, ctx: GateContext, decision: VetoDecision) -> None:
        """Shadow-only: log what score v2 / the trend gate would have done. Never alters the decision."""
        try:
            from edge.scoring.score_v2 import append_jsonl, compute_shadow_v2

            rec = compute_shadow_v2(cand, ctx, decision, self.engine.scorer)
            self.kill_funnel.record(cand.strat, f"V2SHADOW_{rec['effect']}")
            if rec["macro_phase"] != "NONE" and not bool(
                getattr(getattr(self.engine.config, "sniper_v13", None), "ab_macro_calendar_enforce", False)
            ):
                self.kill_funnel.record(cand.strat, f"MACRO_SHADOW_{rec['macro_phase']}")
                logger.info(
                    f"[MACRO-SHADOW] {cand.sig_id}: phase={rec['macro_phase']} event={rec['macro_event']} "
                    f"size_mult={rec['macro_size_mult']:.2f} would_block={rec['macro_would_block']} live={rec['action_live']}"
                )
            if rec["effect"] != "SAME":
                logger.info(
                    f"[SCORE-V2-SHADOW] {cand.sig_id}: live={rec['action_live']}({rec['conf_final_live']:.2f}) "
                    f"v2={rec['action_v2']}({rec['conf_final_v2']:.2f}) counter_trend={rec['counter_trend']} "
                    f"btc_confirm={rec['btc_confirm']} flow_confirm={rec['flow_confirm']}"
                )
            path = getattr(self, "_shadow_v2_path", None)
            if path:
                append_jsonl(path, rec)
        except Exception as exc:  # shadow code must never break live evaluation
            log_decode_error(logger, f"[SCORE-V2-SHADOW] failed: {exc}")

    def _is_deliverable(self, action: str) -> bool:
        """True if this decision reaches the trader (T2 only when send_t2_to_telegram is enabled)."""
        if action != "FIRE_T2":
            return True
        cfg = self.engine.config
        s13 = getattr(cfg, "sniper_v13", None)
        tg = getattr(cfg, "telegram", None)
        src = s13 if s13 is not None else tg
        return bool(getattr(src, "send_t2_to_telegram", False))

    async def on_candidate_msg(self, raw_bytes: bytes) -> None:
        cand: Candidate | None = None
        try:
            cand = decode(raw_bytes, Candidate)
            if cand.sig_id in self._processed_sig_set:
                logger.debug(f"[VETO] Duplicate candidate #{cand.sig_id} skipped.")
                return
            self._processed_sig_set.add(cand.sig_id)
            self._processed_sig_ids.append(cand.sig_id)
            if len(self._processed_sig_ids) == self._processed_sig_ids.maxlen:
                self._processed_sig_set = set(self._processed_sig_ids)

            if 1_000_000_000 <= cand.ts <= 1_000_000_000_000:
                import msgspec.structs
                cand = msgspec.structs.replace(cand, ts=cand.ts * 1000)

            self.kill_funnel.record(cand.strat, "CANDIDATE_RECEIVED")
            logger.info(f"[DEBUG] Veto received candidate: {cand.pair} #{cand.sig_id} ({cand.strat})")
            if self.paused or self._kill_switch_active:
                logger.warning(f"[VETO] 🛑 Vetoing candidate #{cand.sig_id}: Killswitch active / Service paused.")
                self.kill_funnel.record(cand.strat, "G18_LOSS_LIMIT_OR_KILLSWITCH_ACTIVE")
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
                    cohort="B",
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
            open_position_risks = await self._query_open_position_risks()
            db_risk_metrics = await self._query_db_risk_metrics_async(cand.pair, cand.dir)
            ctx = self._build_context(
                cand,
                open_position_risks=open_position_risks,
                db_risk_metrics=db_risk_metrics,
            )
            conf_bonus, has_conflict, conflict_reason = self.engine.confluence_tracker.evaluate_and_record(
                pair=cand.pair,
                direction=cand.dir,
                strat=cand.strat,
                ts_s=ctx.now_s if ctx.now_s is not None else time.time(),
            )
            ctx.confluence_bonus_pts = conf_bonus
            ctx.signal_conflict = has_conflict
            ctx.signal_conflict_reason = conflict_reason
            decision = self.engine.evaluate(cand, ctx)
            self._shadow_score_v2(cand, ctx, decision)
            self._shadow_record(cand, decision)

            if decision.passed:
                self.kill_funnel.record(cand.strat, decision.action)
                # Audit fix 1.2: a FIRE_T2 that Telegram suppresses is not a delivered signal and
                # must not consume daily budget, cooldowns or the per-strategy cap.
                if self._is_deliverable(decision.action):
                    self.engine.budget_controller.record_signal(
                        cand.pair,
                        cand.dir,
                        cand.strat,
                        ts_s=decision.ts / 1000.0,
                    )
                else:
                    self.kill_funnel.record(cand.strat, "T2_SUPPRESSED_NO_BUDGET")
            elif decision.action == "WATCHLIST":
                self.kill_funnel.record(cand.strat, "WATCHLIST")
            else:
                non_score_reasons = [r for r in decision.veto_reasons if "FINAL_SCORE_BELOW_THRESHOLD" not in r]
                stage_key = non_score_reasons[0] if non_score_reasons else "LOW_SCORE_REJECT"
                self.kill_funnel.record(cand.strat, stage_key)

            if hasattr(self.ledger, "arecord"):
                await self.ledger.arecord(decision)
            else:
                self.ledger.record(decision)

            await self.bus.publish(SUBJECT_VETO_DECISION, decision)
            await self.bus.publish(SUBJECT_V2_VETO, decision)

            half_thresh = getattr(self.engine.config.veto, "min_confidence_half_size", 0.70)
            if not decision.passed and decision.conf_final < half_thresh:
                logger.info(
                    f"[DEBUG] Soft reject: Candidate #{cand.sig_id} score {decision.conf_final:.2f} < {half_thresh:.2f} threshold. "
                    f"Penalties: {decision.penalties}"
                )

            log_fn = logger.info if decision.passed else logger.warning
            log_fn(
                f"[VETO] Evaluated {cand.sig_id} ({cand.strat}): "
                f"action={decision.action} passed={decision.passed} cohort={decision.cohort} "
                f"conf={decision.conf_final:.2f} mult={decision.size_multiplier} reasons={decision.veto_reasons}"
            )
        except Exception as e:
            logger.error(f"[VETO] Error processing candidate: {e}", exc_info=True)
            if cand is not None:
                try:
                    self.kill_funnel.record(cand.strat, f"VETO_EXCEPTION_{type(e).__name__}")
                    now_ms = int(time.time() * 1000)
                    fail_decision = VetoDecision(
                        sig_id=cand.sig_id,
                        ts=now_ms,
                        passed=False,
                        action="VETO",
                        conf_raw=cand.conf_raw,
                        conf_cal=0.0,
                        conf_final=0.0,
                        sub_scores=cand.sub_scores,
                        candidate=cand,
                        veto_reasons=[f"VETO_UNEXPECTED_EVAL_EXCEPTION_{type(e).__name__}"],
                        veto_hash=hashlib.sha256(f"{cand.sig_id}:EXCEPTION:{e}".encode()).hexdigest()[:16],
                        cohort="B",
                    )
                    if hasattr(self.ledger, "arecord"):
                        res = self.ledger.arecord(fail_decision)
                        if asyncio.iscoroutine(res):
                            await res
                    elif hasattr(self.ledger, "record"):
                        self.ledger.record(fail_decision)
                    await self.bus.publish(SUBJECT_VETO_DECISION, fail_decision)
                    await self.bus.publish(SUBJECT_V2_VETO, fail_decision)
                except Exception as pub_err:
                    logger.critical(f"[VETO] Failed to publish fail-closed VETO on exception: {pub_err}")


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
    if cfg.env != "test":
        import os as _os
        engine.budget_controller.enable_persistence(
            _os.path.join(_os.path.dirname(cfg.db.path) or ".", "veto_budget.db")
        )
    ledger = VetoLedger(cfg.db.path)
    pnl_ledger = PnLLedger.from_config(cfg)
    await pnl_ledger.initialize()
    svc = VetoService(engine, ledger, bus, pnl_ledger=pnl_ledger)
    if cfg.env != "test":
        import os as _os2

        svc._shadow_v2_path = _os2.path.join(_os2.path.dirname(cfg.db.path) or ".", "score_v2_shadow.jsonl")
        svc._macro_cal = MacroCalendar.load()
        svc._shadow_tracker = ShadowOutcomeTracker(
            _os2.path.join(_os2.path.dirname(cfg.db.path) or ".", "shadow_outcomes.db")
        )
    await svc.load_killswitch_state()
    breaker = MemoryBreaker(memory_max_mb=125, kill_ratio=0.80, proc_name="P7:veto")

    async def heartbeat_loop() -> None:
        logger.info("[VETO] Heartbeat loop started (proc=P7:veto).")
        while True:
            breaker.check_or_exit()
            try:
                now_ms = int(time.time() * 1000)
                svc._agent_heartbeats["P7:veto"] = time.time()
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

    async def kill_funnel_loop() -> None:
        while True:
            try:
                await asyncio.sleep(900.0)
                await svc.flush_kill_funnel()
            except asyncio.CancelledError:
                break
            except Exception as f_err:
                logger.warning(f"[VETO] Kill-funnel flush loop error: {f_err}")

    funnel_task = asyncio.create_task(kill_funnel_loop())

    # Subscribe to candidate signal streams
    await bus.subscribe(SUBJECT_SIGNAL_CANDIDATE, svc.on_candidate_msg)
    await bus.subscribe(SUBJECT_V2_SIGNAL, svc.on_candidate_msg)

    # Subscribe to live market context feeds
    await bus.subscribe("v2.bar.>", svc.on_bar_msg)
    await bus.subscribe("v2.tick.>", svc.on_tick_msg)
    await bus.subscribe("v2.depth.>", svc.on_depth_msg)
    await bus.subscribe("v2.funding.>", svc.on_funding_msg)
    await bus.subscribe("v2.mark.>", svc.on_mark_msg)
    await bus.subscribe("v2.oi.>", svc.on_oi_msg)
    await bus.subscribe("v2.liq.>", svc.on_liq_msg)
    await bus.subscribe("v2.feature.*.*.*", svc.on_feature_msg)
    await bus.subscribe(SUBJECT_NEWS_EVENT, svc.on_news_msg)
    await bus.subscribe(SUBJECT_HEALTH_BEAT, svc.on_heartbeat_msg)
    await bus.subscribe(SUBJECT_KILL_FUNNEL, svc.on_kill_funnel_msg)
    await bus.subscribe(SUBJECT_TRACKER_EVENT, svc.on_tracker_event_msg)
    await bus.subscribe(SUBJECT_CMD_KILLSWITCH, svc.on_killswitch_msg, deliver_policy="last")
    logger.info("[VETO] Armed. Subscribed to candidate, market context, features, heartbeat, and killswitch streams.")

    try:
        while True:
            await asyncio.sleep(60.0)
    except asyncio.CancelledError:
        logger.info("[VETO] Service shutdown requested.")
    finally:
        funnel_task.cancel()
        try:
            await asyncio.wait_for(funnel_task, timeout=1.0)
        except (TimeoutError, asyncio.CancelledError) as exc:
            _ = exc
        await svc.flush_kill_funnel()
        hb_task.cancel()
        await bus.close()


if __name__ == "__main__":
    asyncio.run(main())
