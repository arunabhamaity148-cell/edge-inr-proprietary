"""EDGE/INR Risk Management & Position Sizing Engine.

Blueprint §4.1, §4.2:
- After-tax Kelly formula with 0.25 quarter-Kelly shrink and 1-2% hard equity cap.
- Tax drag modeling: 30% flat VDA tax + 4% cess (total 31.2%).
- Liquidity caps: 5% of 20-day median volume, 10% of ADV 1h depth @ 0.5%.
- Circuit limits ladder: Daily -3%, Weekly -6%, Monthly -10%, 8 consecutive losses.
"""

from dataclasses import dataclass
import logging
from typing import Final

from edge.config import RiskLimitsConfig

logger = logging.getLogger("edge.risk.sizing")


@dataclass(frozen=True)
class SizingResult:
    notional_inr: float
    risk_inr: float
    risk_pct: float
    kelly_fraction: float
    approved: bool
    rejection_reason: str = ""


class RiskManager:
    """Calculates mathematically safe position sizing and enforces circuit breakers."""

    def __init__(self, config: RiskLimitsConfig):
        self.config = config

        # Loss tracking
        self.consecutive_losses: int = 0
        self.daily_pnl_pct: float = 0.0
        self.weekly_pnl_pct: float = 0.0
        self.monthly_pnl_pct: float = 0.0

    def calculate_size(
        self,
        equity_inr: float,
        entry_px: float,
        sl_px: float,
        win_prob_cal: float,
        payoff_b: float = 1.6,
        vol_20d_median_inr: float = 10000000.0,
        depth_1h_inr: float = 5000000.0,
        is_vol_extreme: bool = False,
    ) -> SizingResult:
        """Compute post-tax Kelly position size bound by strict percentage and ADV caps."""
        if equity_inr <= 0 or entry_px <= 0 or sl_px <= 0:
            return SizingResult(0.0, 0.0, 0.0, 0.0, False, "INVALID_PRICING_OR_EQUITY")

        # 1. Circuit limits check
        if self.daily_pnl_pct <= -self.config.daily_loss_limit_pct:
            return SizingResult(0.0, 0.0, 0.0, 0.0, False, f"DAILY_LOSS_LIMIT_HIT_{self.daily_pnl_pct*100:.1f}%")
        if self.weekly_pnl_pct <= -self.config.weekly_loss_limit_pct:
            return SizingResult(0.0, 0.0, 0.0, 0.0, False, f"WEEKLY_LOSS_LIMIT_HIT_{self.weekly_pnl_pct*100:.1f}%")
        if self.monthly_pnl_pct <= -self.config.monthly_loss_limit_pct:
            return SizingResult(0.0, 0.0, 0.0, 0.0, False, f"MONTHLY_LOSS_LIMIT_HIT_{self.monthly_pnl_pct*100:.1f}%")
        if self.consecutive_losses >= self.config.consecutive_loss_limit:
            return SizingResult(0.0, 0.0, 0.0, 0.0, False, f"CONSECUTIVE_LOSS_LIMIT_HIT_{self.consecutive_losses}")

        # Stop loss percentage distance
        sl_distance_pct = abs(entry_px - sl_px) / entry_px
        if sl_distance_pct < 0.002:  # Less than 20 bps stop is unrealistic
            return SizingResult(0.0, 0.0, 0.0, 0.0, False, "STOP_LOSS_TOO_TIGHT")

        # 2. After-tax Kelly calculation (Blueprint §4.1)
        # b_net = b * (1 - 0.312)
        b_net = payoff_b * (1.0 - self.config.tax_drag_rate)
        if b_net <= 0:
            return SizingResult(0.0, 0.0, 0.0, 0.0, False, "INVALID_PAYOFF_RATIO")

        p = win_prob_cal
        q = 1.0 - p

        # Kelly fraction f* = (p * b_net - q) / b_net
        f_star = (p * b_net - q) / b_net

        # Quarter-Kelly shrink and clamp to max_risk_pct (default 2% hard cap)
        if f_star <= 0.0:
            return SizingResult(0.0, 0.0, 0.0, 0.0, False, f"NEGATIVE_KELLY_{f_star:.3f}")

        f_used = min(0.25 * f_star, self.config.max_risk_pct)
        # Default trade risk capped at 1% of equity
        risk_pct = min(f_used, self.config.default_risk_pct)

        # Vol-target: if 20d RVOL extreme, halve sizing
        if is_vol_extreme:
            risk_pct *= 0.50

        risk_inr = risk_pct * equity_inr
        notional = risk_inr / sl_distance_pct

        # 3. Liquidity and ADV caps (Blueprint §4.1)
        # notional = min(notional, 0.05 * 20d_median_volume, 0.10 * ADV_1h_depth_0.5%)
        max_notional_vol = self.config.max_adv_fraction * vol_20d_median_inr
        max_notional_depth = self.config.max_depth_fraction * depth_1h_inr
        notional_capped = min(notional, max_notional_vol, max_notional_depth)

        # Re-derive actual risk_inr after caps
        final_risk_inr = notional_capped * sl_distance_pct
        final_risk_pct = final_risk_inr / equity_inr if equity_inr > 0 else 0.0

        return SizingResult(
            notional_inr=float(notional_capped),
            risk_inr=float(final_risk_inr),
            risk_pct=float(final_risk_pct),
            kelly_fraction=float(f_star),
            approved=True,
            rejection_reason="",
        )

    @staticmethod
    def calculate_tcr(
        expected_gain_pct: float,
        funding_rate_8h_pct: float = 0.0001,
        max_hold_h: int = 24,
    ) -> float:
        """Calculate Theta Coverage Ratio (TCR) with zero division safety.

        TCR = Expected Gain / Cumulative Carry Drag (Theta) over max holding period.
        Benchmark: TCR >= 3.0 required for institutional trade approval.
        """
        hold_periods = max(1.0, float(max_hold_h) / 8.0)
        theta_drag = abs(funding_rate_8h_pct) * hold_periods
        if theta_drag <= 0:
            return 999.0  # Infinite coverage when zero carry drag
        return round(expected_gain_pct / theta_drag, 2)

    def record_trade_result(self, pnl_pct: float) -> None:
        """Update P&L trackers upon trade closure or human /fill ack."""
        self.daily_pnl_pct += pnl_pct
        self.weekly_pnl_pct += pnl_pct
        self.monthly_pnl_pct += pnl_pct

        if pnl_pct < 0:
            self.consecutive_losses += 1
        else:
            self.consecutive_losses = 0

    def reset_daily(self) -> None:
        self.daily_pnl_pct = 0.0

    def reset_weekly(self) -> None:
        self.weekly_pnl_pct = 0.0

    def reset_monthly(self) -> None:
        self.monthly_pnl_pct = 0.0
