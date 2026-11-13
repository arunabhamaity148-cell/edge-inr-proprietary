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

from dataclasses import dataclass, field
import hashlib
import time
from typing import Any

from edge.bus.schemas import Candidate, SubScores, VetoDecision
from edge.config import EdgeConfig


@dataclass
class GateContext:
    """Complete futures market, risk ledger, and system state snapshot."""

    is_context_initialized: bool = True
    missing_data: bool = False
    kill_switch_active: bool = False
    feed_age_s: float | None = 0.0
    clock_skew_s: float = 0.0
    db_writable: bool = True
    loss_limit_breached: bool = False
    agent_heartbeat_dead: bool = False
    dead_agents: list[str] = field(default_factory=list)

    # G01-G02 Funding
    funding_rate_ann: float = 0.0  # Annualized funding rate
    funding_flipped_recently: bool = False

    # G03 EV Hurdle
    ev_net_bps: float = 0.0  # Fail-Closed: 0.0 ensures unprovided EV fails G03
    min_ev_hurdle_bps: float = 15.0

    # G04-G05 Open Interest
    oi_delta_15m_z: float = 0.0
    is_counter_trend: bool = False

    # G06 Cascade Intensity
    cascade_intensity: float = 0.0  # CI > 3.0 indicates active cascade

    # G07-G08 Leverage & Liquidation Geometry
    liq_distance_sl_mult: float = 10.0  # Distance to liquidation / d_sl (must be >= 8.0)
    effective_leverage: float = 1.0  # L_eff = Notional / Equity (must be <= 3.0)
    margin_utilization: float = 0.10  # Isolated margin / wallet (must be <= 0.25)

    # G09-G10 Basis & Mark
    basis_ann_z: float = 0.0
    fiat_premium_z: float = 0.0
    mark_index_dislocation_bps: float = 2.0

    # G11-G13 Liquidity & Costs
    spread_bps: float | None = 15.0
    depth_mult_05pct: float | None = 10.0
    adv_participation_ratio: float = 0.005  # Notional / 20d ADV (must be <= 0.01)
    gross_edge_bps: float = 25.0
    total_friction_bps: float = 8.0

    # G14-G17 Session & Portfolio
    is_dead_zone: bool = False
    is_macro_blackout: bool = False
    adl_top_band_active: bool = False
    cluster_aggregate_risk_pct: float = 0.005  # Must be <= 0.010 (1.0% equity)
    opposite_position_exists: bool = False

    # Legacy & News
    rvol_pctl: float = 0.50
    btc_4h_drawdown: float = 0.0
    has_structural_adverse_news: bool = False
    open_positions: int = 0
    signals_this_week: int = 0

    # Soft Degraders S1-S6
    vol_regime: str = "TRENDING"  # "COMPRESSED" | "TRENDING" | "CHAOTIC"
    fragility_index: float = 0.8  # FRAG (I9), if > 1.5 triggers S2
    quadrant_stable: bool = True  # I2, if False triggers S3
    calibration_drift_pct: float = 0.0  # If > 10% triggers S4
    consecutive_losses: int = 0  # If >= 3 triggers S5
    is_probationary_instrument: bool = False  # Triggers S6


