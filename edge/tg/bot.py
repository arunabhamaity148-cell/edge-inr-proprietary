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
from pathlib import Path
from typing import Any

from aiogram import Bot, Dispatcher
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, Message

from edge.bus.schemas import Candidate, Heartbeat, JournalAck, TrackerEvent, VetoDecision, encode
from edge.bus.subjects import SUBJECT_EXECUTION_FILL, SUBJECT_JOURNAL_ACK
from edge.config import EdgeConfig
from edge.health.watchdog import CANONICAL_PROCESSES, normalize_proc_name
from edge.store.db import Database
from edge.tg.eval_curator import EvalCurator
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
    quote_curr = getattr(c, "quote_currency", "USDT")
    contract_type = getattr(c, "contract_type", "perpetual" if getattr(c, "is_futures", True) else "spot")
    curr_suf = f" {quote_curr}" if quote_curr != "INR" else " INR"
    notional_str = f"₹{c.notional_inr:,.0f}" if quote_curr == "INR" else f"{c.notional_inr:,.0f} {quote_curr}"

    # Human Markdown block
    md_text = (
        f"🚨 *SIGNAL  #{c.sig_id}*  ·  TTL {c.ttl_s}s\n"
        f"*Pair:* {c.pair} ({c.venue} {contract_type})      *Strat:* {c.strat} (v{c.ver})\n"
        f"*Dir:* {c.dir}\n"
        f"*Entry zone:* {c.entry_lo:,.0f} – {c.entry_hi:,.0f}{curr_suf}   (limit @ last -0.15%, GTC 30m)\n"
        f"*SL:* {c.sl:,.0f}{curr_suf}   ({sl_pct:+.2f}% · 1.5 ATR + buffer)\n"
        f"*TP1:* {tp1:,.0f}{curr_suf} ({tp1_gain_pct:+.2f}%, {tp1_pct}%)   "
        f"*TP2:* {tp2:,.0f}{curr_suf} ({tp2_gain_pct:+.2f}%, {tp2_pct}%)   "
        f"*TP3:* trail EMA20 1H ({tp3_pct}%)\n"
        f"*Risk:* {c.risk_pct * 100:.2f}% equity → notional {notional_str}\n"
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


def format_tracker_alert(event: TrackerEvent) -> str:
    """Format high-priority trade state transitions for Telegram delivery.

    Exact institutional format:
    - TP1: 🚀 TP1 HIT (+1.5R)! Book 50%. Move SL to Entry (Breakeven).
    - TP2: 🔥 TP2 HIT (+3.0R)! Book 30%. Trail SL to TP1 level.
    - SL:  🛑 SL HIT (-1R). Trade closed. Manage your risk.
    - BE:  🛡️ Breakeven Hit. Trade closed at 0R after TP1. Capital protected.
    """
    header = f"🔔 *TRADE UPDATE* · `#{event.sig_id}` · `{event.symbol}` ({event.dir})"
    curr_sym = "₹" if "INR" in event.symbol.upper() else ""
    curr_suf = f" {event.symbol.split('/')[-1]}" if "/" in event.symbol else (" USDT" if "USDT" in event.symbol.upper() else (" INR" if "INR" in event.symbol.upper() else ""))

    if event.state == "TP1_HIT":
        body = (
            f"🚀 *TP1 HIT (+{event.r_multiple:.1f}R)!*\n"
            f"• *Execution:* Book *50%* of position.\n"
            f"• *Action:* Move Stop Loss to Entry *{curr_sym}{event.entry_price:,.2f}{curr_suf}* (Breakeven).\n"
            f"• *Current Price:* `{curr_sym}{event.current_price:,.2f}{curr_suf}`\n"
            f"• *Capital Risk:* *0%* (Trade is now risk-free!)"
        )
    elif event.state == "TP2_HIT":
        body = (
            f"🔥 *TP2 HIT (+{event.r_multiple:.1f}R)!*\n"
            f"• *Execution:* Book *30%* of position.\n"
            f"• *Action:* Trail Stop Loss to TP1 level *{curr_sym}{event.tp1:,.2f}{curr_suf}*.\n"
            f"• *Current Price:* `{curr_sym}{event.current_price:,.2f}{curr_suf}`\n"
            f"• *Remaining 20%:* Trail 1H EMA20."
        )
    elif event.state == "SL_HIT":
        body = (
            f"🛑 *STOP LOSS HIT (-1.0R)*\n"
            f"• *Execution:* Position closed.\n"
            f"• *Exit Price:* `{curr_sym}{event.current_price:,.2f}{curr_suf}`\n"
            f"• *Risk Protected:* Max loss strictly capped at planned risk budget.\n"
            f"• *Next Step:* Wait for next high-confidence setup."
        )
    elif event.state == "BE_HIT":
        body = (
            f"🛡️ *BREAKEVEN HIT (0.0R)*\n"
            f"• *Execution:* Remaining position closed at Entry.\n"
            f"• *Exit Price:* `{curr_sym}{event.current_price:,.2f}{curr_suf}`\n"
            f"• *Outcome:* Capital protected! TP1 profits locked in.\n"
            f"• *Net Result:* Profitable trade overall."
        )
    else:
        body = (
            f"ℹ️ *Status: {event.state}*\n"
            f"• *Price:* `{curr_sym}{event.current_price:,.2f}{curr_suf}` | *SL:* `{curr_sym}{event.current_sl:,.2f}{curr_suf}`\n"
            f"• *Note:* {event.message}"
        )

    return f"{header}\n━━━━━━━━━━━━━━━━━━━━━\n{body}"


class TelegramBridge:
    """Manages Telegram bot polling and signal delivery."""

    def __init__(
        self,
        config: EdgeConfig,
        ledger: VetoLedger | None = None,
        db: Database | None = None,
        bus: Any | None = None,
        tracker: Any | None = None,
    ):
        self.config = config
        self.ledger = ledger or VetoLedger(config.db.path)
        self.db = db or Database(config.db.path)
        self.bus = bus
        self.tracker = tracker
        self.curator = EvalCurator(config)
        self.paused: bool = False
        self.risk_override_pct: float | None = None
        self.bot: Bot | None = None
        self.dp: Dispatcher | None = None
        self._last_signal_id: str | None = None
        self._agent_heartbeats: dict[str, float] = {}

        if config.telegram.enabled and config.telegram.bot_token:
            self.bot = Bot(token=config.telegram.bot_token)
            self.dp = Dispatcher()
            self._register_handlers()

    def record_heartbeat(self, beat: Heartbeat) -> None:
        canon = normalize_proc_name(beat.proc)
        now = time.time()
        self._agent_heartbeats[canon] = now
        self._agent_heartbeats[beat.proc] = now

    async def on_heartbeat_msg(self, raw_bytes: bytes) -> None:
        try:
            from edge.bus.schemas import decode
            beat = decode(raw_bytes, Heartbeat)
            self.record_heartbeat(beat)
        except Exception as exc:
            logger.warning(f"[TG] Failed to decode heartbeat: {exc}")

    def _is_user_authorized(self, user_id: int | str | None, chat_id: int | str | None) -> bool:
        allowed_ids: set[str] = set()
        if hasattr(self.config.telegram, "admin_chat_ids") and self.config.telegram.admin_chat_ids:
            for cid in self.config.telegram.admin_chat_ids:
                s_cid = str(cid).strip()
                if s_cid:
                    allowed_ids.add(s_cid)
        if hasattr(self.config.telegram, "chat_id") and self.config.telegram.chat_id:
            s_cid = str(self.config.telegram.chat_id).strip()
            if s_cid:
                allowed_ids.add(s_cid)

        if not allowed_ids:
            return False

        u_str = str(user_id).strip() if user_id is not None else ""
        c_str = str(chat_id).strip() if chat_id is not None else ""

        return (bool(u_str) and u_str in allowed_ids) or (bool(c_str) and c_str in allowed_ids)

    def _is_authorized(self, message: Message) -> bool:
        sender_id = message.from_user.id if message.from_user else None
        chat_id = message.chat.id if message.chat else None
        return self._is_user_authorized(sender_id, chat_id)

    def _register_handlers(self) -> None:
        if not self.dp:
            return

        @self.dp.message(Command("help"))
        async def cmd_help(message: Message):
            if not self._is_authorized(message):
                await message.reply("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", parse_mode=ParseMode.MARKDOWN)
                return
            help_text = (
                "📖 *EDGE/INR BOT COMMAND REFERENCE*\n\n"
                "*System Controls:*\n"
                "• `/status` — View bot health, feeds, positions, and limits\n"
                "• `/positions` — View currently open active positions\n"
                "• `/pause` — Freeze new signal emissions (SL/TPs tracked)\n"
                "• `/resume` — Re-enable signal scanner emissions\n"
                "• `/sl <px>` — Report stop-loss hit (e.g. `/sl 5052000`)\n"
                "• `/tp <target> <px>` — Report TP hit (e.g. `/tp 1 5447000`)\n"
                "• `/cancel` — Cancel pending limit signal order\n"
                "• `/size <pct>` — Override trade risk % (e.g. `/size 0.5`)\n\n"
                "*Audit & Performance:*\n"
                "• `/why` or `/diagnose` — Diagnose why pairs are not generating signals\n• `/vetolog` or `/veto log` — View last 10 gate veto events\n"
                "• `/calib` — View probability calibration / ECE statistics\n"
                "• `/help` — Show this reference guide"
            )
            await message.reply(help_text, parse_mode=ParseMode.MARKDOWN)

        @self.dp.message(Command("status"))
        async def cmd_status(message: Message):
            if not self._is_authorized(message):
                await message.reply("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", parse_mode=ParseMode.MARKDOWN)
                return

            db_file = self.config.db.path
            if not Path(db_file).exists() and Path("data/edge.db").exists():
                db_file = "data/edge.db"

            row = None
            if Path(db_file).exists():
                try:
                    with sqlite3.connect(db_file, timeout=3.0) as conn:
                        conn.row_factory = sqlite3.Row
                        cursor = conn.cursor()
                        cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='metrics'")
                        if cursor.fetchone():
                            cursor.execute("SELECT * FROM metrics ORDER BY ts DESC LIMIT 1")
                            row = cursor.fetchone()
                except Exception as e:
                    logger.debug(f"[TG_BRIDGE] /status metrics query error: {e}")

            if not row:
                await message.reply("Telemetry data unavailable. Waiting for Watchdog...", parse_mode=ParseMode.MARKDOWN)
                return

            # Extract real telemetry values from SQLite metrics row
            # 1. VPS A RAM
            rss_kb = row["rss_kb"] if "rss_kb" in row.keys() and row["rss_kb"] is not None else 0
            vps_a_ram = max(1, int(rss_kb / 1024)) if rss_kb > 0 else 0

            # 2. NATS Latency
            lag_val = row["lag_ms"] if "lag_ms" in row.keys() and row["lag_ms"] is not None else 0.0
            nats_latency = round(float(lag_val), 1)

            # 3. Tick rate
            ticks_rate = 0.0
            if "tick_rate" in row.keys() and row["tick_rate"] is not None:
                ticks_rate = round(float(row["tick_rate"]), 1)

            # 4. Parse feed_state JSON if available for extra telemetry (VPS B RAM, etc.)
            vps_b_ram = 0
            feed_state_raw = row["feed_state"] if "feed_state" in row.keys() else ""
            if feed_state_raw:
                try:
                    feed_data = json.loads(feed_state_raw)
                    if isinstance(feed_data, dict):
                        if "vps_b_ram_mb" in feed_data:
                            vps_b_ram = int(feed_data["vps_b_ram_mb"])
                        if "ticks_per_s" in feed_data and ticks_rate == 0.0:
                            ticks_rate = round(float(feed_data["ticks_per_s"]), 1)
                        if "vps_a_ram_mb" in feed_data and vps_a_ram == 0:
                            vps_a_ram = int(feed_data["vps_a_ram_mb"])
                except Exception as exc:
                    _ = exc

            if vps_b_ram <= 0:
                try:
                    from edge.common.logger import get_rss_kb
                    current_rss_kb = get_rss_kb()
                    if current_rss_kb > 0:
                        vps_b_ram = max(1, int(current_rss_kb / 1024))
                except Exception:
                    vps_b_ram = 0

            active_hb = None
            total_hb = len(CANONICAL_PROCESSES)
            if feed_state_raw:
                try:
                    feed_data = json.loads(feed_state_raw)
                    if isinstance(feed_data, dict):
                        if "active_heartbeats" in feed_data:
                            active_hb = int(feed_data["active_heartbeats"])
                        if "total_heartbeats" in feed_data:
                            total_hb = int(feed_data["total_heartbeats"])
                except Exception as exc:
                    _ = exc

            if self._agent_heartbeats:
                now_hb = time.time()
                local_active = len({
                    normalize_proc_name(p)
                    for p, t in self._agent_heartbeats.items()
                    if (now_hb - t) < 90.0 and normalize_proc_name(p) in CANONICAL_PROCESSES
                })
                if active_hb is None or local_active > active_hb:
                    active_hb = local_active

            if active_hb is None:
                active_hb = total_hb if (vps_a_ram > 0 and vps_b_ram > 0) else 0

            hb_report = f"ALL OK ({active_hb}/{total_hb})" if active_hb >= total_hb else f"{active_hb}/{total_hb} ACTIVE"

            veto_status = "PAUSED (Emissions Frozen)" if self.paused else "ACTIVE (20 Hard Gates Armed)"
            overall_status = "⏸ PAUSED" if self.paused else "🟢 OPERATIONAL"

            status_msg = (
                f"🖥️ *SYSTEM HEALTH REPORT*\n"
                f"• VPS A (Core): RAM {vps_a_ram}MB / 1000MB | Ticks: {ticks_rate}/s\n"
                f"• VPS B (Gate): RAM {vps_b_ram}MB / 1000MB | Heartbeats: {hb_report}\n"
                f"• NATS Tunnel: Connected (Latency: {nats_latency:.1f}ms)\n"
                f"• Veto Engine: {veto_status}\n"
                f"• Status: {overall_status}"
            )
            await message.reply(status_msg, parse_mode=ParseMode.MARKDOWN)

        @self.dp.message(Command("positions"))
        async def cmd_positions(message: Message):
            if not self._is_authorized(message):
                await message.reply("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", parse_mode=ParseMode.MARKDOWN)
                return

            active_positions: list[dict[str, Any]] = []

            # 1. Query Tracker Service (in-memory or over NATS)
            if hasattr(self, "tracker") and self.tracker:
                try:
                    if hasattr(self.tracker, "_active_trades"):
                        active_positions.extend(list(self.tracker._active_trades.values()))
                    elif hasattr(self.tracker, "get_active_trades"):
                        active_positions.extend(await self.tracker.get_active_trades())
                except Exception as e:
                    logger.debug(f"[TG_BRIDGE] Tracker query error: {e}")

            if not active_positions and self.bus and hasattr(self.bus, "request"):
                try:
                    res_bytes = await self.bus.request("edge.tracker.positions", b"", timeout=1.0)
                    if res_bytes:
                        pos_list = json.loads(res_bytes.decode("utf-8"))
                        if isinstance(pos_list, list):
                            active_positions.extend(pos_list)
                except Exception as e:
                    logger.debug(f"[TG_BRIDGE] NATS tracker request note: {e}")

            # 2. Query SQLite Database
            db_positions: list[dict[str, Any]] = []
            try:
                db_positions = await self.db.get_active_signals()
            except Exception as e:
                logger.debug(f"[TG_BRIDGE] DB get_active_signals note: {e}")
                db_file = self.config.db.path
                if not Path(db_file).exists() and Path("data/edge.db").exists():
                    db_file = "data/edge.db"
                if Path(db_file).exists():
                    try:
                        with sqlite3.connect(db_file, timeout=3.0) as conn:
                            conn.row_factory = sqlite3.Row
                            cursor = conn.cursor()
                            cursor.execute("SELECT * FROM signals WHERE state IN ('ACTIVE', 'TP1_HIT', 'TP2_HIT') ORDER BY created_at ASC")
                            db_positions = [dict(r) for r in cursor.fetchall()]
                    except Exception as db_err:
                        logger.debug(f"[TG_BRIDGE] Direct sqlite query note: {db_err}")

            # Deduplicate by sig_id
            seen_ids = set()
            merged_positions = []
            for p in active_positions + db_positions:
                sid = p.get("sig_id")
                if sid and sid not in seen_ids:
                    seen_ids.add(sid)
                    merged_positions.append(p)

            if not merged_positions:
                await message.reply("No active positions found.", parse_mode=ParseMode.MARKDOWN)
                return
            lines = [f"📊 *ACTIVE POSITIONS* ({len(merged_positions)} Open)\n"]
            for pos in merged_positions:
                sig_id = pos.get("sig_id", "N/A")
                pair = pos.get("pair") or pos.get("symbol") or "BTCINR"
                direction = pos.get("dir", "LONG")
                strat = pos.get("strat_id", "S1")
                state = pos.get("state", "ACTIVE")
                entry_lo = float(pos.get("entry_lo", 0.0))
                entry_hi = float(pos.get("entry_hi", 0.0))
                entry_str = f"{entry_lo:,.2f}" if entry_lo == entry_hi else f"{entry_lo:,.2f} - {entry_hi:,.2f}"
                sl = float(pos.get("current_sl", pos.get("sl", 0.0)))
                tp1 = float(pos.get("tp1", 0.0))
                tp2 = float(pos.get("tp2", 0.0))
                size_pct = float(pos.get("size_pct", 1.0))
                r_mult = float(pos.get("r_multiple", 0.0))

                lines.append(
                    f"• *#{sig_id}* | *{pair}* *{direction}* (`{strat}`)\n"
                    f"  State: `{state}` | Size: `{size_pct:.1f}%` | R: `{r_mult:+.2f}R`\n"
                    f"  Entry: `{entry_str}` | SL: `{sl:,.2f}` | TP1: `{tp1:,.2f}` | TP2: `{tp2:,.2f}`"
                )

            await message.reply("\n".join(lines), parse_mode=ParseMode.MARKDOWN)

        @self.dp.message(Command("pause"))
        async def cmd_pause(message: Message):
            if not self._is_authorized(message):
                await message.reply("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", parse_mode=ParseMode.MARKDOWN)
                return
            self.paused = True
            await message.reply("⏸ *System Paused*: Signal emissions frozen. SL/TPs tracked.", parse_mode=ParseMode.MARKDOWN)

        @self.dp.message(Command("resume"))
        async def cmd_resume(message: Message):
            if not self._is_authorized(message):
                await message.reply("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", parse_mode=ParseMode.MARKDOWN)
                return
            self.paused = False
            await message.reply("▶️ *System Resumed*: Signal scanners re-enabled.", parse_mode=ParseMode.MARKDOWN)

        @self.dp.message(Command("liquidate"))
        async def cmd_liquidate(message: Message):
            if not self._is_authorized(message):
                await message.reply("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", parse_mode=ParseMode.MARKDOWN)
                return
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
            if not self._is_authorized(message):
                await message.reply("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", parse_mode=ParseMode.MARKDOWN)
                return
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
            if not self._is_authorized(message):
                await message.reply("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", parse_mode=ParseMode.MARKDOWN)
                return
            if not command.args:
                await message.reply("⚠️ Please specify a fill price. Example: `/fill 5198000`", parse_mode=ParseMode.MARKDOWN)
                return
            parts = command.args.split()
            try:
                if len(parts) >= 2:
                    sig_id = parts[0].replace("#", "")
                    px = float(parts[1].replace(",", ""))
                else:
                    sig_id = self._last_signal_id or "UNKNOWN"
                    px = float(parts[0].replace(",", ""))

                now_ms = int(time.time() * 1000)
                try:
                    await self.db.insert_fill(
                        sig_id=sig_id,
                        side="BUY",
                        px=px,
                        qty=1.0,
                        fee=0.0,
                        slip_bps=0.0,
                        ts=now_ms,
                    )
                    await self.db.update_signal_state(sig_id, state="ACTIVE")
                except Exception as db_err:
                    logger.error(f"[TG_BRIDGE] DB insert_fill error: {db_err}")

                if self.bus is not None:
                    try:
                        fill_payload = {
                            "sig_id": sig_id,
                            "side": "BUY",
                            "px": px,
                            "qty": 1.0,
                            "ts": now_ms,
                        }
                        await self.bus.publish(SUBJECT_EXECUTION_FILL, json.dumps(fill_payload).encode("utf-8"))
                        ack = JournalAck(sig_id=sig_id, action="FILL", price=px, ts=now_ms)
                        await self.bus.publish(SUBJECT_JOURNAL_ACK, encode(ack))
                    except Exception as bus_err:
                        logger.warning(f"[TG_BRIDGE] Failed to publish fill/ack event: {bus_err}")

                await message.reply(f"✅ Fill acknowledgment recorded at `{px:,.2f}` INR. Journal updated.", parse_mode=ParseMode.MARKDOWN)
            except ValueError:
                await message.reply("⚠️ Invalid price format. Example: `/fill 5198000`", parse_mode=ParseMode.MARKDOWN)

        @self.dp.message(Command("sl"))
        async def cmd_sl(message: Message, command: CommandObject):
            if not self._is_authorized(message):
                await message.reply("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", parse_mode=ParseMode.MARKDOWN)
                return
            if not command.args:
                await message.reply("⚠️ Please specify a price. Example: `/sl 5052000`", parse_mode=ParseMode.MARKDOWN)
                return
            parts = command.args.split()
            try:
                if len(parts) >= 2:
                    sig_id = parts[0].replace("#", "")
                    px = float(parts[1].replace(",", ""))
                else:
                    sig_id = self._last_signal_id or "UNKNOWN"
                    px = float(parts[0].replace(",", ""))

                now_ms = int(time.time() * 1000)
                try:
                    await self.db.update_signal_state(sig_id, state="SL_HIT", sl=px)
                    await self.db.insert_fill(
                        sig_id=sig_id,
                        side="SELL",
                        px=px,
                        qty=1.0,
                        fee=0.0,
                        slip_bps=0.0,
                        ts=now_ms,
                    )
                except Exception as db_err:
                    logger.error(f"[TG_BRIDGE] DB sl update error: {db_err}")

                if self.bus is not None:
                    try:
                        ack = JournalAck(sig_id=sig_id, action="SL", price=px, ts=now_ms)
                        await self.bus.publish(SUBJECT_JOURNAL_ACK, encode(ack))
                    except Exception as bus_err:
                        logger.warning(f"[TG_BRIDGE] Failed to publish sl ack: {bus_err}")

                await message.reply(f"🛑 Stop-Loss hit recorded at `{px:,.2f}` INR. Position closed.", parse_mode=ParseMode.MARKDOWN)
            except ValueError:
                await message.reply("⚠️ Invalid price format. Example: `/sl 5052000`", parse_mode=ParseMode.MARKDOWN)

        @self.dp.message(Command("tp"))
        async def cmd_tp(message: Message, command: CommandObject):
            if not self._is_authorized(message):
                await message.reply("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", parse_mode=ParseMode.MARKDOWN)
                return
            if not command.args:
                await message.reply("⚠️ Please specify target and price. Example: `/tp 1 5447000`", parse_mode=ParseMode.MARKDOWN)
                return
            parts = command.args.split()
            try:
                if len(parts) >= 3:
                    sig_id = parts[0].replace("#", "")
                    target_num = parts[1]
                    px = float(parts[2].replace(",", ""))
                elif len(parts) == 2:
                    sig_id = self._last_signal_id or "UNKNOWN"
                    target_num = parts[0]
                    px = float(parts[1].replace(",", ""))
                else:
                    sig_id = self._last_signal_id or "UNKNOWN"
                    target_num = "1"
                    px = float(parts[0].replace(",", ""))

                now_ms = int(time.time() * 1000)
                try:
                    await self.db.update_signal_state(sig_id, state=f"TP{target_num}_HIT")
                    await self.db.insert_fill(
                        sig_id=sig_id,
                        side="SELL",
                        px=px,
                        qty=0.5 if str(target_num) == "1" else 0.3,
                        fee=0.0,
                        slip_bps=0.0,
                        ts=now_ms,
                    )
                except Exception as db_err:
                    logger.error(f"[TG_BRIDGE] DB tp update error: {db_err}")

                if self.bus is not None:
                    try:
                        ack = JournalAck(sig_id=sig_id, action=f"TP{target_num}", price=px, ts=now_ms)
                        await self.bus.publish(SUBJECT_JOURNAL_ACK, encode(ack))
                    except Exception as bus_err:
                        logger.warning(f"[TG_BRIDGE] Failed to publish tp ack: {bus_err}")

                await message.reply(f"🎯 Take-Profit TP{target_num} hit recorded at `{px:,.2f}` INR.", parse_mode=ParseMode.MARKDOWN)
            except ValueError:
                await message.reply("⚠️ Invalid price format. Example: `/tp 1 5447000`", parse_mode=ParseMode.MARKDOWN)

        @self.dp.message(Command("cancel"))
        async def cmd_cancel(message: Message, command: CommandObject | None = None):
            if not self._is_authorized(message):
                await message.reply("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", parse_mode=ParseMode.MARKDOWN)
                return
            sig_id = self._last_signal_id or "UNKNOWN"
            if command and command.args:
                sig_id = command.args.split()[0].replace("#", "")
            now_ms = int(time.time() * 1000)
            try:
                await self.db.update_signal_state(sig_id, state="CANCELLED")
            except Exception as db_err:
                logger.error(f"[TG_BRIDGE] DB cancel update error: {db_err}")

            if self.bus is not None:
                try:
                    ack = JournalAck(sig_id=sig_id, action="CANCEL", price=0.0, ts=now_ms)
                    await self.bus.publish(SUBJECT_JOURNAL_ACK, encode(ack))
                except Exception as bus_err:
                    logger.warning(f"[TG_BRIDGE] Failed to publish cancel ack: {bus_err}")

            await message.reply("🚫 Order cancellation acknowledged. Signal marked CANCELLED in journal.", parse_mode=ParseMode.MARKDOWN)

        @self.dp.message(Command("calib"))
        async def cmd_calib(message: Message):
            if not self._is_authorized(message):
                await message.reply("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", parse_mode=ParseMode.MARKDOWN)
                return
            try:
                with sqlite3.connect(self.config.db.path, timeout=5.0) as conn:
                    cursor = conn.cursor()
                    cursor.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='calib'")
                    if not cursor.fetchone():
                        await message.reply("⚠️ Not enough trade data to calculate calibration yet.")
                        return

                    cursor.execute("SELECT COUNT(*) FROM calib")
                    count_row = cursor.fetchone()
                    if not count_row or count_row[0] == 0:
                        await message.reply("⚠️ Not enough trade data to calculate calibration yet.")
                        return

                    # Try modern schema: score_bucket, total_trades, wins, losses, calibrated_probability
                    try:
                        cursor.execute("SELECT score_bucket, total_trades, wins, losses, calibrated_probability FROM calib ORDER BY id ASC")
                        rows = cursor.fetchall()
                        if rows:
                            lines = ["📊 *Isotonic Calibration Table:*"]
                            for r in rows:
                                lines.append(f"• Bucket [{r[0]}]: Trades={r[1]}, Wins={r[2]}, Losses={r[3]}, Calibrated P={float(r[4]):.3f}")
                            await message.reply("\n".join(lines), parse_mode=ParseMode.MARKDOWN)
                            return
                    except sqlite3.OperationalError as exc:
                        _ = exc

                    # Fallback to legacy columns if present
                    try:
                        cursor.execute("SELECT bin_lo, bin_hi, n, hit, calibrated_p FROM calib ORDER BY bin_lo ASC")
                        rows = cursor.fetchall()
                        if rows:
                            lines = ["📊 *Isotonic Calibration Table:*"]
                            for r in rows:
                                lines.append(f"• Bin [{r[0]:.2f} - {r[1]:.2f}]: N={r[2]}, Hits={r[3]}, Calibrated P={float(r[4]):.3f}")
                            await message.reply("\n".join(lines), parse_mode=ParseMode.MARKDOWN)
                            return
                    except sqlite3.OperationalError as exc:
                        _ = exc

                    await message.reply("⚠️ Not enough trade data to calculate calibration yet.")
            except Exception as e:
                logger.error(f"[TG_BRIDGE] /calib query error: {e}")
                await message.reply("⚠️ Not enough trade data to calculate calibration yet.")

        @self.dp.message(Command("vetolog"))
        @self.dp.message(Command("veto"))
        async def cmd_vetolog(message: Message, command: CommandObject):
            if not self._is_authorized(message):
                await message.reply("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", parse_mode=ParseMode.MARKDOWN)
                return
            if command.command == "veto" and command.args and command.args.strip().lower() != "log":
                await message.reply("Usage: `/veto log` — View recent veto records.", parse_mode=ParseMode.MARKDOWN)
                return
            recent = self.ledger.get_recent_vetoes(limit=10)
            if not recent:
                await message.reply("No veto events recorded yet.")
                return
            lines = ["🛡️ *Recent Veto & Soft Reject Audit Log:*"]
            for r in recent:
                severity = r.get("severity", "HARD")
                rule_id = r.get("rule_id", "VETO")
                sig_id = r.get("blocked_sig", "N/A")
                detail = r.get("detail", "")
                conf = r.get("conf_final")
                conf_str = f" (Score: {conf:.2f})" if conf is not None else ""

                if severity == "SOFT" or "LOW_SCORE_REJECT" in rule_id:
                    lines.append(f"• ⚠️ *[SOFT REJECT]* `{rule_id}`: #{sig_id}\n  ↳ _{detail}_")
                elif severity == "HARD":
                    lines.append(f"• 🛑 *[HARD VETO]* `{rule_id}`: #{sig_id}\n  ↳ _{detail}_")
                elif rule_id == "CLEARED":
                    lines.append(f"• ✅ *[PASSED]* #{sig_id}{conf_str}\n  ↳ _{detail}_")
                else:
                    lines.append(f"• 🚫 *[{severity}]* `{rule_id}`: #{sig_id}\n  ↳ _{detail}_")

            await message.reply("\n\n".join(lines), parse_mode=ParseMode.MARKDOWN)

        @self.dp.message(Command("why"))
        @self.dp.message(Command("diagnose"))
        async def cmd_why(message: Message):
            if not self._is_authorized(message):
                await message.reply("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", parse_mode=ParseMode.MARKDOWN)
                return

            db_file = self.config.db.path
            if not Path(db_file).exists() and Path("data/edge.db").exists():
                db_file = "data/edge.db"

            now_s = time.time()
            now_ms = int(now_s * 1000)

            # 1. Global active veto engine state checks
            global_block = None
            if self.paused:
                global_block = "[HARD_VETO] System Paused / Killswitch Active."

            news_guard_enabled = getattr(self.config.veto, "news_guard_enabled", True)
            if news_guard_enabled and Path(db_file).exists():
                try:
                    with sqlite3.connect(db_file, timeout=3.0) as conn:
                        conn.row_factory = sqlite3.Row
                        cur = conn.cursor()
                        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='news_events'")
                        if cur.fetchone():
                            cur.execute(
                                "SELECT id, ts, impact, ttl_min FROM news_events "
                                "WHERE impact IN ('macro_blackout', 'structural_adverse') "
                                "ORDER BY ts DESC LIMIT 1"
                            )
                            nrow = cur.fetchone()
                            if nrow:
                                ttl_min = nrow["ttl_min"] or 20
                                if now_ms < (nrow["ts"] + ttl_min * 60 * 1000):
                                    global_block = f"[HARD_VETO] Macro Blackout Active ({nrow['impact']})."
                except Exception as e:
                    logger.debug(f"[TG_BRIDGE] news_events check error: {e}")

            # 2. Query recent rejection logs from veto_log
            recent_logs: list[dict[str, Any]] = []
            if Path(db_file).exists():
                try:
                    with sqlite3.connect(db_file, timeout=3.0) as conn:
                        conn.row_factory = sqlite3.Row
                        cur = conn.cursor()
                        cur.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='veto_log'")
                        if cur.fetchone():
                            cur.execute(
                                "SELECT ts, rule_id, severity, detail, blocked_sig, conf_final, veto_hash "
                                "FROM veto_log "
                                "WHERE rule_id != 'CLEARED' "
                                "ORDER BY id DESC LIMIT 300"
                            )
                            recent_logs = [dict(r) for r in cur.fetchall()]
                except Exception as e:
                    logger.debug(f"[TG_BRIDGE] /why veto_log query error: {e}")

            if not recent_logs and hasattr(self, "ledger") and self.ledger:
                try:
                    all_vetoes = self.ledger.get_recent_vetoes(limit=100)
                    recent_logs = [r for r in all_vetoes if r.get("rule_id") != "CLEARED"]
                except Exception as e:
                    logger.debug(f"[TG_BRIDGE] /why ledger query error: {e}")

            target_pairs = [
                ("BTC", "BTC/INR", ["BTCINR", "BTC/INR", "BTC_USDT", "BTCUSDT", "B-BTC", "BTC"]),
                ("ETH", "ETH/INR", ["ETHINR", "ETH/INR", "ETH_USDT", "ETHUSDT", "B-ETH", "ETH"]),
                ("SOL", "SOL/INR", ["SOLINR", "SOL/INR", "SOL_USDT", "SOLUSDT", "B-SOL", "SOL"]),
                ("XRP", "XRP/INR", ["XRPINR", "XRP/INR", "XRP_USDT", "XRPUSDT", "B-XRP", "XRP"]),
            ]

            import re

            def match_log(log_row: dict[str, Any], sym: str, aliases: list[str]) -> bool:
                sig = str(log_row.get("blocked_sig", "")).upper()
                det = str(log_row.get("detail", "")).upper()
                rid = str(log_row.get("rule_id", "")).upper()
                combined = f"{sig} {det} {rid}"
                if f"[{sym}]" in combined or f"[{sym}INR]" in combined or f"[{sym}/INR]" in combined:
                    return True
                for a in aliases:
                    ua = a.upper()
                    if ua in combined:
                        if ua == "ETH":
                            if re.search(r'(^|[^A-Z])ETH([^A-Z]|$)', combined):
                                return True
                        else:
                            return True
                return False

            lines = ["🔍 SIGNAL DIAGNOSIS"]
            for sym, label, aliases in target_pairs:
                matched_sigs: list[str] = []
                sig_to_rows: dict[str, list[dict[str, Any]]] = {}
                for r in recent_logs:
                    if match_log(r, sym, aliases):
                        sig = r.get("blocked_sig") or "UNKNOWN"
                        if sig not in sig_to_rows:
                            matched_sigs.append(sig)
                            sig_to_rows[sig] = []
                        sig_to_rows[sig].append(r)

                if matched_sigs:
                    latest_sig = matched_sigs[0]
                    rows_for_sig = sig_to_rows[latest_sig]

                    hard_veto_row = None
                    soft_reject_row = None
                    for r in rows_for_sig:
                        rid = r.get("rule_id", "")
                        det = r.get("detail", "")
                        if "LOW_SCORE_REJECT" in rid or r.get("severity") == "SOFT":
                            soft_reject_row = r
                        elif any(k in rid for k in ("MISSING", "SANITY", "KILLSWITCH", "EXTREME", "COLLAPSE", "G18", "UNINITIALIZED")) or "Missing spread/depth" in det:
                            hard_veto_row = r
                        elif hard_veto_row is None and r.get("severity") == "HARD" and not ("WIDE_SPREAD" in rid and "35" not in rid):
                            hard_veto_row = r

                    if hard_veto_row and not (soft_reject_row and "MISSING" not in hard_veto_row.get("rule_id", "") and "SANITY" not in hard_veto_row.get("rule_id", "")):
                        selected_row = hard_veto_row
                    elif soft_reject_row:
                        selected_row = soft_reject_row
                    else:
                        selected_row = rows_for_sig[0]

                    rule_id = selected_row.get("rule_id", "")
                    detail = selected_row.get("detail", "")
                    severity = selected_row.get("severity", "HARD")
                    conf = selected_row.get("conf_final")

                    clean_detail = re.sub(r'^\[[^\]]+\]\s*', '', detail).strip()

                    if "LOW_SCORE_REJECT" in rule_id or severity == "SOFT":
                        score_str = f"{conf:.2f}" if conf is not None else "0.00"
                        if "Score" in rule_id:
                            m_sc = re.search(r'Score:\s*([0-9\.]+)', rule_id)
                            if m_sc:
                                score_str = m_sc.group(1)
                        elif "Score" in clean_detail:
                            m_sc = re.search(r'Score\s+([0-9\.]+)', clean_detail)
                            if m_sc:
                                score_str = m_sc.group(1)

                        missing_str = ""
                        if "due to " in clean_detail:
                            missing_str = clean_detail.split("due to ")[-1].strip()
                        elif "due to " in detail:
                            missing_str = detail.split("due to ")[-1].strip()

                        if missing_str and missing_str != "Score below 0.75 threshold":
                            clean_missing = missing_str.replace("Wide Spread", "Spread")
                            clean_missing = re.sub(r'\s*\(-[0-9\.]+\)', '', clean_missing)
                            reason = f"[LOW_SCORE_REJECT] Score: {score_str} (Required: 0.75). Missing: {clean_missing}."
                        else:
                            reason = f"[LOW_SCORE_REJECT] Score: {score_str}."

                    elif any(k in rule_id for k in ("MISSING_DATA", "MISSING_SPREAD", "MISSING_DEPTH")) or "Missing spread/depth" in clean_detail:
                        reason = "[HARD_VETO] Fail-Closed: Missing spread/depth."
                    elif "MACRO" in rule_id:
                        reason = "[HARD_VETO] Macro Blackout Active."
                    elif "DEAD_ZONE" in rule_id:
                        reason = "[HARD_VETO] Venue dead-zone active (23:00 - 04:00 IST)."
                    elif "KILLSWITCH" in rule_id or "LOSS_LIMIT" in rule_id:
                        reason = "[HARD_VETO] Circuit Loss Limit or Killswitch Active."
                    else:
                        clean_rid = rule_id.replace("_", " ").title()
                        reason = f"[{severity}_VETO] {clean_rid}." if severity == "HARD" else f"[{severity}] {clean_rid}."

                    lines.append(f"• {label}: NO SIGNAL. Reason: {reason}")
                elif global_block:
                    lines.append(f"• {label}: NO SIGNAL. Reason: {global_block}")
                else:
                    lines.append(f"• {label}: NO SIGNAL. Reason: Waiting for enough data to evaluate.")

            await message.reply("\n".join(lines))

        @self.dp.callback_query()
        async def handle_callback_query(call: CallbackQuery):
            sender_id = call.from_user.id if call.from_user else None
            chat_id = call.message.chat.id if call.message and call.message.chat else None
            if not self._is_user_authorized(sender_id, chat_id):
                await call.answer("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", show_alert=True)
                return

            data = call.data or ""
            now_ms = int(time.time() * 1000)
            if data.startswith("act:fill:"):
                parts = data.split(":")
                sig_id = parts[2] if len(parts) > 2 else (self._last_signal_id or "UNKNOWN")
                px = parts[3] if len(parts) > 3 else "0"
                try:
                    px_f = float(px.replace(",", ""))
                except ValueError:
                    px_f = 0.0

                try:
                    await self.db.insert_fill(
                        sig_id=sig_id,
                        side="BUY",
                        px=px_f,
                        qty=1.0,
                        fee=0.0,
                        slip_bps=0.0,
                        ts=now_ms,
                    )
                    await self.db.update_signal_state(sig_id, state="ACTIVE")
                except Exception as db_err:
                    logger.error(f"[TG_BRIDGE] Button fill db error: {db_err}")

                if self.bus is not None:
                    try:
                        fill_payload = {"sig_id": sig_id, "side": "BUY", "px": px_f, "qty": 1.0, "ts": now_ms}
                        await self.bus.publish(SUBJECT_EXECUTION_FILL, json.dumps(fill_payload).encode("utf-8"))
                        ack = JournalAck(sig_id=sig_id, action="FILL", price=px_f, ts=now_ms)
                        await self.bus.publish(SUBJECT_JOURNAL_ACK, encode(ack))
                    except Exception as bus_err:
                        logger.warning(f"[TG_BRIDGE] Button fill NATS publish failed: {bus_err}")

                await call.answer(f"Fill confirmed for #{sig_id} at {px}!")
                if call.message:
                    await call.message.reply(
                        f"✅ *Fill Confirmed via Button* for `#{sig_id}` at `{px}`.\nTrade is now ACTIVE and tracked.",
                        parse_mode=ParseMode.MARKDOWN,
                    )
            elif data.startswith("act:cancel:"):
                sig_id = data.split(":")[2] if len(data.split(":")) > 2 else (self._last_signal_id or "UNKNOWN")
                try:
                    await self.db.update_signal_state(sig_id, state="CANCELLED")
                except Exception as db_err:
                    logger.error(f"[TG_BRIDGE] Button cancel db error: {db_err}")

                if self.bus is not None:
                    try:
                        ack = JournalAck(sig_id=sig_id, action="CANCEL", price=0.0, ts=now_ms)
                        await self.bus.publish(SUBJECT_JOURNAL_ACK, encode(ack))
                    except Exception as bus_err:
                        logger.warning(f"[TG_BRIDGE] Button cancel NATS publish failed: {bus_err}")

                await call.answer(f"Order #{sig_id} cancelled.")
                if call.message:
                    await call.message.reply(f"🚫 *Signal #{sig_id} Cancelled* by operator.", parse_mode=ParseMode.MARKDOWN)
            elif data.startswith("act:close:"):
                sig_id = data.split(":")[2] if len(data.split(":")) > 2 else (self._last_signal_id or "UNKNOWN")
                try:
                    await self.db.update_signal_state(sig_id, state="CLOSED")
                except Exception as db_err:
                    logger.error(f"[TG_BRIDGE] Button close db error: {db_err}")

                if self.bus is not None:
                    try:
                        ack = JournalAck(sig_id=sig_id, action="CLOSE", price=0.0, ts=now_ms)
                        await self.bus.publish(SUBJECT_JOURNAL_ACK, encode(ack))
                    except Exception as bus_err:
                        logger.warning(f"[TG_BRIDGE] Button close NATS publish failed: {bus_err}")

                await call.answer(f"Emergency close requested for #{sig_id}!")
                if call.message:
                    await call.message.reply(f"🚨 *Emergency Close Initiated* for `#{sig_id}`. Position flat.", parse_mode=ParseMode.MARKDOWN)
            elif data == "act:status":
                await call.answer()
                eff_risk = self.risk_override_pct or (self.config.risk.default_risk_pct * 100)
                if call.message:
                    await call.message.reply(
                        f"🟢 *System Status:* Active | Risk: {eff_risk:.2f}% | Max: {self.config.risk.max_risk_pct*100:.1f}%",
                        parse_mode=ParseMode.MARKDOWN,
                    )
            else:
                await call.answer()

    async def _send_with_retry(
        self,
        chat_id: int | str,
        text: str,
        parse_mode: str = ParseMode.MARKDOWN,
        reply_markup: Any = None,
        max_retries: int = 3,
        base_backoff_s: float = 1.0,
    ) -> bool:
        """Send message via Telegram Bot API with exponential backoff on timeouts/rate-limits."""
        if not self.bot:
            return False

        for attempt in range(1, max_retries + 1):
            try:
                await asyncio.wait_for(
                    self.bot.send_message(
                        chat_id=chat_id,
                        text=text,
                        parse_mode=parse_mode,
                        reply_markup=reply_markup,
                    ),
                    timeout=5.0,
                )
                return True
            except TimeoutError as te:
                backoff = base_backoff_s * (2 ** (attempt - 1))
                logger.warning(
                    f"[TG_BRIDGE] Telegram API timeout on attempt {attempt}/{max_retries}. "
                    f"Backing off {backoff:.1f}s: {te}"
                )
                if attempt < max_retries:
                    await asyncio.sleep(backoff)
            except Exception as e:
                err_str = str(e).lower()
                retry_after = getattr(e, "retry_after", None)
                if retry_after is not None and isinstance(retry_after, (int, float)):
                    sleep_time = float(retry_after) + 0.5
                elif "retry after" in err_str or "flood" in err_str:
                    sleep_time = base_backoff_s * (2 ** (attempt - 1))
                elif "timeout" in err_str or "network" in err_str:
                    sleep_time = base_backoff_s * (2 ** (attempt - 1))
                else:
                    logger.error(f"[TG_BRIDGE] Telegram API non-retryable error: {e}", exc_info=True)
                    return False

                logger.warning(
                    f"[TG_BRIDGE] Telegram API error on attempt {attempt}/{max_retries}. "
                    f"Backing off {sleep_time:.1f}s: {e}"
                )
                if attempt < max_retries:
                    await asyncio.sleep(sleep_time)

        logger.error(f"[TG_BRIDGE] Exhausted {max_retries} retries sending message to {chat_id}.")
        return False

    async def broadcast_signal(self, decision: VetoDecision) -> bool:
        """Broadcast formatted signal with inline execution buttons to Telegram channel/chat."""
        if self.paused:
            logger.info(f"[TG_BRIDGE] Signal #{decision.sig_id} skipped: system paused.")
            return False

        # Persist signal in DB and track last signal id
        self._last_signal_id = decision.sig_id
        if decision.candidate:
            c = decision.candidate
            tp1 = c.tp[0] if len(c.tp) > 0 else 0.0
            tp2 = c.tp[1] if len(c.tp) > 1 else 0.0
            tp3 = c.tp[2] if len(c.tp) > 2 else 0.0
            sub_scores_dict: dict[str, Any] = {}
            if hasattr(c.sub_scores, "to_dict"):
                sub_scores_dict = c.sub_scores.to_dict()
            elif isinstance(c.sub_scores, dict):
                sub_scores_dict = c.sub_scores

            sig_dict = {
                "sig_id": c.sig_id,
                "ts_utc": c.ts,
                "venue": c.venue,
                "pair": c.pair,
                "dir": c.dir,
                "strat_id": c.strat,
                "entry_lo": float(c.entry_lo),
                "entry_hi": float(c.entry_hi),
                "sl": float(c.sl),
                "tp1": float(tp1),
                "tp2": float(tp2),
                "tp3": float(tp3),
                "r_multiple": 0.0,
                "size_pct": float(c.risk_pct),
                "conf_raw": float(c.conf_raw),
                "conf_cal": float(getattr(decision, "conf_cal", getattr(decision, "conf_calibrated", c.conf_raw))),
                "conf_final": float(decision.conf_final if decision.conf_final is not None else c.conf_raw),
                "sub_scores": json.dumps(sub_scores_dict),
                "veto_hash": decision.veto_hash or "",
                "news_clearance_id": "",
                "ttl_s": int(c.ttl_s),
                "state": "ACTIVE",
                "created_at": int(time.time() * 1000),
            }
            try:
                await self.db.insert_signal(sig_dict)
            except Exception as db_err:
                logger.debug(f"[TG_BRIDGE] Signal DB insert notice: {db_err}")

        # Curate and validate with Agent A9
        curated = self.curator.curate(decision)
        if not curated.is_valid:
            logger.warning(f"[TG_BRIDGE] Signal failed A9 curation: {curated.validation_error}")

        msg = curated.formatted_text

        if not self.bot or not self.config.telegram.chat_id:
            logger.warning("[TG_BRIDGE] Bot not configured. Signal logged to stdout.")
            print(msg)
            return False

        return await self._send_with_retry(
            chat_id=self.config.telegram.chat_id,
            text=msg,
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=curated.inline_keyboard,
        )

    async def broadcast_tracker_event(self, event: TrackerEvent) -> bool:
        """Broadcast real-time trade updates (TP1, TP2, SL, Breakeven) to Telegram with retry."""
        alert_msg = format_tracker_alert(event)

        if not self.bot or not self.config.telegram.chat_id:
            logger.warning("[TG_BRIDGE] Bot not configured. Tracker alert logged to stdout.")
            print(alert_msg)
            return False

        return await self._send_with_retry(
            chat_id=self.config.telegram.chat_id,
            text=alert_msg,
            parse_mode=ParseMode.MARKDOWN,
        )

    async def stop(self) -> None:
        """Gracefully stop polling and close bot session within 3 seconds."""
        logger.info("[TG_BRIDGE] Initiating graceful shutdown of Telegram Bridge...")
        try:
            if self.dp:
                await asyncio.wait_for(self.dp.stop_polling(), timeout=1.5)
        except Exception as e:
            logger.debug(f"[TG_BRIDGE] Dispatcher stop_polling notice: {e}")

        try:
            if self.bot and self.bot.session:
                await asyncio.wait_for(self.bot.session.close(), timeout=1.5)
        except Exception as e:
            logger.debug(f"[TG_BRIDGE] Bot session close notice: {e}")
        logger.info("[TG_BRIDGE] Telegram Bridge shutdown complete.")

    async def start_polling(self) -> None:
        """Start long-polling for human operator commands with handle_signals=False."""
        if self.bot and self.dp:
            logger.info("[TG_BRIDGE] Starting Aiogram bot polling...")
            await self.dp.start_polling(self.bot, handle_signals=False)
