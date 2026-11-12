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

logger = setup_logger("edge.health")


async def main() -> None:
    logger.info("[WATCHDOG] Starting Independent Health Watchdog & OOM Sentinel...")
    cfg = load_config()
    bus = AsyncNatsBus(url=cfg.nats.url)
    await bus.connect()

    async def emit_kill(kill_msg: Kill) -> None:
        logger.critical(f"[WATCHDOG] Broadcasting Kill Command: {kill_msg.reason}")
        await bus.publish(SUBJECT_CMD_KILLSWITCH, kill_msg)

    watchdog = Watchdog(emit_kill_cb=emit_kill)

    async def on_heartbeat_msg(raw_bytes: bytes) -> None:
        try:
            beat = decode(raw_bytes, Heartbeat)
            watchdog.record_heartbeat(beat)
        except Exception as e:
            logger.error(f"[WATCHDOG] Heartbeat decode error: {e}")

    await bus.subscribe(SUBJECT_HEALTH_BEAT, on_heartbeat_msg)
    logger.info("[WATCHDOG] Subscribed to edge.health.beat.")

    await watchdog.run()


if __name__ == "__main__":
    asyncio.run(main())
