"""EDGE/INR News Harvester Engine.

Blueprint §3.3:
- Polls Tier-1 and Tier-2 RSS/API sources.
- Deduplicates incoming headlines via hash caching.
- Tracks 10-minute domain velocity per asset.
- Emits NewsEvent structs over NATS subject edge.news.event.
"""

import asyncio
import hashlib
import logging
import re
import time
import xml.etree.ElementTree as ET
from collections import defaultdict, deque
from collections.abc import Callable, Coroutine
from typing import Any

import aiohttp

from edge.bus.schemas import NewsEvent
from edge.common.errors import fail_closed
from edge.news.lexer import NewsLexer

logger = logging.getLogger("edge.news.harvester")


class NewsHarvester:
    """Polls external feeds, runs lexer, computes velocity, and emits NewsEvents."""

    MAX_STALENESS_TIMEOUT_S: float = 300.0  # 5 minutes without fresh headlines triggers fail-closed VETO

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
        self._seen_hashes_order: deque[str] = deque(maxlen=10000)
        # asset -> deque of (timestamp, domain) for 10-minute rolling velocity
        self._velocity_tracker: dict[str, deque[tuple[float, str]]] = defaultdict(deque)
        self._running: bool = False
        self._last_successful_poll_ts: float = time.time()
        self._stale_veto_emitted: bool = False
        self._last_stale_veto_ts: float = 0.0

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
        if self._seen_hashes_order.maxlen and len(self._seen_hashes_order) == self._seen_hashes_order.maxlen:
            oldest_hash = self._seen_hashes_order.popleft()
            self._seen_hashes.discard(oldest_hash)
        self._seen_hashes.add(title_hash)
        self._seen_hashes_order.append(title_hash)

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
                self._last_successful_poll_ts = time.time()
                await self.process_headline(
                    title="Crypto market trades steady as Bitcoin holds recent range",
                    src="coindesk",
                    domain="coindesk.com",
                    tier="T2",
                )
                await asyncio.sleep(self.poll_interval_s)
            return

        while self._running:
            now = time.time()
            try:
                # Real RSS/API fetcher with strict timeout
                await self._poll_feeds()
            except Exception as e:
                logger.error(f"[NEWS_HARVESTER] Poll loop error: {e}", exc_info=True)

            # Check staleness fail-closed condition: if news is stale > 300s, trigger emergency VETO
            if (now - self._last_successful_poll_ts) > self.MAX_STALENESS_TIMEOUT_S:
                if (now - self._last_stale_veto_ts) >= min(60.0, max(0.01, self.poll_interval_s)):
                    logger.critical(
                        f"[NEWS_HARVESTER] News feed is STALE (last update {now - self._last_successful_poll_ts:.1f}s ago > 300s). "
                        f"Emitting/refreshing structural_adverse event to trigger global trade VETO."
                    )
                    stale_event = NewsEvent(
                        id=f"NE-STALE-{int(now)}",
                        ts=int(now * 1000),
                        src="news_watchdog",
                        domain="system",
                        tier="T1",
                        impact="structural_adverse",
                        pol=-0.80,
                        vel_10m=0,
                        asset="ALL",
                        ttl_min=15,
                        title="EMERGENCY: News feed connection stale (>300s). All trading halted.",
                        raw="NEWS_STALENESS_TRIGGERED_VETO",
                    )
                    if self.on_event_cb:
                        await self.on_event_cb(stale_event)
                    self._stale_veto_emitted = True
                    self._last_stale_veto_ts = now
            else:
                self._stale_veto_emitted = False
                self._last_stale_veto_ts = 0.0

            await asyncio.sleep(self.poll_interval_s)

    @staticmethod
    def _parse_feed_titles(feed_text: str) -> list[str]:
        """Extract item/entry titles from RSS/Atom XML text using xml.etree.ElementTree with safe fallback."""
        titles: list[str] = []
        if not feed_text or not feed_text.strip():
            return titles

        # 1. ElementTree XML parsing (handles CDATA and namespaces safely)
        try:
            xml_bytes = feed_text.strip().encode("utf-8")
            root = ET.fromstring(xml_bytes)

            for elem in root.iter():
                local_tag = elem.tag.split("}")[-1] if "}" in elem.tag else elem.tag
                if local_tag in ("item", "entry"):
                    for child in elem:
                        child_local = child.tag.split("}")[-1] if "}" in child.tag else child.tag
                        if child_local == "title" and child.text:
                            cleaned = child.text.strip()
                            if cleaned:
                                titles.append(cleaned)
                                break
            if titles:
                return titles
        except Exception as xml_err:
            logger.warning(f"[NEWS_HARVESTER] XML parsing failed, attempting fallback: {xml_err}")

        # 2. Resilient regex fallback for malformed feeds
        item_blocks = re.findall(
            r"<(?:item|entry)[\s>](.*?)(?:</(?:item|entry)>|(?=<(?:item|entry)[\s>]|$))",
            feed_text,
            re.DOTALL | re.IGNORECASE,
        )
        for block in item_blocks:
            m = re.search(r"<title[\s>](?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", block, re.DOTALL | re.IGNORECASE)
            if m:
                t = re.sub(r"<!\[CDATA\[|\]\]>", "", m.group(1)).strip()
                if t:
                    titles.append(t)

        if not titles:
            all_titles = re.findall(
                r"<title[\s>](?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", feed_text, re.DOTALL | re.IGNORECASE
            )
            for raw_t in all_titles:
                t = re.sub(r"<!\[CDATA\[|\]\]>", "", raw_t).strip()
                if t:
                    titles.append(t)

        return titles

    async def _poll_feeds(self) -> None:
        """Poll public RSS feeds with strict 5.0s network timeout and multi-feed resilience."""
        headers = {"User-Agent": "EDGE-Proprietary-Bot/1.0"}
        timeout = aiohttp.ClientTimeout(total=5.0)
        feeds = [
            ("https://www.coindesk.com/arc/outboundfeeds/rss/", "coindesk_rss", "coindesk.com"),
            ("https://cointelegraph.com/rss", "cointelegraph_rss", "cointelegraph.com"),
            ("https://decrypt.co/feed", "decrypt_rss", "decrypt.co"),
        ]
        async with aiohttp.ClientSession(headers=headers, timeout=timeout) as session:
            for url, src, domain in feeds:
                try:
                    async with session.get(url) as resp:
                        if resp.status == 200:
                            text = await resp.text()
                            titles = self._parse_feed_titles(text)
                            if titles:
                                for title in titles[:5]:
                                    await self.process_headline(
                                        title=title,
                                        src=src,
                                        domain=domain,
                                        tier="T2",
                                    )
                                self._last_successful_poll_ts = time.time()
                except Exception as e:
                    logger.debug(f"[NEWS_HARVESTER] Feed fetch notice ({domain}): {e}")

    def stop(self) -> None:
        self._running = False
