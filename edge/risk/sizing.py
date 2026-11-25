"""EDGE/INR Risk Management & Position Sizing Engine.

Blueprint §4.1, §4.2:
- After-tax Kelly formula with 0.25 quarter-Kelly shrink and 1-2% hard equity cap.
- Tax drag modeling: 30% flat VDA tax + 4% cess (total 31.2%).
- Liquidity caps: 5% of 20-day median volume, 10% of ADV 1h depth @ 0.5%.
- Circuit limits ladder: Daily -3%, Weekly -6%, Monthly -10%, 8 consecutive losses.
"""

import logging
import math
from dataclasses import dataclass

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


@dataclass(frozen=True)
class FuturesSizingResult:
    notional_usd: float
    risk_usd: float
    risk_pct: float
    effective_leverage: float
    exchange_leverage: int
    tier: str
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
        if not (
            math.isfinite(equity_inr)
            and equity_inr > 0.0
            and math.isfinite(entry_px)
            and entry_px > 0.0
            and math.isfinite(sl_px)
            and sl_px > 0.0
            and math.isfinite(win_prob_cal)
            and 0.0 <= win_prob_cal <= 1.0
            and math.isfinite(payoff_b)
            and math.isfinite(vol_20d_median_inr)
            and vol_20d_median_inr >= 0.0
            and math.isfinite(depth_1h_inr)
            and depth_1h_inr >= 0.0
        ):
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

    def calculate_futures_tier_size(
        self,
        equity_usd: float,
        entry_px: float,
        sl_px: float,
        confidence_c: float,
        vol_20d_adv_usd: float = 50000000.0,
        maintenance_margin_pct: float = 0.004,
        k_liq_factor: float = 8.0,
    ) -> FuturesSizingResult:
        """SNIPER v2 Dynamic Tier Sizing for USDT-M Futures (§2.4 & §2.5).

        T1: C >= 0.78 -> 0.60% base risk
        T2: 0.68 - 0.78 -> 0.35% base risk
        T3: 0.58 - 0.68 -> 0.20% base risk
        C < 0.58 -> NO TRADE
        """
        if equity_usd <= 0 or entry_px <= 0 or sl_px <= 0:
            return FuturesSizingResult(0.0, 0.0, 0.0, 0.0, 1, "NO_TRADE", False, "INVALID_INPUTS")

        # 1. Tier determination
        if confidence_c >= 0.78:
            tier = "T1"
            base_r = 0.0060  # 0.60%
        elif confidence_c >= 0.68:
            tier = "T2"
            base_r = 0.0035  # 0.35%
        elif confidence_c >= 0.58:
            tier = "T3"
            base_r = 0.0020  # 0.20%
        else:
            return FuturesSizingResult(0.0, 0.0, 0.0, 0.0, 1, "NO_TRADE", False, f"CONFIDENCE_BELOW_T3_{confidence_c:.3f}")

        # 2. Consecutive loss derate (3 consecutive losses -> 0.5x size)
        if self.consecutive_losses >= 3:
            base_r *= 0.50

        # 3. Stop distance
        d_sl = abs(entry_px - sl_px) / entry_px
        if d_sl < 0.002:
            return FuturesSizingResult(0.0, 0.0, 0.0, 0.0, 1, tier, False, "STOP_LOSS_TOO_TIGHT")

        # 4. Notional and effective leverage
        # N = (r * Equity) / d_sl
        raw_notional = (base_r * equity_usd) / d_sl
        eff_leverage = raw_notional / equity_usd

        # Hard cap: L_eff <= 3.0
        if eff_leverage > 3.0:
            raw_notional = equity_usd * 3.0
            eff_leverage = 3.0
            base_r = eff_leverage * d_sl

        # 5. ADV 1% Liquidity Cap
        adv_cap = 0.01 * vol_20d_adv_usd
        final_notional = min(raw_notional, adv_cap)
        final_eff_leverage = final_notional / equity_usd
        final_risk_usd = final_notional * d_sl
        final_risk_pct = final_risk_usd / equity_usd

        # 6. Exchange leverage calculation ensuring liquidation distance >= k * d_sl
        # L_exch <= 1 / (k * d_sl + mm)
        denom = (k_liq_factor * d_sl) + maintenance_margin_pct
        max_exch_leverage = max(1, int(1.0 / denom)) if denom > 0 else 1
        safe_exch_leverage = min(10, max_exch_leverage)

        return FuturesSizingResult(
            notional_usd=round(final_notional, 2),
            risk_usd=round(final_risk_usd, 2),
            risk_pct=round(final_risk_pct, 4),
            effective_leverage=round(final_eff_leverage, 2),
            exchange_leverage=safe_exch_leverage,
            tier=tier,
            approved=True,
            rejection_reason="",
        )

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
