"""EDGE Trade Tracker Service Main Entry Point (Process A8).

Blueprint §1.6, §4.2 & Axiom A1/A8:
- Real-time Position & Trade Lifecycle Tracker.
- Subscribes to Veto clearance events (edge.veto.decision, v2.veto) to register active signals.
- Subscribes to execution fills (edge.execution.fill) and operator journal acks (edge.journal.ack).
- Subscribes to tick streams (v2.tick.>) to evaluate state machine transitions against TP1, TP2, SL, BE.
- Records all state transitions in SQLite database.
- Emits TrackerEvent structs over NATS (edge.tracker.event, v2.trade.event).
- Emits heartbeats to edge.health.beat.
"""

from __future__ import annotations

import asyncio
import gc
import json
import logging
import signal
import sys
import time
from typing import Any

try:
    import uvloop
    uvloop.install()
except (ImportError, RuntimeError, AttributeError):
    pass  # Fallback to standard asyncio on Windows

from edge.bus.nats_client import AsyncNatsBus
from edge.bus.schemas import (
    PASSING_VETO_ACTIONS,
    Heartbeat,
    JournalAck,
    Kill,
    TrackerEvent,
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
from edge.common.logger import get_rss_kb, setup_logger
from edge.config import load_config
from edge.store.db import Database, init_db
from edge.tracker.tracker import TradeTracker

logger = setup_logger("edge.tracker")


class TrackerService:
    """Coordinates TradeTracker with NATS event streams, database, and killswitch."""

    def __init__(self, tracker: TradeTracker, db: Database, bus: AsyncNatsBus) -> None:
        self.tracker = tracker
        self.db = db
        self.bus = bus
        self.paused: bool = False
        self._last_event_ts: float = time.time()

    async def on_veto_decision_msg(self, raw_bytes: bytes) -> None:
        """Register newly approved candidate signals in the SQLite DB and active tracking pool."""
        self._last_event_ts = time.time()
        if self.paused:
            logger.info("[TRACKER] Veto decision ignored: Tracker paused by killswitch.")
            return

        try:
            decision = decode(raw_bytes, VetoDecision)
            if not decision.passed or decision.action not in PASSING_VETO_ACTIONS:
                return

            c = decision.candidate
            if c is None:
                return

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

            await self.db.insert_signal(sig_dict)
            await self.tracker.register_signal(sig_dict)
            logger.info(f"[TRACKER] Registered signal #{c.sig_id} ({c.pair} {c.dir}) for live tracking.")
        except Exception as e:
            logger.error(f"[TRACKER] Error registering veto decision signal: {e}", exc_info=True)

    async def on_execution_fill_msg(self, raw_bytes: bytes) -> None:
        """Handle execution fill report."""
        self._last_event_ts = time.time()
        try:
            payload = json.loads(raw_bytes.decode("utf-8"))
            sig_id = payload.get("sig_id")
            px = float(payload.get("px", 0.0))
            if sig_id and px > 0:
                trade = self.tracker._active_trades.get(sig_id)
                if trade:
                    trade["entry_price"] = px
                logger.info(f"[TRACKER] Execution fill recorded for #{sig_id} at ₹{px:,.2f}")
        except Exception as e:
            logger.debug(f"[TRACKER] Fill msg decode notice: {e}")

    async def on_journal_ack_msg(self, raw_bytes: bytes) -> None:
        """Handle human operator journal ack."""
        self._last_event_ts = time.time()
        try:
            ack = decode(raw_bytes, JournalAck)
            sig_id = ack.sig_id
            if ack.action.upper() in ("CANCEL", "CANCELLED"):
                self.tracker._active_trades.pop(sig_id, None)
                await self.db.update_signal_state(sig_id, "CANCELLED")
                logger.info(f"[TRACKER] Trade #{sig_id} marked CANCELLED via journal ack.")
            elif ack.action.upper() in ("CLOSE", "CLOSED", "SL"):
                self.tracker._active_trades.pop(sig_id, None)
                await self.db.update_signal_state(sig_id, "CLOSED", sl=ack.px)
                logger.info(f"[TRACKER] Trade #{sig_id} marked CLOSED via journal ack.")
        except Exception as e:
            logger.debug(f"[TRACKER] Journal ack decode notice: {e}")

    async def on_killswitch_msg(self, raw_bytes: bytes) -> None:
        """Emergency killswitch event handler."""
        try:
            kill = decode(raw_bytes, Kill)
            is_halt = kill.state or (getattr(kill, "action", "").upper() in ("HALT", "KILL", "PAUSE"))
            if is_halt:
                self.paused = True
                logger.warning(f"[TRACKER] 🛑 Killswitch triggered ({kill.reason}). Halting active trade additions.")
            else:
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
    bus = AsyncNatsBus(url=cfg.nats.url, env=cfg.env)
    await bus.connect()

    tracker = TradeTracker(db=db, nats_client=bus, poll_interval_s=1.0)
    svc = TrackerService(tracker, db, bus)

    async def heartbeat_loop() -> None:
        logger.info("[TRACKER] Heartbeat loop started (proc=A8:tracker).")
        while True:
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

    # Subscribe to emergency killswitch
    await bus.subscribe(SUBJECT_CMD_KILLSWITCH, svc.on_killswitch_msg)

    # Subscribe to positions queries for Telegram Bridge
    await bus.subscribe("edge.tracker.positions", svc.on_positions_request)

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
                except Exception:
                    pass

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
            except (asyncio.CancelledError, asyncio.TimeoutError):
                pass

        if not hb_task.done():
            hb_task.cancel()
            try:
                await asyncio.wait_for(hb_task, timeout=1.0)
            except (asyncio.CancelledError, asyncio.TimeoutError):
                pass

        await bus.close()
        logger.info("[TRACKER] Shutdown complete.")


if __name__ == "__main__":
    asyncio.run(main())
