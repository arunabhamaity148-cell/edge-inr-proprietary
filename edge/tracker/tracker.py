"""A8 (Tracker Agent) - Real-time Position & Trade Lifecycle Tracker.

Continuously tracks active trades against live market prices via MCP CCXT.
Drives state machine transitions:
- PENDING -> ACTIVE: Transitions ONLY upon verified JournalAck(action="FILL") or OrderFill.
- PENDING -> STALE: Transitions when signal TTL expires without execution acknowledgment (P0-08).
- ACTIVE -> TP1_HIT (+1.5R): Books 50%, automatically moves SL to Breakeven + fee buffer.
- TP1_HIT -> TP2_HIT (+3.0R): Books 30%, trails SL to TP1 level.
- ACTIVE -> SL_HIT (-1.0R): Closes trade on initial risk stop.
- TP1_HIT -> BE_HIT (0.0R): Protects capital at Breakeven.
Emits TrackerEvent structs over NATS to A9 (Eval Curator / Telegram).
"""

from __future__ import annotations

import asyncio
import json
import math
import time
from collections.abc import Callable, Coroutine
from typing import Any

import structlog

from edge.bus.nats_client import AsyncNatsBus
from edge.bus.schemas import TrackerEvent
from edge.bus.subjects import SUBJECT_TRACKER_EVENT
from edge.common.instruments import InstrumentRegistry
from edge.mcp.ccxt_client import MCPCCXTClient
from edge.store.db import Database
from edge.tg.eval_curator import format_price
from edge.tracker.state_machine import TradeState, TradeStateMachine

logger = structlog.get_logger("tracker.agent")


def resolve_trade_tranches(trade: dict[str, Any] | None) -> tuple[float, float, float, bool]:
    """Return (tp1_frac, tp2_frac, tp3_frac, is_two_tranche) from persisted tp_pct or strategy fallback."""
    if not trade:
        return (0.50, 0.30, 0.20, False)

    strat_u = str(trade.get("strat_id") or trade.get("strat") or "").upper().strip()
    strat_prefix = strat_u.split("-", 1)[0].split("_", 1)[0]
    is_two_tranche_strat = strat_prefix in ("S1", "S5", "S6")
    tp3_raw = trade.get("tp3")
    tp3_val = float(tp3_raw) if tp3_raw is not None else 0.0

    raw_tp_pct = trade.get("tp_pct")
    parsed: list[Any] = []
    if isinstance(raw_tp_pct, str):
        raw_s = raw_tp_pct.strip()
        if raw_s:
            try:
                loaded = json.loads(raw_s)
                if isinstance(loaded, list):
                    parsed = loaded
            except (ValueError, TypeError) as exc:
                logger.debug("tp_pct_json_parse_failed", raw=raw_s, error=str(exc))
    elif isinstance(raw_tp_pct, (list, tuple)):
        parsed = list(raw_tp_pct)

    if len(parsed) >= 2:
        p1 = float(parsed[0])
        p2 = float(parsed[1])
        p3 = float(parsed[2]) if len(parsed) > 2 else 0.0
        is_two = (p3 <= 0.0) or (is_two_tranche_strat and tp3_val <= 0.0)
        return (p1, p2, p3, is_two)

    if is_two_tranche_strat and tp3_val <= 0.0:
        if strat_prefix == "S6":
            return (0.60, 0.40, 0.0, True)
        return (0.70, 0.30, 0.0, True)

    return (0.50, 0.30, 0.20, False)


def _normalize_key(sym: str, venue: str | None = None) -> str:
    try:
        return InstrumentRegistry.to_canonical(sym, venue=venue).upper()
    except Exception:
        return sym.upper().replace("/", "").replace(":", "").replace("-", "")


class ActiveTradesDict(dict[str, dict[str, Any]]):
    """Dictionary holding active trades that transparently falls back to pending trades for membership lookups."""

    def __init__(self, tracker: Any) -> None:
        super().__init__()
        self._tracker = tracker

    def __contains__(self, key: object) -> bool:
        if super().__contains__(key):
            return True
        return hasattr(self, "_tracker") and bool(self._tracker) and key in getattr(self._tracker, "_pending_trades", {})

    def __getitem__(self, key: str) -> dict[str, Any]:
        if super().__contains__(key):
            return super().__getitem__(key)
        if hasattr(self, "_tracker") and bool(self._tracker) and key in getattr(self._tracker, "_pending_trades", {}):
            return self._tracker._pending_trades[key]
        raise KeyError(key)

    def get(self, key: str, default: Any = None) -> Any:
        if super().__contains__(key):
            return super().__getitem__(key)
        if hasattr(self, "_tracker") and bool(self._tracker) and key in getattr(self._tracker, "_pending_trades", {}):
            return self._tracker._pending_trades[key]
        return default


