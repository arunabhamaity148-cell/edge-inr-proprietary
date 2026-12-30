"""SNIPER v2 Veto Engine Gate Stack (20 Hard Gates + 6 Soft Degraders).

RESEARCH_AND_OPTIMIZATION_REPORT.md §4.2:
Hard Gates (Instant REJECT):
- G01: Funding against you (Long & FR_ann > +25% or Short & FR_ann < -25%)
- G02: (removed; input was never produced)
- G03: EV hurdle (EV_net < h_min after fees + slippage + carry)
- G04: OI collapse (ΔOI_15m < -2σ liquidity withdrawal)
- G05: OI squeeze extreme (z(ΔOI) > 3 and counter-trend at extreme)
- G06: removed (cascade intensity was never produced; ingest hardcoded 0.0)
- G07: Liquidation geometry (distance to liquidation < 8 * d_sl)
- G08: Effective leverage (L_eff > 3.0 or margin util > 25%)
- G09: Basis dislocation (|z(basis_ann)| > 3.0 or fiat premium z > 3.0)
- G10: Mark-Last dislocation (|mark - index| > 50 bps)
- G11: Spread/depth (spread > 35 bps or depth < 6x notional)
- G12: ADV participation (notional > 1% of 20d ADV)
- G13: Fee/tier (taker*2 + carry > gross edge)
- G14: Session/liquidity (venue thin-hours dead-zone 23:00 - 04:00 IST)
- G15: Event veto (macro blackout +/-20m, venue maintenance)
- G16: removed (ADL top-band flag was never populated)
- G17: Cluster cap (correlated aggregate risk > 1.0% equity)
- G18: Loss limits (daily -1.5%, weekly -4.0%, monthly -8.0%)
- G19: Data staleness (feed age > 60s or feed_stale=True)
- G20: Position-state conflict (opposite position in same instrument)

Soft Degraders (DEGRADE: downgrade tier, reduce size 50%, or penalty):
- S1: Vol regime CHAOTIC (I8)
- S2: FRAG high (>1.5) (I9)
- S3: Quadrant instability (I2)
- S4: Calibration drift (>10%)
- S5: Consecutive-loss derate (>=3 losses)
- S6: Low-liquidity instrument probation
"""

from __future__ import annotations

import hashlib
import logging
import math
from edge.store.sqlite_util import sqlite_connection
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from edge.bus.schemas import Candidate, VetoDecision
from edge.config import EdgeConfig
from edge.execution.cost_model import get_tier_ev_hurdle_bps
from edge.features.sniper_edges import (
    BTCLeadLagSnapshot,
    compute_structural_sl_corridor,
    evaluate_btc_lead_lag_veto,
)
from edge.scoring.calibration import CompositeScorer
from edge.strategies.confluence import MultiStrategyConfluenceTracker
from edge.veto.risk_caps import evaluate_signed_g17, extract_base_symbol

logger = logging.getLogger("edge.veto.gates")

# Live hard-gate registry. Numbering stays stable; removed gates are omitted.
ACTIVE_HARD_GATES: tuple[str, ...] = (
    "G01",
    "G03",
    "G04",
    "G05",
    "G07",
    "G08",
    "G09",
    "G10",
    "G11",
    "G12",
    "G13",
    "G14",
    "G15",
    "G17",
    "G18",
    "G19",
    "G20",
)


def active_hard_gate_count() -> int:
    """Return the live hard-gate count used by /status."""
    return len(ACTIVE_HARD_GATES)


@dataclass
class GateContext:
    """Complete futures market, risk ledger, and system state snapshot (P1-31, P1-32 fail-closed defaults)."""

    is_context_initialized: bool = True
    missing_data: bool = False
    kill_switch_active: bool = False
    feed_age_s: float | None = 0.0
    clock_skew_s: float | None = 0.0
    db_writable: bool = True
    loss_limit_breached: bool = False
    agent_heartbeat_dead: bool = False
    dead_agents: list[str] = field(default_factory=list)

    # G01-G02 Funding
    funding_rate_ann: float | None = None  # Fail-Closed default None
    funding_flipped_recently: bool = False
    funding_z: float | None = None

    # G03 EV Hurdle
    ev_net_bps: float | None = None  # Fail-Closed: None/0.0 ensures unprovided EV fails G03
    min_ev_hurdle_bps: float = 15.0

    # G04-G05 Open Interest
    oi_delta_15m_z: float | None = None
    oi_delta_15m_pct: float | None = None
    oi_delta_1h_pct: float | None = None
    is_counter_trend: bool = False

    # G06 Cascade Intensity
    cascade_intensity: float | None = None  # CI > 3.0 indicates active cascade

    # G07-G08 Leverage & Liquidation Geometry
    liq_distance_sl_mult: float | None = None  # Distance to liquidation / d_sl (must be >= 8.0)
    effective_leverage: float | None = None  # L_eff = Notional / Equity (must be <= 3.0)
    margin_utilization: float | None = None  # Isolated margin / wallet (must be <= 0.25)

    # G09-G10 Basis & Mark
    basis_ann_z: float | None = None
    fiat_premium_z: float | None = None
    mark_index_dislocation_bps: float | None = None

    # G11-G13 Liquidity & Costs
    spread_bps: float | None = None
    depth_mult_05pct: float | None = None
    adv_participation_ratio: float | None = None  # Notional / 20d ADV (must be <= 0.01)
    gross_edge_bps: float | None = None
    total_friction_bps: float | None = None

    # G14-G17 Session & Portfolio
    is_dead_zone: bool = False
    is_weekend_utc: bool = False
    is_macro_blackout: bool = False
    adl_top_band_active: bool = False
    cluster_aggregate_risk_pct: float | None = None  # Must be <= 0.010 (1.0% equity)
    opposite_position_exists: bool = False

    # Legacy & News (P1-29)
    rvol_pctl: float | None = None
    btc_4h_drawdown: float | None = None
    has_structural_adverse_news: bool = False
    open_positions: int = 0
    signals_this_week: int = 0

    # Soft Degraders S1-S6 (P1-28)
    vol_regime: str = "TRENDING"  # "COMPRESSED" | "TRENDING" | "CHAOTIC"
    fragility_index: float = 0.8  # FRAG (I9), if > 1.5 triggers S2
    quadrant_stable: bool = True  # I2, if False triggers S3
    calibration_drift_pct: float = 0.0  # If > 10% triggers S4
    consecutive_losses: int = 0  # If >= 3 triggers S5
    is_probationary_instrument: bool = False  # Triggers S6

    # Phase 2 Portfolio Cluster & Net BTC-Beta Risk Caps
    open_position_risks: list[Any] = field(default_factory=list)
    beta_tracker: Any = None

    # v1.1 G15 News Decay, Post-News Expansion & Budget Controller context
    news_intensity: float | None = None
    rvol_tod: float | None = None
    directional_delta_ratio: float | None = None
    now_s: float | None = None
    enforce_budget: bool = False
    record_budget_signal: bool = False

    # Scheduled-macro phase (edge/news/macro_calendar.py); enforced only if sniper_v13.ab_macro_calendar_enforce
    macro_phase: str = "NONE"
    macro_event: str = ""
    macro_size_mult: float = 1.0
    macro_block_mr: bool = False
    macro_block_breakout: bool = False

    # v1.3 Sniper Mode context
    btc_lead_lag: BTCLeadLagSnapshot | None = None
    confluence_bonus_pts: float = 0.0
    signal_conflict: bool = False
    signal_conflict_reason: str = ""
    d_swing_5bar_pct: float | None = None
    atr_15_pct: float | None = None

    @classmethod
    def create_valid(cls, **kwargs: Any) -> GateContext:
        """Create a baseline passing market context for testing/simulation (P1-32)."""
        defaults: dict[str, Any] = {
            "is_context_initialized": True,
            "missing_data": False,
            "feed_age_s": 0.0,
            "funding_rate_ann": 0.0,
            "funding_z": 0.0,
            "ev_net_bps": 25.0,
            "oi_delta_15m_z": 0.0,
            "oi_delta_15m_pct": 0.0,
            "oi_delta_1h_pct": 0.0,
            "cascade_intensity": 0.0,
            "liq_distance_sl_mult": 10.0,
            "effective_leverage": 1.0,
            "margin_utilization": 0.10,
            "basis_ann_z": 0.0,
            "fiat_premium_z": 0.0,
            "mark_index_dislocation_bps": 2.0,
            "spread_bps": 10.0,
            "depth_mult_05pct": 10.0,
            "adv_participation_ratio": 0.005,
            "gross_edge_bps": 25.0,
            "total_friction_bps": 8.0,
            "rvol_pctl": 0.50,
            "btc_4h_drawdown": 0.0,
            "is_weekend_utc": False,
        }
        defaults.update(kwargs)
        return cls(**defaults)


