"""EDGE Trade Tracker Service Main Entry Point (Process A8).

Blueprint §1.6, §4.2 & Axiom A1/A8:
- Real-time Position & Trade Lifecycle Tracker.
- Subscribes to Veto clearance events (edge.veto.decision, v2.veto) to register cleared signals in PENDING state.
- Subscribes to execution fills (edge.execution.fill) and operator journal acks (edge.journal.ack).
- Transitions trades from PENDING -> ACTIVE only on verified execution fills (P0-08).
- Transitions unexecuted PENDING signals to STALE once TTL expires (P0-08).
- Subscribes to tick streams (v2.tick.>) to evaluate state machine transitions against TP1, TP2, SL, BE.
- Records all state transitions in SQLite database (Sole writer on signals table).
- Computes realized PnL on trade closure and feeds PnLLedger.
- Emits TrackerEvent structs over NATS (edge.tracker.event, v2.trade.event).
- Emits heartbeats to edge.health.beat.
"""

from __future__ import annotations

import asyncio
import gc
import json
import os
import signal
import time
from collections import deque
from typing import TYPE_CHECKING, Any

import msgspec

from edge.common.loop import setup_event_loop

setup_event_loop()

from edge.bus.nats_client import AsyncNatsBus
from edge.bus.schemas import (
    PASSING_VETO_ACTIONS,
    Heartbeat,
    JournalAck,
    Kill,
    OrderFill,
    VetoDecision,
    decode,
)
from edge.bus.subjects import (
    SUBJECT_CMD_KILLSWITCH,
    SUBJECT_EXECUTION_FILL,
    SUBJECT_HEALTH_BEAT,
    SUBJECT_JOURNAL_ACK,
    SUBJECT_V2_VETO,
    SUBJECT_VETO_DECISION,
)
from edge.common.logger import MemoryBreaker, get_rss_kb, resolve_memory_limit, setup_logger
from edge.config import load_config
from edge.risk.pnl_ledger import PnLLedger
from edge.store.db import Database, init_db
from edge.tracker.state_machine import TradeStateMachine
from edge.tracker.tracker import TradeTracker, resolve_trade_tranches

if TYPE_CHECKING:
    pass

logger = setup_logger("edge.tracker")


