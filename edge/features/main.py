"""EDGE Features & Regime Service Main Entry Point (Process P3)."""

import asyncio
import logging

try:
    import uvloop
    uvloop.install()
except (ImportError, RuntimeError, AttributeError):
    pass  # Fallback to standard asyncio on Windows

from edge.bus.nats_client import AsyncNatsBus
from edge.common.logger import setup_logger
from edge.config import load_config
from edge.store.ring import Ring

logger = setup_logger("edge.features")


async def main() -> None:
    logger.info("[FEATURES] Starting Features & Regime Service...")
    cfg = load_config()
    bus = AsyncNatsBus(url=cfg.nats.url)
    await bus.connect()

    ring_buffer = Ring(cols=8, cap=1000)
    logger.info("[FEATURES] Feature ring buffer initialized.")

    while True:
        try:
            await asyncio.sleep(60.0)
        except asyncio.CancelledError:
            logger.info("[FEATURES] Service shutdown requested.")
            break
        except Exception as exc:
            logger.error(f"[FEATURES] Unexpected error in features service loop: {exc}", exc_info=True)
            await asyncio.sleep(3)


if __name__ == "__main__":
    asyncio.run(main())
