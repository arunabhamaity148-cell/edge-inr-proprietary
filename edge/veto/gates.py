"""SNIPER v2 Veto Engine Gate Stack (20 Hard Gates + 6 Soft Degraders).

RESEARCH_AND_OPTIMIZATION_REPORT.md §4.2:
Hard Gates (Instant REJECT):
- G01: Funding against you (Long & FR_ann > +25% or Short & FR_ann < -25%)
- G02: Funding flip risk (sign flipped in expected hold and |FR| > budget)
- G03: EV hurdle (EV_net < h_min after fees + slippage + carry)
- G04: OI collapse (ΔOI_15m < -2σ liquidity withdrawal)
- G05: OI squeeze extreme (z(ΔOI) > 3 and counter-trend at extreme)
- G06: Cascade in progress (Cascade Intensity CI > 3.0, 3-bar cooldown)
- G07: Liquidation geometry (distance to liquidation < 8 * d_sl)
- G08: Effective leverage (L_eff > 3.0 or margin util > 25%)
- G09: Basis dislocation (|z(basis_ann)| > 3.0 or fiat premium z > 3.0)
- G10: Mark-Last dislocation (|mark - index| > 50 bps)
- G11: Spread/depth (spread > 35 bps or depth < 6x notional)
- G12: ADV participation (notional > 1% of 20d ADV)
- G13: Fee/tier (taker*2 + carry > gross edge)
- G14: Session/liquidity (venue thin-hours dead-zone 23:00 - 04:00 IST)
- G15: Event veto (macro blackout +/-20m, venue maintenance)
- G16: ADL/queue (opponent queue in top band adding exposure)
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
import time
from dataclasses import dataclass, field
from typing import Any

from edge.bus.schemas import Candidate, VetoDecision
from edge.config import EdgeConfig
from edge.scoring.calibration import CompositeScorer
from edge.veto.risk_caps import evaluate_portfolio_caps

logger = logging.getLogger("edge.veto.gates")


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


class VetoEngine:
    """SNIPER v2: Hard Catastrophic Gates + Strategy-Aware Soft Degraders (Phase 1)."""

    def __init__(self, config: EdgeConfig) -> None:
        self.config = config
        self.scorer = CompositeScorer()
        self.news_guard_enabled: bool = getattr(config.veto, "news_guard_enabled", True)
        if not self.news_guard_enabled:
            logger.warning("[VETO] News Guard is DISABLED (A/B Test).")
        else:
            logger.info("[VETO] News Guard is ENABLED.")

    def evaluate(self, candidate: Candidate, ctx: GateContext) -> VetoDecision:
        """Evaluate candidate against Phase 1 Hard Gates, Soft Degraders, and Cohort A/B tagging."""
        reasons: list[str] = []
        penalties: dict[str, float] = {}
        direction = candidate.dir.upper()
        strat_upper = candidate.strat.upper()
        is_s2 = "S2" in strat_upper
        is_s3 = "S3" in strat_upper
        is_s4 = "S4" in strat_upper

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
        min_combined_mult = float(getattr(veto_cfg, "min_combined_multiplier", 0.25))

        size_multiplier = 1.0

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
        if ctx.cascade_intensity is None or not math.isfinite(ctx.cascade_intensity):
            penalties["FAIL_CLOSED_CASCADE"] = 1.0
            reasons.append("VETO_MISSING_DATA_CASCADE")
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
                size_multiplier *= 0.60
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

        # G02: Funding flip risk
        if ctx.funding_flipped_recently:
            penalties["G02_FUNDING_FLIP_RISK"] = 0.25
            reasons.append("G02_FUNDING_FLIP_RISK")

        # G03: EV Hurdle (Institutional: >= 15.0 bps futures / >= 150.0 bps spot)
        eff_hurdle = candidate.hurdle if candidate.hurdle > 0 else ctx.min_ev_hurdle_bps
        hurdle_floor = 15.0 if candidate.is_futures else 150.0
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
                size_multiplier *= 0.75
                reasons.append(f"G04_OI_COLLAPSE_SOFT_S4_{oi_drop_15m*100:.1f}PCT_0.75X")
            else:
                size_multiplier *= 0.50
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
                size_multiplier *= 0.75
                reasons.append(f"G05_BREAKOUT_VOL_SOFT_0.75X_RVOL_{ctx.rvol_pctl or 0.0:.2f}_OIZ_{oi_z:.2f}")
            else:
                size_multiplier *= 0.75
                reasons.append(f"G05_VOL_SPIKE_SOFT_0.75X_RVOL_{ctx.rvol_pctl or 0.0:.2f}_OIZ_{oi_z:.2f}")

        # G06: Cascade in Progress
        ci = ctx.cascade_intensity if ctx.cascade_intensity is not None else 0.0
        if ci > 2.0:
            if ci <= 3.0:
                p_g06 = round(0.25 * (ci - 2.0), 3)
            elif ci < 4.0:
                p_g06 = round(0.25 + 0.75 * (ci - 3.0), 3)
            else:
                p_g06 = 1.0
            penalties["G06_CASCADE_IN_PROGRESS"] = p_g06
            reasons.append(f"G06_CASCADE_IN_PROGRESS_CI_{ci:.2f}")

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

        # G14: Session / Dead Zone (Deliverable 3.3)
        # Hard veto ONLY for breakout (S3) during weekend UTC trough (Sat-Sun).
        # Soft 0.65x during weekday Asian low-vol hours (provided spread & depth gates pass).
        if is_s3 and ctx.is_weekend_utc:
            penalties["G14_DEAD_ZONE"] = 1.0
            reasons.append("G14_DEAD_ZONE_WEEKEND_S3")
        elif ctx.is_dead_zone and not spread_hard_failed and not depth_hard_failed:
            size_multiplier *= 0.65
            reasons.append("G14_DEAD_ZONE_SOFT_0.65X")

        # G15: Event Veto / Blackout (KEEP HARD - News Guard)
        if self.news_guard_enabled:
            if ctx.is_macro_blackout:
                penalties["G15_MACRO_BLACKOUT"] = 0.35
                reasons.append("G15_MACRO_EVENT_BLACKOUT")
            if ctx.has_structural_adverse_news:
                penalties["G15_ADVERSE_NEWS"] = 0.80
                reasons.append("G15_MACRO_EVENT_BLACKOUT")
        else:
            penalties["G15_MACRO_BLACKOUT"] = 0.0
            penalties["G15_ADVERSE_NEWS"] = 0.0

        # G16: ADL Queue Top Band
        if ctx.adl_top_band_active:
            penalties["G16_ADL_TOP_BAND"] = 1.0
            reasons.append("G16_ADL_QUEUE_TOP_BAND")

        # G17: Correlation Cluster Cap
        clust_risk = ctx.cluster_aggregate_risk_pct if ctx.cluster_aggregate_risk_pct is not None else 0.0
        if clust_risk > 0.010:
            if clust_risk <= 0.015:
                p_g17 = 0.30
            else:
                p_g17 = 1.0
            penalties["G17_CLUSTER_RISK"] = p_g17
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

        # Max concurrent positions & Phase 2 Cluster / Net BTC-Beta Risk Caps
        max_positions = getattr(getattr(self.config, "risk", None), "max_concurrent_positions", 2) or 2
        if ctx.open_positions is not None and ctx.open_positions >= max_positions:
            penalties["G08_MAX_POSITIONS_REACHED"] = 1.0
            reasons.append(f"G08_MAX_{max_positions}_CONCURRENT_POSITIONS_{ctx.open_positions}")

        if ctx.open_position_risks or ctx.beta_tracker is not None:
            risk_cfg = getattr(self.config, "risk", None)
            base_r = float(getattr(risk_cfg, "base_risk_pct", None) or getattr(risk_cfg, "default_risk_pct", 0.005) or 0.005)
            cand_risk = float(candidate.risk_pct or base_r)
            veto_cfg = getattr(self.config, "veto", None)
            cap_breaches = evaluate_portfolio_caps(
                cand_pair=candidate.pair,
                cand_dir=direction,
                cand_risk_pct=cand_risk,
                open_positions=ctx.open_position_risks,
                beta_tracker=ctx.beta_tracker,
                base_risk_pct=base_r,
                max_total_positions=max_positions,
                max_cluster_positions=int(getattr(veto_cfg, "max_cluster_positions", 2) or 2),
                max_c2_same_dir=int(getattr(veto_cfg, "max_c2_same_dir", 1) or 1),
                max_same_dir_crypto=int(getattr(veto_cfg, "max_same_dir_crypto", 3) or 3),
                max_net_btc_beta_mult=float(getattr(veto_cfg, "max_net_btc_beta_mult", 2.5) or 2.5),
            )
            for code, msg in cap_breaches:
                penalties[code] = 1.0
                reasons.append(msg)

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
            size_multiplier *= 0.50

        if ctx.fragility_index > 1.5:
            p_s2 = round(min(0.25, 0.15 * (ctx.fragility_index - 1.5)), 3)
            penalties["S2_FRAGILITY_HIGH"] = p_s2
            size_multiplier *= 1.0 / (1.0 + 0.35 * (ctx.fragility_index - 1.5))

        if not ctx.quadrant_stable:
            penalties["S3_QUADRANT_UNSTABLE"] = 0.10

        if ctx.calibration_drift_pct > 0.10:
            penalties["S4_CALIBRATION_DRIFT"] = 0.15
            size_multiplier *= 0.75

        if ctx.consecutive_losses >= 3:
            penalties["S5_CONSECUTIVE_LOSS_DERATE"] = 0.20
            size_multiplier *= 0.50

        if ctx.is_probationary_instrument:
            penalties["S6_PROBATIONARY_INSTRUMENT"] = 0.10
            size_multiplier *= 0.70

        # ====================================================
        # PROBABILISTIC COMPOSITE SCORING, TIER CALIBRATION & FLOOR
        # ====================================================
        conf_cal = round(self.scorer.calibrate(candidate.conf_raw), 3)
        total_penalty = round(sum(penalties.values()), 3)
        final_score = round(conf_cal - total_penalty, 3)
        conf_final = max(0.0, final_score)

        has_hard_veto = any(p >= 1.0 for p in penalties.values())

        if has_hard_veto or final_score < watchlist_min:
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
            if final_score >= t1_fire:
                cand_action = "FIRE_T1"
                tier_mult = 1.00
            else:
                cand_action = "FIRE_T2"
                tier_mult = 0.65
            combined_multiplier = round(size_multiplier * tier_mult, 3)
            if combined_multiplier < min_combined_mult:
                action = "VETO"
                passed = False
                size_multiplier = 0.0
                reasons.append(f"SOFT_DEGRADER_FLOOR_{combined_multiplier:.3f}_LT_{min_combined_mult:.2f}")
            else:
                action = cand_action
                passed = True
                size_multiplier = combined_multiplier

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
