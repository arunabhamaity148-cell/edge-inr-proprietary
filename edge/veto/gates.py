"""EDGE/INR Veto Engine Gate Stack (G0 - G6).

Blueprint §3.1, §3.2, §3.5, §3.6:
- G0: Hard Kill (Killswitch, feed stale >60s, clock skew >1.5s, loss limits).
- G1: Market State (RVOL >95th, BTC DD >10%, stablecoin depeg, INR rail stress).
- G2: Venue/Rail (depth <6x notional @0.5%, spread >35 bps, premium |z|>3.2, dead-zone).
- G3: Positioning (same-direction funding |z|>2.0, OI spike >3 sigma).
- G4: News (structural adverse, macro blackout +/-20m).
- G5: Portfolio (concurrent positions >= 2, weekly count >= 8).
- G6: Operational (human ack latency degraded, SLA breach).
Short-circuits: G0/G1/G2 fail -> immediate hard rejection. G3..G6 apply score penalties.
"""

from dataclasses import dataclass, field
import hashlib
import time
from typing import Final, Literal

from edge.bus.schemas import Candidate, SubScores, VetoDecision
from edge.config import EdgeConfig


@dataclass
class GateContext:
    """Current market, exchange, and system state snapshot for gate evaluation."""

    kill_switch_active: bool = False
    feed_age_s: float = 0.0
    clock_skew_s: float = 0.0
    db_writable: bool = True
    loss_limit_breached: bool = False
    agent_heartbeat_dead: bool = False
    dead_agents: list[str] = field(default_factory=list)

    # G1 Market State
    rvol_pctl: float = 0.50
    btc_4h_drawdown: float = 0.0
    usdt_usd_dev: float = 0.0  # |USDT/USD - 1|
    usdt_inr_premium: float = 0.0  # USDT/INR stress

    # G2 Venue / Rail
    depth_mult_05pct: float = 10.0
    spread_bps: float = 15.0
    premium_abs_z: float = 0.5
    is_dead_zone: bool = False

    # G3 Positioning
    funding_abs_z: float = 0.0
    oi_spike_z: float = 0.0

    # G4 News
    has_structural_adverse_news: bool = False
    is_macro_blackout: bool = False
    news_clearance_id: str = "N-OK"

    # G5 Portfolio
    open_positions: int = 0
    signals_this_week: int = 0

    # G6 Operational
    ack_latency_p50_s: float = 30.0
    tier1_sla_breached: bool = False


