"""A5 (Cost Modeler) - SNIPER v2 Futures Friction & EV Hurdle Engine.

Calculates Futures fees, funding carry drag, square-root market impact,
and enforces the strict institutional EV_net hurdle from Section 2.6 of
RESEARCH_AND_OPTIMIZATION_REPORT.md:
  EV_net = p * E[win_bps] - (1-p) * E[loss_bps] - [2*fee + slippage + carry] >= h_min
"""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class CostBreakdown:
    notional_inr: float
    taker_fee_inr: float
    spread_cost_inr: float
    slippage_impact_inr: float
    tds_inr: float
    total_friction_inr: float
    friction_bps: float
    gross_target_pct: float
    tax_drag_inr: float
    net_expected_profit_inr: float
    is_viable: bool
    rejection_reason: str = ""


@dataclass(frozen=True)
class FuturesEVResult:
    ev_net_bps: float
    hurdle_bps: float
    fee_bps: float
    spread_bps: float
    slippage_bps: float
    carry_bps: float
    gross_edge_bps: float
    carry_to_edge_ratio: float
    approved: bool
    rejection_reason: str = ""


class CostModeler:
    """Agent A5: Institutional Transaction Cost, Carry & EV Hurdle Gatekeeper."""

    def __init__(
        self,
        default_taker_fee_pct: float = 0.0020,  # Spot 0.20% per leg
        futures_taker_fee_bps: float = 5.0,  # Futures 0.05% = 5 bps per leg
        futures_maker_fee_bps: float = 2.0,  # Futures 0.02% = 2 bps per leg
        tds_rate_pct: float = 0.010,  # 1.0% TDS (spot)
        vda_tax_rate_pct: float = 0.312,  # 30% flat tax + 4% cess
        min_expected_move_pct: float = 0.015,  # 1.5% minimum expected move (150 bps spot hurdle)
        impact_coefficient: float = 0.01,  # gamma for sqrt market impact
        min_ev_hurdle_bps: float = 15.0,  # Institutional Futures hurdle: h_min >= 15.0 bps
        min_spot_hurdle_bps: float = 150.0,  # Institutional Spot hurdle: h_min >= 150.0 bps
    ) -> None:
        self.default_taker_fee_pct = default_taker_fee_pct
        self.futures_taker_fee_bps = futures_taker_fee_bps
        self.futures_maker_fee_bps = futures_maker_fee_bps
        self.tds_rate_pct = tds_rate_pct
        self.vda_tax_rate_pct = vda_tax_rate_pct
        self.min_expected_move_pct = min_expected_move_pct
        self.impact_coefficient = impact_coefficient
        self.min_ev_hurdle_bps = min_ev_hurdle_bps
        self.min_spot_hurdle_bps = min_spot_hurdle_bps

    def evaluate_cost(
        self,
        notional_inr: float,
        entry_price: float,
        tp1_price: float,
        spread_bps: float,
        adv_1h_inr: float = 5000000.0,
        is_maker: bool = False,
    ) -> CostBreakdown:
        """Spot/Legacy cost evaluation with TDS and VDA tax drag."""
        if notional_inr <= 0 or entry_price <= 0:
            return CostBreakdown(
                notional_inr=max(0.0, notional_inr),
                taker_fee_inr=0.0,
                spread_cost_inr=0.0,
                slippage_impact_inr=0.0,
                tds_inr=0.0,
                total_friction_inr=0.0,
                friction_bps=0.0,
                gross_target_pct=0.0,
                tax_drag_inr=0.0,
                net_expected_profit_inr=0.0,
                is_viable=False,
                rejection_reason="Invalid notional or entry price (<= 0)",
            )

        fee_rate = 0.0005 if is_maker else self.default_taker_fee_pct
        taker_fee = notional_inr * fee_rate * 2.0
        effective_spread_bps = max(0.0, spread_bps)
        spread_cost = notional_inr * (effective_spread_bps / 10000.0)

        adv = max(100000.0, adv_1h_inr)
        participation = min(1.0, notional_inr / adv)
        slippage_pct = self.impact_coefficient * math.sqrt(participation)
        slippage_cost = notional_inr * slippage_pct

        tds_cost = notional_inr * self.tds_rate_pct
        total_friction = taker_fee + spread_cost + slippage_cost + tds_cost
        friction_bps = (total_friction / notional_inr) * 10000.0 if notional_inr > 0 else 0.0

        target_distance = abs(tp1_price - entry_price)
        gross_target_pct = target_distance / entry_price if entry_price > 0 else 0.0
        gross_profit_inr = notional_inr * gross_target_pct

        tax_drag = gross_profit_inr * self.vda_tax_rate_pct if gross_profit_inr > 0 else 0.0
        net_profit = gross_profit_inr - total_friction - tax_drag

        is_viable = True
        rejection_reason = ""
        if gross_target_pct < self.min_expected_move_pct:
            is_viable = False
            rejection_reason = (
                f"Gross target move {gross_target_pct*100:.2f}% below min threshold "
                f"{self.min_expected_move_pct*100:.2f}%"
            )
        elif net_profit <= 0:
            is_viable = False
            rejection_reason = (
                f"Negative net EV ({net_profit:.2f} INR) after friction "
                f"({total_friction:.2f} INR) and tax drag ({tax_drag:.2f} INR)"
            )

        return CostBreakdown(
            notional_inr=notional_inr,
            taker_fee_inr=round(taker_fee, 2),
            spread_cost_inr=round(spread_cost, 2),
            slippage_impact_inr=round(slippage_cost, 2),
            tds_inr=round(tds_cost, 2),
            total_friction_inr=round(total_friction, 2),
            friction_bps=round(friction_bps, 1),
            gross_target_pct=round(gross_target_pct, 4),
            tax_drag_inr=round(tax_drag, 2),
            net_expected_profit_inr=round(net_profit, 2),
            is_viable=is_viable,
            rejection_reason=rejection_reason,
        )

    def evaluate_futures_ev(
        self,
        side: str,  # "LONG" | "SHORT"
        entry_price: float,
        target_price: float,
        stop_price: float,
        win_prob: float,
        funding_rate_8h: float,
        expected_hold_h: float = 6.0,
        funding_interval_h: int = 8,
        spread_bps: float = 2.0,
        notional_usd: float = 10000.0,
        adv_20d_usd: float = 50000000.0,
        is_maker: bool = False,
    ) -> FuturesEVResult:
        """Evaluate SNIPER v2 Institutional EV_net Hurdle for USDT-M Futures.

        EV_net = p*E[win_bps] - (1-p)*E[loss_bps] - [2*fee + slippage + carry]
        """
        if entry_price <= 0 or target_price <= 0 or stop_price <= 0:
            return FuturesEVResult(
                ev_net_bps=0.0,
                hurdle_bps=self.min_ev_hurdle_bps,
                fee_bps=0.0,
                spread_bps=0.0,
                slippage_bps=0.0,
                carry_bps=0.0,
                gross_edge_bps=0.0,
                carry_to_edge_ratio=1.0,
                approved=False,
                rejection_reason="Invalid prices (<= 0)",
            )

        side_upper = side.upper()
        # 1. Gross target and stop distances in bps
        if side_upper == "LONG":
            target_bps = ((target_price - entry_price) / entry_price) * 10000.0
            stop_bps = ((entry_price - stop_price) / entry_price) * 10000.0
        else:
            target_bps = ((entry_price - target_price) / entry_price) * 10000.0
            stop_bps = ((stop_price - entry_price) / entry_price) * 10000.0

        if target_bps <= 0 or stop_bps <= 0:
            return FuturesEVResult(
                ev_net_bps=0.0,
                hurdle_bps=self.min_ev_hurdle_bps,
                fee_bps=0.0,
                spread_bps=0.0,
                slippage_bps=0.0,
                carry_bps=0.0,
                gross_edge_bps=0.0,
                carry_to_edge_ratio=1.0,
                approved=False,
                rejection_reason="Target or stop distance is non-positive",
            )

        p = max(0.01, min(0.99, win_prob))
        gross_edge_bps = p * target_bps - (1.0 - p) * stop_bps

        # 2. Futures Trading Fees (2 legs)
        per_leg_fee = self.futures_maker_fee_bps if is_maker else self.futures_taker_fee_bps
        roundtrip_fee_bps = per_leg_fee * 2.0

        # 3. Spread in bps
        effective_spread_bps = max(0.5, spread_bps)

        # 4. Square-root market impact slippage in bps
        adv = max(1000000.0, adv_20d_usd)
        participation = min(1.0, notional_usd / adv)
        slippage_bps = self.impact_coefficient * math.sqrt(participation) * 10000.0

        # 5. Funding carry in bps:
        # Long pays positive funding, short receives positive funding
        interval_h = max(1.0, float(funding_interval_h))
        hold_periods = max(0.125, expected_hold_h / interval_h)
        fr_bps = funding_rate_8h * 10000.0
        if side_upper == "LONG":
            carry_bps = fr_bps * hold_periods  # Long pays if FR > 0
        else:
            carry_bps = -fr_bps * hold_periods  # Short pays if FR < 0

        # Total friction in bps
        total_friction_bps = roundtrip_fee_bps + effective_spread_bps + slippage_bps + carry_bps

        # Net EV in bps
        ev_net_bps = gross_edge_bps - total_friction_bps

        # Carry-to-gross-edge ratio
        carry_to_edge = (abs(carry_bps) / gross_edge_bps) if gross_edge_bps > 0 else 1.0

        approved = True
        reason = ""

        # Section 2.6 checks:
        if carry_bps > 0 and carry_to_edge > 0.30:
            approved = False
            reason = f"Funding carry bleed ({carry_bps:.1f} bps) exceeds 30% of gross edge ({gross_edge_bps:.1f} bps)"
        elif ev_net_bps < self.min_ev_hurdle_bps:
            approved = False
            reason = f"EV_net ({ev_net_bps:.1f} bps) below hurdle ({self.min_ev_hurdle_bps:.1f} bps)"

        return FuturesEVResult(
            ev_net_bps=round(ev_net_bps, 2),
            hurdle_bps=round(self.min_ev_hurdle_bps, 2),
            fee_bps=round(roundtrip_fee_bps, 2),
            spread_bps=round(effective_spread_bps, 2),
            slippage_bps=round(slippage_bps, 2),
            carry_bps=round(carry_bps, 2),
            gross_edge_bps=round(gross_edge_bps, 2),
            carry_to_edge_ratio=round(carry_to_edge, 3),
            approved=approved,
            rejection_reason=reason,
        )
