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
import math
import re
import time
import xml.etree.ElementTree as ET
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from collections import defaultdict, deque
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any

import aiohttp

from edge.bus.schemas import NewsEvent
from edge.common.errors import fail_closed
from edge.news.lexer import NewsLexer, classify_news_scope

logger = logging.getLogger("edge.news.harvester")


class NewsHarvester:
    """Polls external feeds, runs lexer, computes velocity, and emits NewsEvents."""

    MAX_STALENESS_TIMEOUT_S: float = 300.0  # 5 minutes without fresh headlines triggers fail-closed VETO
    MAX_HEADLINE_AGE_S: float = 2.0 * 3600.0  # Ignore RSS items older than 2h so restarts cannot re-arm G15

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
        self._session: aiohttp.ClientSession | None = None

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
        published_ts_s: float | None = None,
    ) -> NewsEvent | None:
        """Process headline through lexer and velocity tracker; emit NewsEvent."""
        now = time.time()
        event_ts_s = now
        if published_ts_s is not None and math.isfinite(published_ts_s) and published_ts_s > 0.0:
            age_s = now - published_ts_s
            if age_s > self.MAX_HEADLINE_AGE_S:
                title_hash = self._compute_hash(title)
                if title_hash not in self._seen_hashes:
                    self._seen_hashes.add(title_hash)
                    self._seen_hashes_order.append(title_hash)
                return None
            event_ts_s = published_ts_s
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
            ts=int(event_ts_s * 1000),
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
            scope=sentiment.scope,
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

        try:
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
                            scope="GLOBAL_MACRO",
                        )
                        if self.on_event_cb:
                            await self.on_event_cb(stale_event)
                        self._stale_veto_emitted = True
                        self._last_stale_veto_ts = now
                else:
                    self._stale_veto_emitted = False
                    self._last_stale_veto_ts = 0.0

                await asyncio.sleep(self.poll_interval_s)
        finally:
            await self.close()

    @staticmethod
    def _parse_feed_timestamp(raw: str | None) -> float | None:
        """Parse RSS pubDate / Atom updated into UTC epoch seconds."""
        if not raw or not str(raw).strip():
            return None
        text = str(raw).strip()
        try:
            parsed = parsedate_to_datetime(text)
        except (TypeError, ValueError, IndexError):
            parsed = None
        if parsed is None:
            try:
                parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            except ValueError:
                return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.timestamp()

    @classmethod
    def _parse_feed_items(cls, feed_text: str) -> list[tuple[str, float | None]]:
        """Extract (title, published_ts_s) from RSS/Atom XML with a regex fallback."""
        items: list[tuple[str, float | None]] = []
        if not feed_text or not feed_text.strip():
            return items

        try:
            xml_bytes = feed_text.strip().encode("utf-8")
            root = ET.fromstring(xml_bytes)
            for elem in root.iter():
                local_tag = elem.tag.split("}")[-1] if "}" in elem.tag else elem.tag
                if local_tag not in ("item", "entry"):
                    continue
                title = None
                published = None
                for child in elem:
                    child_local = child.tag.split("}")[-1] if "}" in child.tag else child.tag
                    if child_local == "title" and child.text and title is None:
                        cleaned = child.text.strip()
                        if cleaned:
                            title = cleaned
                    elif child_local in ("pubDate", "updated", "published", "date") and child.text and published is None:
                        published = cls._parse_feed_timestamp(child.text)
                if title:
                    items.append((title, published))
            if items:
                return items
        except Exception as xml_err:
            logger.warning(f"[NEWS_HARVESTER] XML parsing failed, attempting fallback: {xml_err}")

        item_blocks = re.findall(
            r"<(?:item|entry)[\s>](.*?)(?:</(?:item|entry)>|(?=<(?:item|entry)[\s>]|$))",
            feed_text,
            re.DOTALL | re.IGNORECASE,
        )
        for block in item_blocks:
            m = re.search(r"<title[\s>](?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</title>", block, re.DOTALL | re.IGNORECASE)
            if not m:
                continue
            t = re.sub(r"<!\[CDATA\[|\]\]>", "", m.group(1)).strip()
            if not t:
                continue
            dm = re.search(
                r"<(?:pubDate|updated|published)[\s>](?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</(?:pubDate|updated|published)>",
                block,
                re.DOTALL | re.IGNORECASE,
            )
            published = cls._parse_feed_timestamp(dm.group(1).strip() if dm else None)
            items.append((t, published))
        return items

    @classmethod
    def _parse_feed_titles(cls, feed_text: str) -> list[str]:
        """Extract item/entry titles from RSS/Atom XML text using xml.etree.ElementTree with safe fallback."""
        return [title for title, _ in cls._parse_feed_items(feed_text)]

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            headers = {"User-Agent": "EDGE-Proprietary-Bot/1.0"}
            timeout = aiohttp.ClientTimeout(total=5.0)
            connector = aiohttp.TCPConnector(limit=10)
            self._session = aiohttp.ClientSession(headers=headers, timeout=timeout, connector=connector)
        return self._session

    async def _poll_feeds(self) -> None:
        """Poll public RSS feeds with strict 5.0s network timeout and persistent session reuse."""
        feeds = [
            ("https://www.coindesk.com/arc/outboundfeeds/rss/", "coindesk_rss", "coindesk.com"),
            ("https://cointelegraph.com/rss", "cointelegraph_rss", "cointelegraph.com"),
            ("https://decrypt.co/feed", "decrypt_rss", "decrypt.co"),
        ]
        session = await self._get_session()
        for url, src, domain in feeds:
            try:
                async with session.get(url) as resp:
                    if resp.status == 200:
                        text = await resp.text()
                        items = self._parse_feed_items(text)
                        if items:
                            for title, published_ts_s in items[:5]:
                                await self.process_headline(
                                    title=title,
                                    src=src,
                                    domain=domain,
                                    tier="T2",
                                    published_ts_s=published_ts_s,
                                )
                            self._last_successful_poll_ts = time.time()
            except Exception as e:
                logger.debug(f"[NEWS_HARVESTER] Feed fetch notice ({domain}): {e}")

    async def close(self) -> None:
        self._running = False
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    def stop(self) -> None:
        self._running = False


