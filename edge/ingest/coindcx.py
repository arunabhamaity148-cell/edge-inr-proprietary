"""EDGE/INR CoinDCX Ingestion Engine.

Blueprint §1.5:
- Spot market stream for INR execution universe: BTC/INR, ETH/INR, USDT/INR, XRP/INR, SOL/INR, ADA/INR.
- High-reliability REST candle and ticker polling with strict rate-limiting and 429 backoff.
- Stale-mask propagation on feed timeouts.
- Exponential backoff with jitter on WS and REST reconnects.
- Mock simulation mode for offline environments.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import random
import time
from collections.abc import Callable, Coroutine
from typing import Any

import aiohttp
import websockets

from edge.bus.schemas import Bar, DepthEvent, Tick
from edge.common.errors import fail_closed

logger = logging.getLogger("edge.ingest.coindcx")


def _parse_retry_after(header_val: Any, default: float = 15.0) -> float:
    """Parse HTTP Retry-After header safely, returning bounded seconds."""
    if header_val is None:
        return default
    try:
        val = float(header_val)
        if math.isfinite(val) and val > 0.0:
            return min(300.0, val)
    except (TypeError, ValueError):
        return default
    return default


def _futures_resolution(interval: str) -> str:
    """Map EDGE intervals onto CoinDCX futures candlestick resolutions."""
    mapping = {"1m": "1", "5m": "5", "1h": "60", "1d": "1D"}
    return mapping.get(interval, "1")


def _normalize_candle_payload(payload: Any) -> list[dict[str, Any]]:
    """Accept both spot candle lists and futures `{s, data}` candlestick payloads."""
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, list):
            return [row for row in data if isinstance(row, dict)]
    return []


def _parse_interval_ms(interval: str) -> int:
    """Parse interval string into milliseconds."""
    val = int("".join(c for c in interval if c.isdigit()) or "1")
    unit = "".join(c for c in interval if c.isalpha()).lower()
    if unit == "m":
        return val * 60 * 1000
    if unit == "h":
        return val * 3600 * 1000
    if unit == "d":
        return val * 86400 * 1000
    return 60 * 1000


class CoinDCXFeed:
    """Manages CoinDCX USDT-M Futures WebSocket feeds and deterministic REST polling fallback."""

    WS_URL = "wss://stream.coindcx.com"
    REST_URL = "https://api.coindcx.com"
    FUTURES_REST_URL = "https://public.coindcx.com"
    STALE_TIMEOUT_S = 15.0
    MAX_CONNECTION_LIFETIME = 24 * 3600.0  # 24h proactive connection rotation limit

    DEFAULT_PAIRS = ["B-BTC_USDT", "B-ETH_USDT", "B-SOL_USDT", "B-XRP_USDT"]

    def __init__(
        self,
        pairs: list[str] | None = None,
        on_bar_cb: Callable[[Bar], Coroutine[Any, Any, None]] | None = None,
        on_tick_cb: Callable[[Tick], Coroutine[Any, Any, None]] | None = None,
        on_depth_cb: Callable[[DepthEvent], Coroutine[Any, Any, None]] | None = None,
        mock_mode: bool = False,
        rate_limit_hz: float = 1.0,
        stale_timeout_s: float = 60.0,
    ):
        self.pairs = pairs or self.DEFAULT_PAIRS
        self.on_bar_cb = on_bar_cb
        self.on_tick_cb = on_tick_cb
        self.on_depth_cb = on_depth_cb
        self.mock_mode = mock_mode
        self.rate_limit_hz = rate_limit_hz
        self.stale_timeout_s = stale_timeout_s
        self._running: bool = False
        self._last_event_ts: float = time.time()
        self._stale_until: float = 0.0
        self._rate_limited_until: float = 0.0
        self._ws_consecutive_failures: int = 0
        self._rest_error_attempts: int = 0
        self._rest_only_until: float = 0.0
        self._rest_fallback_interval: float = max(3.0, 1.0 / max(0.1, rate_limit_hz))
        self._last_candle_poll_ts: float = 0.0
        self._candle_poll_interval: float = 30.0  # Throttled to avoid REST 429
        self._orderbook_poll_interval: float = 15.0  # Throttled parallel depth refresh while WS is up
        self._last_ws_depth_ts: dict[str, float] = {}
        self._last_emitted_open_ts: dict[tuple[str, str], int] = {}
        self._last_warn_log_ts: dict[str, float] = {}
        self._pair_fail_attempts: dict[str, int] = {}
        self._pair_backoff_until: dict[str, float] = {}
        self._pair_fail_log_ts: dict[str, float] = {}
        self._session: aiohttp.ClientSession | None = None

    def _log_rate_limited_warning(self, key: str, msg: str, interval_s: float = 10.0) -> None:
        """Emit a rate-limited WARNING log to avoid flooding during continuous network/polling outages."""
        now = time.time()
        if now - self._last_warn_log_ts.get(key, 0.0) >= interval_s:
            logger.warning(msg)
            self._last_warn_log_ts[key] = now

    @staticmethod
    def _is_futures_pair(pair: str) -> bool:
        return pair.upper().startswith("B-")

    def _futures_orderbook_url(self, pair: str) -> str:
        return f"{self.FUTURES_REST_URL}/market_data/v3/orderbook/{pair.upper()}-futures/50"

    def _pair_in_backoff(self, pair: str) -> bool:
        return time.time() < self._pair_backoff_until.get(pair.upper(), 0.0)

    def _note_pair_rest_success(self, pair: str) -> None:
        key = pair.upper()
        self._pair_fail_attempts.pop(key, None)
        self._pair_backoff_until.pop(key, None)

    def _note_pair_rest_failure(self, pair: str, kind: str, status: int, url: str) -> None:
        """Isolate a failing symbol: exponential backoff, one WARNING per symbol per hour, no fake data."""
        key = pair.upper()
        attempts = self._pair_fail_attempts.get(key, 0) + 1
        self._pair_fail_attempts[key] = attempts
        delay = min(3600.0, 15.0 * (2 ** min(8, attempts - 1)))
        self._pair_backoff_until[key] = time.time() + delay
        self._rest_error_attempts += 1
        now = time.time()
        if now - self._pair_fail_log_ts.get(key, 0.0) >= 3600.0:
            self._pair_fail_log_ts[key] = now
            logger.warning(
                "[COINDCX_FEED] REST %s non-200 status %s for %s url=%s; backoff %.0fs. "
                "No synthetic book or candles.",
                kind,
                status,
                key,
                url,
                delay,
            )

    @property
    def is_stale(self) -> bool:
        """Feed is stale if no market event arrived within stale_timeout_s or under cooldown."""
        return (time.time() - self._last_event_ts > self.stale_timeout_s) or (time.time() < self._stale_until)

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=5.0),
                headers={"User-Agent": "EDGE-Proprietary/2.0"},
            )
        return self._session

    @fail_closed(default_return=None)
    async def process_trade(self, trade_data: dict[str, Any]) -> None:
        """Process real-time trade event into a Tick struct (P2-21: correct aggressor side)."""
        symbol = str(trade_data.get("s", "")).strip().upper()
        if not symbol:
            self._log_rate_limited_warning(
                "coindcx_trade_missing_sym",
                "[COINDCX_FEED] Skipping trade frame with missing symbol",
            )
            return
        price = float(trade_data.get("p", 0.0))
        size = float(trade_data.get("q", 0.0))
        raw_ts = int(trade_data.get("T") or time.time() * 1000)
        ts = raw_ts * 1000 if raw_ts < 1e11 else raw_ts
        is_buyer_maker = bool(trade_data.get("m", False))
        # m=True means buyer is maker, so taker/aggressor is seller
        side = "sell" if is_buyer_maker else "buy"

        if not (math.isfinite(price) and math.isfinite(size) and price > 0.0 and size >= 0.0):
            return

        self._last_event_ts = time.time()
        if self.on_tick_cb:
            tick = Tick(
                venue="coindcx",
                symbol=symbol,
                ts=ts,
                price=price,
                size=size,
                side=side,
                is_buyer_maker=is_buyer_maker,
            )
            await self.on_tick_cb(tick)

    @fail_closed(default_return=None)
    async def poll_rest_tickers(self) -> None:
        """Deterministic REST polling of public tickers (futures RT for B-* pairs, spot for spot pairs)."""
        if time.time() < self._rate_limited_until:
            return

        session = await self._get_session()
        now_ms = int(time.time() * 1000)

        futures_pairs = [p for p in self.pairs if p.upper().startswith("B-")]
        spot_pairs = [p for p in self.pairs if not p.upper().startswith("B-")]

        if futures_pairs:
            fut_url = f"{self.FUTURES_REST_URL}/market_data/v3/current_prices/futures/rt"
            try:
                async with session.get(fut_url) as resp:
                    if resp.status == 429:
                        retry_after = _parse_retry_after(resp.headers.get("Retry-After"), 15.0)
                        self._rate_limited_until = time.time() + retry_after
                        self._stale_until = time.time() + retry_after
                        logger.warning(f"[COINDCX_FEED] REST futures ticker rate limited (429). Backing off for {retry_after:.1f}s.")
                        return

                    if resp.status == 200:
                        payload = await resp.json()
                        prices_map = payload.get("prices", {}) if isinstance(payload, dict) else {}
                        if isinstance(prices_map, dict):
                            self._last_event_ts = time.time()
                            self._rest_error_attempts = 0
                            for pair in futures_pairs:
                                f_data = prices_map.get(pair) or prices_map.get(pair.upper())
                                if not isinstance(f_data, dict):
                                    continue
                                raw_px = f_data.get("ls")
                                if raw_px in (None, "", 0, 0.0):
                                    raw_px = f_data.get("mp")
                                last_px = float(raw_px or 0.0)
                                vol = float(f_data.get("v", 0.0) or 0.0)
                                if math.isfinite(last_px) and last_px > 0 and self.on_tick_cb:
                                    tick = Tick(
                                        venue="coindcx",
                                        symbol=pair.upper(),
                                        ts=now_ms,
                                        price=last_px,
                                        size=vol if math.isfinite(vol) and vol >= 0.0 else 0.0,
                                        side="buy",
                                    )
                                    await self.on_tick_cb(tick)
                    else:
                        self._rest_error_attempts += 1
                        self._log_rate_limited_warning(
                            f"ticker_status_{resp.status}",
                            f"[COINDCX_FEED] REST futures ticker status: {resp.status}",
                        )
            except Exception as exc:
                self._rest_error_attempts += 1
                self._log_rate_limited_warning(
                    "ticker_exception",
                    f"[COINDCX_FEED] REST ticker exception: {exc}",
                )

        if spot_pairs:
            url = f"{self.REST_URL}/exchange/ticker"
            try:
                async with session.get(url) as resp:
                    if resp.status == 429:
                        retry_after = _parse_retry_after(resp.headers.get("Retry-After"), 15.0)
                        self._rate_limited_until = time.time() + retry_after
                        self._stale_until = time.time() + retry_after
                        logger.warning(f"[COINDCX_FEED] REST rate limited (429). Backing off for {retry_after:.1f}s.")
                        return

                    if resp.status == 200:
                        tickers = await resp.json()
                        self._last_event_ts = time.time()
                        self._rest_error_attempts = 0
                        if isinstance(tickers, list):
                            ticker_map = {str(t.get("market", "")).upper(): t for t in tickers if isinstance(t, dict)}
                            for pair in spot_pairs:
                                norm_p = pair.upper().replace("_", "").replace("-", "").replace("/", "")
                                t_data = ticker_map.get(pair.upper()) or ticker_map.get(norm_p)
                                if t_data:
                                    last_px = float(t_data.get("last_price", 0.0) or 0.0)
                                    if math.isfinite(last_px) and last_px > 0 and self.on_tick_cb:
                                        tick = Tick(
                                            venue="coindcx",
                                            symbol=pair.upper(),
                                            ts=now_ms,
                                            price=last_px,
                                            size=float(t_data.get("volume", 0.0) or 0.0),
                                            side="buy",
                                        )
                                        await self.on_tick_cb(tick)
                    else:
                        self._rest_error_attempts += 1
                        self._log_rate_limited_warning(
                            f"ticker_status_{resp.status}",
                            f"[COINDCX_FEED] REST ticker status: {resp.status}",
                        )
            except Exception as exc:
                self._rest_error_attempts += 1
                self._log_rate_limited_warning(
                    "ticker_exception",
                    f"[COINDCX_FEED] REST ticker exception: {exc}",
                )

    @fail_closed(default_return=None)
    async def poll_rest_candles(self, pair: str, interval: str = "1m") -> None:
        """REST fallback to retrieve futures candles with rate-limiting and stale tracking."""
        if time.time() < self._rate_limited_until or self._pair_in_backoff(pair):
            return

        session = await self._get_session()
        if self._is_futures_pair(pair):
            # Official futures candlesticks. Legacy /market_data/candles returns 422 for B-XAU_USDT.
            now_s = int(time.time())
            url = f"{self.FUTURES_REST_URL}/market_data/candlesticks"
            params = {
                "pair": pair.upper(),
                "from": now_s - 15 * 60,
                "to": now_s,
                "resolution": _futures_resolution(interval),
                "pcode": "f",
            }
        else:
            url = f"{self.REST_URL}/market_data/candles"
            params = {"pair": pair, "interval": interval, "limit": 5}
        async with session.get(url, params=params) as resp:
            if resp.status == 429:
                retry_after = _parse_retry_after(resp.headers.get("Retry-After"), 15.0)
                self._rate_limited_until = time.time() + retry_after
                self._stale_until = time.time() + retry_after
                logger.warning(f"[COINDCX_FEED] REST candles rate limited (429). Cooldown: {retry_after:.1f}s.")
                return

            if resp.status == 200:
                self._rest_error_attempts = 0
                self._note_pair_rest_success(pair)
                candles = _normalize_candle_payload(await resp.json())
                if candles:
                    now_ms = int(time.time() * 1000)
                    interval_ms = _parse_interval_ms(interval)
                    pair_norm = pair.upper()
                    last_emitted = self._last_emitted_open_ts.get((pair_norm, interval), 0)

                    for c in candles:
                        if isinstance(c, dict):
                            raw_time = int(c.get("time", 0))
                            open_ts = raw_time * 1000 if raw_time < 1e11 else raw_time
                            close_ts = open_ts + interval_ms - 1

                            # Emit ONLY newly closed bars (P0-03, R4)
                            is_closed = (open_ts + interval_ms) <= now_ms
                            if not is_closed or open_ts <= last_emitted:
                                continue

                            self._last_emitted_open_ts[(pair_norm, interval)] = open_ts
                            last_emitted = open_ts
                            self._last_event_ts = time.time()

                            bar = Bar(
                                venue="coindcx",
                                symbol=pair_norm,
                                timeframe=interval,
                                open_ts=open_ts,
                                close_ts=close_ts,
                                open=float(c.get("open", 0.0)),
                                high=float(c.get("high", 0.0)),
                                low=float(c.get("low", 0.0)),
                                close=float(c.get("close", 0.0)),
                                volume=float(c.get("volume", 0.0)),
                                is_closed=True,
                                stale=self.is_stale,
                            )
                            if self.on_bar_cb:
                                await self.on_bar_cb(bar)
            else:
                self._note_pair_rest_failure(pair, "candles", int(resp.status), url)

    @fail_closed(default_return=None)
    async def process_orderbook(self, pair: str, data: dict[str, Any]) -> None:
        """Calculate top-of-book spread and 0.5% depth notional for CoinDCX pair."""
        raw_bids = data.get("bids", [])
        raw_asks = data.get("asks", [])
        if not raw_bids or not raw_asks:
            return

        bids: list[tuple[float, float]] = []
        if isinstance(raw_bids, dict):
            bids = [(float(p), float(q)) for p, q in raw_bids.items()]
        elif isinstance(raw_bids, list):
            for item in raw_bids:
                if isinstance(item, list) and len(item) >= 2:
                    bids.append((float(item[0]), float(item[1])))
                elif isinstance(item, dict):
                    bids.append((float(item.get("price", 0.0)), float(item.get("quantity", 0.0))))

        asks: list[tuple[float, float]] = []
        if isinstance(raw_asks, dict):
            asks = [(float(p), float(q)) for p, q in raw_asks.items()]
        elif isinstance(raw_asks, list):
            for item in raw_asks:
                if isinstance(item, list) and len(item) >= 2:
                    asks.append((float(item[0]), float(item[1])))
                elif isinstance(item, dict):
                    asks.append((float(item.get("price", 0.0)), float(item.get("quantity", 0.0))))

        if not bids or not asks:
            return

        bids.sort(key=lambda x: x[0], reverse=True)
        asks.sort(key=lambda x: x[0])

        best_bid = bids[0][0]
        best_ask = asks[0][0]
        if not (math.isfinite(best_bid) and math.isfinite(best_ask)) or best_bid <= 0 or best_ask < best_bid:
            return

        mid = (best_bid + best_ask) / 2.0
        spread_bps = ((best_ask - best_bid) / mid) * 10000.0

        bid_boundary = mid * 0.995
        ask_boundary = mid * 1.005
        depth_05 = sum(p * q for p, q in bids if p >= bid_boundary) + \
                   sum(p * q for p, q in asks if p <= ask_boundary)

        now_ms = int(time.time() * 1000)
        mid_prec = 2 if mid >= 100.0 else (4 if mid >= 1.0 else 6)
        evt = DepthEvent(
            ts=now_ms,
            venue="coindcx",
            sym=pair.upper(),
            spread_bps=round(spread_bps, 2),
            depth_05pct_notional=round(depth_05, 2),
            best_bid=best_bid,
            best_ask=best_ask,
            mid=round(mid, mid_prec),
        )
        if self.on_depth_cb:
            await self.on_depth_cb(evt)

    @fail_closed(default_return=None)
    async def poll_rest_orderbook(self, pair: str) -> None:
        """Poll orderbook snapshot from CoinDCX REST API."""
        if time.time() < self._rate_limited_until or self._pair_in_backoff(pair):
            return
        session = await self._get_session()
        if self._is_futures_pair(pair):
            # Official futures orderbook. Legacy /market_data/orderbook returns 422 for B-XAU_USDT.
            url = self._futures_orderbook_url(pair)
            params = None
        else:
            url = f"{self.REST_URL}/market_data/orderbook"
            params = {"pair": pair}
        try:
            async with session.get(url, params=params) as resp:
                if resp.status == 429:
                    retry_after = _parse_retry_after(resp.headers.get("Retry-After"), 15.0)
                    self._rate_limited_until = time.time() + retry_after
                    self._stale_until = time.time() + retry_after
                    logger.warning(f"[COINDCX_FEED] REST orderbook rate limited (429). Cooldown: {retry_after:.1f}s.")
                    return
                if resp.status == 200:
                    self._rest_error_attempts = 0
                    self._note_pair_rest_success(pair)
                    data = await resp.json()
                    if isinstance(data, dict):
                        await self.process_orderbook(pair, data)
                else:
                    self._note_pair_rest_failure(pair, "orderbook", int(resp.status), url)
        except Exception as exc:
            self._rest_error_attempts += 1
            self._log_rate_limited_warning(
                f"orderbook_{pair}",
                f"[COINDCX_FEED] Orderbook poll error for {pair}: {exc}",
            )

    async def _ws_orderbook_poll_loop(self) -> None:
        """Keep CoinDCX spread/depth fresh via throttled 15s REST polling while WS is connected."""
        while self._running:
            now = time.time()
            for pair in self.pairs:
                if not self._running:
                    break
                if now - self._last_ws_depth_ts.get(pair.upper(), 0.0) >= self._orderbook_poll_interval:
                    try:
                        await self.poll_rest_orderbook(pair)
                    except Exception as exc:
                        self._log_rate_limited_warning(
                            f"ws_ob_poll_{pair}",
                            f"[COINDCX_FEED] Parallel orderbook poll error for {pair}: {exc}",
                        )
            await asyncio.sleep(self._orderbook_poll_interval)

    async def _execute_rest_poll(self) -> None:
        """Execute decoupled REST polling: tickers every cycle, orderbooks every 15s, candles every 30s."""
        await self.poll_rest_tickers()
        now = time.time()
        if now - getattr(self, "_last_ob_poll_ts", 0.0) >= self._orderbook_poll_interval:
            self._last_ob_poll_ts = now
            for p in self.pairs:
                if not self._running:
                    break
                await self.poll_rest_orderbook(p)
        if now - self._last_candle_poll_ts >= self._candle_poll_interval:
            self._last_candle_poll_ts = now
            for p in self.pairs:
                if not self._running:
                    break
                await self.poll_rest_candles(p, "1m")

    async def run(self) -> None:
        """Main WebSocket loop with automatic deterministic REST polling fallback and backoff."""
        self._running = True
        logger.info(
            "[COINDCX_FEED] Futures REST orderbook %s/market_data/v3/orderbook/<PAIR>-futures/50 "
            "candlesticks %s/market_data/candlesticks",
            self.FUTURES_REST_URL,
            self.FUTURES_REST_URL,
        )

        if self.mock_mode:
            logger.info("[COINDCX_FEED] Running in mock simulation mode.")
            while self._running:
                now_ms = int(time.time() * 1000)
                for pair in self.pairs:
                    p_upper = pair.upper()
                    mock_px = (
                        95000.0 if "BTC" in p_upper
                        else (3200.0 if "ETH" in p_upper
                        else (210.0 if "SOL" in p_upper
                        else (1.20 if "XRP" in p_upper else 100.0)))
                    )
                    mock_tick = Tick(
                        venue="coindcx",
                        symbol=p_upper,
                        ts=now_ms,
                        price=mock_px,
                        size=0.1,
                        side="buy",
                    )
                    if self.on_tick_cb:
                        await self.on_tick_cb(mock_tick)
                    if self.on_depth_cb:
                        mock_depth = DepthEvent(
                            ts=now_ms,
                            venue="coindcx",
                            sym=p_upper,
                            spread_bps=2.5,
                            depth_05pct_notional=500000.0,
                            best_bid=mock_px - 0.5,
                            best_ask=mock_px + 0.5,
                            mid=mock_px,
                        )
                        await self.on_depth_cb(mock_depth)
                await asyncio.sleep(2.0)
            return

        try:
            while self._running:
                now = time.time()
                # If in REST fallback window, poll REST with bounded error backoff
                if now < self._rest_only_until:
                    try:
                        await self._execute_rest_poll()
                    except Exception as rest_err:
                        self._rest_error_attempts += 1
                        self._log_rate_limited_warning(
                            "rest_poll_loop",
                            f"[COINDCX_FEED] REST polling error: {rest_err}",
                        )

                    if self._rest_error_attempts > 0:
                        jitter = random.uniform(0.0, 0.5)
                        rest_backoff = min(
                            30.0,
                            self._rest_fallback_interval * (2 ** min(4, self._rest_error_attempts - 1)) + jitter,
                        )
                        await asyncio.sleep(rest_backoff)
                    else:
                        await asyncio.sleep(self._rest_fallback_interval)
                    continue

                try:
                    logger.info(f"[COINDCX_FEED] Connecting to {self.WS_URL}...")
                    connected_at = time.time()
                    async with websockets.connect(
                        self.WS_URL,
                        ping_interval=20,
                        ping_timeout=10,
                        close_timeout=10,
                    ) as ws:
                        self._ws_consecutive_failures = 0
                        # 1. Join trade + orderbook/depth channels
                        channels: list[str] = []
                        for p in self.pairs:
                            p_low = p.lower()
                            channels.append(f"{p_low}@trades")
                            channels.append(f"{p_low}@orderbook")
                        sub_payload = {"event": "join", "channels": channels}
                        await ws.send(json.dumps(sub_payload))
                        # 2. Join 1m candlestick channels (Context7 format)
                        for p in self.pairs:
                            try:
                                await ws.send(json.dumps({"channelName": f"{p}_1m"}))
                            except Exception as exc:
                                logger.warning(f"[CoinDCX] Failed to join channel {p}_1m: {exc}")

                        ob_poll_task = asyncio.create_task(self._ws_orderbook_poll_loop())
                        try:
                            async for msg in ws:
                                if not self._running:
                                    break
                                # Proactive 24h rotation
                                if time.time() - connected_at >= self.MAX_CONNECTION_LIFETIME:
                                    logger.info("[COINDCX_FEED] 24h connection limit reached. Rotating WS connection...")
                                    break

                                raw_msg = (
                                    msg.decode("utf-8", errors="replace")
                                    if isinstance(msg, (bytes, bytearray))
                                    else msg
                                )
                                data = json.loads(raw_msg)
                                if isinstance(data, dict):
                                    ev = data.get("event")
                                    if ev == "trade":
                                        await self.process_trade(data.get("data", {}))
                                    elif ev in ("depth", "orderbook"):
                                        ob_data = data.get("data", {})
                                        if isinstance(ob_data, str):
                                            try:
                                                ob_data = json.loads(ob_data)
                                            except Exception as exc:
                                                logger.debug(f"[COINDCX_FEED] Ignored malformed WS depth JSON: {exc}")
                                                ob_data = {}
                                        c_pair = str(data.get("channel", "")).split("@")[0].upper()
                                        if not c_pair and isinstance(ob_data, dict):
                                            c_pair = str(ob_data.get("s") or ob_data.get("pair") or "").upper()
                                        if c_pair and isinstance(ob_data, dict):
                                            self._last_ws_depth_ts[c_pair] = time.time()
                                            await self.process_orderbook(c_pair, ob_data)
                                    elif ev == "candlestick":
                                        c_data = data.get("data", {})
                                        close_px = float(c_data.get("c", 0.0) or 0.0)
                                        if math.isfinite(close_px) and close_px > 0:
                                            self._last_event_ts = time.time()
                                            sym = str(c_data.get("s", "")).strip().upper()
                                            if not sym:
                                                ch = str(c_data.get("channel") or data.get("channel") or "").strip()
                                                if ch:
                                                    sym = ch.rsplit("_", 1)[0].upper() if "_" in ch else ch.upper()
                                            if sym and self.on_tick_cb:
                                                raw_t = int(c_data.get("T") or time.time() * 1000)
                                                tick_ts = raw_t * 1000 if raw_t < 1e11 else raw_t
                                                await self.on_tick_cb(Tick(
                                                    venue="coindcx",
                                                    symbol=sym,
                                                    ts=tick_ts,
                                                    price=close_px,
                                                    size=float(c_data.get("v", 0.0) or 0.0),
                                                    side="buy",
                                                ))
                        finally:
                            if not ob_poll_task.done():
                                ob_poll_task.cancel()
                            try:
                                await ob_poll_task
                            except asyncio.CancelledError as exc:
                                _ = exc
                except asyncio.CancelledError:
                    break
                except Exception as e:
                    self._ws_consecutive_failures += 1
                    err_str = str(e)
                    is_503 = "503" in err_str or "server rejected WebSocket connection" in err_str

                    if is_503 or self._ws_consecutive_failures > 1:
                        self._log_rate_limited_warning(
                            "coindcx_ws_fail",
                            f"[COINDCX_FEED] WS connection failed ({self._ws_consecutive_failures}/3): {e}. "
                            "Using REST fallback...",
                            interval_s=30.0,
                        )
                    else:
                        logger.warning(f"[COINDCX_FEED] WS connection dropped: {e}. Initiating REST fallback...")

                    # Fallback REST query
                    try:
                        await self._execute_rest_poll()
                    except Exception as rest_err:
                        self._log_rate_limited_warning(
                            "rest_fallback",
                            f"[COINDCX_FEED] REST fallback error: {rest_err}",
                        )

                    if self._ws_consecutive_failures >= 3:
                        self._rest_only_until = time.time() + 900.0  # 15 minutes REST only
                        logger.info(
                            f"[COINDCX_FEED] CoinDCX WS failed {self._ws_consecutive_failures} consecutive times (503). "
                            "Switching to REST API polling ONLY for next 15 minutes."
                        )
                        await asyncio.sleep(self._rest_fallback_interval)
                    else:
                        # Exponential backoff with jitter (base=1s, max=60s)
                        jitter = random.uniform(0.0, 1.0)
                        backoff_delay = min(60.0, 1.0 * (2 ** (self._ws_consecutive_failures - 1)) + jitter)
                        await asyncio.sleep(backoff_delay)
        finally:
            await self.close()

    async def close(self) -> None:
        self._running = False
        if self._session and not self._session.closed:
            await self._session.close()

    def stop(self) -> None:
        self._running = False
