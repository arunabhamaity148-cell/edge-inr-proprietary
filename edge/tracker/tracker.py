"""A8 (Tracker Agent) - Real-time Position & Trade Lifecycle Tracker.

Continuously tracks active trades against live market prices via MCP CCXT.
Drives state machine transitions:
- ACTIVE -> TP1_HIT (+1.5R): Books 50%, automatically moves SL to Breakeven.
- TP1_HIT -> TP2_HIT (+3.0R): Books 30%, trails SL to TP1.
- ACTIVE -> SL_HIT (-1.0R): Closes trade on risk stop.
- TP1_HIT -> BE_HIT (0.0R): Protects capital at Breakeven.
Emits TrackerEvent structs over NATS to A9 (Eval Curator / Telegram).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Coroutine
from typing import Any

import structlog

from edge.bus.nats_client import AsyncNatsBus
from edge.bus.schemas import TrackerEvent, encode
from edge.bus.subjects import SUBJECT_TRACKER_EVENT
from edge.mcp.ccxt_client import MCPCCXTClient
from edge.store.db import Database
from edge.tracker.state_machine import TradeState, TradeStateMachine

logger = structlog.get_logger("tracker.agent")


class TradeTracker:
    """Agent A8: Active Trade State Machine & Position Sentinel."""

    def __init__(
        self,
        db: Database,
        nats_client: AsyncNatsBus | None = None,
        ccxt_client: MCPCCXTClient | None = None,
        poll_interval_s: float = 0.5,
        alert_callback: Callable[[TrackerEvent], Coroutine[Any, Any, None]] | None = None,
    ) -> None:
        self.db = db
        self.nats = nats_client
        self.ccxt = ccxt_client or MCPCCXTClient()
        self.poll_interval_s = poll_interval_s
        self.alert_callback = alert_callback
        self._running = False
        self._active_trades: dict[str, dict[str, Any]] = {}
        self._tick_cache: dict[str, dict[str, float]] = {}

    async def register_signal(self, sig: dict[str, Any]) -> None:
        """Register a new fired signal for real-time tracking."""
        sig_id = sig["sig_id"]
        # Ensure initial state is ACTIVE
        sig["state"] = TradeState.ACTIVE.value
        sig["current_sl"] = float(sig["sl"])
        sig["initial_sl"] = float(sig["sl"])
        sig["entry_price"] = float(sig.get("entry_price") or (sig["entry_lo"] + sig["entry_hi"]) / 2.0)
        self._active_trades[sig_id] = sig
        logger.info("trade_registered_for_tracking", sig_id=sig_id, pair=sig.get("pair"))

    async def sync_from_db(self) -> None:
        """Load any open/active trades from SQLite."""
        try:
            records = await self.db.get_active_signals()
            for r in records:
                sig_id = r["sig_id"]
                if sig_id not in self._active_trades:
                    r["current_sl"] = float(r["sl"])
                    r["initial_sl"] = float(r["sl"])
                    r["entry_price"] = float((r["entry_lo"] + r["entry_hi"]) / 2.0)
                    self._active_trades[sig_id] = r
            logger.info("synced_active_trades_from_db", count=len(self._active_trades))
        except Exception as exc:
            logger.error("failed_to_sync_trades_from_db", error=str(exc))

    async def evaluate_active_trades(self) -> list[TrackerEvent]:
        """Poll market prices and evaluate state machine transitions for all active trades."""
        events: list[TrackerEvent] = []
        now_ms = int(time.time() * 1000)

        for sig_id, trade in list(self._active_trades.items()):
            symbol = trade.get("pair") or trade.get("symbol") or "BTCINR"
            venue = trade.get("venue") or "coindcx"
            direction = trade.get("dir", "LONG")
            entry_px = float(trade.get("entry_price", trade.get("entry_lo", 0.0)))
            initial_sl = float(trade.get("initial_sl", trade.get("sl", 0.0)))
            current_sl = float(trade.get("current_sl", trade.get("sl", 0.0)))
            tp1 = float(trade.get("tp1", 0.0))
            tp2 = float(trade.get("tp2", 0.0))
            cur_state = trade.get("state", TradeState.ACTIVE.value)

            try:
                clean_sym = symbol.upper().replace("/", "").replace(":", "").replace("-", "")
                cached_tick = self._tick_cache.get(clean_sym)
                if cached_tick and (now_ms - cached_tick.get("ts", 0)) < 15000:
                    current_price = float(cached_tick["price"])
                    bid = float(cached_tick.get("bid", current_price))
                    ask = float(cached_tick.get("ask", current_price))
                    high_wick = float(cached_tick.get("high_wick", current_price))
                    low_wick = float(cached_tick.get("low_wick", current_price))
                    # Reset interval wicks after evaluation so next interval samples fresh extrema
                    cached_tick["high_wick"] = current_price
                    cached_tick["low_wick"] = current_price
                else:
                    ticker = await self.ccxt.get_ticker(symbol, venue)
                    current_price = float(ticker.get("price", 0.0))
                    if current_price <= 0:
                        continue
                    bid = float(ticker.get("bid") or current_price)
                    ask = float(ticker.get("ask") or current_price)
                    # Maintain rolling extrema in _tick_cache for REST polling as well
                    prev_c = self._tick_cache.get(clean_sym)
                    high_wick = max(prev_c["high_wick"], ask, current_price) if prev_c and "high_wick" in prev_c else max(ask, current_price)
                    low_wick = min(prev_c["low_wick"], bid, current_price) if prev_c and "low_wick" in prev_c else min(bid, current_price)
                    self._tick_cache[clean_sym] = {
                        "price": current_price,
                        "bid": bid,
                        "ask": ask,
                        "high_wick": current_price,
                        "low_wick": current_price,
                        "ts": now_ms,
                    }

                # Catch interval wicks for SL/TP evaluation with strict Risk Stop Loss precedence
                eval_px = current_price
                if direction.upper() == "LONG":
                    worst_low = min(low_wick, bid, current_price)
                    best_high = max(high_wick, ask, current_price)
                    # Check worst-case low wick against stop first (Axiom A1: Capital Preservation)
                    if worst_low <= current_sl:
                        eval_px = worst_low
                    elif best_high >= tp1:
                        eval_px = best_high
                else:
                    worst_high = max(high_wick, ask, current_price)
                    best_low = min(low_wick, bid, current_price)
                    # Short: check worst-case high wick against stop first
                    if worst_high >= current_sl:
                        eval_px = worst_high
                    elif best_low <= tp1:
                        eval_px = best_low

                # Venue-calibrated fee breakeven buffer (Binance Futures=15 bps, CoinDCX Futures=15 bps)
                epsilon = (
                    float(trade.get("be_epsilon"))
                    if trade.get("be_epsilon") is not None
                    else (
                        float(trade.get("epsilon"))
                        if trade.get("epsilon") is not None
                        else TradeStateMachine.get_be_epsilon_for_venue(venue)
                    )
                )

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
                )

                if res.transitioned:
                    logger.info(
                        "trade_state_transition",
                        sig_id=sig_id,
                        prev=res.prev_state,
                        new=res.new_state,
                        price=res.current_price,
                        new_sl=res.new_sl,
                        r=res.r_multiple,
                    )
                    # Update local state
                    trade["state"] = res.new_state
                    trade["current_sl"] = res.new_sl

                    # Persist to database
                    await self.db.update_signal_state(sig_id, res.new_state, sl=res.new_sl)
                    await self.db.insert_transition(
                        sig_id=sig_id,
                        prev_state=res.prev_state,
                        new_state=res.new_state,
                        price=res.current_price,
                        sl=res.new_sl,
                        r_multiple=res.r_multiple,
                        message=res.alert_message,
                        ts=now_ms,
                    )

                    evt = TrackerEvent(
                        sig_id=sig_id,
                        state=res.new_state,
                        symbol=symbol,
                        dir=direction,
                        current_price=res.current_price,
                        entry_price=entry_px,
                        current_sl=res.new_sl,
                        tp1=tp1,
                        tp2=tp2,
                        r_multiple=res.r_multiple,
                        message=res.alert_message,
                        ts=now_ms,
                    )
                    events.append(evt)

                    # Publish to NATS if connected
                    if self.nats is not None:
                        try:
                            await self.nats.publish(SUBJECT_TRACKER_EVENT, encode(evt))
                        except Exception as nats_err:
                            logger.warning("failed_to_publish_tracker_event", error=str(nats_err))

                    # Direct callback if registered
                    if self.alert_callback is not None:
                        try:
                            await self.alert_callback(evt)
                        except Exception as cb_err:
                            logger.error("tracker_alert_callback_failed", error=str(cb_err))

                    # Remove from active memory if reached a terminal state
                    if res.is_terminal:
                        self._active_trades.pop(sig_id, None)

            except Exception:
                logger.error("error_evaluating_trade", sig_id=sig_id, exc_info=True)

        return events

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
                    sym_norm = tick.symbol.upper().replace("/", "").replace(":", "").replace("-", "")
                    prev = self._tick_cache.get(sym_norm)
                    now_high = max(prev["high_wick"], tick.price) if prev and "high_wick" in prev else tick.price
                    now_low = min(prev["low_wick"], tick.price) if prev and "low_wick" in prev else tick.price
                    self._tick_cache[sym_norm] = {
                        "price": tick.price,
                        "bid": tick.price,
                        "ask": tick.price,
                        "high_wick": now_high,
                        "low_wick": now_low,
                        "ts": tick.ts,
                    }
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

    def stop(self) -> None:
        self._running = False
