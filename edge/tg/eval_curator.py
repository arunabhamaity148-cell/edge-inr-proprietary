"""A9 (Eval Curator) - Signal Quality Validator & Telegram Card Dispatcher.

Validates signal candidate geometry, mathematical invariants, and risk parameters
before formatting premium Telegram execution cards with interactive action buttons.
Blueprint §1.6, §4.3.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from edge.bus.schemas import Candidate, VetoDecision
from edge.config import EdgeConfig


@dataclass(frozen=True)
class CuratedSignal:
    is_valid: bool
    validation_error: str
    decision: VetoDecision
    formatted_text: str
    inline_keyboard: InlineKeyboardMarkup | None = None


class EvalCurator:
    """Agent A9: Signal Evaluator & Premium Notification Curator."""

    def __init__(self, config: EdgeConfig) -> None:
        self.config = config

    def validate_candidate(self, candidate: Candidate) -> tuple[bool, str]:
        """Verify mathematical integrity and price sanity of a Candidate."""
        if candidate.entry_lo <= 0 or candidate.entry_hi <= 0:
            return False, "Entry prices must be positive"
        if candidate.entry_lo > candidate.entry_hi:
            return False, f"Entry lo ({candidate.entry_lo}) > hi ({candidate.entry_hi})"
        if candidate.sl <= 0:
            return False, "Stop-loss must be positive"
        if not candidate.tp or len(candidate.tp) < 2:
            return False, "Candidate requires at least 2 TP targets"

        tp1, tp2 = candidate.tp[0], candidate.tp[1]
        direction = candidate.dir.upper()

        if direction == "LONG":
            if candidate.sl >= candidate.entry_lo:
                return False, f"LONG SL ({candidate.sl}) must be below entry ({candidate.entry_lo})"
            if tp1 <= candidate.entry_hi:
                return False, f"LONG TP1 ({tp1}) must be above entry ({candidate.entry_hi})"
            if tp2 <= tp1:
                return False, f"LONG TP2 ({tp2}) must be above TP1 ({tp1})"
        elif direction == "SHORT":
            if candidate.sl <= candidate.entry_hi:
                return False, f"SHORT SL ({candidate.sl}) must be above entry ({candidate.entry_hi})"
            if tp1 >= candidate.entry_lo:
                return False, f"SHORT TP1 ({tp1}) must be below entry ({candidate.entry_lo})"
            if tp2 >= tp1:
                return False, f"SHORT TP2 ({tp2}) must be below TP1 ({tp1})"
        else:
            return False, f"Invalid direction: {direction}"

        if candidate.risk_pct > self.config.risk.max_risk_pct:
            return False, f"Risk pct {candidate.risk_pct*100:.2f}% exceeds hard cap {self.config.risk.max_risk_pct*100:.2f}%"

        return True, "Valid"

    def build_inline_keyboard(self, sig_id: str, entry_price: float) -> InlineKeyboardMarkup:
        """Create interactive Telegram action buttons for human operator."""
        buttons = [
            [
                InlineKeyboardButton(text="⚡ Confirm Fill", callback_data=f"act:fill:{sig_id}:{entry_price:.0f}"),
                InlineKeyboardButton(text="🚫 Cancel", callback_data=f"act:cancel:{sig_id}"),
            ],
            [
                InlineKeyboardButton(text="❌ Emergency Close", callback_data=f"act:close:{sig_id}"),
                InlineKeyboardButton(text="📊 Status", callback_data="act:status"),
            ],
        ]
        return InlineKeyboardMarkup(inline_keyboard=buttons)

    def curate(self, decision: VetoDecision) -> CuratedSignal:
        """Validate and construct rich notification card for Telegram dispatch."""
        c = decision.candidate
        if not c:
            return CuratedSignal(
                is_valid=False,
                validation_error="VetoDecision missing candidate",
                decision=decision,
                formatted_text=f"🚨 Veto Decision: {decision.sig_id} | Action: {decision.action}",
            )

        valid, err = self.validate_candidate(c)
        if not valid:
            return CuratedSignal(
                is_valid=False,
                validation_error=err,
                decision=decision,
                formatted_text=f"❌ Signal #{c.sig_id} REJECTED BY A9 (Eval Curator): {err}",
            )

        subs = decision.sub_scores
        tp1 = c.tp[0]
        tp2 = c.tp[1]
        tp1_pct = int(c.tp_pct[0] * 100) if len(c.tp_pct) > 0 else 50
        tp2_pct = int(c.tp_pct[1] * 100) if len(c.tp_pct) > 1 else 30
        tp3_pct = int(c.tp_pct[2] * 100) if len(c.tp_pct) > 2 else 20

        entry_mid = (c.entry_lo + c.entry_hi) / 2.0
        sl_pct = ((c.sl - entry_mid) / entry_mid) * 100.0 if entry_mid > 0 else 0.0
        tp1_pct_gain = ((tp1 - entry_mid) / entry_mid) * 100.0 if entry_mid > 0 else 0.0
        tp2_pct_gain = ((tp2 - entry_mid) / entry_mid) * 100.0 if entry_mid > 0 else 0.0
        inval_str = " OR ".join(c.inval) if c.inval else "price breach"

        dir_emoji = "🟢 LONG" if c.dir.upper() == "LONG" else "🔴 SHORT"
        action_tag = "🚀 FIRE FULL SIZE" if decision.action == "FIRE_FULL" else "⚡ FIRE HALF SIZE"
        quote_curr = getattr(c, "quote_currency", "USDT")
        contract_type = getattr(c, "contract_type", "perpetual" if getattr(c, "is_futures", True) else "spot")
        curr_sym = "₹" if quote_curr == "INR" else ""
        curr_suf = f" {quote_curr}" if quote_curr != "INR" else ""

        card = (
            f"{action_tag} · *#{c.sig_id}* · TTL: {c.ttl_s}s\n"
            f"━━━━━━━━━━━━━━━━━━━━━\n"
            f"• *Instrument:* `{c.pair}` ({c.venue.upper()} {contract_type})\n"
            f"• *Setup:* `{c.strat}` (v{c.ver}) · {dir_emoji}\n"
            f"• *Entry Zone:* `{curr_sym}{c.entry_lo:,.0f}{curr_suf} - {curr_sym}{c.entry_hi:,.0f}{curr_suf}` (Limit IOC)\n"
            f"• *Stop Loss:* `{curr_sym}{c.sl:,.0f}{curr_suf}` ({sl_pct:+.2f}% · Risk Protected)\n"
            f"• *TP1 (50%):* `{curr_sym}{tp1:,.0f}{curr_suf}` ({tp1_pct_gain:+.2f}% · Move SL to BE)\n"
            f"• *TP2 (30%):* `{curr_sym}{tp2:,.0f}{curr_suf}` ({tp2_pct_gain:+.2f}% · Trail to TP1)\n"
            f"• *TP3 (20%):* Trail 1H EMA20\n"
            f"• *Risk Sizing:* `{c.risk_pct*100:.2f}%` equity ({curr_sym}{c.notional_inr:,.0f}{curr_suf} notional)\n"
            f"• *Confidence:* `{decision.conf_final:.2f}` (Calibrated Isotonic)\n"
            f"  `[Setup {subs.setup:.2f} | Align {subs.align:.2f} | Regime {subs.regime:.2f} | Rail {subs.rail:.2f}]`\n"
            f"• *Invalidation:* `{inval_str}`\n"
            f"• *Rationale:* _{c.reason}_\n"
            f"━━━━━━━━━━━━━━━━━━━━━\n"
            f"💡 *Action:* Tap button below or type `/fill {c.sig_id} {entry_mid:.0f}`"
        )

        keyboard = self.build_inline_keyboard(c.sig_id, entry_mid)
        return CuratedSignal(
            is_valid=True,
            validation_error="",
            decision=decision,
            formatted_text=card,
            inline_keyboard=keyboard,
        )