class BudgetController:
    """O(1)-bounded 5-7/day Signal Budget & Anti-Spam Controller (v1.1 Section 3.3)."""

    __slots__ = (
        "_base_q",
        "_consec_sl_by_pair_dir",
        "_dead_zone_q_boost",
        "_last_sl_ts",
        "_last_sl_ts_by_sym",
        "_max_daily_signals",
        "_max_q",
        "_max_strat_24h",
        "_max_sym_4h",
        "_max_sym_24h",
        "_min_global_spacing_s",
        "_symbol_cooldown_s",
        "_min_q",
        "_pair_dir_lock_until",
        "_pair_lock_s",
        "_last_persist_warn_ts",
        "_persist_path",
        "_signals",
        "_sl_cooldown_mult",
        "_target_n24",
    )

    def __init__(self, veto_cfg: Any = None, sniper_cfg: Any = None) -> None:
        self._base_q: float = float(getattr(veto_cfg, "budget_q_base", 72.0) or 72.0)
        self._min_q: float = float(getattr(veto_cfg, "budget_q_min", 62.0) or 62.0)
        self._max_q: float = float(getattr(veto_cfg, "budget_q_max", 88.0) or 88.0)
        self._target_n24: int = int(getattr(veto_cfg, "budget_target_n24", 5) or 5)
        self._dead_zone_q_boost: float = float(getattr(veto_cfg, "budget_dead_zone_q_boost", 10.0) or 10.0)
        sniper_on = bool(getattr(sniper_cfg, "enabled", False)) if sniper_cfg is not None else False
        if sniper_on:
            spacing_min = int(getattr(sniper_cfg, "global_cooldown_minutes", 30) or 30)
            self._max_daily_signals: int = int(getattr(sniper_cfg, "max_daily_signals", 3) or 3)
            self._symbol_cooldown_s: float = float(int(getattr(sniper_cfg, "symbol_cooldown_minutes", 90) or 90) * 60)
        else:
            spacing_min = int(getattr(veto_cfg, "min_global_spacing_min", 45) or 45)
            self._max_daily_signals = 0
            self._symbol_cooldown_s = 0.0
        self._min_global_spacing_s: float = float(spacing_min * 60)
        self._max_strat_24h: int = int(getattr(veto_cfg, "max_strategy_per_24h", 2) or 2)
        self._max_sym_4h: int = int(getattr(veto_cfg, "max_symbol_per_4h", 1) or 1)
        self._max_sym_24h: int = int(getattr(veto_cfg, "max_symbol_per_24h", 2) or 2)
        self._sl_cooldown_mult: float = float(getattr(veto_cfg, "sl_cooldown_mult", 2.0) or 2.0)
        lock_h = float(getattr(veto_cfg, "pair_consec_sl_lock_hours", 24.0) or 24.0)
        self._pair_lock_s: float = lock_h * 3600.0

        # Bounded deque of (ts_s, base_sym, strat, dir_u)
        self._signals: deque[tuple[float, str, str, str]] = deque(maxlen=128)
        self._last_sl_ts: float = 0.0
        self._last_sl_ts_by_sym: dict[str, float] = {}
        self._consec_sl_by_pair_dir: dict[tuple[str, str], int] = {}
        self._pair_dir_lock_until: dict[tuple[str, str], float] = {}
        self._persist_path: str | None = None
        self._last_persist_warn_ts: float = 0.0

    # ---- Optional SQLite persistence (survives veto restarts) ----
    def enable_persistence(self, path: str) -> None:
        """Load budget history from `path` and write-through on every change. Never raises."""
        try:
            with sqlite_connection(path, timeout=5.0) as c:
                c.execute("PRAGMA journal_mode=WAL")
                c.execute("CREATE TABLE IF NOT EXISTS budget_signals(ts REAL, base TEXT, strat TEXT, dir TEXT)")
                c.execute("CREATE TABLE IF NOT EXISTS budget_sl(base TEXT, dir TEXT, consec INTEGER, lock_until REAL, last_sl_ts REAL, PRIMARY KEY(base, dir))")
                from edge.store.db import migrate_missing_columns_sync

                added = migrate_missing_columns_sync(c, tables=("budget_signals", "budget_sl"))
                if added:
                    logger.info("[BUDGET] Schema migration added columns: %s", ", ".join(added))
                now = time.time()
                c.execute("DELETE FROM budget_signals WHERE ts < ?", (now - 86400.0,))
                for ts, b, st, d in c.execute("SELECT ts, base, strat, dir FROM budget_signals ORDER BY ts"):
                    self._signals.append((float(ts), b, st, d))
                for b, d, n, lock, last_sl in c.execute("SELECT base, dir, consec, lock_until, last_sl_ts FROM budget_sl"):
                    self._consec_sl_by_pair_dir[(b, d)] = int(n)
                    if lock and lock > now:
                        self._pair_dir_lock_until[(b, d)] = float(lock)
                    if last_sl:
                        self._last_sl_ts_by_sym[b] = max(self._last_sl_ts_by_sym.get(b, 0.0), float(last_sl))
                        self._last_sl_ts = max(self._last_sl_ts, float(last_sl))
            self._persist_path = path
            logger.info(f"[BUDGET] Persistence enabled at {path}: {len(self._signals)} signals restored")
        except Exception as exc:  # fail soft: budget still works in memory
            self._persist_path = None
            logger.error("[BUDGET] Persistence disabled path=%s (%s); running in-memory only", path, exc)

    def _persist(self, sql: str, args: tuple) -> None:
        if not self._persist_path:
            return
        try:
            with sqlite_connection(self._persist_path, timeout=2.0) as c:
                c.execute(sql, args)
        except Exception as exc:
            now = time.time()
            last = getattr(self, "_last_persist_warn_ts", 0.0)
            if (now - last) >= 60.0:
                self._last_persist_warn_ts = now
                logger.warning("[BUDGET] persist failed path=%s: %s", self._persist_path, exc)

    @property
    def has_history(self) -> bool:
        return bool(self._signals or self._last_sl_ts > 0.0 or self._pair_dir_lock_until)

    def _prune(self, now_s: float) -> None:
        cutoff = now_s - 86400.0
        while self._signals and self._signals[0][0] < cutoff:
            self._signals.popleft()

    def compute_q_min(self, now_s: float, is_ist_dead_zone: bool = False) -> float:
        """Q_min = clip(72 + 6*(n24 - 5) - 2*max(0, h_idle - 6), 62, 88) (+10 in G14 IST dead zone)."""
        self._prune(now_s)
        n24 = len(self._signals)
        h_idle = max(0.0, (now_s - self._signals[-1][0]) / 3600.0) if self._signals else 0.0
        raw_q = self._base_q + 6.0 * (n24 - self._target_n24) - 2.0 * max(0.0, h_idle - 6.0)
        q_clipped = max(self._min_q, min(self._max_q, raw_q))
        return round(q_clipped + (self._dead_zone_q_boost if is_ist_dead_zone else 0.0), 2)

    def record_signal(self, pair: str, direction: str, strat: str, ts_s: float | None = None) -> None:
        t = float(ts_s) if ts_s is not None else time.time()
        self._prune(t)
        row = (t, extract_base_symbol(pair), strat.upper(), direction.upper())
        self._signals.append(row)
        self._persist("INSERT INTO budget_signals(ts, base, strat, dir) VALUES (?,?,?,?)", row)

    def record_outcome(self, pair: str, direction: str, outcome: str, ts_s: float | None = None) -> None:
        """Track SL outcomes for 2x cooldown and 24h directional lock after 2 consecutive SLs."""
        t = float(ts_s) if ts_s is not None else time.time()
        base = extract_base_symbol(pair)
        key = (base, direction.upper())
        out_u = (outcome or "").upper()
        if "SL" in out_u:
            self._last_sl_ts = max(self._last_sl_ts, t)
            self._last_sl_ts_by_sym[base] = max(self._last_sl_ts_by_sym.get(base, 0.0), t)
            cnt = self._consec_sl_by_pair_dir.get(key, 0) + 1
            self._consec_sl_by_pair_dir[key] = cnt
            if cnt >= 2:
                self._pair_dir_lock_until[key] = t + self._pair_lock_s
        else:
            self._consec_sl_by_pair_dir[key] = 0
        self._persist(
            "INSERT OR REPLACE INTO budget_sl(base, dir, consec, lock_until, last_sl_ts) VALUES (?,?,?,?,?)",
            (base, key[1], self._consec_sl_by_pair_dir.get(key, 0),
             self._pair_dir_lock_until.get(key, 0.0), self._last_sl_ts_by_sym.get(base, 0.0)),
        )

    def check(
        self,
        *,
        pair: str,
        direction: str,
        strat: str,
        q_score: float,
        now_s: float,
        is_ist_dead_zone: bool = False,
    ) -> tuple[bool, list[str], float]:
        """Validate signal against Q_min floor and all anti-spam/cooldown rules."""
        self._prune(now_s)
        reasons: list[str] = []
        base = extract_base_symbol(pair)
        dir_u = direction.upper()
        strat_u = strat.upper()

        q_min = self.compute_q_min(now_s=now_s, is_ist_dead_zone=is_ist_dead_zone)
        if not math.isfinite(q_score) or q_score < q_min:
            reasons.append(f"BUDGET_Q_FLOOR_{q_score:.1f}_LT_{q_min:.1f}")

        # 24h directional lock after 2 consecutive SLs on a pair
        lock_until = self._pair_dir_lock_until.get((base, dir_u), 0.0)
        if now_s < lock_until:
            reasons.append(f"BUDGET_PAIR_DIR_24H_SL_LOCK_{base}_{dir_u}")

        # v1.3 Anti-churn daily signal cap (max_daily_signals = 3)
        if self._max_daily_signals > 0 and len(self._signals) >= self._max_daily_signals:
            reasons.append(f"BUDGET_MAX_DAILY_SIGNALS_{len(self._signals)}_GE_{self._max_daily_signals}")

        # v1.3 Symbol cooldown (90m)
        if self._symbol_cooldown_s > 0.0:
            sym_recent = [ts for ts, b, _, _ in self._signals if b == base and (now_s - ts) < self._symbol_cooldown_s]
            if sym_recent:
                reasons.append(f"BUDGET_SYMBOL_COOLDOWN_90M_{base}")

        # Global spacing >= 45m (or 30m in Sniper Mode; 2x if SL occurred since last fired signal)
        if self._signals:
            last_sig_ts = self._signals[-1][0]
            eff_global_spacing = (
                self._min_global_spacing_s * self._sl_cooldown_mult
                if self._last_sl_ts > last_sig_ts
                else self._min_global_spacing_s
            )
            if (now_s - last_sig_ts) < eff_global_spacing:
                reasons.append(f"BUDGET_GLOBAL_SPACING_{int(now_s - last_sig_ts)}S_LT_{int(eff_global_spacing)}S")

        # Per-strategy 24h cap (<= 2)
        strat_24h = sum(1 for _, _, s, _ in self._signals if s == strat_u)
        if strat_24h >= self._max_strat_24h:
            reasons.append(f"BUDGET_STRAT_24H_CAP_{strat_u}_{strat_24h}")

        # Per-symbol 4h cap (2x = 8h window after SL on symbol) & 24h cap (<= 2)
        sym_last_sl = self._last_sl_ts_by_sym.get(base, 0.0)
        sym_4h_window = 14400.0 * (self._sl_cooldown_mult if sym_last_sl > 0.0 and (now_s - sym_last_sl) < 14400.0 * self._sl_cooldown_mult else 1.0)
        sym_4h = sum(1 for ts, b, _, _ in self._signals if b == base and (now_s - ts) < sym_4h_window)
        if sym_4h >= self._max_sym_4h:
            reasons.append(f"BUDGET_SYMBOL_COOLDOWN_{base}_{sym_4h}")
        elif sym_last_sl > 0.0 and (now_s - sym_last_sl) < (self._min_global_spacing_s * self._sl_cooldown_mult):
            reasons.append(f"BUDGET_SYMBOL_SL_COOLDOWN_{base}")

        sym_24h = sum(1 for _, b, _, _ in self._signals if b == base)
        if sym_24h >= self._max_sym_24h:
            reasons.append(f"BUDGET_SYMBOL_24H_CAP_{base}_{sym_24h}")

        return len(reasons) == 0, reasons, q_min


