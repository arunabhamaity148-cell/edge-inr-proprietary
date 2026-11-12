"""EDGE/INR News Harvester Engine.

Blueprint §3.3:
- Polls Tier-1 and Tier-2 RSS/API sources.
- Deduplicates incoming headlines via hash caching.
- Tracks 10-minute domain velocity per asset.
- Emits NewsEvent structs over NATS subject edge.news.event.
"""

import asyncio
from collections import defaultdict, deque
import hashlib
import logging
import time
from typing import Any, Callable, Coroutine
import aiohttp

from edge.bus.schemas import NewsEvent
from edge.bus.subjects import SUBJECT_NEWS_EVENT
from edge.common.errors import fail_closed
from edge.news.lexer import NewsLexer

logger = logging.getLogger("edge.news.harvester")


class NewsHarvester:
    """Polls external feeds, runs lexer, computes velocity, and emits NewsEvents."""

    def __init__(
        self,
        on_event_cb: Callable[[NewsEvent], Coroutine[Any, Any, None]] | None = None,
        poll_interval_s: float = 30.0,
        mock_mode: bool = False,
    ):
        self.on_event_cb = on_event_cb
        self.poll_interval_s = poll_interval_s
        self.mock_mode = mock_mode

        self._seen_hashes: set[str] = set()
        # asset -> deque of (timestamp, domain) for 10-minute rolling velocity
        self._velocity_tracker: dict[str, deque[tuple[float, str]]] = defaultdict(deque)
        self._running: bool = False

    def _compute_hash(self, text: str) -> str:
        return hashlib.sha256(text.strip().lower().encode("utf-8")).hexdigest()[:16]

    def _get_velocity_10m(self, asset: str, now: float) -> int:
        """Count unique reporting domains for asset within last 600 seconds."""
        cutoff = now - 600.0
        q = self._velocity_tracker[asset]
        while q and q[0][0] < cutoff:
            q.popleft()
        unique_domains = {domain for _, domain in q}
        return len(unique_domains)

    @fail_closed(default_return=None)
    async def process_headline(
        self,
        title: str,
        src: str,
        domain: str,
        tier: str = "T2",
        ttl_min: int = 15,
    ) -> NewsEvent | None:
        """Process headline through lexer and velocity tracker; emit NewsEvent."""
        now = time.time()
        title_hash = self._compute_hash(title)

        if title_hash in self._seen_hashes:
            return None
        self._seen_hashes.add(title_hash)
        if len(self._seen_hashes) > 10000:
            self._seen_hashes.clear()

        # Sentiment Lexer analysis
        sentiment = NewsLexer.analyze(title)

        # Record domain occurrence for velocity
        self._velocity_tracker[sentiment.asset].append((now, domain))
        vel = self._get_velocity_10m(sentiment.asset, now)

        event = NewsEvent(
            id=f"NE-{title_hash}",
            ts=int(now * 1000),
            src=src,
            domain=domain,
            tier=tier,
            impact=sentiment.impact,
            pol=sentiment.polarity,
            vel_10m=vel,
            asset=sentiment.asset,
            ttl_min=ttl_min,
            title=title,
            raw=title,
        )

        if self.on_event_cb:
            await self.on_event_cb(event)

        return event

    async def run(self) -> None:
        """Periodic poller loop."""
        self._running = True

        if self.mock_mode:
            logger.info("[NEWS_HARVESTER] Mock news poller active.")
            while self._running:
                # Normal operational noise headline
                await self.process_headline(
                    title="Crypto market trades steady as Bitcoin holds recent range",
                    src="coindesk",
                    domain="coindesk.com",
                    tier="T2",
                )
                await asyncio.sleep(self.poll_interval_s)
            return

        while self._running:
            try:
                # Real RSS/API fetcher (e.g. CryptoPanic / CoinDesk RSS)
                await self._poll_feeds()
            except Exception as e:
                logger.error(f"[NEWS_HARVESTER] Poll loop error: {e}", exc_info=True)
                await asyncio.sleep(3)
            await asyncio.sleep(self.poll_interval_s)

    async def _poll_feeds(self) -> None:
        """Poll public RSS feed."""
        headers = {"User-Agent": "EDGE-Proprietary-Bot/1.0"}
        async with aiohttp.ClientSession(headers=headers) as session:
            try:
                async with session.get("https://www.coindesk.com/arc/outboundfeeds/rss/", timeout=10.0) as resp:
                    if resp.status == 200:
                        text = await resp.text()
                        # Extract simple items
                        items = text.split("<item>")
                        for item in items[1:6]:
                            if "<title>" in item and "</title>" in item:
                                title = item.split("<title>")[1].split("</title>")[0]
                                title = title.replace("<![CDATA[", "").replace("]]>", "").strip()
                                await self.process_headline(
                                    title=title,
                                    src="coindesk_rss",
                                    domain="coindesk.com",
                                    tier="T2",
                                )
            except Exception as e:
                logger.debug(f"[NEWS_HARVESTER] Feed fetch notice: {e}")

    def stop(self) -> None:
        self._running = False