class TradeTracker:
    """Agent A8: Active Trade State Machine & Position Sentinel."""

    def __init__(
        self,
        db: Database,
        nats_client: AsyncNatsBus | None = None,
        ccxt_client: MCPCCXTClient | None = None,
        poll_interval_s: float = 0.5,
        alert_callback: Callable[[TrackerEvent], Coroutine[Any, Any, None]] | None = None,
        pnl_ledger: Any | None = None,
        be_offset_r: float = 0.12,
        time_stop_hours: float = 4.0,
        time_stop_max_r: float = 0.50,
        time_stop_abs_pnl_r: float = 0.25,
    ) -> None:
        self.db = db
        self.nats = nats_client
        self.ccxt = ccxt_client or MCPCCXTClient()
        self.poll_interval_s = poll_interval_s
        self.alert_callback = alert_callback
        self.pnl_ledger = pnl_ledger
        self.be_offset_r = float(be_offset_r)
        self.time_stop_hours = float(time_stop_hours)
        self.time_stop_max_r = float(time_stop_max_r)
        self.time_stop_abs_pnl_r = float(time_stop_abs_pnl_r)
        self._running = False
        self._pending_trades: dict[str, dict[str, Any]] = {}
        self._active_trades: dict[str, dict[str, Any]] = ActiveTradesDict(self)
        self._tick_cache: dict[str, dict[str, float]] = {}
        self._max_tracked = 16  # bounded: daily budget is 3 plus TTL overlap

    async def register_signal(self, sig: dict[str, Any]) -> None:
        """Register a new cleared signal in PENDING state awaiting human/bot fill acknowledgment (P0-08)."""
        sig_id = sig["sig_id"]
        if sig_id in self._pending_trades or sig_id in self._active_trades:
            logger.warning("duplicate_signal_registration_ignored", sig_id=sig_id)
            return
        if (len(self._pending_trades) + len(self._active_trades)) >= self._max_tracked:
            logger.warning("tracked_set_full_signal_ignored", sig_id=sig_id, cap=self._max_tracked)
            return

        if hasattr(self.db, "get_signal"):
            try:
                existing = await self.db.get_signal(sig_id)
                if existing is not None:
                    existing_state = str(existing.get("state", "")).upper()
                    if existing_state and existing_state != TradeState.PENDING.value:
                        logger.warning(
                            "replay_signal_registration_blocked_already_settled_or_active",
                            sig_id=sig_id,
                            existing_state=existing_state,
                        )
                        return
            except Exception as exc:
                logger.warning("register_signal_db_check_failed", sig_id=sig_id, error=str(exc))

        initial_sl = float(sig.get("initial_sl") if sig.get("initial_sl") is not None else sig["sl"])
        entry_mid = float(sig.get("entry_price") if sig.get("entry_price") is not None else (sig["entry_lo"] + sig["entry_hi"]) / 2.0)
        ttl_s = int(sig.get("ttl_s", 300))
        now_ms = int(time.time() * 1000)
        ts_utc = int(sig.get("ts_utc", now_ms))
        expiry_ts = ts_utc + (ttl_s * 1000)

        app_notional = float(sig.get("approved_notional") or 0.0)
        est_qty = round(app_notional / entry_mid, 8) if (app_notional > 0 and entry_mid > 0) else float(sig.get("qty") or 1.0)
        trade_record = {
            **sig,
            "state": TradeState.PENDING.value,
            "current_sl": initial_sl,
            "initial_sl": initial_sl,
            "entry_price": entry_mid,
            "qty": est_qty,
            "remaining_qty": est_qty,
            "expiry_ts": expiry_ts,
            "ttl_s": ttl_s,
        }
        self._pending_trades[sig_id] = trade_record
        logger.info("trade_registered_as_pending", sig_id=sig_id, pair=sig.get("pair"), expiry_ts=expiry_ts)

    async def confirm_fill(self, sig_id: str, fill_price: float, fill_qty: float = 0.0) -> bool:
        """Transition trade from PENDING to ACTIVE upon validated fill acknowledgment (P0-08)."""
        if not math.isfinite(fill_price) or fill_price <= 0.0 or not math.isfinite(fill_qty) or fill_qty < 0.0:
            logger.warning("invalid_fill_price_or_qty_rejected", sig_id=sig_id, fill_price=fill_price, fill_qty=fill_qty)
            return False

        trade = self._pending_trades.pop(sig_id, None)
        if trade is None:
            if sig_id in self._active_trades:
                logger.warning("duplicate_fill_rejected_already_active", sig_id=sig_id, fill_price=fill_price)
                return False
            logger.warning("fill_received_for_unknown_or_expired_trade", sig_id=sig_id)
            return False

        app_notional = float(trade.get("approved_notional") or 0.0)
        if fill_qty and fill_qty > 0 and not (
            fill_qty == 1.0 and app_notional > 0 and fill_price > 0 and abs(app_notional / fill_price - 1.0) > 0.01
        ):
            resolved_qty = float(fill_qty)
        elif app_notional > 0 and fill_price > 0:
            resolved_qty = round(app_notional / float(fill_price), 8)
        else:
            resolved_qty = float(trade.get("qty") or 1.0)

        trade["state"] = TradeState.ACTIVE.value
        trade["entry_price"] = float(fill_price)
        trade["qty"] = resolved_qty
        trade["remaining_qty"] = resolved_qty
        trade.setdefault("filled_ts_ms", int(time.time() * 1000))
        trade.setdefault("max_r_seen", 0.0)
        self._active_trades[sig_id] = trade

        # Reset tick wick cache to fill price so pre-fill ticks never cause instant false SL/TP (P0-3)
        sym = str(trade.get("pair") or trade.get("symbol") or "")
        venue = str(trade.get("venue", "coindcx"))
        if sym:
            clean_sym = _normalize_key(sym, venue=venue)
            raw_sym = sym.upper().replace("/", "").replace(":", "").replace("-", "")
            for _k in (clean_sym, raw_sym):
                if _k in self._tick_cache:
                    self._tick_cache[_k]["high_wick"] = float(fill_price)
                    self._tick_cache[_k]["low_wick"] = float(fill_price)

        await self.db.update_signal_fill(sig_id, entry_price=fill_price, state=TradeState.ACTIVE.value)
        logger.info("trade_transitioned_to_active", sig_id=sig_id, fill_price=fill_price, qty=resolved_qty)
        return True

    async def sync_from_db(self) -> None:
        """Load open/active trades from SQLite preserving immutable initial_sl and entry_price (P1-35)."""
        try:
            records = await self.db.get_active_signals()
            for r in records:
                sig_id = r["sig_id"]
                state = r.get("state", "ACTIVE")
                r["current_sl"] = float(r["sl"])
                r["initial_sl"] = float(r.get("initial_sl") if r.get("initial_sl") is not None else r["sl"])
                r["entry_price"] = float(r.get("entry_price") if r.get("entry_price") is not None else (r["entry_lo"] + r["entry_hi"]) / 2.0)
                _app_not = float(r.get("approved_notional") or 0.0)
                r["qty"] = round(_app_not / r["entry_price"], 8) if (_app_not > 0 and r["entry_price"] > 0) else float(r.get("qty") or 1.0)
                tp1_frac, _tp2_frac, tp3_frac, is_two_tranche = resolve_trade_tranches(r)
                if state == TradeState.TP1_HIT.value:
                    rem_frac = max(0.0, 1.0 - tp1_frac)
                    r["remaining_qty"] = float(r.get("remaining_qty") if r.get("remaining_qty") is not None else round(r["qty"] * rem_frac, 8))
                elif state == TradeState.TP2_HIT.value:
                    rem_frac = 0.0 if is_two_tranche else tp3_frac
                    r["remaining_qty"] = float(r.get("remaining_qty") if r.get("remaining_qty") is not None else round(r["qty"] * rem_frac, 8))
                else:
                    r["remaining_qty"] = float(r.get("remaining_qty") if r.get("remaining_qty") is not None else r["qty"])

                if state == TradeState.PENDING.value:
                    ttl_s = int(r.get("ttl_s", 300))
                    ts_utc = int(r.get("ts_utc", time.time() * 1000))
                    r["expiry_ts"] = ts_utc + (ttl_s * 1000)
                    if sig_id not in self._pending_trades:
                        self._pending_trades[sig_id] = r
                elif state in (TradeState.ACTIVE.value, TradeState.TP1_HIT.value, TradeState.TP2_HIT.value):
                    if sig_id not in self._active_trades:
                        self._active_trades[sig_id] = r

            logger.info("synced_trades_from_db", active=len(self._active_trades), pending=len(self._pending_trades))
        except Exception as exc:
            logger.error("failed_to_sync_trades_from_db", error=str(exc))

    def _card_entry_price(self, trade: dict[str, Any]) -> float:
        lo = float(trade.get("entry_lo") or 0.0)
        hi = float(trade.get("entry_hi") or 0.0)
        if lo > 0.0 and hi > 0.0:
            return (lo + hi) / 2.0
        return float(trade.get("entry_price") or 0.0)

    def _zone_bounds(self, trade: dict[str, Any]) -> tuple[float, float]:
        lo = float(trade.get("entry_lo") or 0.0)
        hi = float(trade.get("entry_hi") or 0.0)
        if lo <= 0.0 and hi <= 0.0:
            mid = self._card_entry_price(trade)
            return mid, mid
        if lo <= 0.0:
            lo = hi
        if hi <= 0.0:
            hi = lo
        return (min(lo, hi), max(lo, hi))

    async def _try_paper_enter(self, sig_id: str, pending: dict[str, Any], now_ms: int) -> bool:
        """Enter a paper trade at the card price only after live price trades through the zone."""
        symbol = str(pending.get("pair") or pending.get("symbol") or "")
        venue = str(pending.get("venue") or "coindcx")
        clean_sym = _normalize_key(symbol, venue=venue)
        raw_sym = symbol.upper().replace("/", "").replace(":", "").replace("-", "")
        cached = self._tick_cache.get(clean_sym) or self._tick_cache.get(raw_sym)
        if not cached:
            return False
        recv_ts = cached.get("local_recv_ts", cached.get("ts", 0))
        if (now_ms - recv_ts) >= 15000:
            return False
        low = float(cached.get("low_wick", cached.get("price", 0.0)) or 0.0)
        high = float(cached.get("high_wick", cached.get("price", 0.0)) or 0.0)
        zone_lo, zone_hi = self._zone_bounds(pending)
        if zone_lo <= 0.0 or high < zone_lo or low > zone_hi:
            return False
        card_px = self._card_entry_price(pending)
        if card_px <= 0.0:
            return False
        ok = await self.confirm_fill(sig_id, fill_price=card_px, fill_qty=0.0)
        if ok:
            logger.info("paper_trade_entered_at_card_price", sig_id=sig_id, entry_price=card_px)
        return ok

    async def evaluate_active_trades(self) -> list[TrackerEvent]:
        """Poll market prices and evaluate state machine transitions for pending and active trades."""
        events: list[TrackerEvent] = []
        now_ms = int(time.time() * 1000)

        # 1. Paper-track PENDING signals: enter only if price trades through the card zone within TTL.
        for sig_id, pending in list(self._pending_trades.items()):
            expiry_ts = pending.get("expiry_ts", 0)
            entered = await self._try_paper_enter(sig_id, pending, now_ms)
            if entered:
                active = self._active_trades.get(sig_id)
                if active is not None:
                    entry_px = float(active.get("entry_price") or 0.0)
                    entry_evt = TrackerEvent(
                        sig_id=sig_id,
                        state="ENTRY_TRIGGERED",
                        symbol=str(active.get("pair") or active.get("symbol") or ""),
                        dir=str(active.get("dir") or "LONG"),
                        current_price=entry_px,
                        entry_price=entry_px,
                        current_sl=float(active.get("current_sl") or active.get("sl") or 0.0),
                        tp1=float(active.get("tp1") or 0.0),
                        tp2=float(active.get("tp2") or 0.0),
                        r_multiple=0.0,
                        message="PENDING to ACTIVE. Paper entry tracked at the card price. Not a live fill.",
                        ts=now_ms,
                        filled_ts=int(active.get("filled_ts_ms") or now_ms),
                    )
                    events.append(entry_evt)
                    if self.nats is not None:
                        try:
                            await self.nats.publish(SUBJECT_TRACKER_EVENT, entry_evt)
                        except Exception as nats_err:
                            logger.warning("failed_to_publish_entry_event", error=str(nats_err))
                    if self.alert_callback is not None:
                        try:
                            await self.alert_callback(entry_evt)
                        except Exception as cb_err:
                            logger.error("entry_alert_callback_failed", error=str(cb_err))
                continue
            if now_ms >= expiry_ts:
                self._pending_trades.pop(sig_id, None)
                pending["state"] = TradeState.STALE.value
                await self.db.update_signal_state(sig_id, state=TradeState.STALE.value)
                logger.info("pending_trade_expired_to_stale", sig_id=sig_id, age_ms=now_ms - pending.get("ts_utc", now_ms))
                stale_evt = TrackerEvent(
                    sig_id=sig_id,
                    state=TradeState.STALE.value,
                    symbol=str(pending.get("pair") or pending.get("symbol") or ""),
                    dir=str(pending.get("dir") or "LONG"),
                    current_price=float(pending.get("entry_price") or 0.0),
                    entry_price=float(pending.get("entry_price") or 0.0),
                    current_sl=float(pending.get("sl") or 0.0),
                    tp1=float(pending.get("tp1") or 0.0),
                    tp2=float(pending.get("tp2") or 0.0),
                    r_multiple=0.0,
                    message="TTL expired before price traded through the card entry zone. Paper signal not filled.",
                    ts=now_ms,
                    filled_ts=0,
                )
                events.append(stale_evt)
                if self.nats is not None:
                    try:
                        await self.nats.publish(SUBJECT_TRACKER_EVENT, stale_evt)
                    except Exception as nats_err:
                        logger.warning("failed_to_publish_stale_event", error=str(nats_err))

        # 2. Evaluate ACTIVE trades against price extrema
        for sig_id, trade in list(self._active_trades.items()):
            symbol = trade.get("pair") or trade.get("symbol") or "BTCINR"
            venue = trade.get("venue") or "coindcx"
            direction = trade.get("dir", "LONG")
            entry_px = float(trade.get("entry_price", trade.get("entry_lo", 0.0)))
            initial_sl = float(trade.get("initial_sl", trade.get("sl", 0.0)))
            current_sl = float(trade.get("current_sl", trade.get("sl", 0.0)))
            tp1 = float(trade.get("tp1", 0.0))
            tp2 = float(trade.get("tp2", 0.0))
            tp3 = float(trade.get("tp3", 0.0) or 0.0)
            cur_state = trade.get("state", TradeState.ACTIVE.value)

            try:
                clean_sym = _normalize_key(symbol, venue=venue)
                raw_sym = symbol.upper().replace("/", "").replace(":", "").replace("-", "")
                cached_tick = self._tick_cache.get(clean_sym) or self._tick_cache.get(raw_sym)
                recv_ts = cached_tick.get("local_recv_ts", cached_tick.get("ts", 0)) if cached_tick else 0

                # Check freshness using local receive clock (P1-37: prevents exchange clock skew)
                if cached_tick and (now_ms - recv_ts) < 15000:
                    current_price = float(cached_tick["price"])
                    bid = float(cached_tick.get("bid", current_price))
                    ask = float(cached_tick.get("ask", current_price))
                    high_wick = float(cached_tick.get("high_wick", current_price))
                    low_wick = float(cached_tick.get("low_wick", current_price))
                    # Reset rolling wicks
                    cached_tick["high_wick"] = current_price
                    cached_tick["low_wick"] = current_price
                else:
                    ticker = await self.ccxt.get_ticker(symbol, venue)
                    current_price = float(ticker.get("price", 0.0))
                    if current_price <= 0:
                        continue
                    bid = float(ticker.get("bid") or current_price)
                    ask = float(ticker.get("ask") or current_price)
                    prev_c = self._tick_cache.get(clean_sym) or self._tick_cache.get(raw_sym)
                    high_wick = max(prev_c["high_wick"], ask, current_price) if prev_c and "high_wick" in prev_c else max(ask, current_price)
                    low_wick = min(prev_c["low_wick"], bid, current_price) if prev_c and "low_wick" in prev_c else min(bid, current_price)
                    tick_entry = {
                        "price": current_price,
                        "bid": bid,
                        "ask": ask,
                        "high_wick": current_price,
                        "low_wick": current_price,
                        "exchange_ts": now_ms,
                        "local_recv_ts": now_ms,
                        "ts": now_ms,
                    }
                    self._tick_cache[clean_sym] = tick_entry
                    if raw_sym != clean_sym:
                        self._tick_cache[raw_sym] = tick_entry

                # Catch interval wicks for SL/TP evaluation including TP2 (P1-37)
                eval_px = current_price
                if direction.upper() == "LONG":
                    worst_low = min(low_wick, bid, current_price)
                    best_high = max(high_wick, ask, current_price)
                    # Stop loss takes strict precedence (Capital Preservation)
                    if worst_low <= current_sl:
                        eval_px = worst_low
                    elif cur_state == TradeState.TP1_HIT.value and tp2 > 0.0 and best_high >= tp2:
                        eval_px = best_high
                    elif cur_state == TradeState.TP2_HIT.value and tp3 > 0.0 and best_high >= tp3:
                        eval_px = best_high
                    elif tp1 > 0.0 and best_high >= tp1:
                        eval_px = best_high
                else:
                    worst_high = max(high_wick, ask, current_price)
                    best_low = min(low_wick, bid, current_price)
                    # Short: stop loss takes precedence
                    if worst_high >= current_sl:
                        eval_px = worst_high
                    elif cur_state == TradeState.TP1_HIT.value and tp2 > 0.0 and best_low <= tp2:
                        eval_px = best_low
                    elif cur_state == TradeState.TP2_HIT.value and tp3 > 0.0 and best_low <= tp3:
                        eval_px = best_low
                    elif tp1 > 0.0 and best_low <= tp1:
                        eval_px = best_low

                # Venue-calibrated fee breakeven buffer
                epsilon = (
                    float(trade.get("be_epsilon"))
                    if trade.get("be_epsilon") is not None
                    else (
                        float(trade.get("epsilon"))
                        if trade.get("epsilon") is not None
                        else TradeStateMachine.get_be_epsilon_for_venue(venue)
                    )
                )

                eff_be_offset_r = float(trade.get("be_offset_r", self.be_offset_r))
                res = TradeStateMachine.evaluate_step(
                    direction=direction,
                    entry_price=entry_px,
                    initial_sl=initial_sl,
                    current_sl=current_sl,
                    tp1=tp1,
                    tp2=tp2,
                    current_price=eval_px,
                    current_state=cur_state,
                    epsilon=epsilon,
                    be_offset_r=eff_be_offset_r,
                )

                if (
                    not res.transitioned
                    and cur_state == TradeState.TP2_HIT.value
                    and tp3 > 0.0
                    and (
                        (direction.upper() == "LONG" and eval_px >= tp3)
                        or (direction.upper() == "SHORT" and eval_px <= tp3)
                    )
                ):
                    r_tp3 = TradeStateMachine.calculate_r_multiple(direction, entry_px, initial_sl, eval_px)
                    res = type(res)(
                        transitioned=True,
                        prev_state=cur_state,
                        new_state=TradeState.CLOSED.value,
                        current_price=eval_px,
                        new_sl=current_sl,
                        r_multiple=r_tp3,
                        alert_message=f"TP3 HIT ({r_tp3:+.2f}R). Paper trade closed at card prices.",
                        is_terminal=True,
                    )

                if res.transitioned:
                    tp1_frac, tp2_frac, _tp3_frac, is_two_tranche = resolve_trade_tranches(trade)
                    final_state = res.new_state
                    is_terminal = res.is_terminal
                    alert_msg = res.alert_message
                    persist_sl: float | None = res.new_sl

                    if res.new_state == TradeState.TP1_HIT.value and tp1_frac >= 0.999:
                        final_state = TradeState.CLOSED.value
                        is_terminal = True
                        persist_sl = None
                        alert_msg = (
                            f"🎯 TP1 HIT (+{res.r_multiple:.1f}R)! Book 100% single target. "
                            f"Trade fully closed at {format_price(res.current_price)}."
                        )
                    elif res.new_state == TradeState.TP2_HIT.value and is_two_tranche:
                        final_state = TradeState.CLOSED.value
                        is_terminal = True
                        persist_sl = None
                        alert_msg = (
                            f"🚀 TP2 HIT (+{res.r_multiple:.1f}R)! Book final {round(tp2_frac * 100)}% tranche. "
                            f"Trade fully closed at {format_price(res.current_price)}."
                        )

                    logger.info(
                        "trade_state_transition",
                        sig_id=sig_id,
                        prev=res.prev_state,
                        new=final_state,
                        price=res.current_price,
                        new_sl=res.new_sl,
                        r=res.r_multiple,
                    )
                    trade["state"] = final_state
                    if persist_sl is not None:
                        trade["current_sl"] = persist_sl

                    await self.db.update_signal_state(sig_id, final_state, sl=persist_sl)
                    await self.db.insert_transition(
                        sig_id=sig_id,
                        prev_state=res.prev_state,
                        new_state=final_state,
                        price=res.current_price,
                        sl=res.new_sl,
                        r_multiple=res.r_multiple,
                        message=alert_msg,
                        ts=now_ms,
                    )

                    evt = TrackerEvent(
                        sig_id=sig_id,
                        state=final_state,
                        symbol=symbol,
                        dir=direction,
                        current_price=res.current_price,
                        entry_price=entry_px,
                        current_sl=res.new_sl,
                        tp1=tp1,
                        tp2=tp2,
                        r_multiple=res.r_multiple,
                        message=alert_msg,
                        ts=now_ms,
                        filled_ts=int(trade.get("filled_ts_ms") or 0),
                    )
                    events.append(evt)

                    if self.nats is not None:
                        try:
                            await self.nats.publish(SUBJECT_TRACKER_EVENT, evt)
                        except Exception as nats_err:
                            logger.warning("failed_to_publish_tracker_event", error=str(nats_err))

                    if self.alert_callback is not None:
                        try:
                            await self.alert_callback(evt)
                        except Exception as cb_err:
                            logger.error("tracker_alert_callback_failed", error=str(cb_err))

                    _app_not = float(trade.get("approved_notional") or 0.0)
                    _base_qty = float(
                        trade.get("qty")
                        or (round(_app_not / entry_px, 8) if (_app_not > 0 and entry_px > 0) else 1.0)
                    )
                    _cur_rem = float(
                        trade["remaining_qty"] if trade.get("remaining_qty") is not None else _base_qty
                    )

                    if res.new_state in (TradeState.TP1_HIT.value, TradeState.TP2_HIT.value):
                        if res.new_state == TradeState.TP1_HIT.value:
                            _leg_qty = min(_cur_rem, round(_base_qty * tp1_frac, 8))
                            trade["remaining_qty"] = max(0.0, round(_cur_rem - _leg_qty, 8))
                        elif is_two_tranche:
                            _leg_qty = _cur_rem
                            trade["remaining_qty"] = 0.0
                        else:
                            _leg_qty = min(_cur_rem, round(_base_qty * tp2_frac, 8))
                            trade["remaining_qty"] = max(0.0, round(_cur_rem - _leg_qty, 8))
                        if self.pnl_ledger is not None and _leg_qty > 0.0 and res.current_price > 0.0:
                            try:
                                await self.pnl_ledger.record_trade(
                                    sig_id=sig_id,
                                    venue=venue,
                                    symbol=symbol,
                                    direction=direction,
                                    entry_px=entry_px,
                                    exit_px=res.current_price,
                                    qty=_leg_qty,
                                    initial_sl=initial_sl,
                                )
                            except Exception as ledger_err:
                                logger.error(
                                    "pnl_ledger_partial_tp_record_failed",
                                    sig_id=sig_id,
                                    state=final_state,
                                    error=str(ledger_err),
                                )

                    if is_terminal:
                        trade["remaining_qty"] = 0.0
                        if (
                            self.pnl_ledger is not None
                            and final_state in (TradeState.SL_HIT.value, TradeState.BE_HIT.value)
                            and _cur_rem > 0.0
                            and res.current_price > 0.0
                        ):
                            try:
                                await self.pnl_ledger.record_trade(
                                    sig_id=sig_id,
                                    venue=venue,
                                    symbol=symbol,
                                    direction=direction,
                                    entry_px=entry_px,
                                    exit_px=res.current_price,
                                    qty=_cur_rem,
                                    initial_sl=initial_sl,
                                )
                            except Exception as ledger_err:
                                logger.error(
                                    "pnl_ledger_auto_exit_record_failed",
                                    sig_id=sig_id,
                                    state=final_state,
                                    error=str(ledger_err),
                                )
                        self._active_trades.pop(sig_id, None)

                elif trade.get("swing_time_exit"):
                    trade["swing_time_exit"] = False
                    cur_r = TradeStateMachine.calculate_r_multiple(direction, entry_px, initial_sl, current_price)
                    await self.db.update_signal_state(sig_id, "CLOSED", sl=current_sl)
                    time_evt = TrackerEvent(
                        sig_id=sig_id,
                        state="CLOSED",
                        symbol=str(symbol),
                        dir=str(direction),
                        current_price=current_price,
                        entry_price=entry_px,
                        current_sl=current_sl,
                        tp1=tp1,
                        tp2=tp2,
                        r_multiple=cur_r,
                        message="Swing max-hold reached. Paper trade closed at card prices.",
                        ts=now_ms,
                        filled_ts=int(trade.get("filled_ts_ms") or 0),
                    )
                    events.append(time_evt)
                    if self.nats is not None:
                        try:
                            await self.nats.publish(SUBJECT_TRACKER_EVENT, time_evt)
                        except Exception as nats_err:
                            logger.warning("failed_to_publish_swing_time_exit", error=str(nats_err))
                    self._active_trades.pop(sig_id, None)
                else:
                    # v1.3 4-Hour Dead-Trade Time-Stop Advisory
                    cur_r = TradeStateMachine.calculate_r_multiple(direction, entry_px, initial_sl, current_price)
                    prev_max_r = float(trade.get("max_r_seen", 0.0) or 0.0)
                    max_r = max(prev_max_r, cur_r)
                    trade["max_r_seen"] = max_r
                    open_ts_ms = int(trade.get("filled_ts_ms") or trade.get("ts_utc") or now_ms)
                    age_hours = max(0.0, (now_ms - open_ts_ms) / 3_600_000.0)
                    strat_u = str(trade.get("strat_id") or trade.get("strat") or "").upper()
                    swing_hold = strat_u.startswith("E1") or strat_u.startswith("E2")
                    if swing_hold:
                        max_hold_h = 336.0
                        if strat_u.startswith("E1") and str(trade.get("dir") or "").upper() == "SHORT":
                            max_hold_h = 240.0
                        if age_hours >= max_hold_h:
                            trade["swing_time_exit"] = True
                    if (
                        cur_state == TradeState.ACTIVE.value
                        and not swing_hold
                        and not trade.get("time_stop_alerted")
                        and age_hours >= self.time_stop_hours
                        and max_r < self.time_stop_max_r
                        and abs(cur_r) < self.time_stop_abs_pnl_r
                    ):
                        trade["time_stop_alerted"] = True
                        ts_msg = (
                            f"⏱️ 4H DEAD-TRADE TIME-STOP ({age_hours:.1f}h): "
                            f"Max R={max_r:+.2f}R (< +{self.time_stop_max_r:.2f}R), "
                            f"Current={cur_r:+.2f}R (|PnL| < {self.time_stop_abs_pnl_r:.2f}R). "
                            f"Consider closing at market ({format_price(current_price)}) to free margin."
                        )
                        ts_evt = TrackerEvent(
                            sig_id=sig_id,
                            state="TIME_STOP_ADVISORY",
                            symbol=symbol,
                            dir=direction,
                            current_price=current_price,
                            entry_price=entry_px,
                            current_sl=current_sl,
                            tp1=tp1,
                            tp2=tp2,
                            r_multiple=cur_r,
                            message=ts_msg,
                            ts=now_ms,
                            filled_ts=int(trade.get("filled_ts_ms") or 0),
                        )
                        events.append(ts_evt)
                        if self.nats is not None:
                            try:
                                await self.nats.publish(SUBJECT_TRACKER_EVENT, ts_evt)
                            except Exception as nats_err:
                                logger.warning("failed_to_publish_time_stop_event", error=str(nats_err))
                        if self.alert_callback is not None:
                            try:
                                await self.alert_callback(ts_evt)
                            except Exception as cb_err:
                                logger.error("time_stop_alert_callback_failed", error=str(cb_err))

            except Exception:
                logger.error("error_evaluating_trade", sig_id=sig_id, exc_info=True)

        return events

    async def apply_swing_manage(self, payload: dict[str, Any]) -> None:
        """Apply a strategist swing SL update or exit. Telegram only on a >= 0.25R SL improvement."""
        sig_id = str(payload.get("sig_id") or "")
        trade = self._active_trades.get(sig_id)
        if not trade:
            return
        action = str(payload.get("action") or "")
        now_ms = int(time.time() * 1000)
        entry_px = float(trade.get("entry_price") or 0.0)
        initial_sl = float(trade.get("initial_sl") or trade.get("sl") or 0.0)
        current_sl = float(trade.get("current_sl") or trade.get("sl") or 0.0)
        risk = abs(entry_px - initial_sl)
        direction = str(trade.get("dir") or "LONG")
        if action == "SL":
            new_sl = float(payload.get("sl") or 0.0)
            if new_sl <= 0.0 or risk <= 0.0:
                return
            improved = (new_sl - current_sl) if direction.upper() == "LONG" else (current_sl - new_sl)
            if improved < 0.25 * risk:
                return
            trade["current_sl"] = new_sl
            trade["sl"] = new_sl
            await self.db.update_signal_state(sig_id, str(trade.get("state") or "ACTIVE"), sl=new_sl)
            evt = TrackerEvent(
                sig_id=sig_id,
                state="TRAIL_SL",
                symbol=str(trade.get("pair") or trade.get("symbol") or ""),
                dir=direction,
                current_price=float(trade.get("entry_price") or 0.0),
                entry_price=entry_px,
                current_sl=new_sl,
                tp1=float(trade.get("tp1") or 0.0),
                tp2=float(trade.get("tp2") or 0.0),
                r_multiple=0.0,
                message=f"Swing SL updated ({payload.get('reason') or 'SL'}).",
                ts=now_ms,
                filled_ts=int(trade.get("filled_ts_ms") or 0),
            )
            if self.alert_callback is not None:
                await self.alert_callback(evt)
            if self.nats is not None:
                await self.nats.publish(SUBJECT_TRACKER_EVENT, evt)
            return
        if action == "CLOSE":
            await self.db.update_signal_state(sig_id, "CLOSED", sl=current_sl)
            self._active_trades.pop(sig_id, None)
            evt = TrackerEvent(
                sig_id=sig_id,
                state="CLOSED",
                symbol=str(trade.get("pair") or trade.get("symbol") or ""),
                dir=direction,
                current_price=entry_px,
                entry_price=entry_px,
                current_sl=current_sl,
                tp1=float(trade.get("tp1") or 0.0),
                tp2=float(trade.get("tp2") or 0.0),
                r_multiple=0.0,
                message=f"Swing exit ({payload.get('reason') or 'CLOSE'}).",
                ts=now_ms,
                filled_ts=int(trade.get("filled_ts_ms") or 0),
            )
            if self.alert_callback is not None:
                await self.alert_callback(evt)
            if self.nats is not None:
                await self.nats.publish(SUBJECT_TRACKER_EVENT, evt)

    async def run(self) -> None:
        """Continuous polling loop for trade monitoring with live NATS tick stream subscription."""
        self._running = True
        logger.info("trade_tracker_started")
        await self.sync_from_db()

        if self.nats is not None:
            async def _on_tick(raw_bytes: bytes) -> None:
                try:
                    from edge.bus.schemas import Tick, decode
                    tick = decode(raw_bytes, Tick)
                    sym_norm = _normalize_key(tick.symbol, venue=tick.venue)
                    raw_sym = tick.symbol.upper().replace("/", "").replace(":", "").replace("-", "")
                    now_ms = int(time.time() * 1000)
                    watched = list(self._active_trades.values()) + list(self._pending_trades.values())
                    has_active = any(
                        _normalize_key(str(t.get("pair") or t.get("symbol") or ""), venue=str(t.get("venue", "coindcx"))) == sym_norm
                        or str(t.get("pair") or t.get("symbol") or "").upper().replace("/", "").replace(":", "").replace("-", "") == raw_sym
                        for t in watched
                    )
                    prev = self._tick_cache.get(sym_norm) or self._tick_cache.get(raw_sym)
                    if has_active and prev and "high_wick" in prev:
                        now_high = max(prev["high_wick"], tick.price)
                        now_low = min(prev["low_wick"], tick.price)
                    else:
                        now_high = tick.price
                        now_low = tick.price
                    entry = {
                        "price": tick.price,
                        "bid": tick.price,
                        "ask": tick.price,
                        "high_wick": now_high,
                        "low_wick": now_low,
                        "exchange_ts": tick.ts,
                        "local_recv_ts": now_ms,
                        "ts": now_ms,
                    }
                    self._tick_cache[sym_norm] = entry
                    if raw_sym != sym_norm:
                        self._tick_cache[raw_sym] = entry
                except Exception as exc:
                    logger.warning(f"[TRACKER] Error handling tick in cache: {exc}")

            try:
                await self.nats.subscribe("v2.tick.>", _on_tick)
                logger.info("trade_tracker_subscribed_to_ticks")
            except Exception as e:
                logger.warning("trade_tracker_nats_sub_failed", error=str(e))

        while self._running:
            try:
                await self.evaluate_active_trades()
                await asyncio.sleep(self.poll_interval_s)
            except asyncio.CancelledError:
                break
            except Exception:
                logger.error("trade_tracker_loop_error", exc_info=True)
                await asyncio.sleep(3.0)

    def get_cached_mid_price(self, symbol: str, venue: str = "coindcx") -> float:
        """Return cached mid/last price for symbol if available and positive, else 0.0."""
        clean_sym = _normalize_key(symbol, venue=venue)
        raw_sym = symbol.upper().replace("/", "").replace(":", "").replace("-", "")
        cached = self._tick_cache.get(clean_sym) or self._tick_cache.get(raw_sym)
        if not cached:
            return 0.0
        bid = float(cached.get("bid") or 0.0)
        ask = float(cached.get("ask") or 0.0)
        if bid > 0.0 and ask > 0.0:
            return (bid + ask) / 2.0
        px = float(cached.get("price") or 0.0)
        return px if px > 0.0 else 0.0

    def stop(self) -> None:
        self._running = False

    async def close(self) -> None:
        self.stop()
        if self.ccxt is not None and hasattr(self.ccxt, "close"):
            try:
                await self.ccxt.close()
            except Exception as exc:
                logger.warning("trade_tracker_ccxt_close_error", error=str(exc))
