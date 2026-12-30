"""EDGE/INR Binance Futures Ingestion Engine.

Blueprint §1.5 & Institutional Forensic Upgrade:
- Split WS streams: /public (depth20@500ms) and /market (klines, markPrice@1s, !forceOrder@arr).
- Multi-symbol ingestion for institutional portfolio coverage.
- Sequence gap detection on update IDs (u / lastUpdateId / pu) with 60s cooldown lock.
- Axiom A3: Stale mask on any sequence break (never forward-fill or interpolate).
- Real funding rate (r), index price (i), and mark price (p) extraction.
- Mock playback mode for offline/sandboxed execution.
- 24-hour connection rotation and proper ping/pong heartbeat enforcement.
- Exponential backoff with jitter on reconnections.
- Supervised concurrency isolating stream failures.
"""

from __future__ import annotations
from edge.common.instruments import InstrumentRegistry

import asyncio
import json
import logging
import math
import random
import time
from collections.abc import Callable, Coroutine
from typing import Any

import websockets

from edge.bus.schemas import Bar, DepthEvent, FundingEvent, LiquidationEvent, MarkPriceEvent, OpenInterestEvent, Tick
from edge.common.errors import fail_closed

logger = logging.getLogger("edge.ingest.binance")


class BinanceFeed:
    """Manages Binance USD-M Perps WebSockets with strict integrity verification."""

    BASE_PUBLIC_WS_URL = "wss://fstream.binance.com/public/stream"
    BASE_MARKET_WS_URL = "wss://fstream.binance.com/market/stream"
    MAX_CONNECTION_LIFETIME: float = 24 * 3600.0  # 24h Binance connection rotation limit

    def __init__(
        self,
        symbols: list[str] | str = "BTCUSDT",
        timeframes: list[str] | None = None,
        on_bar_cb: Callable[[Bar], Coroutine[Any, Any, None]] | None = None,
        on_tick_cb: Callable[[Tick], Coroutine[Any, Any, None]] | None = None,
        on_mark_cb: Callable[[MarkPriceEvent], Coroutine[Any, Any, None]] | None = None,
        on_funding_cb: Callable[[FundingEvent], Coroutine[Any, Any, None]] | None = None,
        on_liq_cb: Callable[[LiquidationEvent], Coroutine[Any, Any, None]] | None = None,
        on_oi_cb: Callable[[OpenInterestEvent], Coroutine[Any, Any, None]] | None = None,
        on_depth_cb: Callable[[DepthEvent], Coroutine[Any, Any, None]] | None = None,
        mock_mode: bool = False,
    ):
        raw_symbols = [symbols] if isinstance(symbols, str) else symbols
        self.symbols = [self._normalize_symbol(s) for s in raw_symbols if s]
        if not self.symbols:
            self.symbols = ["btcusdt"]
        self._active_symbols_upper: set[str] = {s.upper() for s in self.symbols}

        self.timeframes = timeframes or ["1m", "5m", "15m", "1h", "4h"]
        self.on_bar_cb = on_bar_cb
        self.on_tick_cb = on_tick_cb
        self.on_mark_cb = on_mark_cb
        self.on_funding_cb = on_funding_cb
        self.on_liq_cb = on_liq_cb
        self.on_oi_cb = on_oi_cb
        self.on_depth_cb = on_depth_cb
        self.mock_mode = mock_mode

        # Real-time state cache for mark prices and sequence gap detection
        self._latest_mark_price: dict[str, float] = {}
        self._last_u: dict[str, int] = {}
        self._depth_stale_until: dict[str, float] = {}
        self._feed_stale_until: dict[str, float] = {}
        self._last_warn_log_ts: dict[str, float] = {}
        self._running: bool = False
        self._tasks: list[asyncio.Task[Any]] = []
        self._last_market_event_ts: float = time.time()
        self.stale_timeout_s: float = 60.0

    def _log_rate_limited_warning(self, key: str, msg: str, interval_s: float = 10.0) -> None:
        """Emit a rate-limited WARNING log to avoid log flooding."""
        now = time.time()
        if now - self._last_warn_log_ts.get(key, 0.0) >= interval_s:
            logger.warning(msg)
            self._last_warn_log_ts[key] = now

    @staticmethod
    def _normalize_symbol(sym: str) -> str:
        """Convert 'BTC/USDT:USDT', 'BTC_USDT', or 'BTCUSDT' into 'btcusdt'."""
        s = sym.upper().replace("/", "").replace("-", "").replace("_", "")
        if ":" in s:
            s = s.split(":")[0]
        return s.lower()

    def is_depth_stale(self, sym: str) -> bool:
        """Check if depth for a specific symbol is within cooldown."""
        return time.time() < self._depth_stale_until.get(sym.upper(), 0.0)

    @property
    def is_stale(self) -> bool:
        """True when no Binance market event has been processed within stale_timeout_s."""
        return (time.time() - self._last_market_event_ts) > float(self.stale_timeout_s)

    def reset_sequence_state(self) -> None:
        """Reset sequence tracking dictionary on reconnect to prevent false gap alarms."""
        self._last_u.clear()
        self._depth_stale_until.clear()

    def build_public_stream_url(self) -> str:
        """Streams for /public: depth20@500ms only (zero-CPU v1.1 eliminates @aggTrade)."""
        streams: list[str] = [f"{sym}@depth20@500ms" for sym in self.symbols]
        return f"{self.BASE_PUBLIC_WS_URL}?streams={'/'.join(streams)}"

    def build_market_stream_url(self) -> str:
        """Streams for /market: klines, combined !markPrice@arr@1s, and !forceOrder@arr."""
        streams: list[str] = []
        for sym in self.symbols:
            for tf in self.timeframes:
                streams.append(f"{sym}@kline_{tf}")
        streams.append("!markPrice@arr@1s")
        streams.append("!forceOrder@arr")
        return f"{self.BASE_MARKET_WS_URL}?streams={'/'.join(streams)}"

    @fail_closed(default_return=None)
    async def process_message(self, raw_msg: str) -> None:
        """Parse incoming WebSocket message (dict or array frame), check sequence IDs, and dispatch events."""
        self._last_market_event_ts = time.time()
        envelope = json.loads(raw_msg)
        data = envelope.get("data", envelope) if isinstance(envelope, dict) else envelope
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict):
                    try:
                        await self._process_single_event(item, filter_active_mark=True)
                    except Exception as item_err:
                        self._log_rate_limited_warning(
                            "binance_list_item_err",
                            f"[BINANCE_FEED] Error processing array frame item: {item_err}",
                        )
            return
        if not isinstance(data, dict):
            return
        await self._process_single_event(data, filter_active_mark=False)

    async def _process_single_event(self, data: dict[str, Any], filter_active_mark: bool = False) -> None:
        """Process a single Binance event payload safely."""
        event_type = data.get("e")

        # 1. Kline Event
        if event_type == "kline":
            k = data.get("k", {})
            symbol = str(data.get("s", "BTCUSDT")).upper()
            tf = str(k.get("i", "1m"))
            k_o = float(k.get("o", 0.0))
            k_h = float(k.get("h", 0.0))
            k_l = float(k.get("l", 0.0))
            k_c = float(k.get("c", 0.0))
            k_v = float(k.get("v", 0.0))
            k_q = float(k.get("q", 0.0))
            k_tbv = float(k.get("V", 0.0) or 0.0)
            if not (
                math.isfinite(k_o)
                and math.isfinite(k_h)
                and math.isfinite(k_l)
                and math.isfinite(k_c)
                and math.isfinite(k_v)
                and math.isfinite(k_q)
                and math.isfinite(k_tbv)
                and k_c > 0.0
                and k_h >= k_l
                and k_v >= 0.0
            ):
                self._log_rate_limited_warning(
                    f"kline_nan_{symbol}",
                    f"[BINANCE_KLINE] Skipping invalid/non-finite kline frame for {symbol} {tf}",
                )
                return
            bar = Bar(
                venue="binance",
                symbol=symbol,
                timeframe=tf,
                open_ts=int(k.get("t", 0)),
                close_ts=int(k.get("T", 0)),
                open=k_o,
                high=k_h,
                low=k_l,
                close=k_c,
                volume=k_v,
                quote_volume=k_q,
                trades=int(k.get("n", 0)),
                is_closed=bool(k.get("x", False)),
                stale=False,  # P1-8: Decoupled from depth sequence gaps
                taker_buy_vol=k_tbv,
            )
            if self.on_bar_cb:
                await self.on_bar_cb(bar)

        # 2. Depth Update Event (Sequence Gap Check with 60s Cooldown + L2 Depth)
        elif event_type == "depthUpdate":
            sym = str(data.get("s", "")).upper()
            stream_key = f"{sym}_depth"
            u = int(data.get("u", 0))
            pu = int(data.get("pu", 0))
            ts = int(data.get("E") or time.time() * 1000)

            last_u = self._last_u.get(stream_key)
            if last_u is not None and pu != last_u:
                logger.info(
                    f"[BINANCE_DEPTH] Top-20 snapshot sequence skip on {stream_key}: "
                    f"expected pu={last_u}, got {pu}. Scoping depth cooldown strictly to {sym}."
                )
                self._depth_stale_until[sym] = time.time() + 60.0

            self._last_u[stream_key] = u

            bids = data.get("b", [])
            asks = data.get("a", [])
            if self.on_depth_cb and bids and asks:
                try:
                    best_bid = float(bids[0][0])
                    best_ask = float(asks[0][0])
                    if math.isfinite(best_bid) and math.isfinite(best_ask) and best_bid > 0 and best_ask >= best_bid:
                        mid = (best_bid + best_ask) / 2.0
                        spread_bps = ((best_ask - best_bid) / mid) * 10000.0
                        bid_boundary = mid * 0.995
                        ask_boundary = mid * 1.005
                        depth_05 = sum(float(p) * float(q) for p, q in bids if float(p) >= bid_boundary) + (
                            sum(float(p) * float(q) for p, q in asks if float(p) <= ask_boundary)
                        )
                        mid_prec = 2 if mid >= 100.0 else (4 if mid >= 1.0 else 6)
                        depth_evt = DepthEvent(
                            ts=ts,
                            venue="binance",
                            sym=sym,
                            spread_bps=round(spread_bps, 2),
                            depth_05pct_notional=round(depth_05, 2),
                            best_bid=best_bid,
                            best_ask=best_ask,
                            mid=round(mid, mid_prec),
                        )
                        await self.on_depth_cb(depth_evt)
                except Exception as depth_err:
                    self._log_rate_limited_warning(
                        f"depth_err_{sym}",
                        f"[BINANCE_DEPTH] Calculation error on {sym}: {depth_err}",
                    )

        # 3. Mark Price Event (supports combined !markPrice@arr@1s including TradFi XAUUSDT)
        elif event_type == "markPriceUpdate":
            sym = str(data.get("s", "")).upper()
            if not sym:
                return
            if filter_active_mark and sym not in self._active_symbols_upper:
                return
            try:
                ts = int(data.get("E") or time.time() * 1000)
                raw_p = data.get("p")
                if raw_p is None or raw_p == "":
                    return
                mark_price = float(raw_p)
                raw_i = data.get("i")
                index_price = float(raw_i) if (raw_i not in (None, "")) else mark_price
                raw_r = data.get("r")
                funding_rate = float(raw_r) if (raw_r not in (None, "")) else 0.0
                next_funding_ts = int(data.get("T") or (ts + 28800000))
                if not (
                    math.isfinite(mark_price)
                    and math.isfinite(index_price)
                    and math.isfinite(funding_rate)
                    and mark_price > 0.0
                ):
                    self._log_rate_limited_warning(
                        f"mark_nan_{sym}",
                        f"[BINANCE_MARK] Skipping non-finite mark frame for {sym}",
                    )
                    return
            except (TypeError, ValueError) as mark_err:
                self._log_rate_limited_warning(
                    f"mark_parse_{sym}",
                    f"[BINANCE_MARK] Malformed mark frame for {sym}: {mark_err}",
                )
                return

            self._latest_mark_price[sym] = mark_price

            if self.on_tick_cb:
                tick = Tick(
                    venue="binance",
                    symbol=sym,
                    ts=ts,
                    price=mark_price,
                    size=0.0,
                    side="mark",
                )
                await self.on_tick_cb(tick)

            if self.on_mark_cb and index_price > 0.0:
                basis_bps = ((mark_price - index_price) / index_price) * 10000.0
                mark_event = MarkPriceEvent(
                    venue="binance",
                    symbol=sym,
                    mark_price=mark_price,
                    index_price=index_price,
                    basis_bps=round(basis_bps, 2),
                    ts=ts,
                )
                await self.on_mark_cb(mark_event)

            if self.on_funding_cb:
                ann_rate = funding_rate * (24.0 / max(1, InstrumentRegistry.get_funding_interval_h(sym, venue="binance"))) * 365.0
                fund_event = FundingEvent(
                    venue="binance",
                    symbol=sym,
                    funding_rate=funding_rate,
                    funding_timestamp=ts,
                    next_funding_timestamp=next_funding_ts,
                    funding_rate_ann=round(ann_rate, 4),
                    mark_price=mark_price,
                    ts=ts,
                )
                await self.on_funding_cb(fund_event)

        # 4. Liquidation Order Event (!forceOrder@arr)
        elif event_type == "forceOrder":
            o = data.get("o") or {}
            sym = str(o.get("s", "")).upper()
            if not sym or sym not in self._active_symbols_upper:
                return
            side = str(o.get("S", "BUY")).lower()
            try:
                px = float(o.get("p", 0.0) or 0.0)
                qty = float(o.get("q", 0.0) or 0.0)
                ts = int(data.get("E") or time.time() * 1000)
                if not (math.isfinite(px) and math.isfinite(qty) and px >= 0.0 and qty >= 0.0):
                    self._log_rate_limited_warning(
                        f"liq_nan_{sym}",
                        f"[BINANCE_LIQ] Skipping non-finite forceOrder frame for {sym}",
                    )
                    return
            except (TypeError, ValueError) as liq_err:
                self._log_rate_limited_warning(
                    f"liq_parse_{sym}",
                    f"[BINANCE_LIQ] Malformed forceOrder frame for {sym}: {liq_err}",
                )
                return

            if self.on_liq_cb:
                liq_event = LiquidationEvent(
                    venue="binance",
                    symbol=sym,
                    side=side,
                    price=px,
                    qty=qty,
                    cascade_intensity=0.0,
                    ts=ts,
                )
                await self.on_liq_cb(liq_event)

        # 5. Aggregate Trade Tick Event (<symbol>@aggTrade)
        elif event_type == "aggTrade":
            sym = str(data.get("s", "")).upper()
            if not sym or (self._active_symbols_upper and sym not in self._active_symbols_upper):
                return
            try:
                raw_p = data.get("p")
                raw_q = data.get("q")
                if raw_p in (None, "") or raw_q in (None, ""):
                    return
                price = float(raw_p)
                size = float(raw_q)
                ts = int(data.get("T") or data.get("E") or time.time() * 1000)
                if ts < 1e11:
                    ts *= 1000
                is_buyer_maker = bool(data.get("m", False))
                if not (math.isfinite(price) and math.isfinite(size) and price > 0.0 and size >= 0.0):
                    self._log_rate_limited_warning(
                        f"agg_nan_{sym}",
                        f"[BINANCE_AGGTRADE] Skipping non-finite aggTrade frame for {sym}",
                    )
                    return
            except (TypeError, ValueError) as agg_err:
                self._log_rate_limited_warning(
                    f"agg_parse_{sym}",
                    f"[BINANCE_AGGTRADE] Malformed aggTrade frame for {sym}: {agg_err}",
                )
                return

            if self.on_tick_cb:
                tick = Tick(
                    venue="binance",
                    symbol=sym,
                    ts=ts,
                    price=price,
                    size=size,
                    side="sell" if is_buyer_maker else "buy",
                    is_buyer_maker=is_buyer_maker,
                )
                await self.on_tick_cb(tick)

    async def _stream_loop(self, url: str, name: str) -> None:
        """Resilient connection loop for a specific WebSocket stream endpoint with 24h rotation and backoff."""
        backoff_base = 1.0
        backoff_max = 60.0
        backoff_factor = 2.0
        current_backoff = backoff_base

        while self._running:
            # Reset sequence tracking dictionary on reconnect to prevent false gap alarms
            self.reset_sequence_state()
            try:
                logger.info(f"[BINANCE_FEED:{name}] Connecting to {url}...")
                connected_at = time.time()
                async with websockets.connect(
                    url,
                    ping_interval=20,
                    ping_timeout=10,
                    close_timeout=10,
                ) as ws:
                    logger.info(f"[BINANCE_FEED:{name}] WebSocket connected.")
                    # Reset backoff on successful connection
                    current_backoff = backoff_base

                    async for message in ws:
                        if not self._running:
                            break
                        # 24-hour proactive connection rotation
                        if time.time() - connected_at >= self.MAX_CONNECTION_LIFETIME:
                            logger.info(
                                f"[BINANCE_FEED:{name}] 24h connection limit reached "
                                f"({self.MAX_CONNECTION_LIFETIME}s). Gracefully rotating WebSocket connection..."
                            )
                            break
                        raw_text = (
                            message.decode("utf-8", errors="replace")
                            if isinstance(message, (bytes, bytearray))
                            else str(message)
                        )
                        self._last_market_event_ts = time.time()
                        await self.process_message(raw_text)
            except asyncio.CancelledError:
                break
            except Exception as e:
                # Exponential backoff with jitter (base=1s, max=60s)
                jitter = random.uniform(0.0, 1.0)
                sleep_duration = min(backoff_max, current_backoff + jitter)
                logger.warning(
                    f"[BINANCE_FEED:{name}] Connection error: {e}. "
                    f"Reconnecting in {sleep_duration:.2f}s (backoff={current_backoff:.1f}s, max={backoff_max}s)..."
                )
                self._feed_stale_until[name] = time.time() + 60.0
                await asyncio.sleep(sleep_duration)
                current_backoff = min(backoff_max, current_backoff * backoff_factor)

    async def _poll_open_interest_loop(self) -> None:
        """Poll Binance Futures REST open interest (/fapi/v1/openInterest) every 60s with persistent session."""
        import aiohttp

        session: aiohttp.ClientSession | None = None
        try:
            while self._running:
                now_ms = int(time.time() * 1000)
                if self.mock_mode:
                    for sym in self.symbols:
                        if self.on_oi_cb:
                            raw_sym = sym.upper()
                            mark_px = self._latest_mark_price.get(raw_sym, 65000.0)
                            evt = OpenInterestEvent(
                                venue="binance",
                                symbol=raw_sym,
                                open_interest=85000.0,
                                open_interest_value=85000.0 * mark_px,
                                ts=now_ms,
                            )
                            await self.on_oi_cb(evt)
                    await asyncio.sleep(60.0)
                    continue

                try:
                    if session is None or session.closed:
                        connector = aiohttp.TCPConnector(limit=10)
                        session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5.0), connector=connector)
                    for sym in self.symbols:
                        if not self._running:
                            break
                        raw_sym = sym.upper()
                        url = f"https://fapi.binance.com/fapi/v1/openInterest?symbol={raw_sym}"
                        try:
                            async with session.get(url) as resp:
                                if resp.status == 200:
                                    data = await resp.json()
                                    oi_val = float(data.get("openInterest", 0.0))
                                    oi_ts = int(data.get("time", now_ms))
                                    if self.on_oi_cb and oi_val > 0:
                                        mark_px = self._latest_mark_price.get(raw_sym, 0.0)
                                        if mark_px <= 0.0:
                                            try:
                                                async with session.get(
                                                    f"https://fapi.binance.com/fapi/v1/premiumIndex?symbol={raw_sym}"
                                                ) as p_resp:
                                                    if p_resp.status == 200:
                                                        p_data = await p_resp.json()
                                                        mark_px = float(p_data.get("markPrice", 0.0))
                                                        if mark_px > 0:
                                                            self._latest_mark_price[raw_sym] = mark_px
                                            except Exception as p_err:
                                                self._log_rate_limited_warning(
                                                    f"prem_idx_{raw_sym}",
                                                    f"[BINANCE_OI] premiumIndex fallback error for {raw_sym}: {p_err}",
                                                )

                                        oi_notional = oi_val * mark_px if mark_px > 0.0 else 0.0
                                        evt = OpenInterestEvent(
                                            venue="binance",
                                            symbol=raw_sym,
                                            open_interest=oi_val,
                                            open_interest_value=oi_notional,
                                            ts=oi_ts,
                                        )
                                        await self.on_oi_cb(evt)
                                else:
                                    self._log_rate_limited_warning(
                                        f"oi_http_{resp.status}_{raw_sym}",
                                        f"[BINANCE_OI] Non-200 status {resp.status} for {raw_sym}",
                                    )
                        except Exception as e:
                            self._log_rate_limited_warning(
                                f"oi_err_{raw_sym}",
                                f"[BINANCE_OI] Query error for {raw_sym}: {e}",
                            )
                except asyncio.CancelledError:
                    raise
                except Exception as loop_e:
                    self._log_rate_limited_warning(
                        "oi_session_err",
                        f"[BINANCE_OI] Session error: {loop_e}",
                    )

                await asyncio.sleep(60.0)
        finally:
            if session is not None and not session.closed:
                await session.close()

    async def run(self) -> None:
        """Main connection runner running market and public streams in parallel with supervised exception isolation."""
        self._running = True

        if self.mock_mode:
            logger.info("[BINANCE_FEED] Running in mock simulation mode.")
            oi_task = asyncio.create_task(self._poll_open_interest_loop())
            try:
                while self._running:
                    now_ms = int(time.time() * 1000)
                    for sym in self.symbols:
                        mock_bar = Bar(
                            venue="binance",
                            symbol=sym.upper(),
                            timeframe="1m",
                            open_ts=now_ms - 60000,
                            close_ts=now_ms,
                            open=65000.0,
                            high=65200.0,
                            low=64900.0,
                            close=65100.0,
                            volume=12.5,
                            is_closed=True,
                            stale=False,
                        )
                        if self.on_bar_cb:
                            await self.on_bar_cb(mock_bar)
                        if self.on_tick_cb:
                            await self.on_tick_cb(
                                Tick(
                                    venue="binance",
                                    symbol=sym.upper(),
                                    ts=now_ms,
                                    price=65100.0,
                                    size=0.05,
                                    side="buy",
                                    is_buyer_maker=False,
                                )
                            )
                        if self.on_depth_cb:
                            mock_depth = DepthEvent(
                                ts=now_ms,
                                venue="binance",
                                sym=sym.upper(),
                                spread_bps=1.5,
                                depth_05pct_notional=1200000.0,
                                best_bid=65095.0,
                                best_ask=65105.0,
                                mid=65100.0,
                            )
                            await self.on_depth_cb(mock_depth)
                    await asyncio.sleep(1.0)
            finally:
                oi_task.cancel()
                try:
                    await asyncio.wait_for(oi_task, timeout=1.0)
                except (TimeoutError, asyncio.CancelledError) as exc:
                    _ = exc
            return

        public_url = self.build_public_stream_url()
        market_url = self.build_market_stream_url()

        async def _supervised(coro_name: str, coro_fn: Callable[[], Coroutine[Any, Any, None]]) -> None:
            """Supervised worker wrapper ensuring one stream crash does not kill sibling streams."""
            while self._running:
                try:
                    await coro_fn()
                    break
                except asyncio.CancelledError:
                    break
                except Exception as ex:
                    logger.error(
                        f"[BINANCE_FEED] Supervised worker '{coro_name}' crashed unexpectedly: {ex}. "
                        "Restarting worker...",
                        exc_info=True,
                    )
                    await asyncio.sleep(1.0)

        tasks = [
            asyncio.create_task(
                _supervised("public_stream", lambda: self._stream_loop(public_url, "public")),
                name="binance_public",
            ),
            asyncio.create_task(
                _supervised("market_stream", lambda: self._stream_loop(market_url, "market")),
                name="binance_market",
            ),
            asyncio.create_task(
                _supervised("open_interest_poller", self._poll_open_interest_loop),
                name="binance_oi",
            ),
        ]
        self._tasks = tasks

        try:
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for task, res in zip(tasks, results, strict=False):
                if isinstance(res, Exception) and not isinstance(res, asyncio.CancelledError):
                    logger.error(f"[BINANCE_FEED] Task {task.get_name()} completed with unhandled exception: {res}")
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()

    def stop(self) -> None:
        self._running = False
        for task in self._tasks:
            if not task.done():
                task.cancel()
