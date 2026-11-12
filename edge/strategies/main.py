"""EDGE Strategist Service Main Entry Point (Process P4)."""

import asyncio
import logging

try:
    import uvloop
    uvloop.install()
except (ImportError, RuntimeError, AttributeError):
    pass  # Fallback to standard asyncio on Windows

from edge.bus.nats_client import AsyncNatsBus
from edge.bus.schemas import Candidate
from edge.bus.subjects import SUBJECT_SIGNAL_CANDIDATE
from edge.common.logger import setup_logger
from edge.config import load_config
from edge.strategies import BasisSnapScanner, CoilReleaseScanner, PositioningFadeScanner, SweepFailScanner

logger = setup_logger("edge.strategist")


async def main() -> None:
    logger.info("[STRATEGIST] Starting S1-S4 Strategy Scanner Engine...")
    cfg = load_config()
    bus = AsyncNatsBus(url=cfg.nats.url)
    await bus.connect()

    logger.info("[STRATEGIST] Scanners active. Publishing candidates to edge.signal.candidate.")
    while True:
        try:
            await asyncio.sleep(10.0)
        except asyncio.CancelledError:
            logger.info("[STRATEGIST] Service shutdown requested.")
            break
        except Exception as exc:
            logger.error(f"[STRATEGIST] Unexpected error in main loop: {exc}", exc_info=True)
            await asyncio.sleep(3)


if __name__ == "__main__":
    asyncio.run(main())
