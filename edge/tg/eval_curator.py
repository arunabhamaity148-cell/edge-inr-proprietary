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
from edge.execution.coindcx_feasibility import evaluate_coindcx_feasibility, format_feasibility_block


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

        is_long = c.dir.upper() == "LONG"
        dir_emoji = "🟢 LONG" if is_long else "🔴 SHORT"

        # Tier detection
        is_t1 = getattr(c, "tier", "T2").upper() == "T1" or decision.action in ("FIRE_T1", "FIRE_FULL")
        if decision.action in ("FIRE_T1", "FIRE_FULL") or is_t1:
            tier_badge = "🏆 TIER-1 | FIRE T1 (100% Size)"
        elif decision.action == "FIRE_T3":
            tier_badge = "🛡️ TIER-3 | FIRE T3 (50% Defensive Size)"
        elif decision.action == "FIRE_T2":
            t2_pct = round(decision.size_multiplier * 100) if decision.size_multiplier > 0 else 65
            tier_badge = f"⚡ TIER-2 | FIRE T2 ({t2_pct}% Size)"
        else:
            tier_badge = "⚡ TIER-2"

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

        is_futures = getattr(c, "is_futures", True)
        contract_type = getattr(c, "contract_type", "perpetual") if is_futures else "spot"
        if "coindcx" in c.venue.lower():
            venue_str = f"CoinDCX {contract_type}"
        elif "binance" in c.venue.lower():
            venue_str = f"Binance {contract_type}"
        else:
            venue_str = f"{html.escape(c.venue.capitalize())} {contract_type}"

        # Mid and level calculations
        entry_mid = (c.entry_lo + c.entry_hi) / 2.0
        risk_dist = abs(entry_mid - c.sl)

        tp1 = c.tp[0]
        tp2 = c.tp[1]
        tp3 = c.tp[2] if len(c.tp) > 2 else 0.0

        if is_long:
            sl_pct = ((c.sl - entry_mid) / entry_mid) * 100.0 if entry_mid > 0 else 0.0
            tp1_gain = tp1 - entry_mid
            tp2_gain = tp2 - entry_mid
            tp3_gain = tp3 - entry_mid if tp3 > 0 else 0.0
        else:
            sl_pct = ((entry_mid - c.sl) / entry_mid) * 100.0 if entry_mid > 0 else 0.0
            # Ensure negative display for SL
            sl_pct = -abs(sl_pct)
            tp1_gain = entry_mid - tp1
            tp2_gain = entry_mid - tp2
            tp3_gain = entry_mid - tp3 if tp3 > 0 else 0.0

        tp1_r = (tp1_gain / risk_dist) if risk_dist > 0 else 1.0
        tp2_r = (tp2_gain / risk_dist) if risk_dist > 0 else 2.0
        tp3_r = (tp3_gain / risk_dist) if (risk_dist > 0 and tp3 > 0) else 3.0

        tp1_pct_gain = (tp1_gain / entry_mid) * 100.0 if entry_mid > 0 else 0.0
        tp2_pct_gain = (tp2_gain / entry_mid) * 100.0 if entry_mid > 0 else 0.0
        tp3_pct_gain = (tp3_gain / entry_mid) * 100.0 if entry_mid > 0 else 0.0

        # Tranches allocation (P2-4)
        if c.tp_pct and len(c.tp_pct) >= 2:
            tp1_pct = round(c.tp_pct[0] * 100)
            tp2_pct = round(c.tp_pct[1] * 100)
            tp3_pct = round(c.tp_pct[2] * 100) if len(c.tp_pct) >= 3 else 0
        else:
            tp1_pct = 70 if "S1" in strat_upper else 50
            tp2_pct = 30
            tp3_pct = 0 if "S1" in strat_upper else 20

        # Sizing and Live FX (P1-13)
        fx_rate = float(getattr(self.config.risk, "default_usdt_inr", 90.0) or 90.0)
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
        notional_usd = app_notional if app_notional > 0 else (c.notional_inr if c.notional_inr > 0 else 1000.0)
        notional_inr = notional_usd * fx_rate

        equity_inr = float(getattr(self.config.risk, "equity_inr", 0.0) or 0.0)
        if equity_inr > 0.0 and fx_rate > 0.0:
            equity_usd = round(equity_inr / fx_rate, 2)
        else:
            equity_usd = float(getattr(self.config.risk, "equity_usd", 5555.56) or 5555.56)
        risk_usd = equity_usd * app_risk_pct
        risk_inr = risk_usd * fx_rate

        base_qty = (notional_usd / entry_mid) if entry_mid > 0 else 0.0
        qty_str = format_qty(base_qty)

        eff_lev = round(notional_usd / equity_usd, 1) if equity_usd > 0 else (c.leverage if c.leverage > 0 else 1.0)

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

        ttl_min = max(1, round(c.ttl_s / 60.0))

        # HTML formatting with dynamic sub-$1 precision
        safe_sig_id = html.escape(str(c.sig_id))
        safe_pair = html.escape(str(c.pair))
        safe_reason = html.escape(str(c.reason))

        subs = decision.sub_scores
        score_val = round((decision.conf_raw or 0.84) * 100)
        inval_raw = getattr(c, "inval", None) or getattr(c, "invalidation", None) or "Adverse break of SL / regime shift"
        if isinstance(inval_raw, (list, tuple)):
            inval_str = ", ".join(str(x) for x in inval_raw)
        else:
            inval_str = str(inval_raw)
        safe_inval = html.escape(inval_str)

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
        max_chase_str = format_price(max_chase_val)
        sl_str = format_price(c.sl)
        tp1_str = format_price(tp1)
        tp2_str = format_price(tp2)
        entry_mid_plain = format_price(entry_mid, include_commas=False)

        # TP levels block (v1.3: single 100% TP1 for Mean-Reversion; omit 0% tranches)
        tp_lines = [
            f"🎯 <b>TP1 ({tp1_pct}%):</b> <code>${tp1_str}</code> (<code>+{tp1_pct_gain:.2f}% / +{tp1_r:.1f}R</code>)",
        ]
        if tp2 > 0.0 and tp2_pct > 0:
            tp_lines.append(
                f"🚀 <b>TP2 ({tp2_pct}%):</b> <code>${tp2_str}</code> (<code>+{tp2_pct_gain:.2f}% / +{tp2_r:.1f}R</code>)"
            )
        if tp3 > 0.0 and tp3_pct > 0 and len(c.tp) >= 3:
            tp3_str = format_price(tp3)
            tp_lines.append(
                f"🏁 <b>TP3 ({tp3_pct}%):</b> <code>${tp3_str}</code> (<code>+{tp3_pct_gain:.2f}% / +{tp3_r:.1f}R</code>)"
            )
        tp_block = "\n".join(tp_lines)

        pos_inr_str = f"approx. ₹{notional_inr:,.0f}"
        risk_inr_str = f"approx. ₹{risk_inr:,.0f}"

        # CoinDCX Mobile 10x small-margin cheat-sheet
        manual_margin_inr = int(getattr(self.config.telegram, "manual_margin_inr", 2000) or 2000)
        manual_lev = int(getattr(self.config.telegram, "manual_leverage", 10) or 10)
        half_margin_inr = max(1, manual_margin_inr // 2)
        liq_dist_frac = max(0.005, (1.0 / max(1, manual_lev)) - 0.005)
        est_liq_px = (entry_mid * (1.0 - liq_dist_frac)) if is_long else (entry_mid * (1.0 + liq_dist_frac))
        sl_dist_frac = (risk_dist / entry_mid) if entry_mid > 0 else 0.0
        lev_warn = " | ⚠️ <b>Reduce Lev to 5x</b>" if sl_dist_frac >= (liq_dist_frac * 0.70) else ""
        coindcx_line = (
            f"• <b>CoinDCX {manual_lev}x:</b> Margin <code>₹{manual_margin_inr:,}</code> @ <code>{manual_lev}x</code> "
            f"| Est. Liq: <code>${format_price(est_liq_px)}</code>{lev_warn}\n"
            + (
                f"• 📱 <b>CoinDCX Tip:</b> Single TP1 100% @ +{tp1_r:.1f}R (no split needed on CoinDCX mobile)\n"
                if tp2_pct <= 0
                else f"• 📱 <b>CoinDCX Tip:</b> Full target TP1 (+{tp1_r:.1f}R) or 2 split ₹{half_margin_inr:,} orders (Order-1 TP1, Order-2 TP2)\n"
            )
        )

        tp3_str = format_price(tp3) if tp3 > 0.0 else "—"
        rr_txt = f"{tp1_r:.1f}"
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
        card = (
            f"📡 <b>SIGNAL · AUTO-TRACK</b>\n"
            f"{dir_emoji} · <b>{safe_pair}</b> · <code>{strat_badge}</code>\n"
            f"#{safe_sig_id}\n"
            f"Entry <code>{html.escape(entry_lo_str)}</code>–<code>{html.escape(entry_hi_str)}</code>"
            f" · mid <code>{html.escape(entry_mid_str)}</code>\n"
            f"SL <code>{html.escape(sl_str)}</code> · TP1 <code>{html.escape(tp1_str)}</code>"
            f" · TP2 <code>{html.escape(tp2_str)}</code> · TP3 <code>{html.escape(tp3_str)}</code>\n"
            f"RR <code>{rr_txt}</code> · Conf <code>{decision.conf_final:.2f}</code>"
            f" · {regime_badge} · TTL <code>{c.ttl_s}s</code>\n"
            f"{skip_line}"
            f"{'🧪 UNPROVEN · no backtest' + chr(10) if 'S7' in c.strat.upper() else ''}"
            f"{'🧪 PAPER · swing' + chr(10) if c.strat.upper().startswith(('E1', 'E2')) else ''}"
            f"{self._x4_hint(c)}"
            f"Paper track at card prices. Not your live fill.\n"
            f"Manual CoinDCX / Delta India only. No auto-order."
        )
        return CuratedSignal(
            is_valid=True,
            validation_error="",
            decision=decision,
            formatted_text=card,
            inline_keyboard=None,
        )
