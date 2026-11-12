"""EDGE Ingest Service Main Entry Point (Process P1/P2)."""

import asyncio
import logging

try:
    import uvloop
    uvloop.install()
except (ImportError, RuntimeError, AttributeError):
    pass  # Fallback to standard asyncio on Windows

from edge.bus.nats_client import AsyncNatsBus
from edge.bus.schemas import Bar, Tick
from edge.bus.subjects import SUBJECT_HEALTH_BEAT
from edge.common.logger import setup_logger
from edge.config import load_config
from edge.ingest.binance import BinanceFeed
from edge.ingest.coindcx import CoinDCXFeed

logger = setup_logger("edge.ingest")


async def main() -> None:
    logger.info("[INGEST] Starting Ingest Service...")
    cfg = load_config()
    bus = AsyncNatsBus(url=cfg.nats.url)
    await bus.connect()

    async def on_bar(bar: Bar) -> None:
        logger.debug(f"[BAR] {bar.venue} {bar.symbol} {bar.timeframe} close={bar.close}")

    async def on_tick(tick: Tick) -> None:
        logger.debug(f"[TICK] {tick.venue} {tick.symbol} px={tick.price}")

    binance_feed = BinanceFeed(
        symbol="BTCUSDT",
        on_bar_cb=on_bar,
        on_tick_cb=on_tick,
        mock_mode=(cfg.env == "test"),
    )
    coindcx_feed = CoinDCXFeed(
        pairs=cfg.coindcx.pairs,
        on_bar_cb=on_bar,
        on_tick_cb=on_tick,
        mock_mode=(cfg.env == "test"),
    )

    while True:
        try:
            await asyncio.gather(
                binance_feed.run(),
                coindcx_feed.run(),
            )
        except asyncio.CancelledError:
            logger.info("[INGEST] Service shutdown requested.")
            binance_feed.stop()
            coindcx_feed.stop()
            break
        except Exception as exc:
            logger.error(f"[INGEST] Unexpected error in feed ingestion loop: {exc}", exc_info=True)
            await asyncio.sleep(3)


if __name__ == "__main__":
    asyncio.run(main())
