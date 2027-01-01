"""A9 (Eval Curator) - Signal Quality Validator & Premium Telegram Card Dispatcher.

Validates signal candidate geometry, mathematical invariants, and risk parameters
before formatting premium Telegram execution cards with interactive action buttons.
Blueprint §1.6, §4.3, R11, R14, P0-11, P0-18, P1-51, P1-53, P2-4.
"""

from __future__ import annotations

import html
from dataclasses import dataclass

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from edge.bus.schemas import Candidate, VetoDecision
from edge.config import EdgeConfig
from edge.execution.coindcx_feasibility import evaluate_coindcx_feasibility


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


def format_qty(qty: float) -> str:
    """Format position quantity dynamically based on magnitude."""
    if qty >= 1000:
        return f"{qty:,.1f}"
    if qty >= 100:
        return f"{qty:,.2f}"
    if qty >= 1:
        return f"{qty:.3f}"
    return f"{qty:.4f}"


MESSAGE_SEPARATOR = "───────────────"
MESSAGE_FOOTER = (
    f"{MESSAGE_SEPARATOR}\n"
    "Arun — Crypto Researcher\n"
    "Signal only · Not financial advice"
)


def format_r_multiple(r_mult: float) -> str:
    """Format an R-multiple to two decimals, with an explicit sign."""
    return f"{float(r_mult):+.2f}R"


def tp_r_from_entry_mid(direction: str, entry_mid: float, sl: float, tp: float) -> float:
    """Exact TP R-multiple from the entry-zone mid and the initial stop."""
    risk = abs(float(entry_mid) - float(sl))
    if risk <= 0.0 or float(tp) <= 0.0 or float(entry_mid) <= 0.0:
        return 0.0
    if str(direction).upper() == "LONG":
        return (float(tp) - float(entry_mid)) / risk
    return (float(entry_mid) - float(tp)) / risk