# v1.1 News Scope (S0, Half-Life minutes) parameters
NEWS_SCOPE_PARAMS: dict[str, tuple[float, float]] = {
    "GLOBAL_MACRO": (1.00, 18.0),
    "CRYPTO_SYSTEMIC": (0.95, 22.0),
    "GOLD_MACRO": (0.90, 15.0),
    "SINGLE_ASSET": (1.00, 18.0),
}


@dataclass(frozen=True, slots=True)
class _ActiveNewsEntry:
    scope: str
    asset: str
    ts_s: float
    s0: float
    half_life_min: float


def _extract_news_base(symbol_or_asset: str) -> str:
    s = (symbol_or_asset or "").upper().strip()
    if s.startswith(("B-", "B_")):
        s = s[2:]
    if ":" in s:
        s = s.split(":", 1)[0]
    for sep in ("/", "-", "_"):
        if sep in s:
            s = s.split(sep, 1)[0]
    for quote in ("USDT", "INR", "USD"):
        if s.endswith(quote) and len(s) > len(quote):
            s = s[: -len(quote)]
            break
    return s


class NewsIntensityTracker:
    """O(1)-bounded v1.1 Asset-Scope & Exponential TTL Decay intensity tracker I_news(s, t)."""

    __slots__ = ("_entries",)

    def __init__(self, maxlen: int = 128) -> None:
        self._entries: deque[_ActiveNewsEntry] = deque(maxlen=maxlen)

    def record_event(self, event: NewsEvent, now_s: float | None = None) -> None:
        """Record an adverse or macro NewsEvent with scope classification & exponential decay."""
        imp = str(getattr(event, "impact", "") or "").lower()
        pol = float(getattr(event, "pol", 0.0) or 0.0)
        is_relevant = imp in ("structural_adverse", "macro_blackout", "macro_impact", "macro") or pol <= -0.60
        if not is_relevant:
            return
        raw_ts = float(getattr(event, "ts", 0) or 0.0)
        if raw_ts > 1e11:
            ts_s = raw_ts / 1000.0
        elif raw_ts > 0.0:
            ts_s = raw_ts
        else:
            ts_s = now_s if now_s is not None else time.time()

        asset_u = _extract_news_base(str(getattr(event, "asset", "GLOBAL") or "GLOBAL"))
        raw_scope = str(getattr(event, "scope", "") or "").upper().strip()
        if raw_scope not in NEWS_SCOPE_PARAMS:
            raw_text = f"{getattr(event, 'title', '')} {getattr(event, 'raw', '')}"
            raw_scope = classify_news_scope(raw_text, asset_u, imp)

        s0, hl_min = NEWS_SCOPE_PARAMS.get(raw_scope, (1.00, 18.0))
        self.record_scoped(scope=raw_scope, asset=asset_u, ts_s=ts_s, s0=s0, half_life_min=hl_min)

    def record_scoped(
        self,
        *,
        scope: str,
        asset: str = "GLOBAL",
        ts_s: float | None = None,
        s0: float | None = None,
        half_life_min: float | None = None,
    ) -> None:
        """Record a scoped news shock directly."""
        sc = scope.upper().strip()
        def_s0, def_hl = NEWS_SCOPE_PARAMS.get(sc, (1.00, 18.0))
        eff_s0 = float(s0) if (s0 is not None and math.isfinite(s0)) else def_s0
        eff_hl = float(half_life_min) if (half_life_min is not None and math.isfinite(half_life_min) and half_life_min > 0.0) else def_hl
        eff_ts = float(ts_s) if (ts_s is not None and math.isfinite(ts_s) and ts_s > 0.0) else time.time()
        self._entries.append(
            _ActiveNewsEntry(
                scope=sc,
                asset=_extract_news_base(asset or "GLOBAL"),
                ts_s=eff_ts,
                s0=max(0.0, min(1.0, eff_s0)),
                half_life_min=max(0.1, eff_hl),
            )
        )

    def intensity(self, symbol: str, now_s: float | None = None) -> float:
        """Compute I_news(s, t) = max(S0 * exp(-ln(2) * (t - t_e) / H)) in [0.0, 1.0]."""
        if not self._entries:
            return 0.0
        t = float(now_s) if (now_s is not None and math.isfinite(now_s)) else time.time()
        base = _extract_news_base(symbol)
        is_gold = base == "XAU"
        best = 0.0
        for item in self._entries:
            dt_min = max(0.0, (t - item.ts_s) / 60.0)
            if item.scope == "GLOBAL_MACRO":
                applies = True
            elif item.scope == "CRYPTO_SYSTEMIC":
                applies = not is_gold
            elif item.scope == "GOLD_MACRO":
                applies = is_gold
            else:  # SINGLE_ASSET
                applies = base == item.asset
            if not applies:
                continue
            val = item.s0 * math.exp(-math.log(2.0) * dt_min / item.half_life_min)
            if math.isfinite(val) and val > best:
                best = val
        return max(0.0, min(1.0, best))

    def stop(self) -> None:
        """No-op stop for bounded NewsIntensityTracker (avoids __slots__ AttributeError)."""
        return
