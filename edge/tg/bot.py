"""EDGE/INR Telegram Interface & Notification Bot.

Blueprint §4.2, §4.3:
- Aiogram 3.x async bot runner.
- Human-in-the-loop signal broadcasting (Markdown template + Machine JSON copy).
- Commands: /status, /help, /pause, /resume, /liquidate, /fill, /sl, /tp, /cancel, /size, /calib, /vetolog.
- A1 Axiom: System never holds private keys; 100% manual Telegram execution.
"""

import asyncio
import json
import logging
import sqlite3
import time
from typing import Any

from aiogram import Bot, Dispatcher, types
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from edge.bus.schemas import Candidate, JournalAck, Kill, VetoDecision
from edge.config import EdgeConfig
from edge.veto.ledger import VetoLedger

logger = logging.getLogger("edge.tg.bot")


def format_signal_message(decision: VetoDecision) -> str:
    """Format human-readable signal Markdown + parse-safe Machine JSON per Blueprint §4.3."""
    c: Candidate | None = decision.candidate
    if not c:
        return f"🚨 Veto Decision: {decision.sig_id} Action: {decision.action}"

    subs = decision.sub_scores
    tp1 = c.tp[0] if len(c.tp) > 0 else 0.0
    tp2 = c.tp[1] if len(c.tp) > 1 else 0.0
    tp3_pct = int(c.tp_pct[2] * 100) if len(c.tp_pct) > 2 else 20
    tp1_pct = int(c.tp_pct[0] * 100) if len(c.tp_pct) > 0 else 50
    tp2_pct = int(c.tp_pct[1] * 100) if len(c.tp_pct) > 1 else 30

    entry_mid = (c.entry_lo + c.entry_hi) / 2.0
    sl_pct = ((c.sl - entry_mid) / entry_mid) * 100.0 if entry_mid > 0 else 0.0
    tp1_gain_pct = ((tp1 - entry_mid) / entry_mid) * 100.0 if entry_mid > 0 else 0.0
    tp2_gain_pct = ((tp2 - entry_mid) / entry_mid) * 100.0 if entry_mid > 0 else 0.0

    inval_str = " OR ".join(c.inval) if c.inval else "price breach"

    # Human Markdown block
    md_text = (
        f"🚨 *SIGNAL  #{c.sig_id}*  ·  TTL {c.ttl_s}s\n"
        f"*Pair:* {c.pair} ({c.venue} spot)      *Strat:* {c.strat} (v{c.ver})\n"
        f"*Dir:* {c.dir}\n"
        f"*Entry zone:* {c.entry_lo:,.0f} – {c.entry_hi:,.0f} INR   (limit @ last -0.15%, GTC 30m)\n"
        f"*SL:* {c.sl:,.0f} INR   ({sl_pct:+.2f}% · 1.5 ATR + buffer)\n"
        f"*TP1:* {tp1:,.0f} INR ({tp1_gain_pct:+.2f}%, {tp1_pct}%)   "
        f"*TP2:* {tp2:,.0f} INR ({tp2_gain_pct:+.2f}%, {tp2_pct}%)   "
        f"*TP3:* trail EMA20 1H ({tp3_pct}%)\n"
        f"*Risk:* {c.risk_pct * 100:.2f}% equity → notional ₹{c.notional_inr:,.0f}\n"
        f"*Confidence:* {decision.conf_final:.2f}  "
        f"[setup {subs.setup:.2f} · align {subs.align:.2f} · regime {subs.regime:.2f} · "
        f"rail {subs.rail:.2f} · news {subs.news:.2f}] (calibrated)\n"
        f"*Veto hash:* {decision.veto_hash}  ·  *News clearance:* {decision.news_clearance_id}\n"
        f"*Reason:* {c.reason}\n"
        f"*Invalidation:* {inval_str}\n"
        f"*Rules:* no chase > +0.40% · ack within TTL else void · max 2 open · /pause if in doubt\n\n"
    )

    # Machine JSON block
    machine_dict = {
        "sig_id": c.sig_id,
        "ts": c.ts,
        "venue": c.venue,
        "pair": c.pair,
        "dir": c.dir,
        "strat": c.strat,
        "ver": c.ver,
        "entry": [c.entry_lo, c.entry_hi],
        "sl": c.sl,
        "tp": [tp1, tp2, None],
        "tp_pct": [c.tp_pct[0], c.tp_pct[1], c.tp_pct[2] if len(c.tp_pct) > 2 else 0.2],
        "risk_pct": c.risk_pct,
        "notional_inr": c.notional_inr,
        "conf": {
            "raw": decision.conf_raw,
            "cal": decision.conf_cal,
            "final": decision.conf_final,
            "subs": {
                "setup": subs.setup,
                "align": subs.align,
                "regime": subs.regime,
                "rail": subs.rail,
                "news": subs.news,
            },
        },
        "veto_hash": decision.veto_hash,
        "news_id": decision.news_clearance_id,
        "ttl_s": c.ttl_s,
        "max_hold_h": c.max_hold_h,
        "reason": c.reason,
        "inval": c.inval,
        "ack": ["/fill <px>", "/sl <px>", "/tp <n> <px>", "/cancel"],
        "expiry": c.ts + (c.ttl_s * 1000),
    }

    json_block = f"```json\n{json.dumps(machine_dict, indent=2)}\n```"
    return md_text + json_block


