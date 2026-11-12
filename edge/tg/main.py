"""EDGE Telegram Bridge Main Entry Point (Process P8)."""

import asyncio
import logging

try:
    import uvloop
    uvloop.install()
except (ImportError, RuntimeError, AttributeError):
    pass  # Fallback to standard asyncio on Windows

from edge.bus.nats_client import AsyncNatsBus
from edge.bus.schemas import VetoDecision, decode
from edge.bus.subjects import SUBJECT_VETO_DECISION
from edge.common.logger import setup_logger
from edge.config import load_config
from edge.tg.bot import TelegramBridge

logger = setup_logger("edge.tg")


async def main() -> None:
    logger.info("[TG_BRIDGE] Starting Telegram Notification & Command Bridge...")
    cfg = load_config()
    bus = AsyncNatsBus(url=cfg.nats.url)
    await bus.connect()

    bridge = TelegramBridge(cfg)

    async def on_veto_decision_msg(raw_bytes: bytes) -> None:
        try:
            decision = decode(raw_bytes, VetoDecision)
            if decision.passed and decision.action in ("FIRE_FULL", "FIRE_HALF"):
                await bridge.broadcast_signal(decision)
        except Exception as e:
            logger.error(f"[TG_BRIDGE] Error handling veto decision: {e}", exc_info=True)

    await bus.subscribe(SUBJECT_VETO_DECISION, on_veto_decision_msg)

    while True:
        try:
            if bridge.bot and bridge.dp:
                await bridge.start_polling()
            else:
                logger.info("[TG_BRIDGE] Bot token not provided; running in passive logger mode.")
                await asyncio.sleep(60.0)
        except asyncio.CancelledError:
            logger.info("[TG_BRIDGE] Service shutdown requested.")
            break
        except Exception as exc:
            logger.error(f"[TG_BRIDGE] Unexpected error in telegram bridge loop: {exc}", exc_info=True)
            await asyncio.sleep(3)


if __name__ == "__main__":
    asyncio.run(main())
