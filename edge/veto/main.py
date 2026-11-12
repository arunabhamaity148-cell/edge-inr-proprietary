"""EDGE Veto Engine Service Main Entry Point (Process P7)."""

import asyncio
import logging

try:
    import uvloop
    uvloop.install()
except (ImportError, RuntimeError, AttributeError):
    pass  # Fallback to standard asyncio on Windows

from edge.bus.nats_client import AsyncNatsBus
from edge.bus.schemas import Candidate, VetoDecision, decode
from edge.bus.subjects import SUBJECT_SIGNAL_CANDIDATE, SUBJECT_VETO_DECISION
from edge.common.logger import setup_logger
from edge.config import load_config
from edge.veto.gates import GateContext, VetoEngine
from edge.veto.ledger import VetoLedger

logger = setup_logger("edge.veto")


async def main() -> None:
    logger.info("[VETO] Starting Veto Engine (G0-G6 Short-Circuit Stack)...")
    cfg = load_config()
    bus = AsyncNatsBus(url=cfg.nats.url)
    await bus.connect()

    engine = VetoEngine(cfg)
    ledger = VetoLedger(cfg.db.path)

    async def on_candidate_msg(raw_bytes: bytes) -> None:
        try:
            cand = decode(raw_bytes, Candidate)
            ctx = GateContext()
            decision = engine.evaluate(cand, ctx)
            ledger.record(decision)
            await bus.publish(SUBJECT_VETO_DECISION, decision)
            logger.info(f"[VETO] Evaluated {cand.sig_id}: action={decision.action} passed={decision.passed}")
        except Exception as e:
            logger.error(f"[VETO] Error processing candidate: {e}", exc_info=True)

    await bus.subscribe(SUBJECT_SIGNAL_CANDIDATE, on_candidate_msg)
    logger.info("[VETO] Subscribed to edge.signal.candidate.")

    while True:
        try:
            await asyncio.sleep(60.0)
        except asyncio.CancelledError:
            logger.info("[VETO] Service shutdown requested.")
            break
        except Exception as exc:
            logger.error(f"[VETO] Unexpected error in main loop: {exc}", exc_info=True)
            await asyncio.sleep(3)


if __name__ == "__main__":
    asyncio.run(main())