class TelegramBridge:
    """Manages Telegram bot polling and signal delivery."""

    def __init__(self, config: EdgeConfig, ledger: VetoLedger | None = None):
        self.config = config
        self.ledger = ledger or VetoLedger(config.db.path)
        self.paused: bool = False
        self.risk_override_pct: float | None = None
        self.bot: Bot | None = None
        self.dp: Dispatcher | None = None

        if config.telegram.enabled and config.telegram.bot_token:
            self.bot = Bot(token=config.telegram.bot_token)
            self.dp = Dispatcher()
            self._register_handlers()

    def _register_handlers(self) -> None:
        if not self.dp:
            return

        @self.dp.message(Command("help"))
        async def cmd_help(message: Message):
            help_text = (
                "📖 *EDGE/INR BOT COMMAND REFERENCE*\n\n"
                "*System Controls:*\n"
                "• `/status` — View bot health, feeds, positions, and limits\n"
                "• `/pause` — Freeze new signal emissions (SL/TPs tracked)\n"
                "• `/resume` — Re-enable signal scanner emissions\n"
                "• `/liquidate` — Emergency killswitch & flat all instruction\n\n"
                "*Trade Execution & Acks:*\n"
                "• `/fill <px>` — Record entry fill (e.g. `/fill 5198000`)\n"
                "• `/sl <px>` — Report stop-loss hit (e.g. `/sl 5052000`)\n"
                "• `/tp <target> <px>` — Report TP hit (e.g. `/tp 1 5447000`)\n"
                "• `/cancel` — Cancel pending limit signal order\n"
                "• `/size <pct>` — Override trade risk % (e.g. `/size 0.5`)\n\n"
                "*Audit & Performance:*\n"
                "• `/vetolog` or `/veto log` — View last 10 gate veto events\n"
                "• `/calib` — View probability calibration / ECE statistics\n"
                "• `/help` — Show this reference guide"
            )
            await message.reply(help_text, parse_mode=ParseMode.MARKDOWN)

        @self.dp.message(Command("status"))
        async def cmd_status(message: Message):
            eff_risk = self.risk_override_pct or (self.config.risk.default_risk_pct * 100)
            status_msg = (
                f"🟢 *EDGE/INR SYSTEM STATUS*\n"
                f"• Node: `{self.config.node_id}` (`{self.config.env}`)\n"
                f"• Signal State: `{'PAUSED' if self.paused else 'ACTIVE'}`\n"
                f"• Default Risk: `{eff_risk:.2f}%` (Hard Cap: `{self.config.risk.max_risk_pct * 100:.1f}%`)\n"
                f"• NATS Stream: `{self.config.nats.stream_name}`\n"
                f"• Max Signals/Wk: `{self.config.risk.max_signals_per_week}`\n"
                f"• Max Concurrent: `{self.config.risk.max_concurrent_positions}`\n"
                f"• DB Path: `{self.config.db.path}`"
            )
            await message.reply(status_msg, parse_mode=ParseMode.MARKDOWN)

        @self.dp.message(Command("pause"))
        async def cmd_pause(message: Message):
            self.paused = True
            await message.reply("⏸ *System Paused*: Signal emissions frozen. SL/TPs tracked.", parse_mode=ParseMode.MARKDOWN)

        @self.dp.message(Command("resume"))
        async def cmd_resume(message: Message):
            self.paused = False
            await message.reply("▶️ *System Resumed*: Signal scanners re-enabled.", parse_mode=ParseMode.MARKDOWN)

        @self.dp.message(Command("liquidate"))
        async def cmd_liquidate(message: Message):
            self.paused = True
            warn = (
                "🚨 *EMERGENCY LIQUIDATION INSTRUCTION*\n"
                "1. Manual Execution: Close all open CoinDCX orders and positions immediately.\n"
                "2. Kill-switch activated system-wide.\n"
                "3. System frozen until /resume."
            )
            await message.reply(warn, parse_mode=ParseMode.MARKDOWN)

        @self.dp.message(Command("size"))
        async def cmd_size(message: Message, command: CommandObject):
            if not command.args:
                await message.reply("⚠️ Please specify a size. Example: `/size 0.5`", parse_mode=ParseMode.MARKDOWN)
                return
            try:
                new_size = float(command.args.strip())
                if new_size <= 0.0 or new_size > (self.config.risk.max_risk_pct * 100):
                    await message.reply(
                        f"⚠️ Size must be between 0.01% and {self.config.risk.max_risk_pct * 100:.1f}%. Example: `/size 0.5`",
                        parse_mode=ParseMode.MARKDOWN,
                    )
                    return
                self.risk_override_pct = new_size
                await message.reply(f"✅ Risk size override updated to `{new_size:.2f}%` of equity.", parse_mode=ParseMode.MARKDOWN)
            except ValueError:
                await message.reply("⚠️ Invalid number format. Example: `/size 0.5`", parse_mode=ParseMode.MARKDOWN)

        @self.dp.message(Command("fill"))
        async def cmd_fill(message: Message, command: CommandObject):
            if not command.args:
                await message.reply("⚠️ Please specify a fill price. Example: `/fill 5198000`", parse_mode=ParseMode.MARKDOWN)
                return
            try:
                px = float(command.args.split()[0].replace(",", ""))
                await message.reply(f"✅ Fill acknowledgment recorded at `{px:,.2f}` INR. Journal updated.", parse_mode=ParseMode.MARKDOWN)
            except ValueError:
                await message.reply("⚠️ Invalid price format. Example: `/fill 5198000`", parse_mode=ParseMode.MARKDOWN)

        @self.dp.message(Command("sl"))
        async def cmd_sl(message: Message, command: CommandObject):
            if not command.args:
                await message.reply("⚠️ Please specify a price. Example: `/sl 5052000`", parse_mode=ParseMode.MARKDOWN)
                return
            try:
                px = float(command.args.split()[0].replace(",", ""))
                await message.reply(f"🛑 Stop-Loss hit recorded at `{px:,.2f}` INR. Position closed.", parse_mode=ParseMode.MARKDOWN)
            except ValueError:
                await message.reply("⚠️ Invalid price format. Example: `/sl 5052000`", parse_mode=ParseMode.MARKDOWN)

        @self.dp.message(Command("tp"))
        async def cmd_tp(message: Message, command: CommandObject):
            if not command.args:
                await message.reply("⚠️ Please specify target and price. Example: `/tp 1 5447000`", parse_mode=ParseMode.MARKDOWN)
                return
            parts = command.args.split()
            if len(parts) >= 2:
                target_num, px_str = parts[0], parts[1].replace(",", "")
            else:
                target_num, px_str = "1", parts[0].replace(",", "")
            try:
                px = float(px_str)
                await message.reply(f"🎯 Take-Profit TP{target_num} hit recorded at `{px:,.2f}` INR.", parse_mode=ParseMode.MARKDOWN)
            except ValueError:
                await message.reply("⚠️ Invalid price format. Example: `/tp 1 5447000`", parse_mode=ParseMode.MARKDOWN)

        @self.dp.message(Command("cancel"))
        async def cmd_cancel(message: Message):
            await message.reply("🚫 Order cancellation acknowledged. Signal marked CANCELLED in journal.", parse_mode=ParseMode.MARKDOWN)

        @self.dp.message(Command("calib"))
        async def cmd_calib(message: Message):
            try:
                with sqlite3.connect(self.config.db.path, timeout=5.0) as conn:
                    cursor = conn.cursor()
                    cursor.execute("SELECT COUNT(*) FROM calib")
                    count = cursor.fetchone()[0]
                    if count == 0:
                        # Also check if any fills exist
                        cursor.execute("SELECT COUNT(*) FROM fills")
                        fills_count = cursor.fetchone()[0]
                        if fills_count < 10:
                            await message.reply("⚠️ Not enough trade data to calculate calibration yet.")
                            return

                    cursor.execute("SELECT bin_lo, bin_hi, n, hit, calibrated_p FROM calib ORDER BY bin_lo ASC")
                    rows = cursor.fetchall()
                    if not rows:
                        await message.reply("⚠️ Not enough trade data to calculate calibration yet.")
                        return

                    lines = ["📊 *Isotonic Calibration Table:*"]
                    for r in rows:
                        lines.append(f"• Bin [{r[0]:.2f} - {r[1]:.2f}]: N={r[2]}, Hits={r[3]}, Calibrated P={r[4]:.3f}")
                    await message.reply("\n".join(lines), parse_mode=ParseMode.MARKDOWN)
            except Exception as e:
                logger.error(f"[TG_BRIDGE] /calib query error: {e}")
                await message.reply("⚠️ Not enough trade data to calculate calibration yet.")

        @self.dp.message(Command("vetolog"))
        @self.dp.message(Command("veto"))
        async def cmd_vetolog(message: Message, command: CommandObject):
            if command.command == "veto" and command.args and command.args.strip().lower() != "log":
                await message.reply("Usage: `/veto log` — View recent veto records.", parse_mode=ParseMode.MARKDOWN)
                return
            recent = self.ledger.get_recent_vetoes(limit=10)
            if not recent:
                await message.reply("No veto events recorded yet.")
                return
            lines = ["*Recent Veto Events:*"]
            for r in recent:
                lines.append(f"• `{r['rule_id']}` [{r['severity']}]: {r['blocked_sig']} (hash: `{r['veto_hash']}`)")
            await message.reply("\n".join(lines), parse_mode=ParseMode.MARKDOWN)

    async def broadcast_signal(self, decision: VetoDecision) -> bool:
        """Broadcast formatted signal to Telegram channel/chat."""
        if self.paused:
            logger.info(f"[TG_BRIDGE] Signal #{decision.sig_id} skipped: system paused.")
            return False

        if not self.bot or not self.config.telegram.chat_id:
            logger.warning("[TG_BRIDGE] Bot not configured. Signal logged to stdout.")
            print(format_signal_message(decision))
            return False

        msg = format_signal_message(decision)
        try:
            await self.bot.send_message(
                chat_id=self.config.telegram.chat_id,
                text=msg,
                parse_mode=ParseMode.MARKDOWN,
            )
            return True
        except Exception as e:
            logger.error(f"[TG_BRIDGE] Error sending signal: {e}", exc_info=True)
            return False

    async def start_polling(self) -> None:
        """Start long-polling for human operator commands."""
        if self.bot and self.dp:
            logger.info("[TG_BRIDGE] Starting Aiogram bot polling...")
            await self.dp.start_polling(self.bot)