class EvalCurator:
    """Agent A9: Signal Evaluator & Premium Notification Curator."""

    def __init__(self, config: EdgeConfig) -> None:
        self.config = config

    def _x4_hint(self, candidate: Candidate) -> str:
        flag = getattr(getattr(self.config, "execution_card_2027", None), "x4_order_type_hint_enabled", False)
        if not flag:
            return ""
        mid = 0.5 * (float(candidate.entry_lo) + float(candidate.entry_hi))
        cap_lo = mid * (1.0 - 0.0010)
        cap_hi = mid * (1.0 + 0.0010)
        return (
            f"X4 hint: collared marketable limit within ±10 bps "
            f"({format_price(cap_lo)}–{format_price(cap_hi)}). Do not chase. "
            f"TP1 as post-only maker.\n"
        )

    def _why_bullets(self, candidate: Candidate, decision: VetoDecision) -> list[str]:
        """Build 2-4 WHY bullets from fields the candidate and veto decision already carry."""
        bullets: list[str] = []
        reason = str(candidate.reason or "").strip()
        if reason:
            bullets.append(f"• {html.escape(reason)}")
        regime = str(getattr(candidate, "regime_state", "") or "").strip()
        if regime:
            bullets.append(f"• Regime <code>{html.escape(regime)}</code>")
        subs = decision.sub_scores or candidate.sub_scores
        if subs is not None and len(bullets) < 4:
            bullets.append(
                "• Score "
                f"setup <code>{float(subs.setup):.2f}</code> · "
                f"align <code>{float(subs.align):.2f}</code> · "
                f"regime <code>{float(subs.regime):.2f}</code> · "
                f"rail <code>{float(subs.rail):.2f}</code>"
            )
        rvol = float(getattr(candidate, "rvol_tod", 0.0) or 0.0)
        bar_dr = float(getattr(candidate, "bar_dr", 0.0) or 0.0)
        ev_net = float(getattr(candidate, "ev_net", 0.0) or 0.0)
        if len(bullets) < 4 and (rvol > 0.0 or bar_dr != 0.0 or ev_net != 0.0):
            bits: list[str] = []
            if rvol > 0.0:
                bits.append(f"RVOL <code>{rvol:.2f}</code>")
            if bar_dr != 0.0:
                bits.append(f"delta <code>{bar_dr:+.2f}</code>")
            if ev_net != 0.0:
                bits.append(f"EV <code>{ev_net:.1f}</code> bps")
            bullets.append("• " + " · ".join(bits))
        if decision.passed and len(bullets) < 4:
            action = html.escape(str(decision.action or "PASS"))
            bullets.append(f"• Veto <code>{action}</code> · hard gates cleared")
        if not bullets:
            bullets.append("• Candidate carried no reason text")
        return bullets[:4]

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

    def build_inline_keyboard(
        self,
        sig_id: str,
        entry_price: float,
        *,
        limit_zone_mode: bool = False,
    ) -> InlineKeyboardMarkup:
        """Create interactive Telegram action buttons for human operator (callback_data < 64 bytes)."""
        formatted_px = format_price(entry_price, include_commas=False)
        cb_fill = f"act:fill:{sig_id}:{formatted_px}"
        if len(cb_fill.encode("utf-8")) > 64:
            cb_fill = f"act:fill:{sig_id}:{entry_price:.4f}"
        if len(cb_fill.encode("utf-8")) > 64:
            cb_fill = f"act:fill:{sig_id}:{entry_price:.2f}"
        if len(cb_fill.encode("utf-8")) > 64:
            cb_fill = f"act:fill:{sig_id}"
        if len(cb_fill.encode("utf-8")) > 64:
            max_sig_bytes = 64 - len(b"act:fill:")
            sig_trunc = sig_id.encode("utf-8")[:max_sig_bytes].decode("utf-8", errors="ignore")
            cb_fill = f"act:fill:{sig_trunc}"

        cb_skip = f"act:skip:{sig_id}"
        if len(cb_skip.encode("utf-8")) > 64:
            cb_skip = f"act:skip:{sig_id[:16]}"
        if len(cb_skip.encode("utf-8")) > 64:
            max_sig_bytes = 64 - len(b"act:skip:")
            cb_skip = f"act:skip:{sig_id.encode('utf-8')[:max_sig_bytes].decode('utf-8', errors='ignore')}"

        cb_close = f"act:close:{sig_id}"
        if len(cb_close.encode("utf-8")) > 64:
            cb_close = f"act:close:{sig_id[:16]}"
        if len(cb_close.encode("utf-8")) > 64:
            max_sig_bytes = 64 - len(b"act:close:")
            cb_close = f"act:close:{sig_id.encode('utf-8')[:max_sig_bytes].decode('utf-8', errors='ignore')}"

        fill_label = "✅ ACK / FILL" if limit_zone_mode else "✅ Fill @ Mid"
        buttons = [
            [
                InlineKeyboardButton(text=fill_label, callback_data=cb_fill),
                InlineKeyboardButton(text="❌ Skip", callback_data=cb_skip),
            ],
            [
                InlineKeyboardButton(text="🚨 Emergency Close", callback_data=cb_close),
                InlineKeyboardButton(text="📊 Status", callback_data="act:status"),
            ],
        ]
        return InlineKeyboardMarkup(inline_keyboard=buttons)

    def curate(
        self,
        decision: VetoDecision,
        *,
        binance_ref_px: float | None = None,
        coindcx_px: float | None = None,
    ) -> CuratedSignal:
        """Validate and construct rich premium notification card for Telegram dispatch (HTML formatted).

        Upgraded to institutional-grade, mobile-first UX with Arun — The Crypto Researcher branding.
        """
        c = decision.candidate
        if not c:
            return CuratedSignal(
                is_valid=False,
                validation_error="VetoDecision missing candidate",
                decision=decision,
                formatted_text=(
                    f"🚨 Veto Decision: {html.escape(decision.sig_id)} | Action: {html.escape(decision.action)}\n"
                    f"{MESSAGE_FOOTER}"
                ),
            )

        valid, err = self.validate_candidate(c)
        if not valid:
            return CuratedSignal(
                is_valid=False,
                validation_error=err,
                decision=decision,
                formatted_text=(
                    f"❌ Signal #{html.escape(c.sig_id)} REJECTED BY A9 (Eval Curator): {html.escape(err)}\n"
                    f"{MESSAGE_FOOTER}"
                ),
            )

        is_long = c.dir.upper() == "LONG"
        dir_emoji = "🟢 LONG" if is_long else "🔴 SHORT"

        # Strategy badge
        strat_upper = c.strat.upper()
        if "S1" in strat_upper:
            strat_badge = "🎯 S1-BASIS"
        elif "S2" in strat_upper:
            strat_badge = "🎯 S2-SWEEP"
        elif "S3" in strat_upper:
            strat_badge = "🎯 S3-COIL"
        elif "S4" in strat_upper:
            strat_badge = "S4-REMOVED"
        elif "S5" in strat_upper:
            strat_badge = "🎯 S5-VWAP"
        elif "S6" in strat_upper:
            strat_badge = "🎯 S6-ORB"
        elif "S7" in strat_upper:
            strat_badge = "🎯 S7-CASCADE"
        elif strat_upper.startswith("E1"):
            strat_badge = "🎯 E1-DONCHIAN"
        elif strat_upper.startswith("E2"):
            strat_badge = "🎯 E2-CTREND"
        elif "S8" in strat_upper:
            strat_badge = "🎯 S8-FUNDING-OI"
        elif "S10" in strat_upper:
            strat_badge = "🎯 S10-MACRO-SESSION"
        else:
            strat_badge = f"🎯 {html.escape(c.strat)}"

        # Mid and level calculations
        entry_mid = (c.entry_lo + c.entry_hi) / 2.0

        tp1 = c.tp[0]
        tp2 = c.tp[1]
        tp3 = c.tp[2] if len(c.tp) > 2 else 0.0

        if is_long:
            sl_pct = ((c.sl - entry_mid) / entry_mid) * 100.0 if entry_mid > 0 else 0.0
        else:
            sl_pct = ((entry_mid - c.sl) / entry_mid) * 100.0 if entry_mid > 0 else 0.0
            sl_pct = -abs(sl_pct)

        tp1_r = tp_r_from_entry_mid(c.dir, entry_mid, c.sl, tp1)
        tp2_r = tp_r_from_entry_mid(c.dir, entry_mid, c.sl, tp2)
        tp3_r = tp_r_from_entry_mid(c.dir, entry_mid, c.sl, tp3) if tp3 > 0.0 else 0.0

        if c.tp_pct and len(c.tp_pct) >= 2:
            tp1_pct = round(c.tp_pct[0] * 100)
            tp2_pct = round(c.tp_pct[1] * 100)
            tp3_pct = round(c.tp_pct[2] * 100) if len(c.tp_pct) >= 3 else 0
        else:
            tp1_pct = 70 if "S1" in strat_upper else 50
            tp2_pct = 30
            tp3_pct = 0 if "S1" in strat_upper else 20

        # Telemetry & Regime
        regime_combined = (
            str(getattr(c, "regime_state", "") or "")
            + " "
            + c.reason
            + " "
            + getattr(c, "strat", "")
        ).upper()
        if "TREND_UP" in regime_combined:
            regime_badge = "📈 TREND_UP"
        elif "TREND_DOWN" in regime_combined:
            regime_badge = "📉 TREND_DOWN"
        elif "TREND" in regime_combined:
            regime_badge = "📈 TREND"
        elif "CHOP" in regime_combined:
            regime_badge = "🌊 CHOP"
        else:
            regime_badge = "↔️ RANGE"

        safe_sig_id = html.escape(str(c.sig_id))
        safe_pair = html.escape(str(c.pair))

        entry_lo_str = format_price(c.entry_lo)
        entry_hi_str = format_price(c.entry_hi)
        entry_mid_str = format_price(entry_mid)
        atr_15_val = float(getattr(c, "atr_15", 0.0) or 0.0)
        max_chase_val = float(getattr(c, "max_chase_px", 0.0) or 0.0)
        if max_chase_val <= 0.0 and entry_mid > 0.0:
            if atr_15_val > 0.0:
                max_chase_val = (entry_mid + 0.25 * atr_15_val) if is_long else max(1e-8, entry_mid - 0.25 * atr_15_val)
            else:
                max_chase_val = (c.entry_hi * 1.0025) if is_long else max(1e-8, c.entry_lo * 0.9975)
        sl_str = format_price(c.sl)
        tp1_str = format_price(tp1)
        tp2_str = format_price(tp2)

        feas = evaluate_coindcx_feasibility(
            pair=c.pair,
            direction=c.dir,
            entry_lo=c.entry_lo,
            entry_hi=c.entry_hi,
            sl=c.sl,
            tp1=tp1,
            tp2=tp2,
            max_chase_px=max_chase_val,
            binance_ref_px=float(binance_ref_px or entry_mid),
            coindcx_px=coindcx_px,
            ttl_s=int(c.ttl_s or 0),
            model_slippage_bps=None,
        )
        skip_line = (
            "⚠️ <b>SKIP THIS TRADE</b> · CoinDCX price missing or unverified\n"
            if feas.skip_reasons
            else ""
        )
        tp_lines = [
            f"TP1 <code>{html.escape(tp1_str)}</code> · <code>{format_r_multiple(tp1_r)}</code>"
            + (f" · {tp1_pct}%" if tp1_pct > 0 else ""),
        ]
        if tp2 > 0.0:
            tp_lines.append(
                f"TP2 <code>{html.escape(tp2_str)}</code> · <code>{format_r_multiple(tp2_r)}</code>"
                + (f" · {tp2_pct}%" if tp2_pct > 0 else "")
            )
        if tp3 > 0.0:
            tp3_str = format_price(tp3)
            tp_lines.append(
                f"TP3 <code>{html.escape(tp3_str)}</code> · <code>{format_r_multiple(tp3_r)}</code>"
                + (f" · {tp3_pct}%" if tp3_pct > 0 else "")
            )
        why = self._why_bullets(c, decision)
        ttl_min = max(1, round(float(c.ttl_s or 0) / 60.0))
        hold_h = int(c.max_hold_h or 0)
        if hold_h >= 48 and hold_h % 24 == 0:
            hold_txt = f"up to {hold_h // 24} days"
        elif hold_h > 0:
            hold_txt = f"Max hold {hold_h} h"
        else:
            hold_txt = "Max hold n/a"
        badge = ""
        if "S7" in strat_upper:
            badge = "🧪 UNPROVEN · no backtest\n"
        elif strat_upper.startswith(("E1", "E2")):
            badge = "🧪 PAPER · swing\n"
        risk_pct = (
            float(decision.approved_risk_pct)
            if float(getattr(decision, "approved_risk_pct", 0.0) or 0.0) > 0.0
            else float(c.risk_pct or 0.0) * float(decision.size_multiplier or 1.0)
        )
        card = (
            f"📡 <b>NEW SIGNAL · AUTO-TRACK</b>\n"
            f"{dir_emoji} · <b>{safe_pair}</b>\n"
            f"<code>{strat_badge}</code> · {regime_badge}\n"
            f"{badge}"
            f"#{safe_sig_id}\n"
            f"Entry <code>{html.escape(entry_lo_str)}</code>–<code>{html.escape(entry_hi_str)}</code>"
            f" · mid <code>{html.escape(entry_mid_str)}</code>\n"
            f"SL <code>{html.escape(sl_str)}</code> · <code>{sl_pct:+.2f}%</code>\n"
            + "\n".join(tp_lines)
            + "\n"
            f"Score <code>{decision.conf_final:.2f}</code> · risk <code>{risk_pct * 100:.2f}%</code>\n"
            f"<b>WHY IT FIRED</b>\n"
            + "\n".join(why)
            + "\n"
            f"TTL · Valid for {ttl_min} min · {hold_txt}\n"
            f"{skip_line}"
            f"{self._x4_hint(c)}"
            f"Paper track at card prices. Not your live fill.\n"
            f"Manual CoinDCX / Delta India only. No auto-order.\n"
            f"{MESSAGE_FOOTER}"
        )
        if len(card) > 4096:
            card = card[:4000] + "\n" + MESSAGE_FOOTER
        return CuratedSignal(
            is_valid=True,
            validation_error="",
            decision=decision,
            formatted_text=card,
            inline_keyboard=None,
        )
