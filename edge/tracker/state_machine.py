"""A8 (Tracker Agent) - SNIPER v2 Futures Trade State Machine.

Implements the deterministic futures trade lifecycle for both LONG and SHORT:
  ACTIVE -> TP1_HIT (SL moved to Breakeven + epsilon) -> TP2_HIT
  ACTIVE -> SL_HIT (-1.0R, Closed on risk stop)
  TP1_HIT -> BE_HIT (Closed at Breakeven + epsilon, guaranteed green exit)
  ACTIVE / TP1_HIT -> EXPIRED / CANCELLED

Zero division safety guaranteed on all R-multiple computations.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from enum import StrEnum

from edge.tg.eval_curator import format_price


class TradeState(StrEnum):
    PENDING = "PENDING"
    ACTIVE = "ACTIVE"
    TP1_HIT = "TP1_HIT"
    TP2_HIT = "TP2_HIT"
    SL_HIT = "SL_HIT"
    BE_HIT = "BE_HIT"
    STALE = "STALE"
    CLOSED = "CLOSED"
    EXPIRED = "EXPIRED"
    CANCELLED = "CANCELLED"


@dataclass(frozen=True)
class TransitionResult:
    transitioned: bool
    prev_state: str
    new_state: str
    current_price: float
    new_sl: float
    r_multiple: float
    alert_message: str
    is_terminal: bool
    reduce_only_action: str = "NONE"  # "REDUCE_ONLY_LIMIT", "REDUCE_ONLY_STOP", "NONE"
    bracket_level: float = 0.0


class TradeStateMachine:
    """Deterministic trade state transition evaluator for Futures."""

    DEFAULT_BE_EPSILON: float = 0.0015  # 15 bps breakeven buffer covering Futures fees & slippage
    VENUE_FEE_EPSILON: dict[str, float] = {
        "binance": 0.0015,         # 15 bps: covers Binance USDT-M futures round-trip (5 bps taker * 2) + slippage
        "binance_futures": 0.0015,
        "coindcx": 0.0015,         # 15 bps: covers CoinDCX USDT-M futures round-trip (fee + slippage)
        "coindcx_futures": 0.0015,
        "coindcx_spot": 0.0055,    # Legacy spot fallback
    }

    @classmethod
    def get_be_epsilon_for_venue(cls, venue: str | None = None) -> float:
        """Return the precise venue-calibrated fee breakeven buffer epsilon."""
        if not venue:
            return cls.DEFAULT_BE_EPSILON
        v = venue.lower().strip()
        if v in cls.VENUE_FEE_EPSILON:
            return cls.VENUE_FEE_EPSILON[v]
        for k in sorted(cls.VENUE_FEE_EPSILON.keys(), key=len, reverse=True):
            if k in v:
                return cls.VENUE_FEE_EPSILON[k]
        return cls.DEFAULT_BE_EPSILON

    @staticmethod
    def calculate_r_multiple(
        direction: str,
        entry_price: float,
        initial_sl: float,
        current_price: float,
    ) -> float:
        """Calculate realized/unrealized R-multiple with zero division and finite-value guard."""
        if not (
            math.isfinite(entry_price)
            and math.isfinite(initial_sl)
            and math.isfinite(current_price)
        ) or entry_price <= 0.0 or initial_sl <= 0.0 or current_price <= 0.0:
            return 0.0
        dir_upper = direction.upper()
        if dir_upper == "LONG":
            risk = entry_price - initial_sl
            if risk <= 0:
                return 0.0
            return round((current_price - entry_price) / risk, 2)
        elif dir_upper == "SHORT":
            risk = initial_sl - entry_price
            if risk <= 0:
                return 0.0
            return round((entry_price - current_price) / risk, 2)
        return 0.0

    @classmethod
    def evaluate_step(
        cls,
        direction: str,
        entry_price: float,
        initial_sl: float,
        current_sl: float,
        tp1: float,
        tp2: float,
        current_price: float,
        current_state: str = TradeState.ACTIVE.value,
        epsilon: float = 0.0,  # Breakeven buffer (I13: fees + carry + 0.25*ATR)
        be_offset_r: float = 0.0,  # v1.3 fee-adjusted BE offset in R (e.g. 0.12R)
    ) -> TransitionResult:
        """Evaluate current market price against active futures trade levels.

        Safe against zero division and invalid states.
        """
        dir_upper = direction.upper()
        cur_st = current_state.upper()

        terminal_states = {
            TradeState.SL_HIT.value,
            TradeState.BE_HIT.value,
            TradeState.EXPIRED.value,
            TradeState.CANCELLED.value,
            TradeState.STALE.value,
            TradeState.CLOSED.value,
        }
        if (
            not (
                math.isfinite(entry_price)
                and math.isfinite(initial_sl)
                and math.isfinite(current_sl)
                and math.isfinite(tp1)
                and math.isfinite(tp2)
                and math.isfinite(current_price)
                and math.isfinite(epsilon)
            )
            or entry_price <= 0.0
            or initial_sl <= 0.0
            or current_sl <= 0.0
            or current_price <= 0.0
        ):
            return TransitionResult(
                transitioned=False,
                prev_state=cur_st,
                new_state=cur_st,
                current_price=current_price if math.isfinite(current_price) else 0.0,
                new_sl=current_sl if math.isfinite(current_sl) else 0.0,
                r_multiple=0.0,
                alert_message="Invalid non-finite or non-positive price/SL input.",
                is_terminal=cur_st in terminal_states,
                reduce_only_action="NONE",
            )
        if cur_st in terminal_states:
            return TransitionResult(
                transitioned=False,
                prev_state=cur_st,
                new_state=cur_st,
                current_price=current_price,
                new_sl=current_sl,
                r_multiple=cls.calculate_r_multiple(dir_upper, entry_price, initial_sl, current_price),
                alert_message="Trade is in a terminal state.",
                is_terminal=True,
                reduce_only_action="NONE",
            )

        if cur_st == TradeState.PENDING.value:
            return TransitionResult(
                transitioned=False,
                prev_state=cur_st,
                new_state=cur_st,
                current_price=current_price,
                new_sl=current_sl,
                r_multiple=0.0,
                alert_message="Trade is PENDING execution fill acknowledgment.",
                is_terminal=False,
                reduce_only_action="NONE",
            )

        r_mult = cls.calculate_r_multiple(dir_upper, entry_price, initial_sl, current_price)

        # ---------------- LONG POSITION LOGIC ----------------
        if dir_upper == "LONG":
            if cur_st == TradeState.ACTIVE.value:
                # 1. Stop loss check (Long SL is below entry)
                if current_price <= current_sl:
                    return TransitionResult(
                        transitioned=True,
                        prev_state=cur_st,
                        new_state=TradeState.SL_HIT.value,
                        current_price=current_price,
                        new_sl=current_sl,
                        r_multiple=-1.0,
                        alert_message="🛑 STOP LOSS HIT (-1.0R)! Trade closed on risk stop.",
                        is_terminal=True,
                        reduce_only_action="REDUCE_ONLY_MARKET_EXIT",
                    )
                # 2. Take profit 1 check
                if tp1 > 0.0 and current_price >= tp1:
                    # Move SL to fee-adjusted Breakeven (+be_offset_r * R or +epsilon)
                    be_eps_buf = (entry_price * epsilon) if (0.0 < epsilon < 1.0) else epsilon
                    risk_dist_be = max(0.0, entry_price - initial_sl)
                    be_r_buf = (be_offset_r * risk_dist_be) if (math.isfinite(be_offset_r) and be_offset_r > 0.0) else 0.0
                    be_buffer = max(be_eps_buf, be_r_buf)
                    new_sl = entry_price + be_buffer
                    return TransitionResult(
                        transitioned=True,
                        prev_state=cur_st,
                        new_state=TradeState.TP1_HIT.value,
                        current_price=current_price,
                        new_sl=new_sl,
                        r_multiple=max(1.0, r_mult),
                        alert_message=(
                            f"🎯 TP1 HIT (+{max(1.0, r_mult):.1f}R)! Book 50%. "
                            f"Move SL to Breakeven {format_price(new_sl)}."
                        ),
                        is_terminal=False,
                        reduce_only_action="REDUCE_ONLY_STOP",
                        bracket_level=new_sl,
                    )

            elif cur_st == TradeState.TP1_HIT.value:
                # Current SL is at Breakeven or trailed in profit (+epsilon / +0.15R)
                if current_price <= current_sl:
                    in_profit = current_sl > entry_price
                    msg = (
                        f"🔒 TRAILING SL HIT (Profit Locked) at {format_price(current_sl)}. Remainder closed in profit."
                        if in_profit
                        else "🔒 SL MOVED TO BREAKEVEN. Remainder closed at profit. Capital protected."
                    )
                    return TransitionResult(
                        transitioned=True,
                        prev_state=cur_st,
                        new_state=TradeState.BE_HIT.value,
                        current_price=current_price,
                        new_sl=current_sl,
                        r_multiple=0.0,
                        alert_message=msg,
                        is_terminal=True,
                        reduce_only_action="REDUCE_ONLY_MARKET_EXIT",
                    )
                # Take profit 2 check
                if tp2 > 0.0 and current_price >= tp2:
                    return TransitionResult(
                        transitioned=True,
                        prev_state=cur_st,
                        new_state=TradeState.TP2_HIT.value,
                        current_price=current_price,
                        new_sl=tp1,  # Trail SL to TP1 level
                        r_multiple=max(2.2, r_mult),
                        alert_message=(
                            f"🚀 TP2 HIT (+{max(2.2, r_mult):.1f}R)! Book 30%. "
                            f"Trail SL to TP1 level {format_price(tp1)}."
                        ),
                        is_terminal=False,
                        reduce_only_action="REDUCE_ONLY_STOP",
                        bracket_level=tp1,
                    )

            elif cur_st == TradeState.TP2_HIT.value:
                if current_price <= current_sl:
                    return TransitionResult(
                        transitioned=True,
                        prev_state=cur_st,
                        new_state=TradeState.BE_HIT.value,
                        current_price=current_price,
                        new_sl=current_sl,
                        r_multiple=r_mult,
                        alert_message=f"🔒 TRAILING SL HIT (Profit Locked +{r_mult:.2f}R) at {format_price(current_price)}. Trade fully closed.",
                        is_terminal=True,
                        reduce_only_action="REDUCE_ONLY_MARKET_EXIT",
                    )

        # ---------------- SHORT POSITION LOGIC ----------------
        elif dir_upper == "SHORT":
            if cur_st == TradeState.ACTIVE.value:
                # 1. Stop loss check (Short SL is strictly ABOVE entry)
                if current_price >= current_sl:
                    return TransitionResult(
                        transitioned=True,
                        prev_state=cur_st,
                        new_state=TradeState.SL_HIT.value,
                        current_price=current_price,
                        new_sl=current_sl,
                        r_multiple=-1.0,
                        alert_message="🛑 STOP LOSS HIT (-1.0R)! Short closed on risk stop.",
                        is_terminal=True,
                        reduce_only_action="REDUCE_ONLY_MARKET_EXIT",
                    )
                # 2. Take profit 1 check (Short TP is strictly BELOW entry)
                if tp1 > 0.0 and current_price <= tp1:
                    # Move SL to fee-adjusted Breakeven (-be_offset_r * R or -epsilon)
                    be_eps_buf = (entry_price * epsilon) if (0.0 < epsilon < 1.0) else epsilon
                    risk_dist_be = max(0.0, initial_sl - entry_price)
                    be_r_buf = (be_offset_r * risk_dist_be) if (math.isfinite(be_offset_r) and be_offset_r > 0.0) else 0.0
                    be_buffer = max(be_eps_buf, be_r_buf)
                    new_sl = entry_price - be_buffer
                    return TransitionResult(
                        transitioned=True,
                        prev_state=cur_st,
                        new_state=TradeState.TP1_HIT.value,
                        current_price=current_price,
                        new_sl=new_sl,
                        r_multiple=max(1.0, r_mult),
                        alert_message=(
                            f"🎯 TP1 HIT (+{max(1.0, r_mult):.1f}R)! Book 50%. "
                            f"Move SL to Breakeven {format_price(new_sl)}."
                        ),
                        is_terminal=False,
                        reduce_only_action="REDUCE_ONLY_STOP",
                        bracket_level=new_sl,
                    )

            elif cur_st == TradeState.TP1_HIT.value:
                # Current SL is at Breakeven - epsilon or trailed in profit
                if current_price >= current_sl:
                    in_profit = 0.0 < current_sl < entry_price
                    msg = (
                        f"🔒 TRAILING SL HIT (Profit Locked) at {format_price(current_sl)}. Short remainder closed in profit."
                        if in_profit
                        else "🔒 SL MOVED TO BREAKEVEN. Short remainder closed at profit. Capital protected."
                    )
                    return TransitionResult(
                        transitioned=True,
                        prev_state=cur_st,
                        new_state=TradeState.BE_HIT.value,
                        current_price=current_price,
                        new_sl=current_sl,
                        r_multiple=0.0,
                        alert_message=msg,
                        is_terminal=True,
                        reduce_only_action="REDUCE_ONLY_MARKET_EXIT",
                    )
                # Take profit 2 check
                if tp2 > 0.0 and current_price <= tp2:
                    return TransitionResult(
                        transitioned=True,
                        prev_state=cur_st,
                        new_state=TradeState.TP2_HIT.value,
                        current_price=current_price,
                        new_sl=tp1,  # Trail SL to TP1 level
                        r_multiple=max(2.2, r_mult),
                        alert_message=(
                            f"🚀 TP2 HIT (+{max(2.2, r_mult):.1f}R)! Book 30%. "
                            f"Trail SL to TP1 level {format_price(tp1)}."
                        ),
                        is_terminal=False,
                        reduce_only_action="REDUCE_ONLY_STOP",
                        bracket_level=tp1,
                    )

            elif cur_st == TradeState.TP2_HIT.value:
                if current_price >= current_sl:
                    return TransitionResult(
                        transitioned=True,
                        prev_state=cur_st,
                        new_state=TradeState.BE_HIT.value,
                        current_price=current_price,
                        new_sl=current_sl,
                        r_multiple=r_mult,
                        alert_message=f"🔒 TRAILING SL HIT (Profit Locked +{r_mult:.2f}R) at {format_price(current_price)}. Trade fully closed.",
                        is_terminal=True,
                        reduce_only_action="REDUCE_ONLY_MARKET_EXIT",
                    )

        return TransitionResult(
            transitioned=False,
            prev_state=cur_st,
            new_state=cur_st,
            current_price=current_price,
            new_sl=current_sl,
            r_multiple=r_mult,
            alert_message="",
            is_terminal=False,
            reduce_only_action="NONE",
        )