class VetoEngine:
    """SNIPER v1.1: Multiplicative Gates, Signed G17, BudgetController & Decay News Guard."""

    def __init__(self, config: EdgeConfig) -> None:
        self.config = config
        self.scorer = CompositeScorer()
        sniper_cfg = getattr(config, "sniper_v13", None)
        self.budget_controller = BudgetController(getattr(config, "veto", None), sniper_cfg=sniper_cfg)
        self.confluence_tracker = MultiStrategyConfluenceTracker(
            window_s=float(getattr(sniper_cfg, "confluence_window_s", 900) or 900),
            bonus_2=float(getattr(sniper_cfg, "confluence_bonus_2", 4.0) or 4.0),
            bonus_3plus=float(getattr(sniper_cfg, "confluence_bonus_3plus", 7.0) or 7.0),
        )
        self.news_guard_enabled: bool = getattr(config.veto, "news_guard_enabled", True)
        if not self.news_guard_enabled:
            logger.warning("[VETO] News Guard is DISABLED (A/B Test).")
        else:
            logger.info("[VETO] News Guard is ENABLED.")

    def evaluate(self, candidate: Candidate, ctx: GateContext) -> VetoDecision:
        """Evaluate candidate against v1.1 Multiplicative Gates, Signed G17, News Decay, and Budget."""
        reasons: list[str] = []
        penalties: dict[str, float] = {}
        direction = candidate.dir.upper()
        d_sign = 1.0 if direction == "LONG" else -1.0
        strat_upper = candidate.strat.upper()
        is_s2 = "S2" in strat_upper
        is_s3 = "S3" in strat_upper
        is_s4 = "S4" in strat_upper
        is_s5 = "S5" in strat_upper
        is_s6 = "S6" in strat_upper

        veto_cfg = self.config.veto
        funding_z_hard = float(getattr(veto_cfg, "funding_abs_z_hard", 3.0))
        funding_z_penalty = float(getattr(veto_cfg, "funding_abs_z_penalty", 2.0))
        oi_spike_hard = float(getattr(veto_cfg, "oi_spike_z_hard", 4.5))
        rvol_pctl_soft = float(getattr(veto_cfg, "rvol_pctl_hard", 0.95))
        oi_drop_15m_hard = float(getattr(veto_cfg, "oi_drop_15m_hard_pct", 0.12))
        oi_drop_1h_hard = float(getattr(veto_cfg, "oi_drop_1h_hard_pct", 0.20))
        oi_drop_soft = float(getattr(veto_cfg, "oi_drop_soft_pct", 0.04))
        t1_fire = float(getattr(veto_cfg, "min_confidence_fire", 0.78))
        t2_half = float(getattr(veto_cfg, "min_confidence_half_size", 0.70))
        watchlist_min = float(getattr(veto_cfg, "min_confidence_watchlist", 0.65))
        min_combined_mult = float(getattr(veto_cfg, "min_combined_multiplier", 0.35))

        # Multiplicative component scalars
        m_g01 = 1.0
        m_g11 = 1.0
        m_g14 = 1.0
        m_g15 = 1.0
        m_g17 = 1.0
        m_extra = 1.0
        post_news_q_bonus = 0.0

        # ====================================================
        # INVIOLABLE CANDIDATE SANITY & CRITICAL BOUNDARIES (P = 1.0)
        # ====================================================
        if candidate.entry_lo <= 0.0 or candidate.entry_hi <= 0.0 or candidate.sl <= 0.0:
            penalties["SANITY_PRICE_ZERO"] = 1.0
            reasons.append("VETO_INVALID_PRICE_ZERO")
        if candidate.risk_pct <= 0.0 or candidate.risk_pct > 0.05:
            penalties["SANITY_RISK_OUT_OF_BOUNDS"] = 1.0
            reasons.append(f"VETO_RISK_PCT_OUT_OF_BOUNDS_{candidate.risk_pct*100:.1f}PCT")
        if direction == "LONG" and candidate.sl >= candidate.entry_lo:
            penalties["SANITY_GEOMETRY_LONG_SL_ABOVE_ENTRY"] = 1.0
            reasons.append("VETO_INVALID_GEOMETRY_LONG_SL_ABOVE_ENTRY")
        elif direction == "SHORT" and candidate.sl <= candidate.entry_hi:
            penalties["SANITY_GEOMETRY_SHORT_SL_BELOW_ENTRY"] = 1.0
            reasons.append("VETO_INVALID_GEOMETRY_SHORT_SL_BELOW_ENTRY")

        # Signal TTL / Expiry Guard (P1-54, Batch 3 remediation)
        cand_ts_ms = (candidate.ts * 1000) if (1_000_000_000 <= candidate.ts <= 1_000_000_000_000) else candidate.ts
        if cand_ts_ms > 1_000_000_000_000 and candidate.ttl_s > 0:
            now_ms = int(time.time() * 1000)
            signal_age_s = (now_ms - cand_ts_ms) / 1000.0
            if signal_age_s > candidate.ttl_s:
                penalties["VETO_SIGNAL_EXPIRED"] = 1.0
                reasons.append(f"VETO_SIGNAL_EXPIRED_{signal_age_s:.1f}S_GT_TTL_{candidate.ttl_s}S")

        # ====================================================
        # FAIL-CLOSED MISSING DATA GATES (P = 1.0)
        # ====================================================
        if not ctx.is_context_initialized or ctx.missing_data:
            penalties["FAIL_CLOSED_UNINITIALIZED"] = 1.0
            reasons.append("VETO_MISSING_DATA_UNINITIALIZED_CONTEXT")
        if ctx.feed_age_s is None or not math.isfinite(ctx.feed_age_s) or ctx.feed_age_s > self.config.veto.feed_stale_max_s:
            penalties["G19_FEED_STALE_MAX"] = 1.0
            reasons.append(f"G19_FEED_STALE_{ctx.feed_age_s if ctx.feed_age_s is not None else 'MISSING'}")
        if ctx.clock_skew_s is None or not math.isfinite(ctx.clock_skew_s):
            penalties["G19_CLOCK_SKEW_MISSING"] = 1.0
            reasons.append("VETO_MISSING_DATA_CLOCK_SKEW")
        elif abs(ctx.clock_skew_s) > self.config.veto.clock_skew_max_s:
            penalties["G19_CLOCK_SKEW_EXCEEDED"] = 1.0
            reasons.append(f"G19_CLOCK_SKEW_{ctx.clock_skew_s:.2f}S_GT_{self.config.veto.clock_skew_max_s:.2f}S")
        if ctx.spread_bps is None or not math.isfinite(ctx.spread_bps):
            penalties["G11_MISSING_SPREAD"] = 1.0
            reasons.append("G11_MISSING_DATA_SPREAD")
        if ctx.depth_mult_05pct is None or not math.isfinite(ctx.depth_mult_05pct):
            penalties["G11_MISSING_DEPTH"] = 1.0
            reasons.append("G11_MISSING_DATA_DEPTH")
        if ctx.funding_rate_ann is None and candidate.is_futures:
            penalties["FAIL_CLOSED_FUNDING"] = 1.0
            reasons.append("VETO_MISSING_DATA_FUNDING")
        if ctx.oi_delta_15m_z is None or not math.isfinite(ctx.oi_delta_15m_z):
            penalties["FAIL_CLOSED_OI"] = 1.0
            reasons.append("VETO_MISSING_DATA_OI")
        if candidate.is_futures and (ctx.liq_distance_sl_mult is None or not math.isfinite(ctx.liq_distance_sl_mult)):
            penalties["FAIL_CLOSED_LIQ_DIST"] = 1.0
            reasons.append("VETO_MISSING_DATA_LIQUIDATION_DISTANCE")
        if candidate.is_futures and (ctx.effective_leverage is None or not math.isfinite(ctx.effective_leverage)):
            penalties["FAIL_CLOSED_LEVERAGE"] = 1.0
            reasons.append("VETO_MISSING_DATA_LEVERAGE")
        if ctx.adv_participation_ratio is None or not math.isfinite(ctx.adv_participation_ratio):
            penalties["FAIL_CLOSED_ADV"] = 1.0
            reasons.append("VETO_MISSING_DATA_ADV")

        # ====================================================
        # GATES: HARD CATASTROPHIC + DIRECTIONAL / STRATEGY-AWARE SOFT
        # ====================================================

        # G01: Directional Funding Crowding (Deliverable 3.1)
        # Contrarian entries pass at 1.0x; trading WITH crowded side:
        # |z| > 3.0 -> hard veto; 2.0 < |z| <= 3.0 -> soft 0.60x size scaler.
        if ctx.funding_z is not None and math.isfinite(ctx.funding_z):
            fz = ctx.funding_z
            abs_fz = abs(fz)
            with_crowded = (direction == "LONG" and fz > 0.0) or (direction == "SHORT" and fz < 0.0)
            if with_crowded and abs_fz > funding_z_hard:
                penalties["G01_FUNDING_CROWDED_EXTREME"] = 1.0
                reasons.append(f"G01_FUNDING_CROWDED_EXTREME_{fz:.2f}Z")
            elif with_crowded and abs_fz > funding_z_penalty:
                m_g01 *= 0.60
                reasons.append(f"G01_FUNDING_CROWDED_SOFT_{fz:.2f}Z_0.60X")

        # Legacy annualized funding bleed penalty when trading against extreme funding cost
        fr_ann = ctx.funding_rate_ann if ctx.funding_rate_ann is not None else 0.0
        if direction == "LONG" and fr_ann > 0.15:
            if fr_ann <= 0.25:
                p_g01 = round(0.20 * (fr_ann - 0.15) / 0.10, 3)
            elif fr_ann < 0.45:
                p_g01 = round(0.20 + 0.80 * (fr_ann - 0.25) / 0.20, 3)
            else:
                p_g01 = 1.0
            penalties["G01_FUNDING_AGAINST_LONG"] = p_g01
            reasons.append(f"G01_FUNDING_AGAINST_LONG_{fr_ann*100:.1f}PCT_P_{p_g01:.2f}")
        elif direction == "SHORT" and fr_ann < -0.15:
            abs_fr = abs(fr_ann)
            if abs_fr <= 0.25:
                p_g01 = round(0.20 * (abs_fr - 0.15) / 0.10, 3)
            elif abs_fr < 0.45:
                p_g01 = round(0.20 + 0.80 * (abs_fr - 0.25) / 0.20, 3)
            else:
                p_g01 = 1.0
            penalties["G01_FUNDING_AGAINST_SHORT"] = p_g01
            reasons.append(f"G01_FUNDING_AGAINST_SHORT_{fr_ann*100:.1f}PCT_P_{p_g01:.2f}")

        # G02 (funding flip) removed: `funding_flipped_recently` was never populated by any producer.

        # G03: Asset-Tier-Specific EV Hurdle (T1=12, T2/T3=15, T4_GOLD=6.5 futures / 150 spot)
        tier_ev_map = getattr(getattr(self.config, "risk", None), "tier_ev_hurdle_bps", None)
        hurdle_floor = (
            get_tier_ev_hurdle_bps(candidate.pair, tier_ev_hurdle_bps=tier_ev_map)
            if candidate.is_futures
            else 150.0
        )
        eff_hurdle = candidate.hurdle if candidate.hurdle > 0 else hurdle_floor
        eff_hurdle = max(hurdle_floor, eff_hurdle)
        eff_ev = candidate.ev_net if candidate.ev_net > 0 else (ctx.ev_net_bps if ctx.ev_net_bps is not None else 0.0)

        if eff_ev <= 0.0:
            penalties["G03_EV_HURDLE_ZERO"] = 1.0
            reasons.append("G03_SUB_HURDLE_EV_MISSING")
        elif eff_ev < eff_hurdle:
            p_g03 = round(min(1.0, (eff_hurdle - eff_ev) / max(1.0, eff_hurdle)), 3)
            penalties["G03_EV_HURDLE_FAILED"] = p_g03
            reasons.append(f"G03_EV_HURDLE_FAILED_{eff_ev:.1f}_LT_{eff_hurdle:.1f}BPS")

        # G04: OI Collapse Split (Deliverable 3.2)
        # Hard veto ONLY on catastrophic flush (15m OI drop > 12% or 1h OI drop > 20%).
        # Moderate 4%-12% 15m drop: S2 passes at 1.0x, S4 soft 0.75x, S1/S3 soft 0.50x.
        oi_z = ctx.oi_delta_15m_z if (ctx.oi_delta_15m_z is not None and math.isfinite(ctx.oi_delta_15m_z)) else 0.0
        oi_drop_15m = (
            -(ctx.oi_delta_15m_pct)
            if (ctx.oi_delta_15m_pct is not None and math.isfinite(ctx.oi_delta_15m_pct))
            else 0.0
        )
        oi_drop_1h = (
            -(ctx.oi_delta_1h_pct)
            if (ctx.oi_delta_1h_pct is not None and math.isfinite(ctx.oi_delta_1h_pct))
            else 0.0
        )
        if oi_drop_15m > oi_drop_15m_hard or oi_drop_1h > oi_drop_1h_hard:
            penalties["G04_OI_COLLAPSE"] = 1.0
            reasons.append(f"G04_OI_COLLAPSE_FLUSH_15M_{oi_drop_15m*100:.1f}PCT_1H_{oi_drop_1h*100:.1f}PCT")
        elif oi_drop_soft <= oi_drop_15m <= oi_drop_15m_hard:
            if is_s2:
                reasons.append(f"G04_OI_COLLAPSE_S2_PASS_{oi_drop_15m*100:.1f}PCT")
            elif is_s4:
                m_extra *= 0.75
                reasons.append(f"G04_OI_COLLAPSE_SOFT_S4_{oi_drop_15m*100:.1f}PCT_0.75X")
            else:
                m_extra *= 0.50
                reasons.append(f"G04_OI_COLLAPSE_SOFT_{oi_drop_15m*100:.1f}PCT_0.50X")

        # G05: OI Spike & Extreme Squeeze (Deliverable 3.4)
        # Hard veto ONLY at extreme oi_spike_z > 4.5 (or extreme counter-trend squeeze > 4.5).
        # Soft 0.75x volatility scaler when rvol_pctl > 0.95 or 3.0 < oi_spike_z <= 4.5 (for S2/S3 breakouts & general).
        if oi_z > oi_spike_hard:
            penalties["G05_OI_SPIKE_EXTREME"] = 1.0
            reasons.append(f"G05_OI_SPIKE_EXTREME_{oi_z:.2f}Z")
        elif oi_z > 2.5 and oi_z <= 3.0 and ctx.is_counter_trend:
            penalties["G05_OI_SQUEEZE_EXTREME"] = 0.20
            reasons.append(f"G05_OI_SQUEEZE_COUNTER_{oi_z:.2f}Z")

        rvol_triggered = ctx.rvol_pctl is not None and math.isfinite(ctx.rvol_pctl) and ctx.rvol_pctl > rvol_pctl_soft
        oi_spike_soft = 3.0 < oi_z <= oi_spike_hard
        if rvol_triggered or oi_spike_soft:
            if is_s2 or is_s3:
                m_extra *= 0.75
                reasons.append(f"G05_BREAKOUT_VOL_SOFT_0.75X_RVOL_{ctx.rvol_pctl or 0.0:.2f}_OIZ_{oi_z:.2f}")
            else:
                m_extra *= 0.75
                reasons.append(f"G05_VOL_SPIKE_SOFT_0.75X_RVOL_{ctx.rvol_pctl or 0.0:.2f}_OIZ_{oi_z:.2f}")

        # G06 removed: cascade_intensity was never produced by ingest (always 0.0).
        # Remaining gate numbers stay unchanged.

        # G07: Liquidation Geometry
        liq_dist = (
            ctx.liq_distance_sl_mult
            if (ctx.liq_distance_sl_mult is not None and math.isfinite(ctx.liq_distance_sl_mult))
            else (0.0 if candidate.is_futures else 10.0)
        )
        if liq_dist < 8.0:
            if liq_dist >= 6.0:
                p_g07 = round(0.50 * (8.0 - liq_dist) / 2.0, 3)
            else:
                p_g07 = 1.0
            penalties["G07_LIQUIDATION_TOO_CLOSE"] = p_g07
            reasons.append(f"G07_LIQUIDATION_TOO_CLOSE_{liq_dist:.1f}X_DSL")

        # G08: Effective Leverage & Margin Utilization Cap
        cand_lev = candidate.leverage if (math.isfinite(candidate.leverage) and candidate.leverage > 1.0) else 0.0
        if ctx.effective_leverage is not None and math.isfinite(ctx.effective_leverage):
            eff_lev = max(ctx.effective_leverage, cand_lev)
        else:
            eff_lev = cand_lev if cand_lev > 1.0 else 1.0
        if eff_lev > 3.0:
            if eff_lev <= 3.5:
                p_lev = round(0.30 + (eff_lev - 3.0) * 0.40, 3)
            else:
                p_lev = 1.0
            penalties["G08_EFFECTIVE_LEVERAGE"] = p_lev
            reasons.append(f"G08_EFFECTIVE_LEVERAGE_EXCEEDED_{eff_lev:.1f}X")
        margin_util = ctx.margin_utilization if ctx.margin_utilization is not None else 0.10
        if margin_util > 0.25:
            if margin_util <= 0.35:
                p_margin = round(0.20 + (margin_util - 0.25) * 5.0, 3)
            else:
                p_margin = 1.0
            penalties["G08_MARGIN_UTILIZATION"] = p_margin
            reasons.append(f"G08_MARGIN_UTILIZATION_EXCEEDED_{margin_util*100:.1f}PCT")

        # G09: Basis Dislocation
        basis_z = ctx.basis_ann_z if ctx.basis_ann_z is not None else 0.0
        fiat_z = ctx.fiat_premium_z if ctx.fiat_premium_z is not None else 0.0
        max_basis_z = max(abs(basis_z), abs(fiat_z))
        if max_basis_z > 2.5:
            if max_basis_z <= 3.5:
                p_g09 = round(0.20 + 0.30 * (max_basis_z - 2.5), 3)
            else:
                p_g09 = 1.0
            penalties["G09_BASIS_DISLOCATION"] = p_g09
            reasons.append(f"G09_BASIS_DISLOCATION_Z_{basis_z:.1f}")

        # G10: Mark-Last Dislocation
        mark_disloc = ctx.mark_index_dislocation_bps if ctx.mark_index_dislocation_bps is not None else 0.0
        if mark_disloc > 35.0:
            if mark_disloc <= 50.0:
                p_g10 = 0.20
            else:
                p_g10 = round(min(1.0, 0.40 + (mark_disloc - 50.0) * 0.02), 3)
            penalties["G10_MARK_INDEX_DISLOCATION"] = p_g10
            reasons.append(f"G10_MARK_INDEX_DISLOCATION_{mark_disloc:.1f}BPS")

        # G11: Spread / Depth (KEEP HARD)
        max_spread = self.config.veto.max_spread_bps
        soft_spread_threshold = 15.0
        spread_hard_failed = False
        if ctx.spread_bps is not None and ctx.spread_bps > soft_spread_threshold:
            if ctx.spread_bps >= max_spread:
                p_spread = 1.0
                spread_hard_failed = True
            elif ctx.spread_bps <= 22.0:
                p_spread = round(0.20 + 0.15 * (ctx.spread_bps - soft_spread_threshold) / (22.0 - soft_spread_threshold), 3)
            else:
                p_spread = round(0.35 + 0.65 * (ctx.spread_bps - 22.0) / (max_spread - 22.0), 3)
            penalties["G11_WIDE_SPREAD"] = p_spread
            reasons.append(f"G11_WIDE_SPREAD_{ctx.spread_bps:.1f}BPS")

        min_depth = self.config.veto.min_depth_mult
        depth_hard_failed = False
        if ctx.depth_mult_05pct is not None and ctx.depth_mult_05pct < min_depth:
            if ctx.depth_mult_05pct < min_depth * 0.3:
                p_depth = 1.0
                depth_hard_failed = True
            else:
                p_depth = round(0.20 + 0.60 * (min_depth - ctx.depth_mult_05pct) / max(0.1, min_depth * 0.7), 3)
            penalties["G11_THIN_DEPTH"] = p_depth
            reasons.append(f"G11_THIN_DEPTH_{ctx.depth_mult_05pct:.1f}X")

        # G12: ADV Participation
        adv_ratio = ctx.adv_participation_ratio if ctx.adv_participation_ratio is not None else 0.0
        if adv_ratio > 0.01:
            if adv_ratio <= 0.02:
                p_g12 = 0.30
            else:
                p_g12 = 1.0
            penalties["G12_ADV_PARTICIPATION"] = p_g12
            reasons.append(f"G12_ADV_PARTICIPATION_EXCEEDED_{adv_ratio*100:.2f}PCT")

        # G13: Fee / Carry vs Gross Edge
        total_friction = ctx.total_friction_bps if ctx.total_friction_bps is not None else 8.0
        gross_edge = ctx.gross_edge_bps if ctx.gross_edge_bps is not None else 25.0
        if total_friction >= gross_edge:
            p_g13 = round(min(1.0, 0.40 + 0.60 * (total_friction - gross_edge) / max(1.0, gross_edge)), 3)
            penalties["G13_FRICTION_EXCEEDS_EDGE"] = p_g13
            reasons.append(f"G13_FRICTION_EXCEEDS_EDGE_{total_friction:.1f}_GE_{gross_edge:.1f}BPS")

        # G14: Session / Dead Zone (v1.1: weekend S3 veto; 02:30-06:30 IST M_G14=0.65 + +10 Q_min)
        if is_s3 and ctx.is_weekend_utc:
            m_g14 = 0.0
            penalties["G14_DEAD_ZONE"] = 1.0
            reasons.append("G14_DEAD_ZONE_WEEKEND_S3")
        elif ctx.is_dead_zone and not spread_hard_failed and not depth_hard_failed:
            m_g14 = 0.65
            reasons.append("G14_DEAD_ZONE_SOFT_0.65X")

        # G15: Exponential-Decay Asset-Scoped News Guard (v1.1 Section 4)
        eff_i_news = (
            max(0.0, min(1.0, float(ctx.news_intensity)))
            if (ctx.news_intensity is not None and math.isfinite(ctx.news_intensity))
            else (1.0 if (ctx.has_structural_adverse_news or ctx.is_macro_blackout) else 0.0)
        )
        if self.news_guard_enabled:
            if ctx.news_intensity is None:
                if ctx.is_macro_blackout:
                    m_g15 = 0.0
                    penalties["G15_MACRO_BLACKOUT"] = 0.35
                    reasons.append("G15_MACRO_EVENT_BLACKOUT")
                if ctx.has_structural_adverse_news:
                    m_g15 = 0.0
                    penalties["G15_ADVERSE_NEWS"] = 0.80
                    if "G15_MACRO_EVENT_BLACKOUT" not in reasons:
                        reasons.append("G15_MACRO_EVENT_BLACKOUT")
            else:
                if eff_i_news > 0.70:
                    m_g15 = 0.0
                    penalties["G15_ADVERSE_NEWS"] = 1.0
                    reasons.append(f"G15_NEWS_PHASE1_HARD_VETO_{eff_i_news:.2f}")
                    reasons.append("G15_MACRO_EVENT_BLACKOUT")
                elif eff_i_news >= 0.20:
                    rvol_val = (
                        float(ctx.rvol_tod)
                        if (ctx.rvol_tod is not None and math.isfinite(ctx.rvol_tod))
                        else float(getattr(candidate, "rvol_tod", 0.0) or 0.0)
                    )
                    dir_dr_val = (
                        float(ctx.directional_delta_ratio)
                        if (ctx.directional_delta_ratio is not None and math.isfinite(ctx.directional_delta_ratio))
                        else (d_sign * float(getattr(candidate, "bar_dr", 0.0) or 0.0))
                    )
                    is_breakout = is_s3 or is_s6
                    is_mr = is_s2 or is_s4 or is_s5
                    if is_breakout and rvol_val >= 2.50 and dir_dr_val >= 0.30:
                        m_g15 = 1.0
                        post_news_q_bonus = 8.0
                        reasons.append("G15_NEWS_PHASE2_EXPANSION_OVERRIDE")
                    else:
                        m_g15 = max(0.0, 1.0 - 0.60 * eff_i_news)
                        tag = "MR" if is_mr else "BRK"
                        reasons.append(f"G15_NEWS_PHASE2_ATTEN_{tag}_{m_g15:.2f}")
        else:
            m_g15 = 1.0
            penalties["G15_MACRO_BLACKOUT"] = 0.0
            penalties["G15_ADVERSE_NEWS"] = 0.0

        # G15M: scheduled-macro phase (FOMC/CPI/NFP/PCE/PPI). Enforced only when ab_macro_calendar_enforce is true.
        if (
            ctx.macro_phase != "NONE"
            and bool(getattr(getattr(self.config, "sniper_v13", None), "ab_macro_calendar_enforce", False))
        ):
            _breakout = is_s3 or is_s6
            _mr = is_s2 or is_s4 or is_s5
            if ctx.macro_phase == "BLACKOUT" or (_breakout and ctx.macro_block_breakout) or (_mr and ctx.macro_block_mr):
                m_g15 = 0.0
                penalties["G15M_MACRO_PHASE"] = 1.0
                reasons.append(f"G15M_MACRO_{ctx.macro_phase}_{ctx.macro_event}")
            else:
                m_extra *= max(0.0, min(1.0, float(ctx.macro_size_mult)))
                reasons.append(f"G15M_MACRO_{ctx.macro_phase}_{ctx.macro_event}_x{ctx.macro_size_mult:.2f}")

        # G16 removed: adl_top_band_active was never set by a live feed.
        # Remaining gate numbers stay unchanged.

        # G17: Legacy Cluster Cap fallback when open_position_risks is absent
        clust_risk = ctx.cluster_aggregate_risk_pct if ctx.cluster_aggregate_risk_pct is not None else 0.0
        if clust_risk > 0.035:
            penalties["G17_CLUSTER_RISK"] = 1.0
            reasons.append(f"G17_CLUSTER_RISK_CAP_EXCEEDED_{clust_risk*100:.2f}PCT")

        # G18: Circuit Loss Limits (KEEP HARD: Daily -3%, Weekly -6%, Monthly -10%, Killswitch)
        if ctx.loss_limit_breached or ctx.kill_switch_active:
            penalties["G18_LOSS_LIMIT"] = 1.0
            reasons.append("G18_LOSS_LIMIT_OR_KILLSWITCH_ACTIVE")

        # G19: Data Staleness & Agent Health (KEEP HARD)
        if ctx.feed_age_s is not None and ctx.feed_age_s > self.config.veto.feed_stale_max_s:
            if not any("G19_FEED_STALE" in r for r in reasons):
                if ctx.feed_age_s <= self.config.veto.feed_stale_max_s * 2.0:
                    penalties["G19_FEED_STALE"] = 0.35
                else:
                    penalties["G19_FEED_STALE"] = 1.0
                reasons.append(f"G19_FEED_STALE_{ctx.feed_age_s:.1f}S")
        if ctx.agent_heartbeat_dead or ctx.dead_agents:
            penalties["G19_AGENT_HEARTBEAT_DEAD"] = 1.0
            dead_str = ",".join(ctx.dead_agents) if ctx.dead_agents else "UNKNOWN"
            reasons.append(f"G19_AGENT_HEARTBEAT_DEAD_{dead_str}")

        # G20: Position-State Conflict
        if ctx.opposite_position_exists:
            penalties["G20_OPPOSITE_POSITION"] = 1.0
            reasons.append("G20_OPPOSITE_POSITION_CONFLICT")

        # BTC 4h Drawdown >= 10% (KEEP HARD)
        if ctx.btc_4h_drawdown is not None and ctx.btc_4h_drawdown >= 0.10:
            penalties["G04_BTC_DRAWDOWN_EXTREME"] = 1.0
            reasons.append(f"G04_BTC_4H_DRAWDOWN_{ctx.btc_4h_drawdown*100:.1f}PCT_GE_10PCT")

        # Max concurrent positions & Signed G17 4-Cluster / Net BTC-Beta Risk Caps
        max_positions = int(getattr(getattr(self.config, "risk", None), "max_concurrent_positions", 5) or 5)
        if ctx.open_positions is not None and ctx.open_positions >= max_positions:
            penalties["G08_MAX_POSITIONS_REACHED"] = 1.0
            reasons.append(f"G08_MAX_{max_positions}_CONCURRENT_POSITIONS_{ctx.open_positions}")

        if ctx.open_position_risks or ctx.beta_tracker is not None:
            risk_cfg = getattr(self.config, "risk", None)
            base_r = float(getattr(risk_cfg, "base_risk_pct", None) or getattr(risk_cfg, "default_risk_pct", 0.005) or 0.005)
            cand_risk = float(candidate.risk_pct or base_r)
            g17_res = evaluate_signed_g17(
                cand_pair=candidate.pair,
                cand_dir=direction,
                cand_risk_pct=cand_risk,
                open_positions=ctx.open_position_risks,
                beta_tracker=ctx.beta_tracker,
                max_total_positions=max_positions,
                max_gross_risk_pct=float(getattr(veto_cfg, "max_gross_risk_pct", 0.0350) or 0.0350),
                max_net_btc_beta_risk_pct=float(getattr(veto_cfg, "max_net_btc_beta_risk_pct", 0.0225) or 0.0225),
                btc_beta_taper_start_pct=float(getattr(veto_cfg, "btc_beta_taper_start_pct", 0.0160) or 0.0160),
            )
            m_g17 = g17_res.m_g17
            for code, msg in g17_res.violations:
                penalties[code] = 1.0
                reasons.append(msg)
            if m_g17 < 1.0 and not g17_res.violations:
                reasons.append(f"G17_BETA_TAPER_{m_g17:.2f}X")

        # Weekly signal quota
        max_signals = getattr(getattr(self.config, "risk", None), "max_signals_per_week", 8) or 8
        if ctx.signals_this_week is not None and ctx.signals_this_week >= max_signals:
            penalties["G08_WEEKLY_QUOTA_REACHED"] = 1.0
            reasons.append(f"G08_MAX_{max_signals}_SIGNALS_PER_WEEK_{ctx.signals_this_week}")

        # ====================================================
        # 6 SOFT DEGRADERS (Apply score penalties & size scalers)
        # ====================================================
        if ctx.vol_regime == "CHAOTIC":
            penalties["S1_VOL_CHAOTIC"] = 0.15
            m_extra *= 0.50

        if ctx.fragility_index > 1.5:
            p_s2 = round(min(0.25, 0.15 * (ctx.fragility_index - 1.5)), 3)
            penalties["S2_FRAGILITY_HIGH"] = p_s2
            m_extra *= 1.0 / (1.0 + 0.35 * (ctx.fragility_index - 1.5))

        if not ctx.quadrant_stable:
            penalties["S3_QUADRANT_UNSTABLE"] = 0.10

        if ctx.calibration_drift_pct > 0.10:
            penalties["S4_CALIBRATION_DRIFT"] = 0.15
            m_extra *= 0.75

        if ctx.consecutive_losses >= 3:
            penalties["S5_CONSECUTIVE_LOSS_DERATE"] = 0.20
            m_extra *= 0.50

        if ctx.is_probationary_instrument:
            penalties["S6_PROBATIONARY_INSTRUMENT"] = 0.10
            m_extra *= 0.70

        if spread_hard_failed or depth_hard_failed:
            m_g11 = 0.0

        # ====================================================
        # v1.3 SNIPER MODE HARD GATES (BTC Lead-Lag, Conflict, 10x SL Corridor & Liq Buffer)
        # ====================================================
        s13 = getattr(self.config, "sniper_v13", None)
        s13_enabled = bool(getattr(s13, "enabled", False)) if s13 is not None else False

        if s13_enabled and getattr(s13, "btc_lead_lag_enabled", True) and ctx.btc_lead_lag is not None:
            btc_vetoed, btc_reason = evaluate_btc_lead_lag_veto(
                candidate.pair,
                direction,
                ctx.btc_lead_lag,
                z_5m_veto=float(getattr(s13, "btc_z_5m_veto", 1.50) or 1.50),
                z_15m_veto=float(getattr(s13, "btc_z_15m_veto", 1.25) or 1.25),
                dr_5m_veto=float(getattr(s13, "btc_dr_5m_veto", 0.22) or 0.22),
                breadth_majors_min=int(getattr(s13, "breadth_majors_min", 4) or 4),
            )
            if btc_vetoed:
                penalties["G_BTC_LEAD_LAG"] = 1.0
                reasons.append(btc_reason)

        if s13_enabled and ctx.signal_conflict:
            penalties["G_CONFLUENCE_CONFLICT"] = 1.0
            reasons.append(ctx.signal_conflict_reason or "VETO_SIGNAL_CONFLICT")

        # 10x Structural SL Corridor + min_liq_buffer_ratio >= 2.30 (protects XAUUSDT / T4_GOLD)
        if s13_enabled and getattr(s13, "sl_corridor_enabled", True) and candidate.is_futures:
            base_coin = extract_base_symbol(candidate.pair)
            if base_coin != "XAU":
                entry_mid_sl = (candidate.entry_lo + candidate.entry_hi) / 2.0
                if entry_mid_sl > 0.0 and candidate.sl > 0.0:
                    sl_pct_actual = abs(entry_mid_sl - candidate.sl) / entry_mid_sl
                    bounds_map = getattr(s13, "sl_bounds_pct", None) or {}
                    sl_atr_val = (
                        entry_mid_sl * float(ctx.atr_15_pct)
                        if (ctx.atr_15_pct is not None and math.isfinite(ctx.atr_15_pct) and ctx.atr_15_pct > 0.0)
                        else (float(candidate.atr_15) if float(getattr(candidate, "atr_15", 0.0) or 0.0) > 0.0 else 0.0)
                    )
                    if sl_atr_val > 0.0:
                        corridor_res = compute_structural_sl_corridor(
                            pair=candidate.pair,
                            direction=direction,
                            entry_px=entry_mid_sl,
                            atr15=sl_atr_val,
                            d_swing_5bar_pct=ctx.d_swing_5bar_pct,
                            sl_bounds_pct=bounds_map,
                        )
                        if not corridor_res.passed:
                            penalties["G_SL_TOO_WIDE"] = 1.0
                            reasons.append(corridor_res.veto_reason)
                        elif sl_pct_actual > corridor_res.sl_max_pct + 1e-6:
                            penalties["G_SL_TOO_WIDE"] = 1.0
                            reasons.append(
                                f"VETO_SL_TOO_WIDE_{sl_pct_actual*100:.2f}PCT_GT_{corridor_res.sl_max_pct*100:.2f}PCT"
                            )
                    # 10x leverage liquidation buffer ratio >= 2.30
                    min_liq_buf = float(getattr(s13, "min_liq_buffer_ratio", 2.30) or 2.30)
                    manual_lev = float(getattr(getattr(self.config, "telegram", None), "manual_leverage", 10) or 10)
                    liq_dist_manual = max(0.005, (1.0 / max(1.0, manual_lev)) - 0.005)
                    liq_buf_ratio = (liq_dist_manual / sl_pct_actual) if sl_pct_actual > 0.0 else 99.0
                    if liq_buf_ratio < min_liq_buf or (
                        ctx.liq_distance_sl_mult is not None
                        and math.isfinite(ctx.liq_distance_sl_mult)
                        and ctx.liq_distance_sl_mult < min_liq_buf
                    ):
                        penalties["G_LIQ_BUFFER_LOW"] = 1.0
                        reasons.append(f"VETO_LIQ_BUFFER_LOW_{liq_buf_ratio:.2f}_LT_{min_liq_buf:.2f}")

        # v1.3 Hard Sub-Score Floors (setup >= 82, align >= 78, regime >= 75, rail >= 80)
        subs_populated = (
            candidate.sub_scores is not None
            and (
                candidate.sub_scores.setup > 0.0
                or candidate.sub_scores.align > 0.0
                or candidate.sub_scores.regime > 0.0
                or candidate.sub_scores.rail > 0.0
            )
        )
        # v1.4.0 Phase 1: Strategy-Specific Floors + XAU/Clock/Cost Gates
        import datetime as _dt, time as _time
        _strat = str(getattr(candidate, "strat", "") or "").upper()
        _sym = str(getattr(candidate, "pair", "") or "").upper()
        _now_ts = float(ctx.now_s) if getattr(ctx, "now_s", None) else _time.time()
        _utc = _dt.datetime.fromtimestamp(_now_ts, _dt.timezone.utc)

        # 1. XAUUSDT Asia Dead-Zone (00:00-06:30 UTC / 05:30-12:00 IST) & Weekend Veto
        if "XAU" in _sym:
            _is_asia_dead = (_utc.hour < 6) or (_utc.hour == 6 and _utc.minute < 30)
            _is_wknd = (_utc.weekday() == 4 and _utc.hour >= 21) or (_utc.weekday() == 5) or (_utc.weekday() == 6 and _utc.hour < 22)
            if _strat in ("S6-ORB", "S3-COIL") and (_is_asia_dead or _is_wknd):
                penalties["G_XAU_SESSION"] = 1.0
                reasons.append("VETO_XAU_WEEKEND" if _is_wknd else "VETO_XAU_ASIA_DEADZONE")

        # 2. Quarter-Hour Algo Burst Filter (:00/:15/:30/:45 first 20s) for Breakouts
        # G_CLOCK_BURST disabled (Batch 1): 15m close bars arrive at :00/:15/:30/:45 + 0.5-3s

        # 3. Asset-Wise Minimum Structural SL / Cost Gate
        _entry_lo = float(getattr(candidate, "entry_lo", 0.0) or 0.0)
        _entry_hi = float(getattr(candidate, "entry_hi", 0.0) or 0.0)
        if _entry_lo > 0.0 and _entry_hi > 0.0:
            _entry = 0.5 * (_entry_lo + _entry_hi)
        else:
            _entry = float(getattr(candidate, "entry", 0.0) or getattr(candidate, "entry_price", 0.0) or 0.0)
        _sl = float(getattr(candidate, "sl", 0.0) or getattr(candidate, "stop_loss", 0.0) or 0.0)
        if _entry > 0.0 and _sl > 0.0:
            _sl_bps = abs(_entry - _sl) / _entry * 10000.0
            _min_sl_bps = 25.0 if "XAU" in _sym else (45.0 if any(x in _sym for x in ("BTC", "ETH")) else 50.0)
            if _sl_bps < _min_sl_bps:
                penalties["G_COST_MIN_SL"] = 1.0
                reasons.append(f"VETO_SL_TOO_TIGHT_{_sl_bps:.1f}BPS_LT_{_min_sl_bps:.0f}BPS")

        # 4. Strategy-Specific Setup & Align Floors
        if s13_enabled and subs_populated:
            _setup_map = {
                "S1-BASIS": 72.0,
                "S2-SWEEP": 72.0,
                "S4-POSN": 74.0,
                "S5-VWAP": 76.0,
                "S3-COIL": 82.0,
                "S6-ORB": 78.0,
            }
            _default_setup = float(getattr(s13, "subscore_floor_setup", 82.0) or 82.0)
            _setup_min = _setup_map.get(_strat, _default_setup)
            _align_min = 60.0 if _strat in ("S1-BASIS", "S2-SWEEP") else float(getattr(s13, "subscore_floor_align", 78.0) or 78.0)
            floors_ok, floor_reasons = self.scorer.check_subscore_floors(
                candidate.sub_scores,
                setup_min=_setup_min,
                align_min=_align_min,
                regime_min=float(getattr(s13, "subscore_floor_regime", 75.0) or 75.0),
                rail_min=float(getattr(s13, "subscore_floor_rail", 80.0) or 80.0),
            )
            if not floors_ok:
                penalties["G_SUBSCORE_FLOOR"] = 1.0
                reasons.extend(floor_reasons)

        # ====================================================
        # PROBABILISTIC COMPOSITE SCORING, BUDGET & MULTIPLICATIVE M_total
        # ====================================================
        conf_cal = round(self.scorer.calibrate(candidate.conf_raw), 3)
        if s13_enabled and subs_populated:
            geom_01 = self.scorer.compute_raw(candidate.sub_scores)
            base_conf = min(conf_cal, geom_01)
            conf_bonus_01 = max(0.0, float(ctx.confluence_bonus_pts or 0.0)) / 100.0
            total_penalty = round(sum(penalties.values()), 3)
            final_score = round(min(1.0, base_conf + conf_bonus_01) - total_penalty, 3)
        else:
            total_penalty = round(sum(penalties.values()), 3)
            final_score = round(conf_cal - total_penalty, 3)
        conf_final = max(0.0, final_score)

        has_hard_veto = any(p >= 1.0 for p in penalties.values())
        binary_mult = 0.0 if (has_hard_veto or m_g11 <= 0.0 or m_g14 <= 0.0 or m_g15 <= 0.0 or m_g17 <= 0.0) else 1.0

        # 5-7/Day Dynamic Budget & Anti-Spam Controller
        eval_ts_s = (
            float(ctx.now_s)
            if ctx.now_s is not None
            else (
                (candidate.ts / 1000.0)
                if candidate.ts > 1_000_000_000_000
                else (float(candidate.ts) if candidate.ts > 0 else time.time())
            )
        )
        q_score = min(100.0, conf_final * 100.0 + post_news_q_bonus)
        if self.budget_controller.has_history or ctx.enforce_budget:
            budget_ok, budget_reasons, _ = self.budget_controller.check(
                pair=candidate.pair,
                direction=direction,
                strat=candidate.strat,
                q_score=q_score,
                now_s=eval_ts_s,
                is_ist_dead_zone=ctx.is_dead_zone,
            )
            if not budget_ok:
                penalties["G08_BUDGET_CONTROLLER"] = 1.0
                reasons.extend(budget_reasons)
                has_hard_veto = True
                binary_mult = 0.0

        if has_hard_veto or final_score < watchlist_min or binary_mult == 0.0:
            action = "VETO"
            passed = False
            size_multiplier = 0.0
            if final_score < t2_half and not any("SCORE_BELOW_THRESHOLD" in r for r in reasons):
                reasons.append(f"FINAL_SCORE_BELOW_THRESHOLD_{final_score:.3f}_LT_{t2_half:.2f}")
        elif final_score < t2_half:
            action = "WATCHLIST"
            passed = False
            size_multiplier = 0.0
            reasons.append(f"WATCHLIST_SCORE_{final_score:.3f}_LT_{t2_half:.2f}")
        else:
            eff_t1_fire = (float(getattr(s13, "fire_t1_min_score", 85.0) or 85.0) / 100.0) if s13_enabled else t1_fire
            if final_score >= eff_t1_fire or q_score >= (eff_t1_fire * 100.0):
                cand_action = "FIRE_T1"
                tier_mult = 1.00
            else:
                cand_action = "FIRE_T2"
                tier_mult = 0.65
            m_total = m_g01 * m_g11 * m_g14 * m_g15 * m_g17 * m_extra * tier_mult * binary_mult
            combined_multiplier = round(m_total, 3)
            if combined_multiplier < min_combined_mult:
                action = "VETO"
                passed = False
                size_multiplier = 0.0
                penalties["M_TOTAL_BELOW_FLOOR"] = 1.0
                reasons.append(f"SOFT_DEGRADER_FLOOR_{combined_multiplier:.3f}_LT_{min_combined_mult:.2f}")
            else:
                action = cand_action
                passed = True
                size_multiplier = combined_multiplier
                if ctx.record_budget_signal:
                    self.budget_controller.record_signal(
                        pair=candidate.pair,
                        direction=direction,
                        strat=candidate.strat,
                        ts_s=eval_ts_s,
                    )

        # ====================================================
        # COHORT A/B TAGGING (Phase 1 Deliverable 5)
        # "A" if legacy-eligible (conf >= 0.85, move >= 1.5%, no demoted hard-gate); else "B".
        # ====================================================
        entry_mid = (candidate.entry_lo + candidate.entry_hi) / 2.0
        tp1 = candidate.tp[0] if (candidate.tp and len(candidate.tp) > 0 and candidate.tp[0] > 0.0) else 0.0
        expected_move_pct = (abs(tp1 - entry_mid) / entry_mid) if (entry_mid > 0.0 and tp1 > 0.0) else 0.0
        demoted_hard_gate = (
            (ctx.funding_z is not None and math.isfinite(ctx.funding_z) and abs(ctx.funding_z) > 2.5)
            or (ctx.oi_delta_15m_pct is not None and math.isfinite(ctx.oi_delta_15m_pct) and ctx.oi_delta_15m_pct < -oi_drop_soft)
            or (ctx.oi_delta_15m_z is not None and math.isfinite(ctx.oi_delta_15m_z) and (ctx.oi_delta_15m_z < -3.0 or ctx.oi_delta_15m_z > 3.0))
            or ctx.is_dead_zone
            or (ctx.rvol_pctl is not None and math.isfinite(ctx.rvol_pctl) and ctx.rvol_pctl >= rvol_pctl_soft)
        )
        is_legacy_strat = not ("S5" in strat_upper or "S6" in strat_upper)
        cohort = (
            "A"
            if (is_legacy_strat and conf_final >= 0.85 and expected_move_pct >= 0.015 and not demoted_hard_gate)
            else "B"
        )

        return self._build_decision(
            candidate=candidate,
            passed=passed,
            action=action,
            reasons=reasons,
            penalties=penalties,
            conf_cal=conf_cal,
            conf_final=conf_final,
            size_multiplier=round(size_multiplier, 3),
            cohort=cohort,
            ctx=ctx,
        )

    def _build_decision(
        self,
        candidate: Candidate,
        passed: bool,
        action: str,
        reasons: list[str],
        penalties: dict[str, float],
        conf_cal: float,
        conf_final: float,
        size_multiplier: float,
        ctx: GateContext,
        cohort: str = "B",
    ) -> VetoDecision:
        now_ms = int(time.time() * 1000)
        hasher = hashlib.sha256()
        hasher.update(candidate.sig_id.encode())
        hasher.update(action.encode())
        for r in reasons:
            hasher.update(r.encode())
        for k in sorted(penalties.keys()):
            hasher.update(f"{k}:{penalties[k]:.3f}".encode())
        veto_hash = hasher.hexdigest()[:16]

        approved_notional = round(candidate.notional_inr * size_multiplier, 2)
        approved_risk_pct = round(candidate.risk_pct * size_multiplier, 6)
        news_clearance = "PASS" if not self.news_guard_enabled else ("BLOCKED" if ctx.has_structural_adverse_news else "PASS")

        return VetoDecision(
            sig_id=candidate.sig_id,
            ts=now_ms,
            passed=passed,
            action=action,
            conf_raw=candidate.conf_raw,
            conf_cal=conf_cal,
            conf_final=round(conf_final, 3),
            sub_scores=candidate.sub_scores,
            penalties=penalties,
            veto_reasons=reasons,
            veto_hash=veto_hash,
            news_clearance_id=news_clearance,
            candidate=candidate,
            size_multiplier=size_multiplier,
            approved_notional=approved_notional,
            approved_risk_pct=approved_risk_pct,
            cohort=cohort,
        )
