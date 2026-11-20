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
import time
from dataclasses import dataclass, field

from edge.bus.schemas import Candidate, VetoDecision
from edge.config import EdgeConfig

logger = logging.getLogger("edge.veto.gates")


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
        self.news_guard_enabled: bool = getattr(config.veto, "news_guard_enabled", True)
        if not self.news_guard_enabled:
            logger.warning("[VETO] News Guard is DISABLED (A/B Test).")
        else:
            logger.info("[VETO] News Guard is ENABLED.")

    def evaluate(self, candidate: Candidate, ctx: GateContext) -> VetoDecision:
        """Evaluate candidate against the complete 20 Gates and 6 Degraders using Probabilistic Scoring."""
        reasons: list[str] = []
        penalties: dict[str, float] = {}
        direction = candidate.dir.upper()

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

        # Signal TTL / Expiry Guard (P1-54)
        if candidate.ts > 1_000_000_000_000 and candidate.ttl_s > 0:
            now_ms = int(time.time() * 1000)
            signal_age_s = (now_ms - candidate.ts) / 1000.0
            if signal_age_s > candidate.ttl_s:
                penalties["VETO_SIGNAL_EXPIRED"] = 1.0
                reasons.append(f"VETO_SIGNAL_EXPIRED_{signal_age_s:.1f}S_GT_TTL_{candidate.ttl_s}S")

        # ====================================================
        # FAIL-CLOSED MISSING DATA GATES (P = 1.0)
        # ====================================================
        if not ctx.is_context_initialized or ctx.missing_data:
            penalties["FAIL_CLOSED_UNINITIALIZED"] = 1.0
            reasons.append("VETO_MISSING_DATA_UNINITIALIZED_CONTEXT")
        if ctx.feed_age_s is None or ctx.feed_age_s > self.config.veto.feed_stale_max_s:
            penalties["G19_FEED_STALE_MAX"] = 1.0
            reasons.append(f"G19_FEED_STALE_{ctx.feed_age_s if ctx.feed_age_s is not None else 'MISSING'}")
        if ctx.spread_bps is None:
            penalties["G11_MISSING_SPREAD"] = 1.0
            reasons.append("G11_MISSING_DATA_SPREAD")
        if ctx.depth_mult_05pct is None:
            penalties["G11_MISSING_DEPTH"] = 1.0
            reasons.append("G11_MISSING_DATA_DEPTH")

        # ====================================================
        # 20 GATES: PROBABILISTIC PENALTY SCORING (0.0 to 1.0)
        # ====================================================

        # G01: Funding against you
        fr_ann = ctx.funding_rate_ann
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

        # G04: OI Collapse
        if ctx.oi_delta_15m_z < -1.5:
            if ctx.oi_delta_15m_z >= -2.0:
                p_g04 = 0.15
            elif ctx.oi_delta_15m_z > -3.0:
                p_g04 = round(0.20 + 0.80 * (abs(ctx.oi_delta_15m_z) - 2.0) / 1.0, 3)
            else:
                p_g04 = 1.0
            penalties["G04_OI_COLLAPSE"] = p_g04
            reasons.append(f"G04_OI_COLLAPSE_{ctx.oi_delta_15m_z:.2f}Z")

        # G05: OI Squeeze Extreme
        if ctx.oi_delta_15m_z > 2.5 and ctx.is_counter_trend:
            if ctx.oi_delta_15m_z <= 3.0:
                p_g05 = 0.20
            elif ctx.oi_delta_15m_z < 4.0:
                p_g05 = round(min(1.0, 0.40 + (ctx.oi_delta_15m_z - 3.0) * 0.30), 3)
            else:
                p_g05 = 1.0
            penalties["G05_OI_SQUEEZE_EXTREME"] = p_g05
            reasons.append(f"G05_OI_SQUEEZE_EXTREME_{ctx.oi_delta_15m_z:.2f}Z")

        # G06: Cascade in Progress
        if ctx.cascade_intensity > 2.0:
            if ctx.cascade_intensity <= 3.0:
                p_g06 = round(0.25 * (ctx.cascade_intensity - 2.0), 3)
            elif ctx.cascade_intensity < 4.0:
                p_g06 = round(0.25 + 0.75 * (ctx.cascade_intensity - 3.0), 3)
            else:
                p_g06 = 1.0
            penalties["G06_CASCADE_IN_PROGRESS"] = p_g06
            reasons.append(f"G06_CASCADE_IN_PROGRESS_CI_{ctx.cascade_intensity:.2f}")

        # G07: Liquidation Geometry
        if ctx.liq_distance_sl_mult < 8.0:
            if ctx.liq_distance_sl_mult >= 6.0:
                p_g07 = round(0.50 * (8.0 - ctx.liq_distance_sl_mult) / 2.0, 3)
            else:
                p_g07 = 1.0
            penalties["G07_LIQUIDATION_TOO_CLOSE"] = p_g07
            reasons.append(f"G07_LIQUIDATION_TOO_CLOSE_{ctx.liq_distance_sl_mult:.1f}X_DSL")

        # G08: Effective Leverage & Margin Utilization Cap
        eff_lev = candidate.leverage if candidate.leverage > 1.0 else ctx.effective_leverage
        if eff_lev > 3.0:
            if eff_lev <= 3.5:
                p_lev = round(0.30 + (eff_lev - 3.0) * 0.40, 3)
            else:
                p_lev = 1.0
            penalties["G08_EFFECTIVE_LEVERAGE"] = p_lev
            reasons.append(f"G08_EFFECTIVE_LEVERAGE_EXCEEDED_{eff_lev:.1f}X")
        if ctx.margin_utilization > 0.25:
            if ctx.margin_utilization <= 0.35:
                p_margin = round(0.20 + (ctx.margin_utilization - 0.25) * 5.0, 3)
            else:
                p_margin = 1.0
            penalties["G08_MARGIN_UTILIZATION"] = p_margin
            reasons.append(f"G08_MARGIN_UTILIZATION_EXCEEDED_{ctx.margin_utilization*100:.1f}PCT")

        # G09: Basis Dislocation
        max_basis_z = max(abs(ctx.basis_ann_z), abs(ctx.fiat_premium_z))
        if max_basis_z > 2.5:
            if max_basis_z <= 3.5:
                p_g09 = round(0.20 + 0.30 * (max_basis_z - 2.5), 3)
            else:
                p_g09 = 1.0
            penalties["G09_BASIS_DISLOCATION"] = p_g09
            reasons.append(f"G09_BASIS_DISLOCATION_Z_{ctx.basis_ann_z:.1f}")

        # G10: Mark-Last Dislocation
        if ctx.mark_index_dislocation_bps > 35.0:
            if ctx.mark_index_dislocation_bps <= 50.0:
                p_g10 = 0.20
            else:
                p_g10 = round(min(1.0, 0.40 + (ctx.mark_index_dislocation_bps - 50.0) * 0.02), 3)
            penalties["G10_MARK_INDEX_DISLOCATION"] = p_g10
            reasons.append(f"G10_MARK_INDEX_DISLOCATION_{ctx.mark_index_dislocation_bps:.1f}BPS")

        # G11: Spread / Depth
        # Baseline soft threshold is 15.0 bps; extreme threshold is max_spread_bps (35.0 bps)
        max_spread = self.config.veto.max_spread_bps
        soft_spread_threshold = 15.0
        if ctx.spread_bps is not None and ctx.spread_bps > soft_spread_threshold:
            if ctx.spread_bps >= max_spread:
                p_spread = 1.0  # Extreme spread -> Hard Veto
            elif ctx.spread_bps <= 22.0:
                p_spread = round(0.20 + 0.15 * (ctx.spread_bps - soft_spread_threshold) / (22.0 - soft_spread_threshold), 3)
            else:
                p_spread = round(0.35 + 0.65 * (ctx.spread_bps - 22.0) / (max_spread - 22.0), 3)
            penalties["G11_WIDE_SPREAD"] = p_spread
            reasons.append(f"G11_WIDE_SPREAD_{ctx.spread_bps:.1f}BPS")

        min_depth = self.config.veto.min_depth_mult
        if ctx.depth_mult_05pct is not None and ctx.depth_mult_05pct < min_depth:
            if ctx.depth_mult_05pct < min_depth * 0.3:
                p_depth = 1.0
            else:
                p_depth = round(0.20 + 0.60 * (min_depth - ctx.depth_mult_05pct) / max(0.1, min_depth * 0.7), 3)
            penalties["G11_THIN_DEPTH"] = p_depth
            reasons.append(f"G11_THIN_DEPTH_{ctx.depth_mult_05pct:.1f}X")

        # G12: ADV Participation
        if ctx.adv_participation_ratio > 0.01:
            if ctx.adv_participation_ratio <= 0.02:
                p_g12 = 0.30
            else:
                p_g12 = 1.0
            penalties["G12_ADV_PARTICIPATION"] = p_g12
            reasons.append(f"G12_ADV_PARTICIPATION_EXCEEDED_{ctx.adv_participation_ratio*100:.2f}PCT")

        # G13: Fee / Carry vs Gross Edge
        if ctx.total_friction_bps >= ctx.gross_edge_bps:
            p_g13 = round(min(1.0, 0.40 + 0.60 * (ctx.total_friction_bps - ctx.gross_edge_bps) / max(1.0, ctx.gross_edge_bps)), 3)
            penalties["G13_FRICTION_EXCEEDS_EDGE"] = p_g13
            reasons.append(f"G13_FRICTION_EXCEEDS_EDGE_{ctx.total_friction_bps:.1f}_GE_{ctx.gross_edge_bps:.1f}BPS")

        # G14: Session / Thin Hours
        if ctx.is_dead_zone:
            penalties["G14_DEAD_ZONE"] = 0.20
            reasons.append("G14_DEAD_ZONE_HOURS")

        # G15: Event Veto / Blackout (News Guard / Macro Blackout / Structural Adverse News)
        if self.news_guard_enabled:
            if ctx.is_macro_blackout:
                penalties["G15_MACRO_BLACKOUT"] = 0.35
                reasons.append("G15_MACRO_EVENT_BLACKOUT")
            if ctx.has_structural_adverse_news:
                penalties["G15_ADVERSE_NEWS"] = 0.80
                reasons.append("G15_MACRO_EVENT_BLACKOUT")
        else:
            # A/B Test: News Guard is DISABLED. Bypass G4/G15 Hard Veto & set news penalties to 0.0
            penalties["G15_MACRO_BLACKOUT"] = 0.0
            penalties["G15_ADVERSE_NEWS"] = 0.0

        # G16: ADL Queue Top Band
        if ctx.adl_top_band_active:
            penalties["G16_ADL_TOP_BAND"] = 0.25
            reasons.append("G16_ADL_QUEUE_TOP_BAND")

        # G17: Correlation Cluster Cap
        if ctx.cluster_aggregate_risk_pct > 0.010:
            if ctx.cluster_aggregate_risk_pct <= 0.015:
                p_g17 = 0.30
            else:
                p_g17 = 1.0
            penalties["G17_CLUSTER_RISK"] = p_g17
            reasons.append(f"G17_CLUSTER_RISK_CAP_EXCEEDED_{ctx.cluster_aggregate_risk_pct*100:.2f}PCT")

        # G18: Circuit Loss Limits
        if ctx.loss_limit_breached or ctx.kill_switch_active:
            penalties["G18_LOSS_LIMIT"] = 1.0
            reasons.append("G18_LOSS_LIMIT_OR_KILLSWITCH_ACTIVE")

        # G19: Data Staleness & Agent Health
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
            penalties["G20_OPPOSITE_POSITION"] = 0.50
            reasons.append("G20_OPPOSITE_POSITION_CONFLICT")

        # ====================================================
        # 6 SOFT DEGRADERS (Apply score penalties & size scalers)
        # ====================================================
        size_multiplier = 1.0

        # S1: Vol regime CHAOTIC
        if ctx.vol_regime == "CHAOTIC":
            penalties["S1_VOL_CHAOTIC"] = 0.15
            size_multiplier *= 0.50

        # S2: High Fragility Index
        if ctx.fragility_index > 1.5:
            p_s2 = round(min(0.25, 0.15 * (ctx.fragility_index - 1.5)), 3)
            penalties["S2_FRAGILITY_HIGH"] = p_s2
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
        # PROBABILISTIC COMPOSITE SCORING & FIRING LOGIC
        # Final Score = (Weighted Edge Score) - (Total Penalty Score)
        # Threshold: Final Score >= 0.75 triggers trade firing.
        # ====================================================
        weighted_edge_score = candidate.conf_raw
        total_penalty = round(sum(penalties.values()), 3)
        final_score = round(weighted_edge_score - total_penalty, 3)

        has_hard_veto = any(p >= 1.0 for p in penalties.values())

        if not has_hard_veto and final_score >= 0.75:
            passed = True
            if final_score >= 0.85:
                action = "FIRE_T1"
                size_multiplier = round(size_multiplier * 1.0, 3)
            elif final_score >= 0.78:
                action = "FIRE_T2"
                size_multiplier = round(size_multiplier * 0.75, 3)
            else:
                action = "FIRE_T3"
                size_multiplier = round(size_multiplier * 0.50, 3)
        else:
            action = "VETO"
            passed = False
            size_multiplier = 0.0
            if final_score < 0.75 and not any("SCORE_BELOW_THRESHOLD" in r for r in reasons):
                reasons.append(f"FINAL_SCORE_BELOW_THRESHOLD_{final_score:.3f}_LT_0.75")

        conf_final = max(0.0, final_score)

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

        approved_notional = round(candidate.notional_inr * size_multiplier, 2)
        approved_risk_pct = round(candidate.risk_pct * size_multiplier, 6)
        news_clearance = "PASS" if not self.news_guard_enabled else ("BLOCKED" if ctx.has_structural_adverse_news else "PASS")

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
            news_clearance_id=news_clearance,
            candidate=candidate,
            size_multiplier=size_multiplier,
            approved_notional=approved_notional,
            approved_risk_pct=approved_risk_pct,
        )
