"""A9 (Eval Curator) - Signal Quality Validator & Telegram Card Dispatcher.

Validates signal candidate geometry, mathematical invariants, and risk parameters
before formatting premium Telegram execution cards with interactive action buttons.
Blueprint §1.6, §4.3, R11, R14, P0-11, P0-18, P1-51, P1-53.
"""

from __future__ import annotations

import html
from dataclasses import dataclass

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


def format_price(px: float, include_commas: bool = True) -> str:
    """Format price dynamically based on magnitude: >= 100 -> 2 dec, >= 1 -> 4 dec, < 1 -> 5 dec."""
    if px >= 100:
        return f"{px:,.2f}" if include_commas else f"{px:.2f}"
    if px >= 1:
        return f"{px:,.4f}" if include_commas else f"{px:.4f}"
    return f"{px:,.5f}" if include_commas else f"{px:.5f}"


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

        if candidate.risk_pct > self.config.risk.max_risk_pct * (1.0 + 1e-9):
            return False, f"Risk pct {candidate.risk_pct*100:.2f}% exceeds hard cap {self.config.risk.max_risk_pct*100:.2f}%"

        return True, "Valid"

    def build_inline_keyboard(self, sig_id: str, entry_price: float) -> InlineKeyboardMarkup:
        """Create interactive Telegram action buttons for human operator."""
        formatted_px = format_price(entry_price, include_commas=False)
        cb_data = f"act:fill:{sig_id}:{formatted_px}"
        if len(cb_data.encode("utf-8")) > 64:
            cb_data = f"act:fill:{sig_id}:{entry_price:.4f}"
        buttons = [
            [
                InlineKeyboardButton(text="⚡ Confirm Fill", callback_data=cb_data),
                InlineKeyboardButton(text="🚫 Cancel", callback_data=f"act:cancel:{sig_id}"),
            ],
            [
                InlineKeyboardButton(text="❌ Emergency Close", callback_data=f"act:close:{sig_id}"),
                InlineKeyboardButton(text="📊 Status", callback_data="act:status"),
            ],
        ]
        return InlineKeyboardMarkup(inline_keyboard=buttons)

    def curate(self, decision: VetoDecision) -> CuratedSignal:
        """Validate and construct rich notification card for Telegram dispatch (HTML formatted)."""
        c = decision.candidate
        if not c:
            return CuratedSignal(
                is_valid=False,
                validation_error="VetoDecision missing candidate",
                decision=decision,
                formatted_text=f"🚨 Veto Decision: {html.escape(decision.sig_id)} | Action: {html.escape(decision.action)}",
            )

        valid, err = self.validate_candidate(c)
        if not valid:
            return CuratedSignal(
                is_valid=False,
                validation_error=err,
                decision=decision,
                formatted_text=f"❌ Signal #{html.escape(c.sig_id)} REJECTED BY A9 (Eval Curator): {html.escape(err)}",
            )

        subs = decision.sub_scores
        tp1 = c.tp[0]
        tp2 = c.tp[1]

        entry_mid = (c.entry_lo + c.entry_hi) / 2.0
        sl_pct = ((c.sl - entry_mid) / entry_mid) * 100.0 if entry_mid > 0 else 0.0
        tp1_pct_gain = ((tp1 - entry_mid) / entry_mid) * 100.0 if entry_mid > 0 else 0.0
        tp2_pct_gain = ((tp2 - entry_mid) / entry_mid) * 100.0 if entry_mid > 0 else 0.0
        inval_str = " OR ".join(c.inval) if c.inval else "price breach"

        dir_emoji = "🟢 LONG" if c.dir.upper() == "LONG" else "🔴 SHORT"

        # Explicit tier mapping (P1-53)
        act = decision.action
        if act in ("FIRE_T1", "FIRE_FULL"):
            action_tag = f"🔥 FIRE T1 (100% Size · Multiplier: {decision.size_multiplier:.2f}x)"
        elif act == "FIRE_T2":
            action_tag = f"⚡ FIRE T2 (75% Size · Multiplier: {decision.size_multiplier:.2f}x)"
        elif act in ("FIRE_T3", "FIRE_HALF"):
            action_tag = f"🛡️ FIRE T3 (50% Defensive Size · Multiplier: {decision.size_multiplier:.2f}x)"
        elif act == "WATCHLIST":
            action_tag = "👁️ WATCHLIST (Observation Only)"
        else:
            action_tag = f"⚡ {act}"

        # Contract metadata: for futures always render perpetual/futures and USDT (P0-18)
        is_futures = getattr(c, "is_futures", True)
        quote_curr = "USDT" if is_futures else getattr(c, "quote_currency", "USDT")
        contract_type = "perpetual" if is_futures else "spot"
        curr_suf = f" {quote_curr}"

        # Sizing binding from VetoDecision (P0-11, R11)
        app_risk_pct = (
            decision.approved_risk_pct
            if getattr(decision, "approved_risk_pct", 0.0) > 0.0
            else (c.risk_pct * decision.size_multiplier)
        )
        app_notional = (
            decision.approved_notional
            if getattr(decision, "approved_notional", 0.0) > 0.0
            else (c.notional_inr * decision.size_multiplier)
        )
        if quote_curr == "USDT":
            notional_str = f"{app_notional:,.2f} USDT"
        else:
            notional_str = f"₹{app_notional:,.2f} INR"

        # HTML-safe card formatting (P1-51)
        safe_sig_id = html.escape(str(c.sig_id))
        safe_pair = html.escape(str(c.pair))
        safe_venue = html.escape(str(c.venue).upper())
        safe_strat = html.escape(str(c.strat))
        safe_ver = html.escape(str(c.ver))
        safe_reason = html.escape(str(c.reason))
        safe_inval = html.escape(str(inval_str))

        entry_lo_str = format_price(c.entry_lo)
        entry_hi_str = format_price(c.entry_hi)
        sl_str = format_price(c.sl)
        tp1_str = format_price(tp1)
        tp2_str = format_price(tp2)
        entry_mid_plain = format_price(entry_mid, include_commas=False)

        card = (
            f"<b>{action_tag}</b> · <b>#{safe_sig_id}</b> · TTL: {c.ttl_s}s\n"
            f"━━━━━━━━━━━━━━━━━━━━━\n"
            f"• <b>Instrument:</b> <code>{safe_pair}</code> ({safe_venue} {contract_type})\n"
            f"• <b>Setup:</b> <code>{safe_strat}</code> (v{safe_ver}) · {dir_emoji}\n"
            f"• <b>Entry Zone:</b> <code>{entry_lo_str}{curr_suf} - {entry_hi_str}{curr_suf}</code> (Limit IOC)\n"
            f"• <b>Stop Loss:</b> <code>{sl_str}{curr_suf}</code> ({sl_pct:+.2f}% · Risk Protected)\n"
            f"• <b>TP1 (50%):</b> <code>{tp1_str}{curr_suf}</code> ({tp1_pct_gain:+.2f}% · Move SL to BE)\n"
            f"• <b>TP2 (30%):</b> <code>{tp2_str}{curr_suf}</code> ({tp2_pct_gain:+.2f}% · Trail to TP1)\n"
            f"• <b>TP3 (20%):</b> Trail 1H EMA20\n"
            f"• <b>Risk Sizing:</b> <code>{app_risk_pct*100:.2f}%</code> equity ({notional_str} notional)\n"
            f"• <b>Confidence:</b> <code>{decision.conf_final:.2f}</code>\n"
            f"  <code>[Setup {subs.setup:.2f} | Align {subs.align:.2f} | Regime {subs.regime:.2f} | Rail {subs.rail:.2f}]</code>\n"
            f"• <b>Invalidation:</b> <code>{safe_inval}</code>\n"
            f"• <b>Rationale:</b> <i>{safe_reason}</i>\n"
            f"━━━━━━━━━━━━━━━━━━━━━\n"
            f"💡 <b>Action:</b> Tap button below or type <code>/fill {safe_sig_id} {entry_mid_plain}</code>"
        )

        keyboard = self.build_inline_keyboard(c.sig_id, entry_mid)
        return CuratedSignal(
            is_valid=True,
            validation_error="",
            decision=decision,
            formatted_text=card,
            inline_keyboard=keyboard,
        )