class TrackerService:
    """Coordinates TradeTracker with NATS event streams, database, and killswitch."""

    def __init__(
        self,
        tracker: TradeTracker,
        db: Database,
        bus: AsyncNatsBus,
        pnl_ledger: PnLLedger | None = None,
    ) -> None:
        self.tracker = tracker
        self.db = db
        self.bus = bus
        self.pnl_ledger = pnl_ledger
        if self.pnl_ledger is not None and getattr(self.tracker, "pnl_ledger", None) is None:
            self.tracker.pnl_ledger = self.pnl_ledger
        self.paused: bool = False
        self._last_event_ts: float = time.time()
        self._processed_sig_ids: deque[str] = deque(maxlen=500)
        self._processed_sig_set: set[str] = set()

    async def on_swing_manage_msg(self, raw_bytes: bytes) -> None:
        try:
            payload = json.loads(raw_bytes.decode("utf-8"))
            if isinstance(payload, dict):
                await self.tracker.apply_swing_manage(payload)
        except Exception as exc:
            logger.error(f"[TRACKER] Swing manage decode error: {exc}")

    async def on_veto_decision_msg(self, raw_bytes: bytes) -> None:
        """Register newly approved candidate signals in PENDING state awaiting fill (P0-08, R10)."""
        self._last_event_ts = time.time()
        if self.paused:
            logger.info("[TRACKER] Veto decision ignored: Tracker paused by killswitch.")
            return

        try:
            decision = decode(raw_bytes, VetoDecision)
            if not decision.passed or decision.action not in PASSING_VETO_ACTIONS:
                return
            cand_guard = decision.candidate
            if cand_guard is not None and str(getattr(cand_guard, "strat", "")).upper().startswith("S4"):
                logger.info(f"[TRACKER] S4 decision #{decision.sig_id} ignored: S4 is disabled.")
                return

            if decision.sig_id in self._processed_sig_set:
                logger.debug(f"[TRACKER] Duplicate veto decision #{decision.sig_id} skipped.")
                return
            self._processed_sig_set.add(decision.sig_id)
            self._processed_sig_ids.append(decision.sig_id)
            if len(self._processed_sig_ids) == self._processed_sig_ids.maxlen:
                self._processed_sig_set = set(self._processed_sig_ids)

            c = decision.candidate
            if c is None:
                return

            tp1 = c.tp[0] if len(c.tp) > 0 else 0.0
            tp2 = c.tp[1] if len(c.tp) > 1 else 0.0
            tp3 = c.tp[2] if len(c.tp) > 2 else 0.0

            sub_scores_dict: dict[str, Any] = {}
            if isinstance(c.sub_scores, msgspec.Struct):
                sub_scores_dict = msgspec.structs.asdict(c.sub_scores)
            elif hasattr(c.sub_scores, "to_dict"):
                sub_scores_dict = c.sub_scores.to_dict()
            elif isinstance(c.sub_scores, dict):
                sub_scores_dict = c.sub_scores

            # Apply approved notional and risk percentage from VetoDecision (P0-11, R11)
            app_notional = getattr(decision, "approved_notional", c.notional_inr * decision.size_multiplier)
            app_risk_pct = getattr(decision, "approved_risk_pct", c.risk_pct * decision.size_multiplier)

            tp_pct_list = [float(x) for x in (getattr(c, "tp_pct", None) or [])]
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
                "initial_sl": float(c.sl),
                "entry_price": float((c.entry_lo + c.entry_hi) / 2.0),
                "tp1": float(tp1),
                "tp2": float(tp2),
                "tp3": float(tp3),
                "tp_pct": json.dumps(tp_pct_list) if tp_pct_list else "",
                "r_multiple": 0.0,
                "size_pct": float(app_risk_pct),
                "approved_notional": float(app_notional),
                "approved_risk_pct": float(app_risk_pct),
                "conf_raw": float(c.conf_raw),
                "conf_cal": float(getattr(decision, "conf_cal", c.conf_raw)),
                "conf_final": float(decision.conf_final if decision.conf_final is not None else c.conf_raw),
                "sub_scores": json.dumps(sub_scores_dict),
                "veto_hash": decision.veto_hash or "",
                "news_clearance_id": getattr(decision, "news_clearance_id", ""),
                "ttl_s": int(c.ttl_s),
                "state": "PENDING",  # Strictly PENDING until verified fill (P0-08)
                "cohort": getattr(decision, "cohort", "") or "",
                "created_at": int(time.time() * 1000),
            }

            # Tracker is sole writer on signals table (P1-39)
            await self.db.insert_signal(sig_dict)
            await self.tracker.register_signal(sig_dict)
            logger.info(f"[TRACKER] Registered signal #{c.sig_id} ({c.pair} {c.dir}) in PENDING state (TTL {c.ttl_s}s).")
        except Exception as e:
            logger.error(f"[TRACKER] Error registering veto decision signal: {e}", exc_info=True)

    async def on_execution_fill_msg(self, raw_bytes: bytes) -> None:
        """Handle execution fill report and transition PENDING -> ACTIVE (P0-08, P1-05)."""
        self._last_event_ts = time.time()
        sig_id = ""
        px = 0.0
        qty = 0.0
        status = ""
        try:
            fill = decode(raw_bytes, OrderFill)
            sig_id = fill.sig_id
            px = fill.fill_price
            qty = fill.fill_qty
            status = str(getattr(fill, "status", "") or "").strip().upper()
        except Exception:
            try:
                payload = json.loads(raw_bytes.decode("utf-8"))
                sig_id = str(payload.get("sig_id", ""))
                px = float(payload.get("px", payload.get("fill_price", 0.0)))
                qty = float(payload.get("qty", payload.get("fill_qty", 0.0)))
                status = str(payload.get("status", "") or "").strip().upper()
            except Exception as e:
                logger.debug(f"[TRACKER] Execution fill decode notice: {e}")
                return

        if status in ("REJECTED", "CANCELLED", "CANCELED", "EXPIRED", "FAILED"):
            logger.warning(f"[TRACKER] Ignoring non-filled OrderFill #{sig_id} with status={status}.")
            return

        if sig_id and px > 0:
            confirmed = await self.tracker.confirm_fill(sig_id, fill_price=px, fill_qty=qty)
            if confirmed:
                logger.info(f"[TRACKER] OrderFill confirmed for #{sig_id} at {px:,.2f} (qty={qty}) -> ACTIVE.")

    async def on_journal_ack_msg(self, raw_bytes: bytes) -> None:
        """Handle human operator journal ack (P1-04: uses ack.price, handles FILL and CLOSE)."""
        self._last_event_ts = time.time()
        try:
            ack = decode(raw_bytes, JournalAck)
            sig_id = ack.sig_id
            action = ack.action.upper()

            if action == "FILL":
                confirmed = await self.tracker.confirm_fill(sig_id, fill_price=ack.price, fill_qty=ack.qty or 0.0)
                if confirmed:
                    logger.info(f"[TRACKER] JournalAck FILL confirmed for #{sig_id} at {ack.price:,.2f} -> ACTIVE.")

            elif action in ("CANCEL", "CANCELLED"):
                self.tracker._pending_trades.pop(sig_id, None)
                self.tracker._active_trades.pop(sig_id, None)
                await self.db.update_signal_state(sig_id, "CANCELLED")
                logger.info(f"[TRACKER] Trade #{sig_id} marked CANCELLED via journal ack.")

            elif action.startswith("TP"):
                stage = ack.tp_stage if getattr(ack, "tp_stage", 0) > 0 else (
                    int(action[2:]) if len(action) > 2 and action[2:].isdigit() else 1
                )
                trade = self.tracker._active_trades.get(sig_id)
                if trade is None:
                    trade = self.tracker._pending_trades.get(sig_id)
                trade_meta = trade
                if trade_meta is None and hasattr(self.db, "get_signal"):
                    trade_meta = await self.db.get_signal(sig_id)

                tp1_frac, tp2_frac, tp3_frac, is_two_tranche = resolve_trade_tranches(trade_meta)
                exit_px = ack.price if ack.price > 0 else (
                    float(trade_meta.get(f"tp{stage}") or 0.0) if trade_meta else 0.0
                )

                if stage == 1:
                    new_sl: float | None = None
                    if trade:
                        entry_px = float(trade.get("entry_price") or trade.get("entry_lo") or 0.0)
                        if entry_px > 0:
                            venue = str(trade.get("venue", "coindcx"))
                            eps = TradeStateMachine.get_be_epsilon_for_venue(venue)
                            be_buf = (entry_px * eps) if (0.0 < eps < 1.0) else eps
                            dir_u = str(trade.get("dir", "LONG")).upper()
                            new_sl = (entry_px + be_buf) if dir_u == "LONG" else (entry_px - be_buf)
                            trade["current_sl"] = new_sl
                        trade["state"] = "TP1_HIT"
                    await self.db.update_signal_state(sig_id, "TP1_HIT", sl=new_sl)
                elif stage == 2 and not is_two_tranche:
                    new_sl_2: float | None = None
                    if trade:
                        tp1_val = float(trade.get("tp1") or 0.0)
                        if tp1_val > 0:
                            new_sl_2 = tp1_val
                            trade["current_sl"] = tp1_val
                        trade["state"] = "TP2_HIT"
                    await self.db.update_signal_state(sig_id, "TP2_HIT", sl=new_sl_2)
                else:
                    self.tracker._active_trades.pop(sig_id, None)
                    self.tracker._pending_trades.pop(sig_id, None)
                    await self.db.update_signal_state(sig_id, "CLOSED")

                logger.info(f"[TRACKER] Trade #{sig_id} TP{stage} ack processed (exit_px={exit_px:,.2f}).")

                if trade and self.pnl_ledger and exit_px > 0:
                    entry_px = float(trade.get("entry_price") or trade.get("entry_lo", exit_px))
                    initial_sl = float(trade.get("initial_sl") or trade.get("sl", entry_px))
                    _app_not = float(trade.get("approved_notional") or 0.0)
                    base_qty = float(
                        trade.get("qty") or (round(_app_not / entry_px, 8) if (_app_not > 0 and entry_px > 0) else 1.0)
                    )
                    cur_rem = float(trade["remaining_qty"] if trade.get("remaining_qty") is not None else base_qty)
                    if stage == 1:
                        frac = tp1_frac
                        tp_qty = float(ack.qty) if (ack.qty and ack.qty > 0) else round(base_qty * frac, 8)
                        trade["remaining_qty"] = max(0.0, round(cur_rem - tp_qty, 8))
                    elif stage == 2 and is_two_tranche:
                        tp_qty = float(ack.qty) if (ack.qty and ack.qty > 0) else cur_rem
                        trade["remaining_qty"] = 0.0
                    elif stage == 2:
                        frac = tp2_frac
                        tp_qty = float(ack.qty) if (ack.qty and ack.qty > 0) else round(base_qty * frac, 8)
                        trade["remaining_qty"] = max(0.0, round(cur_rem - tp_qty, 8))
                    else:
                        frac = tp3_frac
                        tp_qty = float(ack.qty) if (ack.qty and ack.qty > 0) else cur_rem
                        trade["remaining_qty"] = 0.0
                    dir_str = str(trade.get("dir", "LONG"))
                    sym = str(trade.get("pair") or trade.get("symbol") or "BTC_USDT")
                    venue = str(trade.get("venue", "coindcx"))
                    await self.pnl_ledger.record_trade(
                        sig_id=sig_id,
                        venue=venue,
                        symbol=sym,
                        direction=dir_str,
                        entry_px=entry_px,
                        exit_px=exit_px,
                        qty=tp_qty,
                        initial_sl=initial_sl,
                    )

            elif action in ("CLOSE", "CLOSED", "SL"):
                trade = self.tracker._active_trades.pop(sig_id, None)
                if trade is None:
                    trade = self.tracker._pending_trades.pop(sig_id, None)

                # Fix P1-04 & P0 #5: /close uses live/cached mid price instead of current_sl when price == 0.0
                if ack.price > 0:
                    exit_px = float(ack.price)
                elif action == "SL":
                    exit_px = float(trade.get("current_sl", 0.0) if trade else 0.0)
                else:
                    exit_px = 0.0
                    trade_meta = trade
                    if trade_meta is None and hasattr(self.db, "get_signal"):
                        trade_meta = await self.db.get_signal(sig_id)
                    if trade_meta:
                        sym_fb = str(trade_meta.get("pair") or trade_meta.get("symbol") or "")
                        venue_fb = str(trade_meta.get("venue") or "coindcx")
                        if sym_fb and hasattr(self.tracker, "get_cached_mid_price"):
                            exit_px = float(self.tracker.get_cached_mid_price(sym_fb, venue_fb) or 0.0)
                        if exit_px <= 0.0 and sym_fb and getattr(self.tracker, "ccxt", None) is not None:
                            try:
                                ticker = await asyncio.wait_for(self.tracker.ccxt.get_ticker(sym_fb, venue_fb), timeout=1.5)
                                if isinstance(ticker, dict):
                                    bid = float(ticker.get("bid") or 0.0)
                                    ask = float(ticker.get("ask") or 0.0)
                                    if bid > 0.0 and ask > 0.0:
                                        exit_px = (bid + ask) / 2.0
                                    else:
                                        exit_px = float(ticker.get("price") or 0.0)
                            except Exception as exc:
                                logger.debug(f"[TRACKER] Live mid lookup failed for #{sig_id} close: {exc}")

                await self.db.update_signal_state(sig_id, "CLOSED")
                logger.info(f"[TRACKER] Trade #{sig_id} marked CLOSED via journal ack (exit_px={exit_px:,.2f}).")

                # Record realized P&L for remaining open quantity only (avoids double-count after /tp)
                if trade and self.pnl_ledger and exit_px > 0:
                    entry_px = float(trade.get("entry_price") or trade.get("entry_lo", exit_px))
                    initial_sl = float(trade.get("initial_sl") or trade.get("sl", entry_px))
                    _app_not = float(trade.get("approved_notional") or 0.0)
                    _base_qty = float(trade.get("qty") or (round(_app_not / entry_px, 8) if (_app_not > 0 and entry_px > 0) else 1.0))
                    _rem_qty = float(trade["remaining_qty"] if trade.get("remaining_qty") is not None else _base_qty)
                    qty = float(ack.qty) if (ack.qty and ack.qty > 0 and not (ack.qty == 1.0 and abs(_rem_qty - 1.0) > 0.01)) else _rem_qty
                    if qty > 0:
                        trade["remaining_qty"] = max(0.0, round(_rem_qty - qty, 8))
                        dir_str = trade.get("dir", "LONG")
                        sym = trade.get("pair") or trade.get("symbol") or "BTC_USDT"
                        venue = trade.get("venue", "coindcx")
                        await self.pnl_ledger.record_trade(
                            sig_id=sig_id,
                            venue=venue,
                            symbol=sym,
                            direction=dir_str,
                            entry_px=entry_px,
                            exit_px=exit_px,
                            qty=qty,
                            initial_sl=initial_sl,
                        )
        except Exception as e:
            logger.error(f"[TRACKER] Journal ack processing error: {e}", exc_info=True)

    async def on_killswitch_msg(self, raw_bytes: bytes) -> None:
        """Emergency killswitch event handler."""
        try:
            kill = decode(raw_bytes, Kill)
            action = str(getattr(kill, "action", "") or "").strip().upper()
            is_halt = bool(kill.state) or action in ("HALT", "KILL", "PAUSE")
            if is_halt:
                from edge.store.db import stale_halt_superseded

                db_path = getattr(self.db, "db_path", "/var/lib/edge/edge.db")
                if await stale_halt_superseded(db_path, int(getattr(kill, "ts", 0) or 0)):
                    logger.warning("[TRACKER] Ignoring stale killswitch halt ts=%s; SQLite killswitch is already clear.", getattr(kill, "ts", 0))
                    return
                self.paused = True
                logger.warning(f"[TRACKER] 🛑 Killswitch triggered ({kill.reason}). Halting active trade additions.")
            else:
                if action and action not in ("RESUME", "UNPAUSE", "START", "NORMAL", "CLEAR"):
                    return
                self.paused = False
                logger.info("[TRACKER] ▶️ Killswitch resumed. Resuming normal trade tracking.")
        except Exception as e:
            logger.error(f"[TRACKER] Killswitch decode error: {e}")

    async def on_positions_request(self, raw_bytes: bytes) -> bytes:
        """Handle request for current active tracked positions."""
        trades = list(self.tracker._active_trades.values())
        return json.dumps(trades).encode("utf-8")


