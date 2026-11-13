"""A5 (Cost Modeler) - Institutional Friction & Tax Drag Engine.

Calculates fees, bid-ask spread cost, square-root market impact, 1% TDS (194S),
and 31.2% VDA tax drag before any candidate signal is submitted or confirmed.
Blueprint §0 A2, §1.1, §4.1.
"""

from __future__ import annotations

from dataclasses import dataclass
import math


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


class CostModeler:
    """Agent A5: Institutional Transaction Cost & Tax Drag Evaluator."""

    def __init__(
        self,
        default_taker_fee_pct: float = 0.0020,  # 0.20% per leg
        tds_rate_pct: float = 0.010,  # 1.0% TDS on sell leg
        vda_tax_rate_pct: float = 0.312,  # 30% flat tax + 4% cess
        min_expected_move_pct: float = 0.015,  # 1.5% minimum expected move
        impact_coefficient: float = 0.01,  # gamma for sqrt market impact (~14 bps @ 2% ADV)
    ) -> None:
        self.default_taker_fee_pct = default_taker_fee_pct
        self.tds_rate_pct = tds_rate_pct
        self.vda_tax_rate_pct = vda_tax_rate_pct
        self.min_expected_move_pct = min_expected_move_pct
        self.impact_coefficient = impact_coefficient

    def evaluate_cost(
        self,
        notional_inr: float,
        entry_price: float,
        tp1_price: float,
        spread_bps: float,
        adv_1h_inr: float = 5000000.0,  # Default 50L INR 1h ADV
        is_maker: bool = False,
    ) -> CostBreakdown:
        """Evaluate complete cost breakdown and net profitability after Indian taxes.

        Safe against zero division.
        """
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

        # 1. Trading fees (both entry and exit legs)
        fee_rate = 0.0005 if is_maker else self.default_taker_fee_pct
        taker_fee = notional_inr * fee_rate * 2.0

        # 2. Spread cost (incurred crossing the half-spread on entry + exit)
        effective_spread_bps = max(0.0, spread_bps)
        spread_cost = notional_inr * (effective_spread_bps / 10000.0)

        # 3. Market impact (square root model: gamma * sqrt(Notional / ADV))
        adv = max(100000.0, adv_1h_inr)
        participation = min(1.0, notional_inr / adv)
        slippage_pct = self.impact_coefficient * math.sqrt(participation)
        slippage_cost = notional_inr * slippage_pct

        # 4. Indian Section 194S TDS: 1% deducted on exit (gross proceeds)
        tds_cost = notional_inr * self.tds_rate_pct

        # Total transaction friction (fees + spread + slippage + TDS)
        total_friction = taker_fee + spread_cost + slippage_cost + tds_cost
        friction_bps = (total_friction / notional_inr) * 10000.0 if notional_inr > 0 else 0.0

        # 5. Expected gross target gain
        target_distance = abs(tp1_price - entry_price)
        gross_target_pct = target_distance / entry_price if entry_price > 0 else 0.0
        gross_profit_inr = notional_inr * gross_target_pct

        # 6. Indian VDA 31.2% tax drag on gross positive profit
        tax_drag = gross_profit_inr * self.vda_tax_rate_pct if gross_profit_inr > 0 else 0.0

        # 7. Net expected profit after friction and taxes
        net_profit = gross_profit_inr - total_friction - tax_drag

        # 8. Viability check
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
