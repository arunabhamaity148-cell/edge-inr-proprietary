"""EDGE Telegram Bridge Main Entry Point (Process P8)."""

import asyncio
import signal
from collections import deque
from typing import Any

from edge.common.loop import setup_event_loop

setup_event_loop()

import time

from edge.bus.nats_client import AsyncNatsBus
from edge.bus.schemas import (
    PASSING_VETO_ACTIONS,
    Heartbeat,
    MarkPriceEvent,
    Tick,
    TrackerEvent,
    VetoDecision,
    decode,
)
from edge.bus.subjects import (
    SUBJECT_CMD_KILLSWITCH,
    SUBJECT_HEALTH_BEAT,
    SUBJECT_TRACKER_EVENT,
    SUBJECT_VETO_DECISION,
)
from edge.common.logger import MemoryBreaker, get_rss_kb, resolve_memory_limit, setup_logger
from edge.common.logger import log_decode_error
from edge.config import load_config
from edge.store.db import init_db
from edge.tg.bot import TelegramBridge

logger = setup_logger("edge.tg")


async def main() -> None:
    logger.info("[TG_BRIDGE] Starting Telegram Notification & Command Bridge...")
    cfg = load_config()
    db = await init_db(cfg.db.path)
    bus = AsyncNatsBus(url=cfg.nats.url, env=cfg.env)
    await bus.connect()

    bridge = TelegramBridge(cfg, db=db, bus=bus)
    try:
        ks_val = await db.get_config("killswitch")
        if ks_val in ("1", "true", "True", "ON", "kill"):
            bridge.paused = True
            logger.critical("[TG_BRIDGE] Restored active KILLSWITCH from SQLite config on startup.")
    except Exception as exc:
        bridge.paused = True
        logger.critical(f"[TG_BRIDGE] Failed to read killswitch from DB on startup, failing closed: {exc}")
    last_tg_event_ts = time.time()

    tg_max_mb, tg_limit_source = resolve_memory_limit(
        None,
        default_max_mb=280,
        env_var="EDGE_TG_MEMORY_MAX_MB",
    )
    tg_kill_ratio = 0.78
    logger.info(
        "[TG_BRIDGE] MemoryBreaker limit %s MB source=%s kill_ratio=%.2f threshold_kb=%s",
        tg_max_mb,
        tg_limit_source,
        tg_kill_ratio,
        int(tg_max_mb * 1024 * tg_kill_ratio),
    )
    breaker = MemoryBreaker(memory_max_mb=tg_max_mb, kill_ratio=tg_kill_ratio, proc_name="P8:tg.bridge")

    async def heartbeat_loop() -> None:
        logger.info("[TG_BRIDGE] Heartbeat loop started (proc=P8:tg.bridge).")
        while True:
            breaker.check_or_exit()
            try:
                now_ms = int(time.time() * 1000)
                rss = get_rss_kb()
                lag = max(0, int((time.time() - last_tg_event_ts) * 1000))
                last_event = int(last_tg_event_ts * 1000)

                hb_p8 = Heartbeat(
                    proc="P8:tg.bridge",
                    ts=now_ms,
                    rss_kb=rss,
                    lag_ms=lag,
                    last_bar_ts=last_event,
                    status="OK",
                )
                await asyncio.wait_for(bus.publish(SUBJECT_HEALTH_BEAT, hb_p8), timeout=3.0)

                hb_legacy = Heartbeat(
                    proc="tg",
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
                logger.error(f"[TG_BRIDGE] Heartbeat emission error: {e}")
                await asyncio.sleep(5.0)

    hb_task = asyncio.create_task(heartbeat_loop())

    seen_tg_sigs: set[str] = set()
    seen_tg_deque: deque[str] = deque(maxlen=500)
    bg_tasks: set[asyncio.Task[Any]] = set()

    def _spawn_broadcast(decision: VetoDecision) -> asyncio.Task[bool]:
        task = asyncio.create_task(bridge.broadcast_signal(decision))
        bg_tasks.add(task)

        def _on_done(t: asyncio.Task[bool]) -> None:
            bg_tasks.discard(t)
            if not t.cancelled():
                exc = t.exception()
                if exc is not None:
                    logger.error(f"[TG_BRIDGE] Async broadcast task failed for #{decision.sig_id}: {exc}", exc_info=exc)

        task.add_done_callback(_on_done)
        return task

    async def on_veto_decision_msg(raw_bytes: bytes) -> None:
        nonlocal last_tg_event_ts
        last_tg_event_ts = time.time()
        try:
            decision = decode(raw_bytes, VetoDecision)
            if decision.sig_id in seen_tg_sigs:
                logger.debug(f"[TG_BRIDGE] Duplicate veto decision #{decision.sig_id} skipped.")
                return
            seen_tg_sigs.add(decision.sig_id)
            seen_tg_deque.append(decision.sig_id)
            if len(seen_tg_deque) == seen_tg_deque.maxlen:
                seen_tg_sigs.intersection_update(seen_tg_deque)

            if decision.passed and decision.action in PASSING_VETO_ACTIONS:
                _spawn_broadcast(decision)
        except Exception as e:
            logger.error(f"[TG_BRIDGE] Error handling veto decision: {e}", exc_info=True)

    async def on_tracker_event_msg(raw_bytes: bytes) -> None:
        nonlocal last_tg_event_ts
        last_tg_event_ts = time.time()
        try:
            event = decode(raw_bytes, TrackerEvent)
            await bridge.broadcast_tracker_event(event)
        except Exception as e:
            logger.error(f"[TG_BRIDGE] Error handling tracker event: {e}", exc_info=True)

    async def on_tick_msg(raw_bytes: bytes) -> None:
        try:
            tick = decode(raw_bytes, Tick)
            bridge.record_market_price(tick.symbol, tick.price, venue=tick.venue)
        except Exception as exc:
            log_decode_error(logger, f"[TG_BRIDGE] Tick decode error: {exc}")

    async def on_mark_msg(raw_bytes: bytes) -> None:
        try:
            mark = decode(raw_bytes, MarkPriceEvent)
            bridge.record_market_price(mark.symbol, mark.mark_price, venue=mark.venue)
        except Exception as exc:
            log_decode_error(logger, f"[TG_BRIDGE] Mark decode error: {exc}")

    await bus.subscribe(SUBJECT_VETO_DECISION, on_veto_decision_msg)
    await bus.subscribe(SUBJECT_TRACKER_EVENT, on_tracker_event_msg)
    await bus.subscribe(SUBJECT_HEALTH_BEAT, bridge.on_heartbeat_msg)
    await bus.subscribe(SUBJECT_CMD_KILLSWITCH, bridge.on_killswitch_msg, deliver_policy="last")
    await bus.subscribe("v2.tick.>", on_tick_msg)
    await bus.subscribe("v2.mark.>", on_mark_msg)

    # Shutdown coordination event
    stop_event = asyncio.Event()

    def _on_shutdown_signal(sig_name: str) -> None:
        logger.info(f"[TG_BRIDGE] Received {sig_name}. Initiating clean shutdown within 3s...")
        stop_event.set()

    loop = asyncio.get_running_loop()

    # Register POSIX signal handlers (systemd SIGTERM & SIGINT)
    for sig_name in ("SIGTERM", "SIGINT"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                loop.add_signal_handler(sig, lambda s=sig_name: _on_shutdown_signal(s))
            except (NotImplementedError, RuntimeError):
                # Fallback for Windows or non-main thread
                try:
                    signal.signal(sig, lambda s, f, n=sig_name: _on_shutdown_signal(n))
                except Exception as exc:
                    _ = exc

    polling_task = None
    poll_error: BaseException | None = None
    if bridge.bot and bridge.dp:
        async def _poll_runner() -> None:
            nonlocal poll_error
            try:
                logger.info("[TG_BRIDGE] Starting Aiogram bot polling task...")
                await bridge.start_polling()
                if not stop_event.is_set():
                    poll_error = RuntimeError("Telegram polling exited unexpectedly")
                    logger.critical("[TG_BRIDGE] Polling task exited unexpectedly! Triggering shutdown.")
                    stop_event.set()
            except asyncio.CancelledError:
                logger.info("[TG_BRIDGE] Polling task cancelled.")
            except Exception as e:
                poll_error = e
                logger.critical(f"[TG_BRIDGE] Fatal polling failure: {e}. Triggering shutdown.", exc_info=True)
                stop_event.set()

        polling_task = asyncio.create_task(_poll_runner())
    else:
        logger.info("[TG_BRIDGE] Bot token not provided; running in passive logger mode.")

    # Wait for shutdown signal or task termination
    try:
        await stop_event.wait()
    except asyncio.CancelledError:
        logger.info("[TG_BRIDGE] Main task cancelled.")

    # Clean shutdown within 3 seconds
    logger.info("[TG_BRIDGE] Cleaning up resources...")
    for t in list(bg_tasks):
        if not t.done():
            t.cancel()
    if hb_task and not hb_task.done():
        hb_task.cancel()
        try:
            await asyncio.wait_for(hb_task, timeout=1.0)
        except (TimeoutError, asyncio.CancelledError) as exc:
            _ = exc

    if polling_task and not polling_task.done():
        polling_task.cancel()
        try:
            await asyncio.wait_for(polling_task, timeout=1.0)
        except (TimeoutError, asyncio.CancelledError) as exc:
            _ = exc

    try:
        await asyncio.wait_for(bridge.stop(), timeout=1.5)
    except Exception as e:
        logger.debug(f"[TG_BRIDGE] Error during bridge.stop: {e}")

    try:
        await asyncio.wait_for(bus.close(), timeout=1.0)
    except Exception as e:
        logger.debug(f"[TG_BRIDGE] Error closing NATS bus: {e}")

    if poll_error is not None:
        logger.critical(f"[TG_BRIDGE] Exiting due to fatal polling failure: {poll_error}")
        raise poll_error

    logger.info("[TG_BRIDGE] Graceful shutdown completed cleanly within 3s. Exiting.")


if __name__ == "__main__":
    asyncio.run(main())