async def main() -> None:
    logger.info("[TRACKER] Starting EDGE Trade Tracker Service (Process A8)...")
    gc.set_threshold(1000, 12, 12)

    cfg = load_config()
    db = await init_db(cfg.db.path)
    pnl_ledger = PnLLedger.from_config(cfg)
    await pnl_ledger.initialize()

    bus = AsyncNatsBus(url=cfg.nats.url, env=cfg.env)
    await bus.connect()

    tracker = TradeTracker(db=db, nats_client=bus, poll_interval_s=1.0, pnl_ledger=pnl_ledger)
    svc = TrackerService(tracker, db, bus, pnl_ledger=pnl_ledger)

    try:
        ks_val = await db.get_config("killswitch")
        if ks_val in ("1", "true", "True", "ON", "kill"):
            svc.paused = True
            logger.critical("[TRACKER] Restored active KILLSWITCH from SQLite config on startup.")
    except Exception as exc:
        svc.paused = True
        logger.critical(f"[TRACKER] Failed to read killswitch from DB on startup, failing closed: {exc}")

    tracker_max_mb, tracker_limit_source = resolve_memory_limit(
        getattr(getattr(cfg, "resources", None), "memory_max_mb", None),
        default_max_mb=320,
        env_var="EDGE_TRACKER_MEMORY_MAX_MB",
    )
    tracker_kill_ratio = 0.74
    for ratio_env in ("EDGE_TRACKER_MEMORY_KILL_RATIO", "EDGE_MEMORY_KILL_RATIO"):
        raw_ratio = os.getenv(ratio_env, "").strip()
        if raw_ratio:
            try:
                parsed_ratio = float(raw_ratio)
                if 0.50 < parsed_ratio <= 1.0:
                    tracker_kill_ratio = parsed_ratio
                    break
            except ValueError as exc:
                logger.warning(f"[TRACKER] Ignoring invalid {ratio_env}='{raw_ratio}': {exc}")
    logger.info(
        "[TRACKER] MemoryBreaker limit %s MB source=%s kill_ratio=%.2f threshold_kb=%s",
        tracker_max_mb,
        tracker_limit_source,
        tracker_kill_ratio,
        int(tracker_max_mb * 1024 * tracker_kill_ratio),
    )
    breaker = MemoryBreaker(
        memory_max_mb=tracker_max_mb,
        kill_ratio=tracker_kill_ratio,
        proc_name="A8:tracker",
    )

    async def heartbeat_loop() -> None:
        logger.info("[TRACKER] Heartbeat loop started (proc=A8:tracker).")
        while True:
            breaker.check_or_exit()
            try:
                now_ms = int(time.time() * 1000)
                rss = get_rss_kb()
                lag = max(0, int((time.time() - svc._last_event_ts) * 1000))
                last_event = int(svc._last_event_ts * 1000)

                hb_a8 = Heartbeat(
                    proc="A8:tracker",
                    ts=now_ms,
                    rss_kb=rss,
                    lag_ms=lag,
                    last_bar_ts=last_event,
                    status="OK",
                )
                await asyncio.wait_for(bus.publish(SUBJECT_HEALTH_BEAT, hb_a8), timeout=3.0)

                hb_legacy = Heartbeat(
                    proc="tracker",
                    ts=now_ms,
                    rss_kb=rss,
                    lag_ms=lag,
                    last_bar_ts=last_event,
                    status="OK",
                )
                await asyncio.wait_for(bus.publish(SUBJECT_HEALTH_BEAT, hb_legacy), timeout=3.0)

                await asyncio.sleep(30.0)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"[TRACKER] Heartbeat emission error: {e}")
                await asyncio.sleep(5.0)

    hb_task = asyncio.create_task(heartbeat_loop())

    # Subscribe to veto decisions to register newly cleared signals
    await bus.subscribe(SUBJECT_VETO_DECISION, svc.on_veto_decision_msg)
    await bus.subscribe(SUBJECT_V2_VETO, svc.on_veto_decision_msg)

    # Subscribe to execution fills and operator journal acks
    await bus.subscribe(SUBJECT_EXECUTION_FILL, svc.on_execution_fill_msg)
    await bus.subscribe(SUBJECT_JOURNAL_ACK, svc.on_journal_ack_msg)

    # Subscribe to emergency killswitch (deliver_policy="last" syncs latest active halt)
    await bus.subscribe(SUBJECT_CMD_KILLSWITCH, svc.on_killswitch_msg, deliver_policy="last")

    # Subscribe to positions queries for Telegram Bridge
    await bus.subscribe("edge.tracker.positions", svc.on_positions_request)
    await bus.subscribe("edge.swing.manage", svc.on_swing_manage_msg)

    logger.info("[TRACKER] Subscribed to veto decisions, execution fills, journal acks, killswitch, and positions queries.")

    tracker_task = asyncio.create_task(tracker.run())

    stop_event = asyncio.Event()

    def _on_shutdown_signal(sig_name: str) -> None:
        logger.info(f"[TRACKER] Received {sig_name}. Initiating clean shutdown...")
        stop_event.set()

    loop = asyncio.get_running_loop()
    for sig_name in ("SIGTERM", "SIGINT"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                loop.add_signal_handler(sig, lambda s=sig_name: _on_shutdown_signal(s))
            except (NotImplementedError, RuntimeError):
                try:
                    signal.signal(sig, lambda s, f, n=sig_name: _on_shutdown_signal(n))
                except Exception as exc:
                    _ = exc

    try:
        await stop_event.wait()
    except asyncio.CancelledError:
        logger.info("[TRACKER] Main task cancelled.")
    finally:
        logger.info("[TRACKER] Cleaning up resources...")
        tracker.stop()
        if not tracker_task.done():
            tracker_task.cancel()
            try:
                await asyncio.wait_for(tracker_task, timeout=1.5)
            except (TimeoutError, asyncio.CancelledError) as exc:
                _ = exc

        if not hb_task.done():
            hb_task.cancel()
            try:
                await asyncio.wait_for(hb_task, timeout=1.0)
            except (TimeoutError, asyncio.CancelledError) as exc:
                _ = exc

        if hasattr(tracker, "close"):
            await tracker.close()
        await bus.close()
        logger.info("[TRACKER] Shutdown complete.")


if __name__ == "__main__":
    asyncio.run(main())
