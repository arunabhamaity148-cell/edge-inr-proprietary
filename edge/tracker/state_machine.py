"""A8 (Tracker Agent) - Trade State Machine.

Implements the deterministic trade lifecycle:
  ACTIVE -> TP1_HIT (SL moved to Breakeven) -> TP2_HIT
  ACTIVE -> SL_HIT (-1.0R, Closed)
  TP1_HIT -> BE_HIT (0.0R on remaining, Closed)
  ACTIVE / TP1_HIT -> EXPIRED / CANCELLED

Zero division safety guaranteed on all R-multiple computations.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import time


class TradeState(str, Enum):
    ACTIVE = "ACTIVE"
    TP1_HIT = "TP1_HIT"
    TP2_HIT = "TP2_HIT"
    SL_HIT = "SL_HIT"
    BE_HIT = "BE_HIT"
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


class TradeStateMachine:
    """Deterministic trade state transition evaluator."""

    @staticmethod
    def calculate_r_multiple(
        direction: str,
        entry_price: float,
        initial_sl: float,
        current_price: float,
    ) -> float:
        """Calculate realized/unrealized R-multiple with zero division guard."""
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
        self,
        direction: str,
        entry_price: float,
        initial_sl: float,
        current_sl: float,
        tp1: float,
        tp2: float,
        current_price: float,
        current_state: str = TradeState.ACTIVE.value,
    ) -> TransitionResult:
        """Evaluate current market price against active trade levels.

        Safe against zero division and invalid states.
        """
        dir_upper = direction.upper()
        cur_st = current_state.upper()

        # Terminal states cannot transition further
        terminal_states = {
            TradeState.SL_HIT.value,
            TradeState.BE_HIT.value,
            TradeState.EXPIRED.value,
            TradeState.CANCELLED.value,
        }
        if cur_st in terminal_states:
            return TransitionResult(
                transitioned=False,
                prev_state=cur_st,
                new_state=cur_st,
                current_price=current_price,
                new_sl=current_sl,
                r_multiple=self.calculate_r_multiple(dir_upper, entry_price, initial_sl, current_price),
                alert_message="Trade is in a terminal state.",
                is_terminal=True,
            )

        r_mult = self.calculate_r_multiple(dir_upper, entry_price, initial_sl, current_price)

        # ---------------- LONG POSITION LOGIC ----------------
        if dir_upper == "LONG":
            if cur_st == TradeState.ACTIVE.value:
                # Check Stop Loss first (Fail-Closed)
                if current_price <= current_sl:
                    return TransitionResult(
                        transitioned=True,
                        prev_state=cur_st,
                        new_state=TradeState.SL_HIT.value,
                        current_price=current_price,
                        new_sl=current_sl,
                        r_multiple=-1.0,
                        alert_message="🛑 SL HIT (-1.0R)! Trade closed. Manage your risk.",
                        is_terminal=True,
                    )
                # Check Take Profit 1
                if current_price >= tp1:
                    # Move SL to Entry (Breakeven) upon hitting TP1
                    new_sl = entry_price
                    return TransitionResult(
                        transitioned=True,
                        prev_state=cur_st,
                        new_state=TradeState.TP1_HIT.value,
                        current_price=current_price,
                        new_sl=new_sl,
                        r_multiple=max(1.0, r_mult),
                        alert_message=(
                            f"🚀 TP1 HIT (+{max(1.0, r_mult):.1f}R)! Book 50%. "
                            f"Move SL to Entry {entry_price:,.2f} (Breakeven)."
                        ),
                        is_terminal=False,
                    )

            elif cur_st == TradeState.TP1_HIT.value:
                # In TP1_HIT state, current_sl is at entry_price (Breakeven)
                if current_price <= current_sl:
                    return TransitionResult(
                        transitioned=True,
                        prev_state=cur_st,
                        new_state=TradeState.BE_HIT.value,
                        current_price=current_price,
                        new_sl=current_sl,
                        r_multiple=0.0,
                        alert_message="🛡️ Breakeven Hit. Trade closed at 0R after TP1. Capital protected.",
                        is_terminal=True,
                    )
                # Check Take Profit 2
                if current_price >= tp2:
                    return TransitionResult(
                        transitioned=True,
                        prev_state=cur_st,
                        new_state=TradeState.TP2_HIT.value,
                        current_price=current_price,
                        new_sl=tp1,  # Trail SL to TP1 level
                        r_multiple=max(2.5, r_mult),
                        alert_message=(
                            f"🔥 TP2 HIT (+{max(2.5, r_mult):.1f}R)! Book 30%. "
                            f"Trail SL to TP1 level {tp1:,.2f}."
                        ),
                        is_terminal=False,
                    )

            elif cur_st == TradeState.TP2_HIT.value:
                # If price drops below trailed SL (TP1)
                if current_price <= current_sl:
                    return TransitionResult(
                        transitioned=True,
                        prev_state=cur_st,
                        new_state=TradeState.BE_HIT.value,
                        current_price=current_price,
                        new_sl=current_sl,
                        r_multiple=r_mult,
                        alert_message=f"🏁 Trailing Stop Triggered at {current_price:,.2f}. Trade fully closed.",
                        is_terminal=True,
                    )

        # ---------------- SHORT POSITION LOGIC ----------------
        elif dir_upper == "SHORT":
            if cur_st == TradeState.ACTIVE.value:
                # Check Stop Loss first (Fail-Closed)
                if current_price >= current_sl:
                    return TransitionResult(
                        transitioned=True,
                        prev_state=cur_st,
                        new_state=TradeState.SL_HIT.value,
                        current_price=current_price,
                        new_sl=current_sl,
                        r_multiple=-1.0,
                        alert_message="🛑 SL HIT (-1.0R)! Trade closed. Manage your risk.",
                        is_terminal=True,
                    )
                # Check Take Profit 1
                if current_price <= tp1:
                    # Move SL to Entry (Breakeven) upon hitting TP1
                    new_sl = entry_price
                    return TransitionResult(
                        transitioned=True,
                        prev_state=cur_st,
                        new_state=TradeState.TP1_HIT.value,
                        current_price=current_price,
                        new_sl=new_sl,
                        r_multiple=max(1.0, r_mult),
                        alert_message=(
                            f"🚀 TP1 HIT (+{max(1.0, r_mult):.1f}R)! Book 50%. "
                            f"Move SL to Entry {entry_price:,.2f} (Breakeven)."
                        ),
                        is_terminal=False,
                    )

            elif cur_st == TradeState.TP1_HIT.value:
                # In TP1_HIT state, current_sl is at entry_price (Breakeven)
                if current_price >= current_sl:
                    return TransitionResult(
                        transitioned=True,
                        prev_state=cur_st,
                        new_state=TradeState.BE_HIT.value,
                        current_price=current_price,
                        new_sl=current_sl,
                        r_multiple=0.0,
                        alert_message="🛡️ Breakeven Hit. Trade closed at 0R after TP1. Capital protected.",
                        is_terminal=True,
                    )
                # Check Take Profit 2
                if current_price <= tp2:
                    return TransitionResult(
                        transitioned=True,
                        prev_state=cur_st,
                        new_state=TradeState.TP2_HIT.value,
                        current_price=current_price,
                        new_sl=tp1,  # Trail SL to TP1 level
                        r_multiple=max(2.5, r_mult),
                        alert_message=(
                            f"🔥 TP2 HIT (+{max(2.5, r_mult):.1f}R)! Book 30%. "
                            f"Trail SL to TP1 level {tp1:,.2f}."
                        ),
                        is_terminal=False,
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
                        alert_message=f"🏁 Trailing Stop Triggered at {current_price:,.2f}. Trade fully closed.",
                        is_terminal=True,
                    )

        # No state transition occurred
        return TransitionResult(
            transitioned=False,
            prev_state=cur_st,
            new_state=cur_st,
            current_price=current_price,
            new_sl=current_sl,
            r_multiple=r_mult,
            alert_message="",
            is_terminal=False,
        )