class VetoEngine:
    """Executes ordered short-circuit gate validation G0-G6 on signal Candidates."""

    def __init__(self, config: EdgeConfig):
        self.config = config

    def evaluate(self, candidate: Candidate, ctx: GateContext) -> VetoDecision:
        """Run ordered evaluation of G0..G6 gates.

        Returns a frozen VetoDecision struct.
        """
        now_ms = int(time.time() * 1000)
        reasons: list[str] = []
        penalties: dict[str, float] = {}

        # ----------------------------------------------------
        # G0: HARD KILL (Zero tolerance, short-circuit)
        # ----------------------------------------------------
        if ctx.kill_switch_active:
            reasons.append("G0_KILL_SWITCH_ACTIVE")
        if ctx.agent_heartbeat_dead or ctx.dead_agents:
            dead_str = ",".join(ctx.dead_agents) if ctx.dead_agents else "UNKNOWN"
            reasons.append(f"G0_AGENT_HEARTBEAT_DEAD_{dead_str}")
        if ctx.feed_age_s > self.config.veto.feed_stale_max_s:
            reasons.append(f"G0_FEED_STALE_{ctx.feed_age_s:.1f}S")
        if ctx.clock_skew_s > self.config.veto.clock_skew_max_s:
            reasons.append(f"G0_CLOCK_SKEW_{ctx.clock_skew_s:.2f}S")
        if not ctx.db_writable:
            reasons.append("G0_DB_UNWRITABLE")
        if ctx.loss_limit_breached:
            reasons.append("G0_LOSS_LIMIT_BREACHED")

        if reasons:
            return self._build_decision(candidate, passed=False, action="VETO", reasons=reasons, penalties={}, conf_final=0.0, ctx=ctx)

        # ----------------------------------------------------
        # G1: MARKET STATE (Short-circuit)
        # ----------------------------------------------------
        if ctx.rvol_pctl > self.config.veto.rvol_pctl_hard:
            reasons.append(f"G1_RVOL_P95_{ctx.rvol_pctl:.2f}")
        if ctx.btc_4h_drawdown > self.config.veto.btc_dd_4h_hard:
            reasons.append(f"G1_BTC_DD_{ctx.btc_4h_drawdown*100:.1f}PCT")
        if ctx.usdt_usd_dev > 0.005:
            reasons.append(f"G1_USDT_DEPEG_{ctx.usdt_usd_dev*100:.2f}PCT")
        if ctx.usdt_inr_premium > self.config.veto.usdt_inr_prem_stress:
            reasons.append(f"G1_INR_RAIL_STRESS_{ctx.usdt_inr_premium*100:.2f}PCT")

        if reasons:
            return self._build_decision(candidate, passed=False, action="VETO", reasons=reasons, penalties={}, conf_final=0.0, ctx=ctx)

        # ----------------------------------------------------
        # G2: VENUE / RAIL (Short-circuit)
        # ----------------------------------------------------
        if ctx.depth_mult_05pct < self.config.veto.min_depth_mult:
            reasons.append(f"G2_THIN_DEPTH_{ctx.depth_mult_05pct:.1f}X")
        if ctx.spread_bps > self.config.veto.max_spread_bps:
            reasons.append(f"G2_WIDE_SPREAD_{ctx.spread_bps:.1f}BPS")
        if ctx.premium_abs_z > self.config.veto.premium_z_stress:
            reasons.append(f"G2_PREMIUM_Z_STRESS_{ctx.premium_abs_z:.2f}")
        if ctx.is_dead_zone:
            reasons.append("G2_DEAD_ZONE_HOURS")

        if reasons:
            return self._build_decision(candidate, passed=False, action="VETO", reasons=reasons, penalties={}, conf_final=0.0, ctx=ctx)

        # ----------------------------------------------------
        # G3: POSITIONING (Score penalty / Hard veto)
        # ----------------------------------------------------
        if ctx.funding_abs_z > self.config.veto.funding_abs_z_hard:
            reasons.append(f"G3_FUNDING_CROWDED_{ctx.funding_abs_z:.2f}")
        elif ctx.funding_abs_z > self.config.veto.funding_abs_z_penalty:
            penalties["G3_FUNDING_PENALTY"] = 0.15

        if ctx.oi_spike_z > self.config.veto.oi_spike_z_hard:
            reasons.append(f"G3_OI_SPIKE_{ctx.oi_spike_z:.2f}")

        # ----------------------------------------------------
        # G4: NEWS (Structural veto / Blackout)
        # ----------------------------------------------------
        if ctx.has_structural_adverse_news:
            reasons.append("G4_STRUCTURAL_ADVERSE_NEWS")
        if ctx.is_macro_blackout:
            reasons.append("G4_MACRO_BLACKOUT_WINDOW")

        # ----------------------------------------------------
        # G5: PORTFOLIO (Limits)
        # ----------------------------------------------------
        if ctx.open_positions >= self.config.risk.max_concurrent_positions:
            reasons.append(f"G5_MAX_POSITIONS_REACHED_{ctx.open_positions}")
        if ctx.signals_this_week >= self.config.risk.max_signals_per_week:
            reasons.append(f"G5_WEEKLY_SIGNALS_EXHAUSTED_{ctx.signals_this_week}")

        # ----------------------------------------------------
        # G6: OPERATIONAL
        # ----------------------------------------------------
        if ctx.tier1_sla_breached:
            reasons.append("G6_TIER1_SLA_BREACH")
        if ctx.ack_latency_p50_s > (candidate.ttl_s / 2.0):
            penalties["G6_HUMAN_LATENCY_PENALTY"] = 0.10

        # If any hard veto was recorded in G3..G6
        if reasons:
            return self._build_decision(candidate, passed=False, action="VETO", reasons=reasons, penalties=penalties, conf_final=0.0, ctx=ctx)

        # ----------------------------------------------------
        # COMPOSITE CONFIDENCE & LADDER (Blueprint §3.6)
        # ----------------------------------------------------
        conf_raw = candidate.conf_raw
        conf_cal = conf_raw  # Monotonic isotonic identity baseline

        # C_final = C_cal * product(1 - penalty_i)
        penalty_mult = 1.0
        for p in penalties.values():
            penalty_mult *= (1.0 - p)
        conf_final = conf_cal * penalty_mult

        # Ladder Classification
        if conf_final >= self.config.veto.min_confidence_fire:
            action = "FIRE_FULL"
            size_mult = 1.0
            passed = True
        elif conf_final >= self.config.veto.min_confidence_half_size:
            action = "FIRE_HALF"
            size_mult = 0.5
            passed = True
        elif conf_final >= self.config.veto.min_confidence_watchlist:
            action = "WATCHLIST"
            size_mult = 0.0
            passed = False
        else:
            action = "VETO"
            size_mult = 0.0
            passed = False
            reasons.append(f"CONFIDENCE_BELOW_THRESHOLD_{conf_final:.3f}")

        return self._build_decision(
            candidate=candidate,
            passed=passed,
            action=action,
            reasons=reasons,
            penalties=penalties,
            conf_final=conf_final,
            ctx=ctx,
            size_multiplier=size_mult,
        )

    def _build_decision(
        self,
        candidate: Candidate,
        passed: bool,
        action: str,
        reasons: list[str],
        penalties: dict[str, float],
        conf_final: float,
        ctx: GateContext,
        size_multiplier: float = 0.0,
    ) -> VetoDecision:
        """Construct deterministic VetoDecision with cryptographic audit hash."""
        now_ms = int(time.time() * 1000)
        audit_str = f"{candidate.sig_id}:{passed}:{action}:{','.join(reasons)}:{conf_final:.4f}:{now_ms}"
        veto_hash = hashlib.sha256(audit_str.encode("utf-8")).hexdigest()[:16]

        return VetoDecision(
            sig_id=candidate.sig_id,
            ts=now_ms,
            passed=passed,
            action=action,
            conf_raw=candidate.conf_raw,
            conf_cal=candidate.conf_raw,
            conf_final=conf_final,
            sub_scores=candidate.sub_scores,
            penalties=penalties,
            veto_reasons=reasons,
            veto_hash=veto_hash,
            news_clearance_id=ctx.news_clearance_id,
            candidate=candidate,
            size_multiplier=size_multiplier,
        )
