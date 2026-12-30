"""EDGE News Harvester & Sentiment Service Main Entry Point (Process P5/P6)."""

import asyncio
import time

from edge.common.loop import setup_event_loop

setup_event_loop()

from edge.bus.nats_client import AsyncNatsBus
from edge.bus.schemas import Heartbeat, NewsEvent
from edge.bus.subjects import SUBJECT_HEALTH_BEAT, SUBJECT_NEWS_EVENT
from edge.common.logger import MemoryBreaker, get_rss_kb, setup_logger
from edge.config import load_config
from edge.news.harvester import NewsHarvester
from edge.store.db import Database

logger = setup_logger("edge.news")


async def main() -> None:
    logger.info("[NEWS] Starting News Harvester & Sentiment Classifier...")
    cfg = load_config()
    bus = AsyncNatsBus(url=cfg.nats.url, env=cfg.env)
    await bus.connect()

    db = Database(cfg.db.path)
    logger.info("[NEWS] SQLite persistence path=%s", db.db_path)
    try:
        await db.init_db()
    except Exception as e:
        logger.error("[NEWS] DB init failed path=%s: %s", db.db_path, e)
    else:
        try:
            async with db.connect() as conn:
                mode_row = await (await conn.execute("PRAGMA journal_mode;")).fetchone()
                await conn.execute("BEGIN IMMEDIATE;")
                await conn.execute("ROLLBACK;")
            logger.info("[NEWS] SQLite ready path=%s journal_mode=%s", db.db_path, mode_row[0] if mode_row else "unknown")
        except Exception as e:
            logger.error("[NEWS] SQLite WAL/write check failed path=%s: %s", db.db_path, e)

    breaker = MemoryBreaker(memory_max_mb=110, kill_ratio=0.80, proc_name="P6:news")
    last_news_event_ts = time.time()
    last_persist_warn_ts = 0.0

    async def on_news_event(event: NewsEvent) -> None:
        nonlocal last_news_event_ts, last_persist_warn_ts
        last_news_event_ts = time.time()
        # Persist news event into SQLite news_events table (P1-42 / R21)
        try:
            await db.insert_news_event(
                event_id=event.id,
                ts=event.ts,
                src=event.src,
                domain=event.domain,
                tier=event.tier,
                pol=event.pol,
                impact=event.impact,
                action=getattr(event, "action", "HOLD"),
                ttl_s=event.ttl_min * 60,
                ttl_min=event.ttl_min,
                vel_10m=event.vel_10m,
                asset=event.asset,
                summary=getattr(event, "title", ""),
                raw=getattr(event, "raw", "") or getattr(event, "title", ""),
            )
        except Exception as err:
            now = time.time()
            if (now - last_persist_warn_ts) >= 60.0:
                last_persist_warn_ts = now
                logger.error(
                    "[NEWS] News persistence failed path=%s event=%s: %s",
                    db.db_path,
                    event.id,
                    err,
                )

        try:
            logger.info(f"[NEWS] Event: {event.asset} impact={event.impact} pol={event.pol:.2f} src={event.src}")
            await asyncio.wait_for(bus.publish(SUBJECT_NEWS_EVENT, event), timeout=3.0)
        except TimeoutError:
            logger.error(f"[NEWS] Timeout publishing news event {event.id} to {SUBJECT_NEWS_EVENT}")
        except Exception as exc:
            logger.error(f"[NEWS] Failed to publish news event {event.id}: {exc}", exc_info=True)

    harvester = NewsHarvester(
        on_event_cb=on_news_event,
        poll_interval_s=30.0,
        mock_mode=(cfg.env == "test"),
    )

    async def heartbeat_loop() -> None:
        logger.info("[NEWS] Heartbeat loop started (proc=P6:news, P6:sentiment).")
        while True:
            breaker.check_or_exit()
            try:
                now_ms = int(time.time() * 1000)
                rss = get_rss_kb()
                lag = max(0, int((time.time() - last_news_event_ts) * 1000))
                last_event = int(last_news_event_ts * 1000)

                hb_p6 = Heartbeat(
                    proc="P6:news",
                    ts=now_ms,
                    rss_kb=rss,
                    lag_ms=lag,
                    last_bar_ts=last_event,
                    status="OK",
                )
                await asyncio.wait_for(bus.publish(SUBJECT_HEALTH_BEAT, hb_p6), timeout=3.0)

                hb_sentiment = Heartbeat(
                    proc="P6:sentiment",
                    ts=now_ms,
                    rss_kb=rss,
                    lag_ms=lag,
                    last_bar_ts=last_event,
                    status="OK",
                )
                await asyncio.wait_for(bus.publish(SUBJECT_HEALTH_BEAT, hb_sentiment), timeout=3.0)

                hb_legacy = Heartbeat(
                    proc="news",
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
                logger.error(f"[NEWS] Heartbeat emission error: {e}")
                await asyncio.sleep(5.0)

    hb_task = asyncio.create_task(heartbeat_loop())

    try:
        while True:
            try:
                await harvester.run()
            except asyncio.CancelledError:
                logger.info("[NEWS] Service shutdown requested.")
                break
            except Exception as exc:
                logger.error(f"[NEWS] Unexpected error in news service loop: {exc}", exc_info=True)
                await asyncio.sleep(3)
    finally:
        hb_task.cancel()
        await bus.close()


if __name__ == "__main__":
    asyncio.run(main())
