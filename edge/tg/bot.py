"""EDGE/INR Telegram Interface & Notification Bot.

Blueprint §4.2, §4.3:
- Aiogram 3.x async bot runner.
- Human-in-the-loop signal broadcasting (Markdown template + Machine JSON copy).
- Commands: /status, /help, /pause, /resume, /liquidate, /fill, /sl, /tp, /cancel, /size, /calib, /vetolog.
- A1 Axiom: System never holds private keys; 100% manual Telegram execution.
"""

import asyncio
import html
import inspect
import json
import logging
import math
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

import aiosqlite
from aiogram import Bot, Dispatcher
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, Message

from edge.bus.schemas import (
    Candidate,
    Heartbeat,
    JournalAck,
    Kill,
    OrderFill,
    TrackerEvent,
    VetoDecision,
    decode,
)
from edge.bus.subjects import (
    SUBJECT_CMD_KILLSWITCH,
    SUBJECT_CMD_RISK_OVERRIDE,
    SUBJECT_EXECUTION_FILL,
    SUBJECT_JOURNAL_ACK,
)
from edge.common.instruments import InstrumentRegistry
from edge.config import EdgeConfig
from edge.health.watchdog import CANONICAL_PROCESSES, normalize_proc_name
from edge.store.db import Database, get_db_connection
from edge.tg.eval_curator import MESSAGE_FOOTER, EvalCurator, format_price, format_r_multiple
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
    tp1_pct = int(c.tp_pct[0] * 100) if len(c.tp_pct) > 0 else 50
    tp2_pct = int(c.tp_pct[1] * 100) if len(c.tp_pct) > 1 else 30

    entry_mid = (c.entry_lo + c.entry_hi) / 2.0
    sl_pct = ((c.sl - entry_mid) / entry_mid) * 100.0 if entry_mid > 0 else 0.0
    tp1_gain_pct = ((tp1 - entry_mid) / entry_mid) * 100.0 if entry_mid > 0 else 0.0
    tp2_gain_pct = ((tp2 - entry_mid) / entry_mid) * 100.0 if entry_mid > 0 else 0.0

    inval_str = " OR ".join(c.inval) if c.inval else "price breach"
    is_futures = getattr(c, "is_futures", True)
    quote_curr = "USDT" if is_futures else getattr(c, "quote_currency", "USDT")
    contract_type = "perpetual" if is_futures else "spot"
    curr_suf = f" {quote_curr}"
    app_risk_pct = getattr(decision, "approved_risk_pct", c.risk_pct * decision.size_multiplier)
    app_notional = getattr(decision, "approved_notional", c.notional_inr * decision.size_multiplier)
    notional_str = f"{app_notional:,.2f} {quote_curr}"

    entry_lo_str = format_price(c.entry_lo)
    entry_hi_str = format_price(c.entry_hi)
    sl_str = format_price(c.sl)
    tp1_str = format_price(tp1)
    tp2_str = format_price(tp2)

    # Human Markdown block
    md_text = (
        f"🚨 *SIGNAL  #{c.sig_id}*  ·  TTL {c.ttl_s}s\n"
        f"*Pair:* {c.pair} ({c.venue} {contract_type})      *Strat:* {c.strat} (v{c.ver})\n"
        f"*Dir:* {c.dir}\n"
        f"*Entry zone:* {entry_lo_str} – {entry_hi_str}{curr_suf}   (limit @ last -0.15%, GTC 30m)\n"
        f"*SL:* {sl_str}{curr_suf}   ({sl_pct:+.2f}% · 1.5 ATR + buffer)\n"
        f"*TP1:* {tp1_str}{curr_suf} ({tp1_gain_pct:+.2f}%, {tp1_pct}%)   "
        f"*TP2:* {tp2_str}{curr_suf} ({tp2_gain_pct:+.2f}%, {tp2_pct}%)\n"
        f"*Risk:* {app_risk_pct * 100:.2f}% equity → notional {notional_str}\n"
        f"*Confidence:* {decision.conf_final:.2f}  "
        f"[setup {subs.setup:.2f} · align {subs.align:.2f} · regime {subs.regime:.2f} · "
        f"rail {subs.rail:.2f} · news {subs.news:.2f}]\n"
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
        "tp_pct": [c.tp_pct[0], c.tp_pct[1], c.tp_pct[2] if len(c.tp_pct) > 2 else 0.0],
        "risk_pct": app_risk_pct,
        "notional_inr": app_notional,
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


def _time_in_trade(event: TrackerEvent) -> str:
    """Render elapsed paper time from filled_ts to the event timestamp."""
    filled = int(getattr(event, "filled_ts", 0) or 0)
    ts = int(getattr(event, "ts", 0) or 0)
    if filled <= 0 or ts < filled:
        return "Time in trade: n/a"
    total_s = max(0, (ts - filled) // 1000)
    days, rem = divmod(total_s, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, _seconds = divmod(rem, 60)
    if days:
        span = f"{days}d {hours}h"
    elif hours:
        span = f"{hours}h {minutes}m"
    else:
        span = f"{minutes}m"
    return f"Time in trade: {span}"


def format_tracker_alert(event: TrackerEvent) -> str:
    """Format paper-tracker state transitions for Telegram delivery (HTML)."""
    safe_sig = html.escape(str(event.sig_id))
    safe_sym = html.escape(str(event.symbol))
    direction = event.dir.upper()
    dir_emoji = "🟢 LONG" if direction == "LONG" else "🔴 SHORT"

    header = (
        f"📌 <b>PAPER UPDATE</b> · #{safe_sig}\n"
        f"<code>{safe_sym}</code> · {dir_emoji}"
    )

    curr_px_str = format_price(event.current_price)
    entry_px_str = format_price(event.entry_price)
    sl_str = format_price(event.current_sl)

    if event.entry_price > 0:
        if direction == "LONG":
            pnl_pct = ((event.current_price - event.entry_price) / event.entry_price) * 100.0
        else:
            pnl_pct = ((event.entry_price - event.current_price) / event.entry_price) * 100.0
    else:
        pnl_pct = 0.0

    st = event.state.upper()
    elapsed = _time_in_trade(event)
    r_txt = format_r_multiple(event.r_multiple)
    if st == "ENTRY_TRIGGERED":
        body = (
            "▶️ <b>ENTRY TRIGGERED</b> · paper PENDING → ACTIVE\n"
            f"Tracked at card price <code>{entry_px_str}</code>\n"
            f"SL <code>{sl_str}</code>\n"
            "This is a paper mark. No exchange order was sent."
        )
    elif st == "TP1_HIT":
        body = (
            f"🎯 <b>TP1 HIT ({r_txt})</b> · <code>{pnl_pct:+.2f}%</code>\n"
            f"Px <code>{curr_px_str}</code> · entry <code>{entry_px_str}</code>\n"
            f"Plan: paper SL moved to BE <code>{sl_str}</code>. Remainder stays tracked toward TP2.\n"
            f"{elapsed}"
        )
    elif st == "TIME_STOP_ADVISORY":
        body = (
            f"⏱️ <b>4H DEAD-TRADE TIME-STOP</b> · <code>{pnl_pct:+.2f}%</code> ({r_txt})\n"
            f"Px <code>{curr_px_str}</code>\n"
            f"{html.escape(event.message or 'Paper trade stalled. Review the tracked mark.')}\n"
            f"{elapsed}"
        )
    elif st == "TP2_HIT":
        body = (
            f"🚀 <b>TP2 HIT ({r_txt})</b> · <code>{pnl_pct:+.2f}%</code>\n"
            f"Px <code>{curr_px_str}</code>\n"
            "Plan: paper track of the remaining size ends at TP2.\n"
            f"{elapsed}"
        )
    elif st in ("BE_HIT", "BREAKEVEN_HIT", "BE_MOVED", "BREAKEVEN_MOVED"):
        msg_lower = (event.message or "").lower()
        sl_in_profit = (
            event.entry_price > 0.0
            and event.current_sl > 0.0
            and (
                (direction == "LONG" and event.current_sl > event.entry_price)
                or (direction == "SHORT" and event.current_sl < event.entry_price)
            )
        )
        is_trailed_profit = (
            (event.r_multiple > 0.0)
            or sl_in_profit
            or ("trailing" in msg_lower)
            or ("profit locked" in msg_lower)
        )
        if is_trailed_profit:
            body = (
                f"🔒 <b>TRAILING SL HIT (Profit Locked)</b> · <code>{r_txt}</code> · <code>{pnl_pct:+.2f}%</code>\n"
                f"Paper mark <code>{curr_px_str}</code>\n"
                "Plan: remaining paper size is marked out at the trailed SL.\n"
                f"{elapsed}"
            )
        else:
            body = (
                "🔒 <b>SL MOVED TO BREAKEVEN (0.00R)</b>\n"
                f"Paper mark <code>{curr_px_str}</code>\n"
                "Plan: remaining paper size is marked out at the breakeven SL.\n"
                f"{elapsed}"
            )
    elif st in ("SL_HIT", "STOP_HIT", "STOP_LOSS_HIT"):
        body = (
            f"🛑 <b>SL HIT ({r_txt})</b> · <code>{pnl_pct:+.2f}%</code>\n"
            f"Paper mark <code>{curr_px_str}</code> · entry <code>{entry_px_str}</code>\n"
            "The tracked paper stop was reached. Review the next setup on its own merits.\n"
            f"{elapsed}"
        )
    elif st == "CLOSED":
        body = (
            f"✅ <b>PAPER TRACK CLOSED ({r_txt})</b> · <code>{pnl_pct:+.2f}%</code>\n"
            f"Mark <code>{curr_px_str}</code>\n"
            f"{html.escape(event.message)}\n"
            f"{elapsed}"
        )
    elif st in ("EXPIRED", "STALE"):
        body = (
            "⏱️ <b>SIGNAL EXPIRED (0.00R)</b>\n"
            "Price did not trade through the card entry zone before TTL.\n"
            "Paper signal was not filled. No capital was deployed."
        )
    elif st.startswith("TRAIL_SL") or "swing sl updated" in (event.message or "").lower():
        body = (
            "📐 <b>TRAILING SL UPDATED</b>\n"
            f"Paper SL <code>{sl_str}</code> · entry <code>{entry_px_str}</code>\n"
            f"{html.escape(event.message)}\n"
            f"{elapsed}"
        )
    else:
        body = (
            f"ℹ️ <b>Status: {html.escape(event.state)}</b>\n"
            f"Px <code>{curr_px_str}</code> · SL <code>{sl_str}</code>\n"
            f"{html.escape(event.message)}"
        )

    unproven = ""
    if str(event.sig_id).upper().startswith("S7"):
        unproven = "\n🧪 UNPROVEN · no backtest"
    elif str(event.sig_id).upper().startswith(("E1", "E2")):
        unproven = "\n🧪 PAPER · swing"
    text = (
        f"{header}\n{body}{unproven}\n"
        "Paper PnL at card prices. Approx fee/slippage haircut. Not a live fill.\n"
        f"{MESSAGE_FOOTER}"
    )
    if len(text) > 4096:
        text = text[:4000] + "\n" + MESSAGE_FOOTER
    return text


def format_relative_age(ts_ms: int | float, now_ms: int | float | None = None) -> str:
    """Format UTC millisecond timestamp into concise relative age (e.g. '5s ago', '5m ago', '2h 15m ago', '8h ago')."""
    if ts_ms <= 0:
        return "unknown"
    if now_ms is None:
        now_ms = time.time() * 1000
    if 1e9 <= ts_ms <= 1e12:
        ts_ms = ts_ms * 1000
    diff_s = max(0.0, (now_ms - ts_ms) / 1000.0)
    if diff_s < 60:
        return f"{max(1, int(diff_s))}s ago"
    diff_min = int(diff_s / 60)
    if diff_min < 60:
        return f"{diff_min}m ago"
    diff_h = int(diff_min / 60)
    rem_min = diff_min % 60
    if diff_h < 24:
        if rem_min > 0:
            return f"{diff_h}h {rem_min}m ago"
        return f"{diff_h}h ago"
    diff_days = int(diff_h / 24)
    return f"{diff_days}d ago"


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
        self._latest_mid: dict[str, float] = {}
        self._latest_mid_venue: dict[tuple[str, str], float] = {}
        self._latest_mid_ts: dict[str, float] = {}
        self._force_delay_in_test: bool = False

        if config.telegram.enabled and config.telegram.bot_token:
            self.bot = Bot(token=config.telegram.bot_token)
            self.dp = Dispatcher()
            self._register_handlers()

    def record_heartbeat(self, beat: Heartbeat) -> None:
        canon = normalize_proc_name(beat.proc)
        now = time.time()
        self._agent_heartbeats[canon] = now
        self._agent_heartbeats[beat.proc] = now

    async def on_killswitch_msg(self, raw_bytes: bytes) -> None:
        """Sync TelegramBridge paused state from NATS killswitch stream (P0-6)."""
        try:
            kill = decode(raw_bytes, Kill)
            action = str(getattr(kill, "action", "") or "").strip().upper()
            is_halt = bool(kill.state) or action in ("HALT", "KILL", "PAUSE")
            if is_halt:
                db_path = getattr(self.db, "db_path", getattr(self.config.db, "path", "/var/lib/edge/edge.db"))
                from edge.store.db import stale_halt_superseded

                if await stale_halt_superseded(db_path, int(getattr(kill, "ts", 0) or 0)):
                    logger.warning(
                        "[TG_BRIDGE] Ignoring stale killswitch halt ts=%s; SQLite killswitch is already clear.",
                        getattr(kill, "ts", 0),
                    )
                    return
                self.paused = True
                logger.warning(f"[TG_BRIDGE] Killswitch synced -> PAUSED ({kill.reason}).")
                actor_l = str(getattr(kill, "actor", "") or "").strip().lower()
                if self.bot and self.config.telegram.chat_id and (actor_l == "watchdog" or action in ("HALT", "KILL", "")):
                    safe_reason = html.escape(str(kill.reason or "unknown"))
                    safe_actor = html.escape(str(getattr(kill, "actor", "system") or "system"))
                    alert_text = (
                        f"🚨 <b>WATCHDOG KILLSWITCH ACTIVATED</b>\n"
                        f"• <b>Actor:</b> <code>{safe_actor}</code>\n"
                        f"• <b>Reason:</b> <code>{safe_reason}</code>\n"
                        f"• <b>Status:</b> System halted. Inspect logs and run /resume once safe."
                    )
                    try:
                        await self._send_with_retry(
                            chat_id=self.config.telegram.chat_id,
                            text=alert_text,
                            parse_mode=ParseMode.HTML,
                        )
                    except Exception as send_exc:
                        logger.error(f"[TG_BRIDGE] Failed to send killswitch alert: {send_exc}")
            else:
                if action and action not in ("RESUME", "UNPAUSE", "START", "NORMAL", "CLEAR"):
                    return
                self.paused = False
                logger.info("[TG_BRIDGE] Killswitch synced -> RESUMED.")
        except Exception as exc:
            logger.error(f"[TG_BRIDGE] Killswitch decode error: {exc}")

    async def _aget_recent_vetoes(self, limit: int = 20) -> list[dict[str, Any]]:
        """Fetch recent veto rows without blocking the asyncio event loop."""
        aget_fn = getattr(self.ledger, "aget_recent_vetoes", None)
        if aget_fn is not None and inspect.iscoroutinefunction(aget_fn):
            return await aget_fn(limit=limit)
        return await asyncio.to_thread(self.ledger.get_recent_vetoes, limit=limit)

    def record_market_price(self, symbol: str, price: float, venue: str = "binance") -> None:
        """Update latest observed live mid/mark price for T+15s invalidation checks."""
        if not math.isfinite(price) or price <= 0.0:
            return
        canon = InstrumentRegistry.to_canonical(symbol, venue=venue).lower()
        now = time.time()
        self._latest_mid[canon] = float(price)
        self._latest_mid[symbol.strip().lower()] = float(price)
        self._latest_mid_venue[(venue.strip().lower(), canon)] = float(price)
        self._latest_mid_ts[canon] = now
        self._latest_mid_ts[symbol.strip().lower()] = now
        self._latest_mid_ts[f"{venue.strip().lower()}:{canon}"] = now
        # Last price only. Cap keys so a noisy symbol stream cannot grow without bound.
        if len(self._latest_mid) > 64:
            for old_key in list(self._latest_mid)[:16]:
                self._latest_mid.pop(old_key, None)
                self._latest_mid_ts.pop(old_key, None)

    def _live_tick(self, pair: str, venue: str = "binance") -> tuple[float | None, float | None]:
        """Return the latest tick price and its age in seconds."""
        px = self._get_live_mid(pair, venue=venue)
        if px is None:
            px = self._get_live_mid(pair, venue="coindcx")
        if px is None:
            return None, None
        canon = InstrumentRegistry.to_canonical(pair, venue=venue).lower()
        ts = (
            self._latest_mid_ts.get(f"{venue.strip().lower()}:{canon}")
            or self._latest_mid_ts.get(canon)
            or self._latest_mid_ts.get(pair.strip().lower())
        )
        if ts is None:
            return px, None
        return px, max(0.0, time.time() - ts)

    def _format_position_size(self, pos: dict[str, Any]) -> str:
        """Show suggested risk. size_pct is stored as a fraction such as 0.005."""
        raw = pos.get("approved_risk_pct")
        if raw is None or float(raw or 0.0) <= 0.0:
            raw = pos.get("size_pct")
        try:
            value = float(raw or 0.0)
        except (TypeError, ValueError):
            value = 0.0
        if value <= 0.0:
            value = float(getattr(self.config.risk, "default_risk_pct", 0.005) or 0.005)
            pct = value * 100.0 if value <= 0.05 else value
            return f"Suggested risk: <code>{pct:.2f}%</code>"
        pct = value * 100.0 if value <= 0.05 else value
        return f"Suggested risk: <code>{pct:.2f}%</code>"

    def _get_live_mid(self, pair: str, venue: str = "binance") -> float | None:
        canon = InstrumentRegistry.to_canonical(pair, venue=venue).lower()
        venue_px = self._latest_mid_venue.get((venue.strip().lower(), canon))
        if venue_px is not None:
            return venue_px
        px = self._latest_mid.get(canon)
        if px is not None:
            return px
        return self._latest_mid.get(pair.strip().lower())

    async def _validate_manual_fill(self, sig_id: str, px: float) -> tuple[bool, str, dict[str, Any] | None]:
        """Fail-closed checks before a manual fill is journaled."""
        if not math.isfinite(px) or px <= 0.0:
            return False, "Fill price must be a positive finite number.", None
        try:
            sig = await self.db.get_signal(sig_id)
        except Exception as exc:
            logger.error(f"[TG_BRIDGE] Fill validation DB read failed: {exc}")
            return False, "Journal unavailable. Fill was not recorded.", None
        if not isinstance(sig, dict):
            return False, f"Signal #{sig_id} not found in DB.", None
        state = str(sig.get("state") or "").upper()
        if state != "PENDING":
            return False, f"Signal #{sig_id} is {state or 'UNKNOWN'}, not PENDING. Duplicate or late fill rejected.", None
        now_ms = int(time.time() * 1000)
        ts = int(sig.get("ts_utc") or sig.get("created_at") or 0)
        ttl_s = int(sig.get("ttl_s") or 0)
        if ts > 0 and ttl_s > 0 and ((now_ms - ts) / 1000.0) > ttl_s:
            return False, f"Signal #{sig_id} expired (TTL {ttl_s}s). Do not chase.", None
        direction = str(sig.get("dir") or "").upper()
        sl = float(sig.get("sl") or 0.0)
        if sl > 0.0:
            if direction == "LONG" and px <= sl:
                return False, "Fill price is at or beyond the LONG stop. Fill rejected.", None
            if direction == "SHORT" and px >= sl:
                return False, "Fill price is at or beyond the SHORT stop. Fill rejected.", None
        elo = float(sig.get("entry_lo") or 0.0)
        ehi = float(sig.get("entry_hi") or 0.0)
        mid = (elo + ehi) / 2.0 if elo > 0.0 and ehi > 0.0 else 0.0
        if mid > 0.0 and abs(px - mid) / mid > 0.10:
            return False, "Fill price is more than 10% away from the signal mid. Typo guard rejected the fill.", None
        return True, "", sig

    async def on_heartbeat_msg(self, raw_bytes: bytes) -> None:
        try:
            from edge.bus.schemas import decode
            beat = decode(raw_bytes, Heartbeat)
            self.record_heartbeat(beat)
        except Exception as exc:
            logger.warning(f"[TG] Failed to decode heartbeat: {exc}")

    def _is_user_authorized(self, user_id: int | str | None, chat_id: int | str | None = None) -> bool:
        """P1-55: Fail-closed authorization checking user_id ONLY (rejects unauthorized users in groups)."""
        allowed_ids: set[str] = set()
        if hasattr(self.config.telegram, "admin_chat_ids") and self.config.telegram.admin_chat_ids:
            for cid in self.config.telegram.admin_chat_ids:
                s_cid = str(cid).strip()
                if s_cid:
                    allowed_ids.add(s_cid)

        if not allowed_ids or user_id is None:
            return False

        u_str = str(user_id).strip()
        return bool(u_str) and (u_str in allowed_ids)

    def _is_authorized(self, message: Message) -> bool:
        sender_id = message.from_user.id if message.from_user else None
        return self._is_user_authorized(sender_id)

    def _register_handlers(self) -> None:
        if not self.dp:
            return

        @self.dp.message(Command("start"))
        async def cmd_start(message: Message):
            if not self._is_authorized(message):
                await message.reply("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", parse_mode=ParseMode.HTML)
                return
            welcome = (
                "💎 <b>EDGE QUANT | Arun — The Crypto Researcher</b>\n"
                "━━━━━━━━━━━━━━━━━━━━━\n"
                "Welcome to <b>EDGE/INR Institutional Quant Terminal</b>.\n\n"
                "The bot is active and listening for human-in-the-loop trade execution commands.\n"
                "• Type /status to check node health and feeds\n"
                "• Type /why to diagnose signal gating\n"
                "• Type /help for the full command reference\n"
                "━━━━━━━━━━━━━━━━━━━━━\n"
                "✍️ <i>Arun — The Crypto Researcher</i>"
            )
            await message.reply(welcome, parse_mode=ParseMode.HTML)

        @self.dp.message(Command("help"))
        async def cmd_help(message: Message):
            if not self._is_authorized(message):
                await message.reply("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", parse_mode=ParseMode.HTML)
                return
            help_text = (
                "📖 <b>COMMANDS</b>\n"
                "• <code>/status</code> — health, RAM, ticks, heartbeats\n"
                "• <code>/positions</code> — paper-tracked signals and live R\n"
                "• <code>/pnl</code> — paper PnL, win rate, R at card prices\n"
                "• <code>/why</code> — latest signal/veto diagnosis\n"
                "• <code>/pause</code> — soft halt new signals\n"
                "• <code>/resume</code> — resume signals\n"
                "• <code>/kill</code> — emergency halt\n"
                "• <code>/close</code> — optional manual close override\n"
                "Old /fill /confirm /tp /sl stay as hidden aliases. Auto-track needs no ACK."
            )
            await message.reply(help_text, parse_mode=ParseMode.HTML)

        @self.dp.message(Command("status"))
        async def cmd_status(message: Message):
            if not self._is_authorized(message):
                await message.reply("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", parse_mode=ParseMode.HTML)
                return

            db_file = self.config.db.path
            if not Path(db_file).exists() and Path("data/edge.db").exists():
                db_file = "data/edge.db"

            row = None
            db_killswitch_on = False
            if Path(db_file).exists():
                try:
                    async with get_db_connection(db_file) as conn:
                        conn.row_factory = aiosqlite.Row
                        async with conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='metrics'") as cur:
                            if await cur.fetchone():
                                async with conn.execute("SELECT * FROM metrics ORDER BY ts DESC LIMIT 1") as mcur:
                                    row = await mcur.fetchone()
                        async with conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='config'") as ccur:
                            if await ccur.fetchone():
                                async with conn.execute("SELECT v FROM config WHERE k = 'killswitch'") as kcur:
                                    krow = await kcur.fetchone()
                                    if krow and str(krow[0]).strip() in ("1", "true", "True", "ON", "kill"):
                                        db_killswitch_on = True
                except Exception as e:
                    logger.warning(f"[TG_BRIDGE] /status metrics/config query error: {e}")

            if not row:
                await message.reply("Telemetry data unavailable. Waiting for Watchdog...", parse_mode=ParseMode.HTML)
                return

            # Extract real telemetry values from SQLite metrics row
            # 1. VPS A RAM (P1-50: Do NOT synthesize if absent)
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
                        if "vps_b_ram_mb" in feed_data and feed_data["vps_b_ram_mb"] is not None:
                            vps_b_ram = int(feed_data["vps_b_ram_mb"])
                        if "ticks_per_s" in feed_data and ticks_rate == 0.0:
                            ticks_rate = round(float(feed_data["ticks_per_s"]), 1)
                        if "vps_a_ram_mb" in feed_data and vps_a_ram == 0:
                            ram_val = feed_data["vps_a_ram_mb"]
                            vps_a_ram = int(ram_val) if ram_val is not None else 0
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
            missing_procs: list[str] = []
            if feed_state_raw:
                try:
                    feed_data = json.loads(feed_state_raw)
                    if isinstance(feed_data, dict):
                        if "active_heartbeats" in feed_data and feed_data["active_heartbeats"] is not None:
                            active_hb = int(feed_data["active_heartbeats"])
                        if "total_heartbeats" in feed_data and feed_data["total_heartbeats"] is not None:
                            total_hb = int(feed_data["total_heartbeats"])
                        raw_missing = feed_data.get("missing_procs")
                        if isinstance(raw_missing, list):
                            missing_procs = [str(p) for p in raw_missing]
                except Exception as exc:
                    _ = exc

            if self._agent_heartbeats:
                now_hb = time.time()
                local_active_set = {
                    normalize_proc_name(p)
                    for p, t in self._agent_heartbeats.items()
                    if (now_hb - t) < 90.0 and normalize_proc_name(p) in CANONICAL_PROCESSES
                }
                local_active = len(local_active_set)
                row_ts_ms = int(row["ts"]) if ("ts" in row.keys() and row["ts"] is not None) else 0
                row_stale = row_ts_ms > 0 and (int(now_hb * 1000) - row_ts_ms) > 90_000
                if active_hb is None or row_stale or local_active > active_hb:
                    active_hb = local_active
                    missing_procs = sorted(CANONICAL_PROCESSES - local_active_set)

            # P1-49: Never synthesize active_hb from RAM! Report UNKNOWN if absent.
            if active_hb is None:
                hb_report = "UNKNOWN"
            elif active_hb >= total_hb:
                hb_report = f"ALL OK ({active_hb}/{total_hb})"
            else:
                hb_report = f"{active_hb}/{total_hb} ACTIVE"
                if missing_procs:
                    hb_report += f" | Missing: {', '.join(missing_procs)}"

            vps_a_ram_str = f"{vps_a_ram}MB / 1000MB" if vps_a_ram > 0 else "UNKNOWN"
            vps_b_ram_str = f"{vps_b_ram}MB / 1000MB" if vps_b_ram > 0 else "UNKNOWN"

            effective_paused = self.paused or db_killswitch_on
            from edge.veto.gates import active_hard_gate_count

            gate_n = active_hard_gate_count()
            veto_status = (
                "PAUSED (Emissions Frozen)"
                if effective_paused
                else f"ACTIVE ({gate_n} Hard Gates Armed)"
            )
            pause_source = []
            if db_killswitch_on:
                pause_source.append("db")
            if self.paused:
                pause_source.append("telegram")
            pause_detail = ",".join(pause_source) if pause_source else "none"
            overall_status = "⏸ PAUSED" if effective_paused else "🟢 OPERATIONAL"
            bus_state = (
                "Disconnected"
                if (self.bus is not None and not getattr(self.bus, "is_connected", True))
                else "Connected"
            )

            status_msg = (
                "🖥️ <b>STATUS</b>\n"
                f"• VPS A (Core): RAM {html.escape(vps_a_ram_str)} | Ticks: {ticks_rate}/s\n"
                f"• VPS B (Gate): RAM {html.escape(vps_b_ram_str)} | Heartbeats: {html.escape(hb_report)}\n"
                f"• NATS Tunnel: {bus_state} (Latency: {nats_latency:.1f}ms)\n"
                f"• Veto Engine: {html.escape(veto_status)}\n"
                f"• Killswitch: DB={'1' if db_killswitch_on else '0'} local_pause={'1' if self.paused else '0'} source={html.escape(pause_detail)}\n"
                f"• Status: {html.escape(overall_status)}"
            )
            await message.reply(status_msg, parse_mode=ParseMode.HTML)

        @self.dp.message(Command("positions"))
        async def cmd_positions(message: Message):
            if not self._is_authorized(message):
                await message.reply("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", parse_mode=ParseMode.HTML)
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
                        async with get_db_connection(db_file) as conn:
                            conn.row_factory = aiosqlite.Row
                            async with conn.execute(
                                "SELECT * FROM signals WHERE state IN ('ACTIVE', 'TP1_HIT', 'TP2_HIT') ORDER BY created_at ASC"
                            ) as cur:
                                db_positions = [dict(r) for r in await cur.fetchall()]
                    except Exception as db_err:
                        logger.debug(f"[TG_BRIDGE] Direct async sqlite query note: {db_err}")

            # Deduplicate by sig_id
            seen_ids = set()
            merged_positions = []
            for p in active_positions + db_positions:
                sid = p.get("sig_id")
                if sid and sid not in seen_ids:
                    seen_ids.add(sid)
                    merged_positions.append(p)

            if not merged_positions:
                await message.reply(
                    "No active paper-tracked signals.\nPaper performance at card prices, not live fills.",
                    parse_mode=ParseMode.HTML,
                )
                return
            lines = [
                f"📊 <b>PAPER POSITIONS</b> ({len(merged_positions)})\n"
                "Signal/paper performance at card prices, not live fills.\n"
            ]
            for pos in merged_positions:
                sig_id = html.escape(str(pos.get("sig_id", "N/A")))
                pair = html.escape(str(pos.get("pair") or pos.get("symbol") or "BTCINR"))
                direction = html.escape(str(pos.get("dir", "LONG")).upper())
                dir_emoji = "🟢" if "LONG" in direction else "🔴"
                strat = html.escape(str(pos.get("strat_id", "S1")))
                state = html.escape(str(pos.get("state", "ACTIVE")))
                entry_lo = float(pos.get("entry_lo", 0.0))
                entry_hi = float(pos.get("entry_hi", 0.0))
                entry_str = format_price(entry_lo) if entry_lo == entry_hi else f"{format_price(entry_lo)} - {format_price(entry_hi)}"
                sl = float(pos.get("current_sl", pos.get("sl", 0.0)))
                tp1 = float(pos.get("tp1", 0.0))
                tp2 = float(pos.get("tp2", 0.0))
                size_txt = self._format_position_size(pos)
                entry_px = float(pos.get("entry_price") or 0.0)
                if entry_px <= 0.0 and entry_lo > 0.0 and entry_hi > 0.0:
                    entry_px = (entry_lo + entry_hi) / 2.0
                initial_sl = float(pos.get("initial_sl") or pos.get("sl") or 0.0)
                live_px, tick_age = self._live_tick(str(pos.get("pair") or pos.get("symbol") or ""), str(pos.get("venue") or "binance"))
                stale = tick_age is None or tick_age > 60.0
                if live_px is not None and entry_px > 0.0 and initial_sl > 0.0:
                    from edge.tracker.state_machine import TradeStateMachine

                    r_mult = TradeStateMachine.calculate_r_multiple(direction, entry_px, initial_sl, live_px)
                    if "SHORT" in direction:
                        move_pct = ((entry_px - live_px) / entry_px) * 100.0
                    else:
                        move_pct = ((live_px - entry_px) / entry_px) * 100.0
                    px_txt = format_price(live_px)
                else:
                    r_mult = float(pos.get("r_multiple", 0.0) or 0.0)
                    move_pct = 0.0
                    px_txt = "n/a"
                    stale = True
                stale_txt = " · STALE" if stale else ""
                strat_u = str(pos.get("strat_id", "")).upper()
                if "S7" in strat_u:
                    unproven = "\n  🧪 UNPROVEN · no backtest"
                elif strat_u.startswith(("E1", "E2")):
                    unproven = "\n  🧪 PAPER · swing"
                else:
                    unproven = ""

                lines.append(
                    f"• {dir_emoji} <b>#{sig_id}</b> | <b>{pair}</b> {direction} (<code>{strat}</code>)\n"
                    f"  State: <code>{state}</code> | {size_txt} | R: <code>{r_mult:+.2f}R</code> | <code>{move_pct:+.2f}%</code>{stale_txt}\n"
                    f"  Px: <code>{px_txt}</code> | Entry: <code>{entry_str}</code> | SL: <code>{format_price(sl)}</code> | TP1: <code>{format_price(tp1)}</code> | TP2: <code>{format_price(tp2)}</code>"
                    f"{unproven}"
                )

            await message.reply("\n".join(lines), parse_mode=ParseMode.HTML)

        @self.dp.message(Command("pnl"))
        async def cmd_pnl(message: Message):
            if not self._is_authorized(message):
                await message.reply("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", parse_mode=ParseMode.HTML)
                return

            db_file = self.config.db.path
            if not Path(db_file).exists() and Path("data/edge.db").exists():
                db_file = "data/edge.db"

            total_trades = 0
            wins = 0
            losses = 0
            total_net_pnl_usd = 0.0
            total_r = 0.0
            today_pnl_usd = 0.0
            now = time.time()
            today_date = time.strftime("%Y-%m-%d", time.gmtime(now))

            if Path(db_file).exists():
                try:
                    from edge.store.db import get_db_connection
                    async with get_db_connection(db_file) as conn:
                        conn.row_factory = sqlite3.Row
                        async with conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='pnl_ledger'") as cur:
                            if await cur.fetchone():
                                async with conn.execute("SELECT net_pnl_usd, r_multiple, date_utc FROM pnl_ledger ORDER BY ts ASC") as pcur:
                                    rows = await pcur.fetchall()
                                    for r in rows:
                                        total_trades += 1
                                        pnl = float(r["net_pnl_usd"] or 0.0)
                                        r_mult = float(r["r_multiple"] or 0.0)
                                        total_net_pnl_usd += pnl
                                        total_r += r_mult
                                        if pnl > 0 or r_mult > 0:
                                            wins += 1
                                        else:
                                            losses += 1
                                        if r["date_utc"] == today_date:
                                            today_pnl_usd += pnl
                except Exception as e:
                    logger.debug(f"[TG_BRIDGE] /pnl query error: {e}")

            if total_trades == 0 and Path(db_file).exists():
                try:
                    from edge.store.db import get_db_connection
                    async with get_db_connection(db_file) as conn:
                        conn.row_factory = sqlite3.Row
                        async with conn.execute("SELECT state, r_multiple FROM signals WHERE state IN ('TP1_HIT', 'TP2_HIT', 'SL_HIT', 'CLOSED')") as scur:
                            rows = await scur.fetchall()
                            for r in rows:
                                total_trades += 1
                                r_mult = float(r["r_multiple"] or 0.0)
                                total_r += r_mult
                                if r_mult > 0 or "TP" in str(r["state"]):
                                    wins += 1
                                else:
                                    losses += 1
                except Exception as e:
                    logger.debug(f"[TG_BRIDGE] /pnl signals fallback error: {e}")

            win_rate = (wins / total_trades * 100.0) if total_trades > 0 else 0.0
            usdt_rate = getattr(self.config.risk, "default_usdt_inr", 90.0)
            total_net_pnl_inr = total_net_pnl_usd * usdt_rate
            today_pnl_inr = today_pnl_usd * usdt_rate

            haircut_note = "Approx fee/slippage haircut is not a live fill cost."
            pnl_text = (
                "📈 <b>PAPER PnL</b>\n"
                "Signal/paper performance at card prices, not your real fills.\n"
                f"Closed <code>{total_trades}</code> · W <code>{wins}</code> · L <code>{losses}</code>\n"
                f"Win rate <code>{win_rate:.1f}%</code> · R <code>{total_r:+.2f}</code>\n"
                f"Paper PnL <code>${total_net_pnl_usd:+,.2f}</code> · today <code>${today_pnl_usd:+,.2f}</code>\n"
                f"{haircut_note}"
            )
            await message.reply(pnl_text, parse_mode=ParseMode.HTML)

        async def _resolve_sig_info(sig_id: str) -> tuple[str, str, str]:
            try:
                sig = await self.db.get_signal(sig_id)
                if sig:
                    return (
                        str(sig.get("dir", "LONG")).upper(),
                        str(sig.get("pair") or sig.get("symbol") or "BTC_USDT"),
                        str(sig.get("venue", "coindcx")),
                    )
            except Exception as e:
                logger.debug(f"[TG_BRIDGE] _resolve_sig_info notice: {e}")
            return "LONG", "BTC_USDT", "coindcx"

        async def _resolve_sig_qty(sig_id: str, px: float, use_entry_price: bool = False) -> tuple[float, bool]:
            try:
                sig = await self.db.get_signal(sig_id)
                if sig:
                    app_not = float(sig.get("approved_notional") or 0.0)
                    ref_px = px
                    if use_entry_price:
                        entry_px = float(sig.get("entry_price") or 0.0)
                        if entry_px <= 0.0:
                            elo = float(sig.get("entry_lo") or 0.0)
                            ehi = float(sig.get("entry_hi") or 0.0)
                            if elo > 0.0 and ehi > 0.0:
                                entry_px = (elo + ehi) / 2.0
                        if entry_px > 0.0:
                            ref_px = entry_px
                    if app_not > 0 and ref_px > 0:
                        return round(app_not / ref_px, 8), True
                    return 1.0, True
            except Exception as e:
                logger.debug(f"[TG_BRIDGE] _resolve_sig_qty notice: {e}")
            return 1.0, False

        async def _resolve_close_price(sig_id: str) -> float:
            try:
                sig = await self.db.get_signal(sig_id) if hasattr(self.db, "get_signal") else None
                if not sig and getattr(self, "tracker", None) is not None and hasattr(self.tracker, "_active_trades"):
                    sig = self.tracker._active_trades.get(sig_id)
                if sig:
                    pair = str(sig.get("pair") or sig.get("symbol") or "")
                    venue = str(sig.get("venue") or "coindcx")
                    if pair:
                        live_mid = self._get_live_mid(pair, venue) or 0.0
                        if live_mid > 0.0:
                            return float(live_mid)
                        if getattr(self, "tracker", None) is not None and hasattr(self.tracker, "get_cached_mid_price"):
                            cached = float(self.tracker.get_cached_mid_price(pair, venue) or 0.0)
                            if cached > 0.0:
                                return cached
            except Exception as exc:
                logger.debug(f"[TG_BRIDGE] _resolve_close_price notice: {exc}")
            return 0.0

        def _fmt_px(v: float) -> str:
            if v >= 100.0:
                return f"{v:,.2f}"
            if v >= 1.0:
                return f"{v:,.4f}"
            return f"{v:,.5f}"

        @self.dp.message(Command("pause"))
        async def cmd_pause(message: Message):
            if not self._is_authorized(message):
                await message.reply("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", parse_mode=ParseMode.HTML)
                return
            self.paused = True
            now_ms = int(time.time() * 1000)
            user_id = message.from_user.id if message.from_user else 0
            try:
                await self.db.set_config("killswitch", "1")
            except Exception as e:
                logger.error(f"[TG_BRIDGE] DB killswitch set error: {e}")

            if self.bus is not None:
                try:
                    kill = Kill(state=True, reason="manual_telegram_pause", actor=str(user_id), ts=now_ms, action="PAUSE")
                    await self.bus.publish(SUBJECT_CMD_KILLSWITCH, kill)
                except Exception as e:
                    logger.warning(f"[TG_BRIDGE] Failed to publish killswitch: {e}")

            await message.reply("⏸ <b>System Paused</b>: Signal emissions frozen. SL/TPs tracked.", parse_mode=ParseMode.HTML)

        @self.dp.message(Command("resume"))
        async def cmd_resume(message: Message):
            if not self._is_authorized(message):
                await message.reply("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", parse_mode=ParseMode.HTML)
                return
            self.paused = False
            now_ms = int(time.time() * 1000)
            user_id = message.from_user.id if message.from_user else 0
            try:
                await self.db.set_config("killswitch", "0")
                from edge.store.db import get_db_connection
                _dbp = getattr(self.db, "db_path", getattr(self.db, "path", "/var/lib/edge/edge.db"))
                async with get_db_connection(_dbp) as _conn:
                    await _conn.execute("UPDATE risk_state SET v = '0' WHERE k = 'consecutive_losses';")
                    await _conn.commit()
            except Exception as e:
                logger.error(f"[TG_BRIDGE] DB killswitch/loss reset error: {e}")

            if self.bus is not None:
                try:
                    kill = Kill(state=False, reason="manual_telegram_resume", actor=str(user_id), ts=now_ms, action="RESUME")
                    await self.bus.publish(SUBJECT_CMD_KILLSWITCH, kill)
                except Exception as e:
                    logger.warning(f"[TG_BRIDGE] Failed to publish resume killswitch: {e}")

            await message.reply("▶️ <b>System Resumed</b>: Signal scanners re-enabled.", parse_mode=ParseMode.HTML)

        @self.dp.message(Command("liquidate"))
        @self.dp.message(Command("kill"))
        async def cmd_liquidate(message: Message):
            if not self._is_authorized(message):
                await message.reply("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", parse_mode=ParseMode.HTML)
                return
            self.paused = True
            now_ms = int(time.time() * 1000)
            user_id = message.from_user.id if message.from_user else 0
            try:
                await self.db.set_config("killswitch", "1")
            except Exception as e:
                logger.error(f"[TG_BRIDGE] DB killswitch set error: {e}")

            if self.bus is not None:
                try:
                    kill = Kill(state=True, reason="emergency_telegram_liquidate", actor=str(user_id), ts=now_ms, action="KILL")
                    await self.bus.publish(SUBJECT_CMD_KILLSWITCH, kill)
                except Exception as e:
                    logger.warning(f"[TG_BRIDGE] Failed to publish emergency killswitch: {e}")

            warn = (
                "🚨 <b>EMERGENCY LIQUIDATION INSTRUCTION</b>\n"
                "1. Manual Execution: Close all open CoinDCX orders and positions immediately.\n"
                "2. Kill-switch activated system-wide.\n"
                "3. System frozen until /resume."
            )
            await message.reply(warn, parse_mode=ParseMode.HTML)

        @self.dp.message(Command("size"))
        async def cmd_size(message: Message, command: CommandObject):
            if not self._is_authorized(message):
                await message.reply("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", parse_mode=ParseMode.HTML)
                return
            if not command.args:
                await message.reply("⚠️ Please specify a size. Example: <code>/size 0.5</code>", parse_mode=ParseMode.HTML)
                return
            try:
                new_size = float(command.args.strip())
                if new_size <= 0.0 or new_size > (self.config.risk.max_risk_pct * 100):
                    await message.reply(
                        f"⚠️ Size must be between 0.01% and {self.config.risk.max_risk_pct * 100:.1f}%. Example: <code>/size 0.5</code>",
                        parse_mode=ParseMode.HTML,
                    )
                    return
                self.risk_override_pct = new_size
                mult = new_size / (self.config.risk.default_risk_pct * 100.0) if self.config.risk.default_risk_pct > 0 else 1.0
                now_ms = int(time.time() * 1000)
                user_id = message.from_user.id if message.from_user else 0
                try:
                    await self.db.set_config("size_override", str(mult))
                except Exception as e:
                    logger.error(f"[TG_BRIDGE] DB set_config size_override error: {e}")

                if self.bus is not None:
                    try:
                        payload = json.dumps({"multiplier": mult, "actor": str(user_id), "ts": now_ms}).encode("utf-8")
                        await self.bus.publish(SUBJECT_CMD_RISK_OVERRIDE, payload)
                    except Exception as e:
                        logger.warning(f"[TG_BRIDGE] NATS size override publish error: {e}")

                await message.reply(
                    f"✅ Risk size override updated to <code>{new_size:.2f}%</code> of equity (multiplier: <code>{mult:.2f}x</code>).",
                    parse_mode=ParseMode.HTML,
                )
            except ValueError:
                await message.reply("⚠️ Invalid number format. Example: <code>/size 0.5</code>", parse_mode=ParseMode.HTML)

        @self.dp.message(Command("confirm"))
        async def cmd_confirm(message: Message, command: CommandObject):
            if not self._is_authorized(message):
                await message.reply("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", parse_mode=ParseMode.HTML)
                return
            if not command.args:
                await message.reply("⚠️ Please specify a signal ID. Example: <code>/confirm SIG-123</code>", parse_mode=ParseMode.HTML)
                return
            sig_id = command.args.split()[0].replace("#", "").strip()
            now_ms = int(time.time() * 1000)
            sig = None
            try:
                sig = await self.db.get_signal(sig_id)
            except Exception as e:
                logger.debug(f"[TG_BRIDGE] get_signal error: {e}")

            if not sig:
                await message.reply(f"⚠️ Signal <code>#{html.escape(sig_id)}</code> not found in database.", parse_mode=ParseMode.HTML)
                return

            ts_utc = sig.get("ts_utc") or sig.get("created_at") or 0
            ttl_s = sig.get("ttl_s", 180)
            age_s = (now_ms - ts_utc) / 1000.0

            if age_s > ttl_s:
                await message.reply(
                    f"🛑 Signal <code>#{html.escape(sig_id)}</code> has expired ({age_s:.1f}s > TTL {ttl_s}s). Cannot confirm.",
                    parse_mode=ParseMode.HTML,
                )
                return

            if self.bus is not None:
                try:
                    ack = JournalAck(sig_id=sig_id, action="CONFIRM", price=0.0, ts=now_ms)
                    await self.bus.publish(SUBJECT_JOURNAL_ACK, ack)
                except Exception as e:
                    logger.warning(f"[TG_BRIDGE] Failed to publish confirm ack: {e}")

            await message.reply(
                f"✅ Signal <code>#{html.escape(sig_id)}</code> confirmed (age: {age_s:.1f}s / TTL: {ttl_s}s).",
                parse_mode=ParseMode.HTML,
            )

        @self.dp.message(Command("fill"))
        async def cmd_fill(message: Message, command: CommandObject):
            if not self._is_authorized(message):
                await message.reply("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", parse_mode=ParseMode.HTML)
                return
            if not command.args:
                await message.reply("⚠️ Please specify a fill price. Example: <code>/fill 5198000</code>", parse_mode=ParseMode.HTML)
                return
            parts = command.args.split()
            try:
                if len(parts) >= 2:
                    sig_id = parts[0].replace("#", "")
                    px = float(parts[1].replace(",", ""))
                else:
                    sig_id = self._last_signal_id or "UNKNOWN"
                    px = float(parts[0].replace(",", ""))

                if not math.isfinite(px) or px <= 0:
                    raise ValueError("non-finite or non-positive price")
                ok_fill, fill_err, sig_row = await self._validate_manual_fill(sig_id, px)
                if not ok_fill:
                    await message.reply(f"⚠️ {html.escape(fill_err)}", parse_mode=ParseMode.HTML)
                    return

                fill_qty, sig_exists = await _resolve_sig_qty(sig_id, px)
                if not sig_exists:
                    await message.reply(f"⚠️ Signal <code>#{html.escape(sig_id)}</code> not found in DB.", parse_mode=ParseMode.HTML)
                    return

                now_ms = int(time.time() * 1000)
                direction = str(sig_row.get("dir") or "").upper() if isinstance(sig_row, dict) else ""
                pair = str((sig_row or {}).get("pair") or (sig_row or {}).get("symbol") or "")
                venue = str((sig_row or {}).get("venue") or "")
                if direction not in ("LONG", "SHORT") or not pair:
                    await message.reply("⚠️ Signal direction or pair missing. Fill rejected.", parse_mode=ParseMode.HTML)
                    return
                fill_side = "SELL" if direction == "SHORT" else "BUY"

                try:
                    await self.db.insert_fill(
                        sig_id=sig_id,
                        side=fill_side,
                        px=px,
                        qty=fill_qty,
                        fee=0.0,
                        slip_bps=0.0,
                        ts=now_ms,
                    )
                    await self.db.update_signal_fill(sig_id, entry_price=px, state="ACTIVE")
                    if hasattr(self.db, "record_execution_fill_audit"):
                        sig_row = await self.db.get_signal(sig_id) if hasattr(self.db, "get_signal") else None
                        p_mid_fb = 0.0
                        strat_name = ""
                        if isinstance(sig_row, dict):
                            strat_name = str(sig_row.get("strat_id") or sig_row.get("strat") or "")
                            elo = float(sig_row.get("entry_lo") or 0.0)
                            ehi = float(sig_row.get("entry_hi") or 0.0)
                            if elo > 0 and ehi > 0:
                                p_mid_fb = (elo + ehi) / 2.0
                        await self.db.record_execution_fill_audit(
                            signal_id=sig_id,
                            p_fill=px,
                            t_ack=now_ms,
                            t_fill=now_ms,
                            direction=direction,
                            symbol=pair,
                            strategy=strat_name,
                            p_signal_fallback=p_mid_fb,
                        )
                except Exception as db_err:
                    logger.error(f"[TG_BRIDGE] DB insert_fill error: {db_err}")
                    await message.reply("⚠️ Journal write failed. Fill was NOT recorded.", parse_mode=ParseMode.HTML)
                    return

                if self.bus is not None:
                    try:
                        fill_event = OrderFill(
                            order_id=f"fill_{sig_id}_{now_ms}",
                            sig_id=sig_id,
                            symbol=pair,
                            venue=venue,
                            fill_price=px,
                            fill_qty=fill_qty,
                            fee_inr=0.0,
                            status="FILLED",
                            reason="telegram_manual_fill",
                            ts=now_ms,
                        )
                        await self.bus.publish(SUBJECT_EXECUTION_FILL, fill_event)
                        ack = JournalAck(sig_id=sig_id, action="FILL", price=px, qty=fill_qty, ts=now_ms)
                        await self.bus.publish(SUBJECT_JOURNAL_ACK, ack)
                    except Exception as bus_err:
                        logger.warning(f"[TG_BRIDGE] Failed to publish fill/ack event: {bus_err}")

                quote_curr = "INR" if "INR" in pair else "USDT"
                await message.reply(f"✅ Fill recorded at <code>{_fmt_px(px)}</code> {quote_curr} (qty <code>{fill_qty:.6g}</code>). Journal updated.", parse_mode=ParseMode.HTML)
            except ValueError:
                await message.reply("⚠️ Invalid price format. Example: <code>/fill 5198000</code>", parse_mode=ParseMode.HTML)

        @self.dp.message(Command("sl"))
        async def cmd_sl(message: Message, command: CommandObject):
            if not self._is_authorized(message):
                await message.reply("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", parse_mode=ParseMode.HTML)
                return
            if not command.args:
                await message.reply("⚠️ Please specify a price. Example: <code>/sl 5052000</code>", parse_mode=ParseMode.HTML)
                return
            parts = command.args.split()
            try:
                if len(parts) >= 2:
                    sig_id = parts[0].replace("#", "")
                    px = float(parts[1].replace(",", ""))
                else:
                    sig_id = self._last_signal_id or "UNKNOWN"
                    px = float(parts[0].replace(",", ""))

                if not math.isfinite(px) or px <= 0:
                    raise ValueError("non-finite or non-positive price")
                sl_qty, _sig_exists = await _resolve_sig_qty(sig_id, px)
                now_ms = int(time.time() * 1000)
                direction, _pair, _venue = await _resolve_sig_info(sig_id)
                exit_side = "BUY" if direction == "SHORT" else "SELL"

                try:
                    await self.db.update_signal_state(sig_id, state="SL_HIT", sl=px)
                    await self.db.insert_fill(
                        sig_id=sig_id,
                        side=exit_side,
                        px=px,
                        qty=sl_qty,
                        fee=0.0,
                        slip_bps=0.0,
                        ts=now_ms,
                    )
                except Exception as db_err:
                    logger.error(f"[TG_BRIDGE] DB sl update error: {db_err}")

                if self.bus is not None:
                    try:
                        ack = JournalAck(sig_id=sig_id, action="SL", price=px, qty=sl_qty, ts=now_ms)
                        await self.bus.publish(SUBJECT_JOURNAL_ACK, ack)
                    except Exception as bus_err:
                        logger.warning(f"[TG_BRIDGE] Failed to publish sl ack: {bus_err}")

                await message.reply(
                    f"Paper SL mark recorded at <code>{_fmt_px(px)} USDT</code>. Tracked paper row updated. No exchange order was sent.",
                    parse_mode=ParseMode.HTML,
                )
            except ValueError:
                await message.reply("⚠️ Invalid price format. Example: <code>/sl 5052000</code>", parse_mode=ParseMode.HTML)

        @self.dp.message(Command("tp"))
        async def cmd_tp(message: Message, command: CommandObject):
            if not self._is_authorized(message):
                await message.reply("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", parse_mode=ParseMode.HTML)
                return
            if not command.args:
                await message.reply("⚠️ Please specify target and price. Example: <code>/tp 1 5447000</code>", parse_mode=ParseMode.HTML)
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

                if not math.isfinite(px) or px <= 0:
                    raise ValueError("non-finite or non-positive price")
                now_ms = int(time.time() * 1000)
                direction, _pair, _venue = await _resolve_sig_info(sig_id)
                exit_side = "BUY" if direction == "SHORT" else "SELL"
                sig_row = await self.db.get_signal(sig_id) if hasattr(self.db, "get_signal") else None
                from edge.tracker.tracker import resolve_trade_tranches

                tp1_frac, tp2_frac, tp3_frac, is_two_tranche = resolve_trade_tranches(sig_row)
                stage = int(target_num) if str(target_num).isdigit() else 1
                qty_fraction = tp1_frac if stage == 1 else (tp2_frac if stage == 2 else tp3_frac)
                new_state = "CLOSED" if (stage >= 3 or (stage == 2 and is_two_tranche)) else f"TP{target_num}_HIT"
                base_qty, _sig_exists = await _resolve_sig_qty(sig_id, px, use_entry_price=True)
                tp_qty = round(base_qty * qty_fraction, 8)

                try:
                    await self.db.update_signal_state(sig_id, state=new_state)
                    await self.db.insert_fill(
                        sig_id=sig_id,
                        side=exit_side,
                        px=px,
                        qty=tp_qty,
                        fee=0.0,
                        slip_bps=0.0,
                        ts=now_ms,
                    )
                except Exception as db_err:
                    logger.error(f"[TG_BRIDGE] DB tp update error: {db_err}")

                if self.bus is not None:
                    try:
                        ack = JournalAck(sig_id=sig_id, action=f"TP{target_num}", price=px, qty=tp_qty, tp_stage=stage, ts=now_ms)
                        await self.bus.publish(SUBJECT_JOURNAL_ACK, ack)
                    except Exception as bus_err:
                        logger.warning(f"[TG_BRIDGE] Failed to publish tp ack: {bus_err}")

                await message.reply(f"🎯 Take-Profit TP{target_num} hit recorded at <code>{_fmt_px(px)} USDT</code>.", parse_mode=ParseMode.HTML)
            except ValueError:
                await message.reply("⚠️ Invalid price format. Example: <code>/tp 1 5447000</code>", parse_mode=ParseMode.HTML)

        @self.dp.message(Command("cancel"))
        async def cmd_cancel(message: Message, command: CommandObject | None = None):
            if not self._is_authorized(message):
                await message.reply("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", parse_mode=ParseMode.HTML)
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
                    await self.bus.publish(SUBJECT_JOURNAL_ACK, ack)
                except Exception as bus_err:
                    logger.warning(f"[TG_BRIDGE] Failed to publish cancel ack: {bus_err}")

            await message.reply(f"🚫 Order cancellation acknowledged for <code>#{html.escape(sig_id)}</code>. Signal marked CANCELLED in journal.", parse_mode=ParseMode.HTML)

        @self.dp.message(Command("skip"))
        async def cmd_skip(message: Message, command: CommandObject | None = None):
            if not self._is_authorized(message):
                await message.reply("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", parse_mode=ParseMode.HTML)
                return
            sig_id = self._last_signal_id or "UNKNOWN"
            if command and command.args:
                sig_id = command.args.split()[0].replace("#", "")
            now_ms = int(time.time() * 1000)
            try:
                await self.db.update_signal_state(sig_id, state="CANCELLED")
            except Exception as db_err:
                logger.error(f"[TG_BRIDGE] DB skip update error: {db_err}")

            if self.bus is not None:
                try:
                    ack = JournalAck(sig_id=sig_id, action="CANCEL", price=0.0, ts=now_ms)
                    await self.bus.publish(SUBJECT_JOURNAL_ACK, ack)
                except Exception as bus_err:
                    logger.warning(f"[TG_BRIDGE] Failed to publish skip ack: {bus_err}")

            await message.reply(f"🚫 Signal <code>#{html.escape(sig_id)}</code> skipped/cancelled by operator.", parse_mode=ParseMode.HTML)

        @self.dp.message(Command("close"))
        async def cmd_close(message: Message, command: CommandObject | None = None):
            if not self._is_authorized(message):
                await message.reply("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", parse_mode=ParseMode.HTML)
                return
            sig_id = self._last_signal_id or "UNKNOWN"
            explicit_px = 0.0
            if command and command.args:
                parts = command.args.split()
                sig_id = parts[0].replace("#", "")
                if len(parts) >= 2:
                    try:
                        parsed_px = float(parts[1].replace(",", ""))
                        if math.isfinite(parsed_px) and parsed_px > 0.0:
                            explicit_px = parsed_px
                    except ValueError as exc:
                        logger.debug(f"[TG_BRIDGE] Ignoring non-numeric /close arg: {exc}")
            close_px = explicit_px if explicit_px > 0.0 else await _resolve_close_price(sig_id)
            now_ms = int(time.time() * 1000)
            try:
                await self.db.update_signal_state(sig_id, state="CLOSED")
            except Exception as db_err:
                logger.error(f"[TG_BRIDGE] DB close update error: {db_err}")

            if self.bus is not None:
                try:
                    ack = JournalAck(sig_id=sig_id, action="CLOSE", price=close_px, ts=now_ms)
                    await self.bus.publish(SUBJECT_JOURNAL_ACK, ack)
                except Exception as bus_err:
                    logger.warning(f"[TG_BRIDGE] Failed to publish close ack: {bus_err}")

            await message.reply(
                f"Paper track <code>#{html.escape(sig_id)}</code> marked CLOSED. No exchange order was sent.\n{MESSAGE_FOOTER}",
                parse_mode=ParseMode.HTML,
            )

        @self.dp.message(Command("calib"))
        async def cmd_calib(message: Message):
            if not self._is_authorized(message):
                await message.reply("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", parse_mode=ParseMode.HTML)
                return
            try:
                async with get_db_connection(self.config.db.path) as conn:
                    async with conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='calib'") as cur:
                        if not await cur.fetchone():
                            await message.reply("⚠️ Not enough trade data to calculate calibration yet.", parse_mode=ParseMode.HTML)
                            return

                    async with conn.execute("SELECT COUNT(*) FROM calib") as cur:
                        count_row = await cur.fetchone()
                    if not count_row or count_row[0] == 0:
                        await message.reply("⚠️ Not enough trade data to calculate calibration yet.", parse_mode=ParseMode.HTML)
                        return

                    # Try modern schema: score_bucket, total_trades, wins, losses, calibrated_probability
                    try:
                        async with conn.execute(
                            "SELECT score_bucket, total_trades, wins, losses, calibrated_probability FROM calib ORDER BY id ASC"
                        ) as cur:
                            rows = await cur.fetchall()
                        if rows:
                            lines = ["📊 <b>Isotonic Calibration Table:</b>\n━━━━━━━━━━━━━━━━━━━━━"]
                            for r in rows:
                                bucket = html.escape(str(r[0]))
                                lines.append(
                                    f"• Bucket [<code>{bucket}</code>]: Trades=<code>{r[1]}</code>, Wins=<code>{r[2]}</code>, Losses=<code>{r[3]}</code>, Calibrated P=<code>{float(r[4]):.3f}</code>"
                                )
                            await message.reply("\n".join(lines), parse_mode=ParseMode.HTML)
                            return
                    except sqlite3.OperationalError as exc:
                        _ = exc

                    # Fallback to legacy columns if present
                    try:
                        async with conn.execute("SELECT bin_lo, bin_hi, n, hit, calibrated_p FROM calib ORDER BY bin_lo ASC") as cur:
                            rows = await cur.fetchall()
                        if rows:
                            lines = ["📊 <b>Isotonic Calibration Table:</b>\n━━━━━━━━━━━━━━━━━━━━━"]
                            for r in rows:
                                lines.append(
                                    f"• Bin [<code>{r[0]:.2f} - {r[1]:.2f}</code>]: N=<code>{r[2]}</code>, Hits=<code>{r[3]}</code>, Calibrated P=<code>{float(r[4]):.3f}</code>"
                                )
                            await message.reply("\n".join(lines), parse_mode=ParseMode.HTML)
                            return
                    except sqlite3.OperationalError as exc:
                        _ = exc

                    await message.reply("⚠️ Not enough trade data to calculate calibration yet.", parse_mode=ParseMode.HTML)
            except Exception as e:
                logger.error(f"[TG_BRIDGE] /calib query error: {e}")
                await message.reply("⚠️ Not enough trade data to calculate calibration yet.", parse_mode=ParseMode.HTML)

        @self.dp.message(Command("vetolog"))
        @self.dp.message(Command("veto"))
        async def cmd_vetolog(message: Message, command: CommandObject):
            if not self._is_authorized(message):
                await message.reply("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", parse_mode=ParseMode.HTML)
                return
            if command.command == "veto" and command.args and command.args.strip().lower() != "log":
                await message.reply("Usage: <code>/veto log</code> — View recent veto records.", parse_mode=ParseMode.HTML)
                return
            recent = await self._aget_recent_vetoes(limit=10)
            if not recent:
                await message.reply("No veto events recorded yet.", parse_mode=ParseMode.HTML)
                return
            lines = ["🛡️ <b>Recent Veto & Soft Reject Audit Log:</b>\n━━━━━━━━━━━━━━━━━━━━━"]
            for r in recent:
                severity = html.escape(str(r.get("severity", "HARD")))
                rule_id = html.escape(str(r.get("rule_id", "VETO")))
                sig_id = html.escape(str(r.get("blocked_sig", "N/A")))
                detail = html.escape(str(r.get("detail", "")))
                conf = r.get("conf_final")
                conf_str = f" (Score: {conf:.2f})" if conf is not None else ""

                if severity == "SOFT" or "LOW_SCORE_REJECT" in rule_id:
                    lines.append(f"• ⚠️ [SOFT REJECT] {rule_id}: #{sig_id}\n  ↳ <i>{detail}</i>")
                elif severity == "HARD":
                    lines.append(f"• 🛑 [HARD VETO] {rule_id}: #{sig_id}\n  ↳ <i>{detail}</i>")
                elif rule_id == "CLEARED":
                    lines.append(f"• ✅ [PASSED] #{sig_id}{conf_str}\n  ↳ <i>{detail}</i>")
                else:
                    lines.append(f"• 🚫 [{severity}] {rule_id}: #{sig_id}\n  ↳ <i>{detail}</i>")

            await message.reply("\n\n".join(lines), parse_mode=ParseMode.HTML)

        @self.dp.message(Command("why"))
        @self.dp.message(Command("diagnose"))
        async def cmd_why(message: Message):
            if not self._is_authorized(message):
                await message.reply("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", parse_mode=ParseMode.HTML)
                return

            db_file = self.config.db.path
            if not Path(db_file).exists() and Path("data/edge.db").exists():
                db_file = "data/edge.db"

            now_s = time.time()
            now_ms = int(now_s * 1000)

            # 1. Global active veto engine state checks & asset-scoped news blocks
            global_block = None
            if self.paused:
                global_block = "[HARD_VETO] System Paused / Killswitch Active."

            active_news_blocks: dict[str, str] = {}
            news_guard_enabled = getattr(self.config.veto, "news_guard_enabled", True)
            if news_guard_enabled and Path(db_file).exists():
                try:
                    async with get_db_connection(db_file) as conn_news:
                        conn_news.row_factory = aiosqlite.Row
                        async with conn_news.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='news_events'") as cur:
                            if await cur.fetchone():
                                async with conn_news.execute(
                                    "SELECT id, ts, impact, ttl_min, asset FROM news_events "
                                    "WHERE impact IN ('macro_blackout', 'structural_adverse') "
                                    "ORDER BY ts DESC LIMIT 20"
                                ) as ncur:
                                    for nrow in await ncur.fetchall():
                                        ttl_min = nrow["ttl_min"] if nrow["ttl_min"] else 15
                                        if now_ms < (nrow["ts"] + ttl_min * 60 * 1000):
                                            n_asset = str(nrow["asset"] or "GLOBAL").upper().strip()
                                            if n_asset not in active_news_blocks:
                                                active_news_blocks[n_asset] = f"[HARD_VETO] Macro Blackout Active ({nrow['impact']})."
                except Exception as e:
                    logger.warning("[TG_BRIDGE] news_events check error: %s", e)

            # 2. Query recent rejection logs from veto_log
            recent_logs: list[dict[str, Any]] = []
            if Path(db_file).exists():
                try:
                    async with get_db_connection(db_file) as conn_veto:
                        conn_veto.row_factory = aiosqlite.Row
                        async with conn_veto.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='veto_log'") as cur:
                            if await cur.fetchone():
                                async with conn_veto.execute(
                                    "SELECT ts, rule_id, severity, detail, blocked_sig, conf_final, veto_hash "
                                    "FROM veto_log "
                                    "WHERE rule_id != 'CLEARED' "
                                    "ORDER BY id DESC LIMIT 1000"
                                ) as vcur:
                                    recent_logs = [dict(r) for r in await vcur.fetchall()]
                except Exception as e:
                    logger.debug(f"[TG_BRIDGE] /why veto_log query error: {e}")

            if not recent_logs and hasattr(self, "ledger") and self.ledger:
                try:
                    all_vetoes = await self._aget_recent_vetoes(limit=100)
                    recent_logs = [r for r in all_vetoes if r.get("rule_id") != "CLEARED"]
                except Exception as e:
                    logger.debug(f"[TG_BRIDGE] /why ledger query error: {e}")

            # 3. Dynamic discovery covering all configured traded symbols (all 7 pairs)
            configured_symbols: list[str] = []
            if hasattr(self.config, "binance") and hasattr(self.config.binance, "symbols") and self.config.binance.symbols:
                for s in self.config.binance.symbols:
                    base = s.split("/")[0].split(":")[0].replace("B-", "").replace("USDT", "").replace("INR", "").replace("_", "").strip().upper()
                    if base and base not in configured_symbols:
                        configured_symbols.append(base)

            if hasattr(self.config, "coindcx") and hasattr(self.config.coindcx, "pairs") and self.config.coindcx.pairs:
                for p in self.config.coindcx.pairs:
                    base = p.split("/")[0].split(":")[0].replace("B-", "").replace("USDT", "").replace("INR", "").replace("_", "").strip().upper()
                    if base and base not in configured_symbols:
                        configured_symbols.append(base)

            # Ensure all 7 canonical traded symbols are present in institutional priority order
            canonical_symbols = ["BTC", "ETH", "SOL", "XRP", "DOGE", "LINK", "ADA"]
            for s in canonical_symbols:
                if s not in configured_symbols:
                    configured_symbols.append(s)

            target_pairs: list[tuple[str, str, list[str]]] = []
            for sym in configured_symbols:
                target_pairs.append((
                    sym,
                    f"{sym}/USDT",
                    [
                        f"{sym}INR", f"{sym}/INR", f"{sym}_USDT", f"{sym}USDT",
                        f"{sym}/USDT", f"B-{sym}", f"B-{sym}_USDT", sym
                    ]
                ))

            def match_log(log_row: dict[str, Any], sym: str, aliases: list[str]) -> bool:
                sig = str(log_row.get("blocked_sig", "")).upper()
                det = str(log_row.get("detail", "")).upper()
                rid = str(log_row.get("rule_id", "")).upper()
                combined = f"{sig} {det} {rid}"
                if f"[{sym}]" in combined or f"[{sym}INR]" in combined or f"[{sym}/INR]" in combined or f"[{sym}USDT]" in combined:
                    return True
                for a in aliases:
                    ua = a.upper()
                    if ua in combined:
                        if ua.isalpha() and len(ua) <= 6:
                            if re.search(rf'(^|[^A-Z]){re.escape(ua)}([^A-Z]|$)', combined):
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
                    log_ts = selected_row.get("ts", 0)
                    age_str = format_relative_age(log_ts, now_ms)
                    # Check if veto is active (within last 1 hour) or stale
                    is_recent = (now_ms - (log_ts if log_ts > 1e12 else log_ts * 1000)) <= 3600 * 1000
                    status_badge = f"(Active veto: {age_str})" if is_recent else f"(Stale reject: {age_str})"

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

                        req_score = float(getattr(self.config.veto, "min_confidence_half_size", 0.70) or 0.70)
                        if missing_str and missing_str not in ("Score below 0.75 threshold", "Score below threshold"):
                            clean_missing = missing_str.replace("Wide Spread", "Spread")
                            clean_missing = re.sub(r'\s*\(-[0-9\.]+\)', '', clean_missing)
                            reason = f"[LOW_SCORE_REJECT] Score: {score_str} (Required: {req_score:.2f}). Missing: {clean_missing}. {status_badge}"
                        else:
                            reason = f"[LOW_SCORE_REJECT] Score: {score_str}. {status_badge}"

                    elif any(k in rule_id for k in ("MISSING_DATA", "MISSING_SPREAD", "MISSING_DEPTH")) or "Missing spread/depth" in clean_detail:
                        reason = f"[HARD_VETO] Fail-Closed: Missing spread/depth. {status_badge}"
                    elif "MACRO" in rule_id:
                        reason = f"[HARD_VETO] Macro Blackout Active. {status_badge}"
                    elif "DEAD_ZONE" in rule_id:
                        dz_s = str(getattr(self.config.veto, "dead_zone_start_ist", "02:30") or "02:30")
                        dz_e = str(getattr(self.config.veto, "dead_zone_end_ist", "06:30") or "06:30")
                        reason = f"[HARD_VETO] Venue dead-zone active ({dz_s} - {dz_e} IST). {status_badge}"
                    elif "KILLSWITCH" in rule_id or "LOSS_LIMIT" in rule_id:
                        reason = f"[HARD_VETO] Circuit Loss Limit or Killswitch Active. {status_badge}"
                    else:
                        clean_rid = rule_id.replace("_", " ").title()
                        prefix = f"[{severity}_VETO]" if severity == "HARD" else f"[{severity}]"
                        reason = f"{prefix} {clean_rid}. {status_badge}"

                    lines.append(f"• {label}: NO SIGNAL. Reason: {reason}")
                elif global_block:
                    lines.append(f"• {label}: NO SIGNAL. Reason: {global_block}")
                elif (
                    sym in active_news_blocks
                    or "ALL" in active_news_blocks
                    or "GLOBAL" in active_news_blocks
                ):
                    scoped_block = (
                        active_news_blocks.get(sym)
                        or active_news_blocks.get("ALL")
                        or active_news_blocks.get("GLOBAL")
                    )
                    lines.append(f"• {label}: NO SIGNAL. Reason: {scoped_block}")
                else:
                    lines.append(f"• {label}: NO SIGNAL. Reason: Scanning — no qualifying setup triggered recently.")

            await message.reply("\n".join(lines))

        @self.dp.message(Command("funnel"))
        async def cmd_funnel(message: Message, command: CommandObject | None = None):
            if not self._is_authorized(message):
                await message.reply("⛔ Unauthorized: Your ID is not registered in admin_chat_ids.", parse_mode=ParseMode.HTML)
                return
            target_date = time.strftime("%Y-%m-%d", time.gmtime())
            if command and command.args:
                arg_d = command.args.strip().split()[0]
                if re.match(r"^\d{4}-\d{2}-\d{2}$", arg_d):
                    target_date = arg_d
            try:
                rows = await self.db.get_kill_funnel(date_utc=target_date)
            except Exception as exc:
                logger.warning(f"[TG_BRIDGE] /funnel query error: {exc}")
                rows = []
            if not rows:
                await message.reply(
                    f"📊 <b>KILL FUNNEL ({html.escape(target_date)})</b>\nNo rejection telemetry recorded yet.",
                    parse_mode=ParseMode.HTML,
                )
                return
            grouped: dict[str, list[tuple[str, int]]] = {}
            for r in rows:
                s_name = str(r.get("strategy", "UNKNOWN"))
                stage = str(r.get("gate_or_stage", "UNKNOWN"))
                cnt = int(r.get("count", 0) or 0)
                grouped.setdefault(s_name, []).append((stage, cnt))
            lines = [f"📊 <b>KILL FUNNEL ({html.escape(target_date)} UTC)</b>", "━━━━━━━━━━━━━━━━━━━━━"]
            for strat_k in sorted(grouped.keys()):
                top_stages = sorted(grouped[strat_k], key=lambda x: x[1], reverse=True)[:5]
                stage_str = " | ".join(f"{html.escape(st)}: <code>{cnt}</code>" for st, cnt in top_stages)
                lines.append(f"• <b>{html.escape(strat_k)}</b>: {stage_str}")
            await message.reply("\n".join(lines), parse_mode=ParseMode.HTML)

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
                px = parts[3] if len(parts) > 3 else ""
                try:
                    px_f = float(px.replace(",", "")) if px else 0.0
                except ValueError:
                    px_f = 0.0
                if (not math.isfinite(px_f) or px_f <= 0.0) and len(parts) <= 3:
                    try:
                        sig_row_fb = await self.db.get_signal(sig_id) if hasattr(self.db, "get_signal") else None
                        if isinstance(sig_row_fb, dict):
                            ep_fb = float(sig_row_fb.get("entry_price") or 0.0)
                            if ep_fb > 0.0:
                                px_f = ep_fb
                            else:
                                elo_fb = float(sig_row_fb.get("entry_lo") or 0.0)
                                ehi_fb = float(sig_row_fb.get("entry_hi") or 0.0)
                                if elo_fb > 0.0 and ehi_fb > 0.0:
                                    px_f = (elo_fb + ehi_fb) / 2.0
                    except Exception as fb_exc:
                        logger.debug(f"[TG_BRIDGE] Button fill DB fallback error: {fb_exc}")
                if not math.isfinite(px_f) or px_f <= 0.0:
                    await call.answer("⚠️ Invalid fill price.", show_alert=True)
                    return

                ok_fill, fill_err, sig_row = await self._validate_manual_fill(sig_id, px_f)
                if not ok_fill:
                    await call.answer(fill_err[:180], show_alert=True)
                    return

                fill_qty, _sig_exists = await _resolve_sig_qty(sig_id, px_f)
                direction = str((sig_row or {}).get("dir") or "").upper()
                pair = str((sig_row or {}).get("pair") or (sig_row or {}).get("symbol") or "")
                venue = str((sig_row or {}).get("venue") or "")
                if direction not in ("LONG", "SHORT") or not pair:
                    await call.answer("Signal direction or pair missing. Fill rejected.", show_alert=True)
                    return
                fill_side = "SELL" if direction == "SHORT" else "BUY"

                try:
                    await self.db.insert_fill(
                        sig_id=sig_id,
                        side=fill_side,
                        px=px_f,
                        qty=fill_qty,
                        fee=0.0,
                        slip_bps=0.0,
                        ts=now_ms,
                    )
                    await self.db.update_signal_fill(sig_id, entry_price=px_f, state="ACTIVE")
                    if hasattr(self.db, "record_execution_fill_audit"):
                        p_mid_fb = 0.0
                        strat_name = ""
                        if isinstance(sig_row, dict):
                            strat_name = str(sig_row.get("strat_id") or sig_row.get("strat") or "")
                            elo = float(sig_row.get("entry_lo") or 0.0)
                            ehi = float(sig_row.get("entry_hi") or 0.0)
                            if elo > 0 and ehi > 0:
                                p_mid_fb = (elo + ehi) / 2.0
                        await self.db.record_execution_fill_audit(
                            signal_id=sig_id,
                            p_fill=px_f,
                            t_ack=now_ms,
                            t_fill=now_ms,
                            direction=direction,
                            symbol=pair,
                            strategy=strat_name,
                            p_signal_fallback=p_mid_fb,
                        )
                except Exception as db_err:
                    logger.error(f"[TG_BRIDGE] Button fill db error: {db_err}")
                    await call.answer("Journal write failed. Fill was NOT recorded.", show_alert=True)
                    return

                if self.bus is not None:
                    try:
                        fill_event = OrderFill(
                            order_id=f"fill_{sig_id}_{now_ms}",
                            sig_id=sig_id,
                            symbol=pair,
                            venue=venue,
                            fill_price=px_f,
                            fill_qty=fill_qty,
                            fee_inr=0.0,
                            status="FILLED",
                            reason="telegram_button_fill",
                            ts=now_ms,
                        )
                        await self.bus.publish(SUBJECT_EXECUTION_FILL, fill_event)
                        ack = JournalAck(sig_id=sig_id, action="FILL", price=px_f, qty=fill_qty, ts=now_ms)
                        await self.bus.publish(SUBJECT_JOURNAL_ACK, ack)
                    except Exception as bus_err:
                        logger.warning(f"[TG_BRIDGE] Button fill NATS publish failed: {bus_err}")

                await call.answer(f"Fill confirmed for #{sig_id} at {_fmt_px(px_f)} USDT!")
                if call.message:
                    await call.message.reply(
                        f"✅ <b>Fill Confirmed via Button</b> for <code>#{html.escape(sig_id)}</code> at <code>{_fmt_px(px_f)} USDT</code> (qty <code>{fill_qty:.6g}</code>).\nTrade is now ACTIVE and tracked.",
                        parse_mode=ParseMode.HTML,
                    )
            elif data.startswith("act:cancel:") or data.startswith("act:skip:"):
                parts = data.split(":")
                sig_id = parts[2] if len(parts) > 2 else (self._last_signal_id or "UNKNOWN")
                try:
                    await self.db.update_signal_state(sig_id, state="CANCELLED")
                except Exception as db_err:
                    logger.error(f"[TG_BRIDGE] Button cancel/skip db error: {db_err}")

                if self.bus is not None:
                    try:
                        ack = JournalAck(sig_id=sig_id, action="CANCEL", price=0.0, ts=now_ms)
                        await self.bus.publish(SUBJECT_JOURNAL_ACK, ack)
                    except Exception as bus_err:
                        logger.warning(f"[TG_BRIDGE] Button cancel/skip NATS publish failed: {bus_err}")

                await call.answer(f"Signal #{sig_id} skipped/cancelled.")
                if call.message:
                    await call.message.reply(f"🚫 <b>Signal #{html.escape(sig_id)} Skipped / Cancelled</b> by operator.", parse_mode=ParseMode.HTML)
            elif data.startswith("act:close:"):
                sig_id = data.split(":")[2] if len(data.split(":")) > 2 else (self._last_signal_id or "UNKNOWN")
                close_px = await _resolve_close_price(sig_id)
                try:
                    await self.db.update_signal_state(sig_id, state="CLOSED")
                except Exception as db_err:
                    logger.error(f"[TG_BRIDGE] Button close db error: {db_err}")

                if self.bus is not None:
                    try:
                        ack = JournalAck(sig_id=sig_id, action="CLOSE", price=close_px, ts=now_ms)
                        await self.bus.publish(SUBJECT_JOURNAL_ACK, ack)
                    except Exception as bus_err:
                        logger.warning(f"[TG_BRIDGE] Button close NATS publish failed: {bus_err}")

                await call.answer(f"Emergency close requested for #{sig_id}!")
                if call.message:
                    await call.message.reply(f"🚨 <b>Emergency Close Initiated</b> for <code>#{html.escape(sig_id)}</code>. Position flat.", parse_mode=ParseMode.HTML)
            elif data == "act:status":
                await call.answer()
                eff_risk = self.risk_override_pct or (self.config.risk.default_risk_pct * 100)
                ks_active = self.paused
                try:
                    ks_db = await self.db.get_config("killswitch")
                    if ks_db in ("1", "true", "True", "ON", "kill"):
                        ks_active = True
                except Exception as exc:
                    logger.debug(f"[TG_BRIDGE] act:status killswitch read error: {exc}")
                state_str = "⏸ Paused" if ks_active else "🟢 Active"
                if call.message:
                    await call.message.reply(
                        f"{state_str} | <b>System Status</b> | Risk: <code>{eff_risk:.2f}%</code> | Max: <code>{self.config.risk.max_risk_pct*100:.1f}%</code>",
                        parse_mode=ParseMode.HTML,
                    )
            else:
                await call.answer()

    async def _send_with_retry(
        self,
        chat_id: int | str,
        text: str,
        parse_mode: str | None = ParseMode.HTML,
        reply_markup: Any = None,
        max_retries: int = 3,
        base_backoff_s: float = 1.0,
        sig_id: str | None = None,
    ) -> bool:
        """Send message via Telegram Bot API with exponential backoff, DB deduplication, and parse error fallback."""
        if not self.bot:
            return False

        for attempt in range(1, max_retries + 1):
            if sig_id and attempt > 1:
                # Dedupe before retry so 5s send timeout cannot emit duplicate cards (P2-8)
                if await self.db.is_signal_broadcast_sent(sig_id):
                    logger.warning(
                        f"[TG_BRIDGE] Signal #{sig_id} marked sent in DB before retry attempt {attempt}. "
                        "Suppressing duplicate broadcast."
                    )
                    return True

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
                if sig_id:
                    await self.db.mark_signal_broadcast_sent(sig_id, str(chat_id), status="SENT")
                return True
            except TimeoutError as te:
                backoff = base_backoff_s * (2 ** (attempt - 1))
                logger.warning(
                    f"[TG_BRIDGE] Telegram API timeout on attempt {attempt}/{max_retries}. "
                    f"Backing off {backoff:.1f}s (will retry): {te}"
                )
                if attempt < max_retries:
                    await asyncio.sleep(backoff)
            except Exception as e:
                err_str = str(e).lower()
                # If parse error occurred with formatted text, fallback to plain text (P1-51)
                if parse_mode is not None and any(k in err_str for k in ("can't parse", "parse", "entity", "tag", "bad request")):
                    logger.warning(f"[TG_BRIDGE] Telegram parse error with {parse_mode}: {e}. Retrying with plain text.")
                    try:
                        await asyncio.wait_for(
                            self.bot.send_message(
                                chat_id=chat_id,
                                text=text,
                                parse_mode=None,
                                reply_markup=reply_markup,
                            ),
                            timeout=5.0,
                        )
                        if sig_id:
                            await self.db.mark_signal_broadcast_sent(sig_id, str(chat_id), status="SENT")
                        return True
                    except Exception as fallback_err:
                        logger.error(f"[TG_BRIDGE] Plain-text fallback failed: {fallback_err}")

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

        cand_guard = decision.candidate
        if cand_guard is not None and str(getattr(cand_guard, "strat", "")).upper().startswith("S4"):
            logger.info(
                f"[TG_BRIDGE] S4 signal #{decision.sig_id} suppressed: S4 is disabled and must not reach Telegram."
            )
            return False

        # v1.3 Sniper Mode: suppress FIRE_T2 alerts from Telegram when send_t2_to_telegram is False
        if decision.action == "FIRE_T2":
            s13 = getattr(self.config, "sniper_v13", None)
            tg_cfg = getattr(self.config, "telegram", None)
            send_t2 = (
                bool(getattr(s13, "send_t2_to_telegram", False))
                if s13 is not None
                else bool(getattr(tg_cfg, "send_t2_to_telegram", False))
            )
            if not send_t2:
                logger.info(
                    f"[TG_BRIDGE] FIRE_T2 signal #{decision.sig_id} suppressed from Telegram "
                    "(send_t2_to_telegram=False; logged to SQLite only)."
                )
                return False

        # Dedupe via DB sent-marker before sending (P2-8)
        if await self.db.is_signal_broadcast_sent(decision.sig_id):
            logger.info(f"[TG_BRIDGE] Signal #{decision.sig_id} already marked sent in DB. Deduplicating broadcast.")
            return True

        # Phase 2 Deliverable 4: Configurable T+15s post-close confirmation delay for 15m/intraday cards
        cand = decision.candidate
        delay_s = int(getattr(self.config.telegram, "post_close_delay_sec", 15) or 0)
        if cand is not None and delay_s > 0:
            is_intraday = (cand.ttl_s <= 3600) or any(
                tag in cand.strat.upper() for tag in ("S2", "S3", "S4", "S5", "S6")
            )
            if is_intraday:
                if self.config.env != "test" or self._force_delay_in_test:
                    await asyncio.sleep(delay_s)
                if self.paused:
                    logger.info(f"[TG_BRIDGE] Signal #{decision.sig_id} skipped after T+{delay_s}s delay: system paused.")
                    return False
                live_mid = self._get_live_mid(cand.pair, cand.venue)
                if live_mid is not None and live_mid > 0.0:
                    breached_sl = (
                        (cand.dir.upper() == "LONG" and live_mid <= cand.sl)
                        or (cand.dir.upper() == "SHORT" and live_mid >= cand.sl)
                    )
                    if breached_sl:
                        logger.warning(
                            f"[TG_BRIDGE] Signal #{decision.sig_id} invalidated during T+{delay_s}s check: "
                            f"live_mid={live_mid} breached SL={cand.sl}"
                        )
                        try:
                            await self.db.update_signal_state(decision.sig_id, state="CANCELLED")
                        except Exception as exc:
                            logger.debug(f"[TG_BRIDGE] Failed to cancel delayed signal in DB: {exc}")
                        if self.bus is not None:
                            try:
                                ack = JournalAck(
                                    sig_id=decision.sig_id,
                                    action="CANCEL",
                                    price=0.0,
                                    actor="tg_delay_guard",
                                    ts=int(time.time() * 1000),
                                )
                                await self.bus.publish(SUBJECT_JOURNAL_ACK, ack)
                            except Exception as exc:
                                logger.warning(f"[TG_BRIDGE] Failed to publish delay CANCEL ack: {exc}")
                        if hasattr(self.db, "upsert_execution_audit"):
                            try:
                                await self.db.upsert_execution_audit(
                                    signal_id=cand.sig_id,
                                    symbol=cand.pair,
                                    strategy=cand.strat,
                                    t_close=cand.ts,
                                    t_tg=int(time.time() * 1000),
                                    p_signal=(cand.entry_lo + cand.entry_hi) / 2.0,
                                    status="INVALIDATED_DELAY",
                                )
                            except Exception as exc:
                                logger.warning(f"[TG_BRIDGE] Failed to record INVALIDATED_DELAY audit: {exc}")
                        return False

        # Curate and validate with Agent A9
        binance_ref = None
        coindcx_ref = None
        if cand is not None:
            binance_ref = self._get_live_mid(cand.pair, "binance")
            coindcx_ref = self._latest_mid_venue.get(
                ("coindcx", InstrumentRegistry.to_canonical(cand.pair, venue="coindcx").lower())
            )
        curated = self.curator.curate(decision, binance_ref_px=binance_ref, coindcx_px=coindcx_ref)
        if not curated.is_valid:
            logger.warning(f"[TG_BRIDGE] Signal failed A9 curation: {curated.validation_error}")
            return False

        msg = curated.formatted_text

        if not self.bot or not self.config.telegram.chat_id:
            logger.warning("[TG_BRIDGE] Bot not configured. Signal logged to stdout.")
            print(msg)
            return False

        sent_ok = await self._send_with_retry(
            chat_id=self.config.telegram.chat_id,
            text=msg,
            parse_mode=ParseMode.HTML,
            reply_markup=curated.inline_keyboard,
            sig_id=decision.sig_id,
        )
        if sent_ok:
            self._last_signal_id = decision.sig_id
        if sent_ok and cand is not None and hasattr(self.db, "upsert_execution_audit"):
            try:
                await self.db.upsert_execution_audit(
                    signal_id=cand.sig_id,
                    symbol=cand.pair,
                    strategy=cand.strat,
                    t_close=cand.ts,
                    t_tg=int(time.time() * 1000),
                    p_signal=(cand.entry_lo + cand.entry_hi) / 2.0,
                    status="SENT",
                )
            except Exception as exc:
                logger.warning(f"[TG_BRIDGE] Failed to record SENT execution audit: {exc}")
        return sent_ok

    async def broadcast_tracker_event(self, event: TrackerEvent) -> bool:
        """Broadcast real-time trade updates (TP1, TP2, SL, Breakeven) to Telegram with retry."""
        dedup_state = event.state
        if str(event.state).upper().startswith("TRAIL_SL"):
            dedup_state = f"TRAIL_SL:{float(event.current_sl):.8f}"
        if hasattr(self.db, "is_tracker_alert_sent") and await self.db.is_tracker_alert_sent(event.sig_id, dedup_state):
            logger.info("[TG_BRIDGE] Duplicate tracker alert suppressed #%s %s", event.sig_id, event.state)
            return True

        alert_msg = format_tracker_alert(event)

        if not self.bot or not self.config.telegram.chat_id:
            logger.warning("[TG_BRIDGE] Bot not configured. Tracker alert logged to stdout.")
            print(alert_msg)
            if hasattr(self.db, "mark_tracker_alert_sent"):
                await self.db.mark_tracker_alert_sent(event.sig_id, dedup_state)
            return False

        sent = await self._send_with_retry(
            chat_id=self.config.telegram.chat_id,
            text=alert_msg,
            parse_mode=ParseMode.HTML,
        )
        if sent and hasattr(self.db, "mark_tracker_alert_sent"):
            await self.db.mark_tracker_alert_sent(event.sig_id, dedup_state)
        return sent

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
            try:
                from aiogram.types import BotCommand

                from edge.tg.menu import SLIM_BOT_COMMANDS

                await self.bot.set_my_commands(
                    [BotCommand(command=name, description=desc) for name, desc in SLIM_BOT_COMMANDS]
                )
                logger.info("[TG_BRIDGE] Telegram command menu refreshed to slim set.")
            except Exception as menu_err:
                logger.warning("[TG_BRIDGE] setMyCommands failed: %s", menu_err)
            logger.info("[TG_BRIDGE] Starting Aiogram bot polling...")
            await self.dp.start_polling(self.bot, handle_signals=False)
