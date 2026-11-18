"""EDGE Independent Watchdog Main Entry Point (Process P9)."""

import asyncio
import logging

try:
    import uvloop
    uvloop.install()
except (ImportError, RuntimeError, AttributeError):
    pass  # Fallback to standard asyncio on Windows

from edge.bus.nats_client import AsyncNatsBus
from edge.bus.schemas import Heartbeat, Kill, decode
from edge.bus.subjects import SUBJECT_CMD_KILLSWITCH, SUBJECT_HEALTH_BEAT
from edge.common.logger import setup_logger
from edge.config import load_config
from edge.health.watchdog import Watchdog
from edge.store.db import Database

logger = setup_logger("edge.health")


async def main() -> None:
    logger.info("[WATCHDOG] Starting Independent Health Watchdog & OOM Sentinel...")
    cfg = load_config()
    bus = AsyncNatsBus(url=cfg.nats.url, env=cfg.env)
    await bus.connect()

    async def emit_kill(kill_msg: Kill) -> None:
        logger.critical(f"[WATCHDOG] Broadcasting Kill Command: {kill_msg.reason}")
        await bus.publish(SUBJECT_CMD_KILLSWITCH, kill_msg)

    # Initialize SQLite database for telemetry persistence
    db = Database(cfg.db.path)
    try:
        await db.init_db()
    except Exception as e:
        logger.warning(f"[WATCHDOG] DB init note: {e}")

    watchdog = Watchdog(
        emit_kill_cb=emit_kill,
        bus=bus,
        db=db,
        telemetry_interval_s=5.0,
    )

    async def on_heartbeat_msg(raw_bytes: bytes) -> None:
        try:
            beat = decode(raw_bytes, Heartbeat)
            watchdog.record_heartbeat(beat)
        except Exception as e:
            logger.error(f"[WATCHDOG] Heartbeat decode error: {e}", exc_info=True)

    await bus.subscribe(SUBJECT_HEALTH_BEAT, on_heartbeat_msg)
    logger.info("[WATCHDOG] Subscribed to edge.health.beat.")

    # Subscribe to live ticks for real-time throughput telemetry
    async def on_tick_msg(raw_bytes: bytes) -> None:
        watchdog.record_tick()

    await bus.subscribe("v2.tick.>", on_tick_msg)
    logger.info("[WATCHDOG] Subscribed to v2.tick.> for tick rate telemetry.")

    while True:
        try:
            await watchdog.run()
        except asyncio.CancelledError:
            logger.info("[WATCHDOG] Service shutdown requested.")
            watchdog.stop()
            break
        except Exception as exc:
            logger.error(f"[WATCHDOG] Unexpected error in watchdog supervisor loop: {exc}", exc_info=True)
            await asyncio.sleep(3)


if __name__ == "__main__":
    asyncio.run(main())