class VetoEngine:
    """SNIPER v2: 20 Hard Gates + 6 Soft Degraders."""

    def __init__(self, config: EdgeConfig) -> None:
        self.config = config

    def evaluate(self, candidate: Candidate, ctx: GateContext) -> VetoDecision:
        """Evaluate candidate against the complete 20 Hard Gates and 6 Soft Degraders."""
        reasons: list[str] = []
        penalties: dict[str, float] = {}
        direction = candidate.dir.upper()

        # ====================================================
        # CANDIDATE SANITY & GEOMETRY VERIFICATION (Fail-Closed)
        # ====================================================
        if candidate.entry_lo <= 0.0 or candidate.entry_hi <= 0.0 or candidate.sl <= 0.0:
            reasons.append("VETO_INVALID_PRICE_ZERO")
        if candidate.risk_pct <= 0.0 or candidate.risk_pct > 0.05:
            reasons.append(f"VETO_RISK_PCT_OUT_OF_BOUNDS_{candidate.risk_pct*100:.1f}PCT")
        if direction == "LONG" and candidate.sl >= candidate.entry_lo:
            reasons.append("VETO_INVALID_GEOMETRY_LONG_SL_ABOVE_ENTRY")
        elif direction == "SHORT" and candidate.sl <= candidate.entry_hi:
            reasons.append("VETO_INVALID_GEOMETRY_SHORT_SL_BELOW_ENTRY")

        # ====================================================
        # FAIL-CLOSED MISSING DATA GATES
        # ====================================================
        if not ctx.is_context_initialized or ctx.missing_data:
            reasons.append("VETO_MISSING_DATA_UNINITIALIZED_CONTEXT")
        if ctx.feed_age_s is None or ctx.feed_age_s > self.config.veto.feed_stale_max_s:
            reasons.append(f"G19_FEED_STALE_{ctx.feed_age_s if ctx.feed_age_s is not None else 'MISSING'}")
        if ctx.spread_bps is None:
            reasons.append("G11_MISSING_DATA_SPREAD")
        if ctx.depth_mult_05pct is None:
            reasons.append("G11_MISSING_DATA_DEPTH")

        # ====================================================
        # 20 HARD GATES (Instant Short-Circuit REJECT)
        # ====================================================

        # G01: Funding against you
        if direction == "LONG" and ctx.funding_rate_ann > 0.25:
            reasons.append(f"G01_FUNDING_AGAINST_LONG_{ctx.funding_rate_ann*100:.1f}PCT")
        elif direction == "SHORT" and ctx.funding_rate_ann < -0.25:
            reasons.append(f"G01_FUNDING_AGAINST_SHORT_{ctx.funding_rate_ann*100:.1f}PCT")

        # G02: Funding flip risk
        if ctx.funding_flipped_recently:
            reasons.append("G02_FUNDING_FLIP_RISK")

        # G03: EV Hurdle (Institutional: >= 15.0 bps futures / >= 150.0 bps spot)
        eff_hurdle = candidate.hurdle if candidate.hurdle > 0 else ctx.min_ev_hurdle_bps
        hurdle_floor = 15.0 if candidate.is_futures else 150.0
        eff_hurdle = max(hurdle_floor, eff_hurdle)

        eff_ev = candidate.ev_net if candidate.ev_net > 0 else (ctx.ev_net_bps if ctx.ev_net_bps is not None else 0.0)
        if eff_ev <= 0.0:
            reasons.append("G03_SUB_HURDLE_EV_MISSING")
        elif eff_ev < eff_hurdle:
            reasons.append(f"G03_EV_HURDLE_FAILED_{eff_ev:.1f}_LT_{eff_hurdle:.1f}BPS")

        # G04: OI Collapse
        if ctx.oi_delta_15m_z < -2.0:
            reasons.append(f"G04_OI_COLLAPSE_{ctx.oi_delta_15m_z:.2f}Z")

        # G05: OI Squeeze Extreme
        if ctx.oi_delta_15m_z > 3.0 and ctx.is_counter_trend:
            reasons.append(f"G05_OI_SQUEEZE_EXTREME_{ctx.oi_delta_15m_z:.2f}Z")

        # G06: Cascade in Progress
        if ctx.cascade_intensity > 3.0:
            reasons.append(f"G06_CASCADE_IN_PROGRESS_CI_{ctx.cascade_intensity:.2f}")

        # G07: Liquidation Geometry
        if ctx.liq_distance_sl_mult < 8.0:
            reasons.append(f"G07_LIQUIDATION_TOO_CLOSE_{ctx.liq_distance_sl_mult:.1f}X_DSL")

        # G08: Effective Leverage Cap
        eff_lev = candidate.leverage if candidate.leverage > 1.0 else ctx.effective_leverage
        if eff_lev > 3.0:
            reasons.append(f"G08_EFFECTIVE_LEVERAGE_EXCEEDED_{eff_lev:.1f}X")
        if ctx.margin_utilization > 0.25:
            reasons.append(f"G08_MARGIN_UTILIZATION_EXCEEDED_{ctx.margin_utilization*100:.1f}PCT")

        # G09: Basis Dislocation
        if abs(ctx.basis_ann_z) > 3.0 or abs(ctx.fiat_premium_z) > 3.0:
            reasons.append(f"G09_BASIS_DISLOCATION_Z_{ctx.basis_ann_z:.1f}")

        # G10: Mark-Last Dislocation
        if ctx.mark_index_dislocation_bps > 50.0:
            reasons.append(f"G10_MARK_INDEX_DISLOCATION_{ctx.mark_index_dislocation_bps:.1f}BPS")

        # G11: Spread / Depth
        if ctx.spread_bps is not None and ctx.spread_bps > self.config.veto.max_spread_bps:
            reasons.append(f"G11_WIDE_SPREAD_{ctx.spread_bps:.1f}BPS")
        if ctx.depth_mult_05pct is not None and ctx.depth_mult_05pct < self.config.veto.min_depth_mult:
            reasons.append(f"G11_THIN_DEPTH_{ctx.depth_mult_05pct:.1f}X")

        # G12: ADV Participation
        if ctx.adv_participation_ratio > 0.01:
            reasons.append(f"G12_ADV_PARTICIPATION_EXCEEDED_{ctx.adv_participation_ratio*100:.2f}PCT")

        # G13: Fee / Carry vs Gross Edge
        if ctx.total_friction_bps >= ctx.gross_edge_bps:
            reasons.append(f"G13_FRICTION_EXCEEDS_EDGE_{ctx.total_friction_bps:.1f}_GE_{ctx.gross_edge_bps:.1f}BPS")

        # G14: Session / Thin Hours
        if ctx.is_dead_zone:
            reasons.append("G14_DEAD_ZONE_HOURS")

        # G15: Event Veto / Blackout
        if ctx.is_macro_blackout or ctx.has_structural_adverse_news:
            reasons.append("G15_MACRO_EVENT_BLACKOUT")

        # G16: ADL Queue Top Band
        if ctx.adl_top_band_active:
            reasons.append("G16_ADL_QUEUE_TOP_BAND")

        # G17: Correlation Cluster Cap
        if ctx.cluster_aggregate_risk_pct > 0.010:
            reasons.append(f"G17_CLUSTER_RISK_CAP_EXCEEDED_{ctx.cluster_aggregate_risk_pct*100:.2f}PCT")

        # G18: Circuit Loss Limits
        if ctx.loss_limit_breached or ctx.kill_switch_active:
            reasons.append("G18_LOSS_LIMIT_OR_KILLSWITCH_ACTIVE")

        # G19: Data Staleness & Agent Health
        if ctx.feed_age_s is not None and ctx.feed_age_s > self.config.veto.feed_stale_max_s:
            if not any("G19_FEED_STALE" in r for r in reasons):
                reasons.append(f"G19_FEED_STALE_{ctx.feed_age_s:.1f}S")
        if ctx.agent_heartbeat_dead or ctx.dead_agents:
            dead_str = ",".join(ctx.dead_agents) if ctx.dead_agents else "UNKNOWN"
            reasons.append(f"G19_AGENT_HEARTBEAT_DEAD_{dead_str}")

        # G20: Position-State Conflict
        if ctx.opposite_position_exists:
            reasons.append("G20_OPPOSITE_POSITION_CONFLICT")

        # If any hard gate triggered -> Immediate VETO
        if reasons:
            return self._build_decision(
                candidate=candidate,
                passed=False,
                action="VETO",
                reasons=reasons,
                penalties={},
                conf_final=0.0,
                size_multiplier=0.0,
                ctx=ctx,
            )

        # ====================================================
        # 6 SOFT DEGRADERS (Apply score penalties & size scalers)
        # ====================================================
        size_multiplier = 1.0

        # S1: Vol regime CHAOTIC
        if ctx.vol_regime == "CHAOTIC":
            penalties["S1_VOL_CHAOTIC"] = 0.20
            size_multiplier *= 0.50

        # S2: High Fragility Index
        if ctx.fragility_index > 1.5:
            penalties["S2_FRAGILITY_HIGH"] = 0.15
            size_multiplier *= 1.0 / (1.0 + 0.35 * (ctx.fragility_index - 1.5))

        # S3: Quadrant Instability
        if not ctx.quadrant_stable:
            penalties["S3_QUADRANT_UNSTABLE"] = 0.10

        # S4: Calibration Drift
        if ctx.calibration_drift_pct > 0.10:
            penalties["S4_CALIBRATION_DRIFT"] = 0.15
            size_multiplier *= 0.75

        # S5: Consecutive Loss Derate
        if ctx.consecutive_losses >= 3:
            penalties["S5_CONSECUTIVE_LOSS_DERATE"] = 0.20
            size_multiplier *= 0.50

        # S6: Low-liquidity Instrument Probation
        if ctx.is_probationary_instrument:
            penalties["S6_PROBATIONARY_INSTRUMENT"] = 0.10
            size_multiplier *= 0.70

        # ====================================================
        # COMPOSITE CONFIDENCE & DYNAMIC RISK TIERS (§2.4)
        # ====================================================
        conf_raw = candidate.conf_raw
        penalty_mult = 1.0
        for p_val in penalties.values():
            penalty_mult *= (1.0 - p_val)

        conf_final = conf_raw * penalty_mult

        # Section 2.4 Dynamic Tiers:
        # T1: C >= 0.78 -> 0.60% base risk
        # T2: 0.68 - 0.78 -> 0.35% base risk
        # T3: 0.58 - 0.68 -> 0.20% base risk
        # < 0.58 -> NO TRADE (Log only)
        if conf_final >= 0.78:
            action = "FIRE_T1"
            passed = True
        elif conf_final >= 0.68:
            action = "FIRE_T2"
            passed = True
        elif conf_final >= 0.58:
            action = "FIRE_T3"
            passed = True
            size_multiplier *= 0.60
        else:
            action = "VETO"
            passed = False
            reasons.append(f"CONFIDENCE_BELOW_T3_{conf_final:.3f}")
            size_multiplier = 0.0

        return self._build_decision(
            candidate=candidate,
            passed=passed,
            action=action,
            reasons=reasons,
            penalties=penalties,
            conf_final=conf_final,
            size_multiplier=round(size_multiplier, 3),
            ctx=ctx,
        )

    def _build_decision(
        self,
        candidate: Candidate,
        passed: bool,
        action: str,
        reasons: list[str],
        penalties: dict[str, float],
        conf_final: float,
        size_multiplier: float,
        ctx: GateContext,
    ) -> VetoDecision:
        now_ms = int(time.time() * 1000)
        # Merkle audit hash
        hasher = hashlib.sha256()
        hasher.update(candidate.sig_id.encode())
        hasher.update(action.encode())
        for r in reasons:
            hasher.update(r.encode())
        veto_hash = hasher.hexdigest()[:16]

        return VetoDecision(
            sig_id=candidate.sig_id,
            ts=now_ms,
            passed=passed,
            action=action,
            conf_raw=candidate.conf_raw,
            conf_cal=candidate.conf_raw,
            conf_final=round(conf_final, 3),
            sub_scores=candidate.sub_scores,
            penalties=penalties,
            veto_reasons=reasons,
            veto_hash=veto_hash,
            news_clearance_id="PASS" if not ctx.has_structural_adverse_news else "BLOCKED",
            candidate=candidate,
            size_multiplier=size_multiplier,
        )
