"""EDGE News Harvester & Sentiment Service Main Entry Point (Process P5/P6)."""

import asyncio
import logging

try:
    import uvloop
    uvloop.install()
except (ImportError, RuntimeError, AttributeError):
    pass  # Fallback to standard asyncio on Windows

from edge.bus.nats_client import AsyncNatsBus
from edge.bus.schemas import NewsEvent
from edge.bus.subjects import SUBJECT_NEWS_EVENT
from edge.common.logger import setup_logger
from edge.config import load_config
from edge.news.harvester import NewsHarvester

logger = setup_logger("edge.news")


async def main() -> None:
    logger.info("[NEWS] Starting News Harvester & Sentiment Classifier...")
    cfg = load_config()
    bus = AsyncNatsBus(url=cfg.nats.url)
    await bus.connect()

    async def on_news_event(event: NewsEvent) -> None:
        try:
            logger.info(f"[NEWS] Event: {event.asset} impact={event.impact} pol={event.pol:.2f} src={event.src}")
            await asyncio.wait_for(bus.publish(SUBJECT_NEWS_EVENT, event), timeout=3.0)
        except asyncio.TimeoutError:
            logger.error(f"[NEWS] Timeout publishing news event {event.id} to {SUBJECT_NEWS_EVENT}")
        except Exception as exc:
            logger.error(f"[NEWS] Failed to publish news event {event.id}: {exc}", exc_info=True)

    harvester = NewsHarvester(
        on_event_cb=on_news_event,
        poll_interval_s=30.0,
        mock_mode=(cfg.env == "test"),
    )

    while True:
        try:
            await harvester.run()
        except asyncio.CancelledError:
            logger.info("[NEWS] Service shutdown requested.")
            break
        except Exception as exc:
            logger.error(f"[NEWS] Unexpected error in news service loop: {exc}", exc_info=True)
            await asyncio.sleep(3)


if __name__ == "__main__":
    asyncio.run(main())
