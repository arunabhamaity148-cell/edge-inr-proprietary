"""EDGE Independent Watchdog Main Entry Point (Process P9)."""

import asyncio

try:
    import uvloop
    uvloop.install()
except (ImportError, RuntimeError, AttributeError) as exc:
    _ = exc  # Fallback to standard asyncio on Windows

from edge.bus.nats_client import AsyncNatsBus
from edge.bus.schemas import Heartbeat, Kill, decode
from edge.bus.subjects import SUBJECT_CMD_KILLSWITCH, SUBJECT_HEALTH_BEAT
from edge.common.logger import MemoryBreaker, setup_logger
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

    # Wire P9 memory breaker (90 MB systemd cap, kill_ratio=0.80 -> 72 MB < MemoryHigh=75M)
    breaker = MemoryBreaker(memory_max_mb=90, kill_ratio=0.80, proc_name="P9:watchdog")

    watchdog = Watchdog(
        emit_kill_cb=emit_kill,
        bus=bus,
        db=db,
        telemetry_interval_s=30.0,
        memory_breaker=breaker,
    )
    await watchdog.init()

    async def on_heartbeat_msg(raw_bytes: bytes) -> None:
        breaker.check_or_exit()
        try:
            beat = decode(raw_bytes, Heartbeat)
            watchdog.record_heartbeat(beat)
        except Exception as e:
            logger.error(f"[WATCHDOG] Heartbeat decode error: {e}", exc_info=True)

    await bus.subscribe(SUBJECT_HEALTH_BEAT, on_heartbeat_msg)
    logger.info("[WATCHDOG] Subscribed to edge.health.beat.")

    # Subscribe to killswitch messages (P1-48)
    async def on_kill_msg(raw_bytes: bytes) -> None:
        await watchdog.on_killswitch_msg(raw_bytes)

    await bus.subscribe(SUBJECT_CMD_KILLSWITCH, on_kill_msg, deliver_policy="last")
    logger.info("[WATCHDOG] Subscribed to edge.cmd.killswitch.")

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
