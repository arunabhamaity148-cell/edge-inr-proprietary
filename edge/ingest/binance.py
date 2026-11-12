"""EDGE/INR Binance Ingestion Engine.

Blueprint §1.5:
- Combined WS streams: klines (1m, 5m, 15m, 1h, 4h), depth20@100ms, markPrice@1s, !forceOrder@500ms.
- Sequence gap detection on update IDs (u / lastUpdateId).
- Axiom A3: Stale mask on any sequence break (never forward-fill or interpolate).
- Mock playback mode for offline/sandboxed execution.
"""

import asyncio
import json
import logging
import time
from typing import Any, Callable, Coroutine
import websockets

from edge.bus.schemas import Bar, Tick
from edge.common.errors import fail_closed

logger = logging.getLogger("edge.ingest.binance")


class BinanceFeed:
    """Manages Binance USD-M Perps and Spot WebSockets with integrity verification."""

    COMBINED_WS_URL = "wss://fstream.binance.com/ws"

    def __init__(
        self,
        symbol: str = "BTCUSDT",
        timeframes: list[str] | None = None,
        on_bar_cb: Callable[[Bar], Coroutine[Any, Any, None]] | None = None,
        on_tick_cb: Callable[[Tick], Coroutine[Any, Any, None]] | None = None,
        mock_mode: bool = False,
    ):
        self.symbol = symbol.lower()
        self.timeframes = timeframes or ["1m", "5m", "15m", "1h", "4h"]
        self.on_bar_cb = on_bar_cb
        self.on_tick_cb = on_tick_cb
        self.mock_mode = mock_mode

        # Sequence gap detection
        self._last_u: dict[str, int] = {}
        self._is_stale: bool = False
        self._running: bool = False

    def build_stream_url(self) -> str:
        """Construct multi-stream subscription endpoint."""
        streams = [f"{self.symbol}@kline_{tf}" for tf in self.timeframes]
        streams.append(f"{self.symbol}@depth20@100ms")
        streams.append(f"{self.symbol}@markPrice@1s")
        streams.append("!forceOrder@500ms")
        return f"{self.COMBINED_WS_URL}/{'/'.join(streams)}"

    @fail_closed(default_return=None)
    async def process_message(self, raw_msg: str) -> None:
        """Parse incoming WebSocket message, check sequence IDs, and dispatch events."""
        data = json.loads(raw_msg)
        event_type = data.get("e")

        # 1. Kline Event
        if event_type == "kline":
            k = data.get("k", {})
            symbol = data.get("s", self.symbol).upper()
            tf = k.get("t")
            bar = Bar(
                venue="binance",
                symbol=symbol,
                timeframe=k.get("i", "1m"),
                open_ts=int(k.get("t", 0)),
                close_ts=int(k.get("T", 0)),
                open=float(k.get("o", 0.0)),
                high=float(k.get("h", 0.0)),
                low=float(k.get("l", 0.0)),
                close=float(k.get("c", 0.0)),
                volume=float(k.get("v", 0.0)),
                quote_volume=float(k.get("q", 0.0)),
                trades=int(k.get("n", 0)),
                is_closed=bool(k.get("x", False)),
                stale=self._is_stale,
            )
            if self.on_bar_cb:
                await self.on_bar_cb(bar)

        # 2. Depth Update Event (Sequence Gap Check)
        elif event_type == "depthUpdate":
            stream_key = f"{data.get('s')}_depth"
            u = int(data.get("u", 0))  # Final update ID in event
            pu = int(data.get("pu", 0))  # Previous final update ID

            last_u = self._last_u.get(stream_key)
            if last_u is not None and pu != last_u:
                logger.warning(
                    f"[BINANCE_GAP] Sequence break detected on {stream_key}: "
                    f"expected pu={last_u}, got {pu}. Flagging feed as stale."
                )
                self._is_stale = True
            else:
                self._is_stale = False
            self._last_u[stream_key] = u

        # 3. Mark Price Event
        elif event_type == "markPriceUpdate":
            symbol = data.get("s", self.symbol).upper()
            ts = int(data.get("E", time.time() * 1000))
            price = float(data.get("p", 0.0))
            if self.on_tick_cb:
                tick = Tick(
                    venue="binance",
                    symbol=symbol,
                    ts=ts,
                    price=price,
                    size=0.0,
                    side="mark",
                )
                await self.on_tick_cb(tick)

    async def run(self) -> None:
        """Main connection and reconnection loop."""
        self._running = True

        if self.mock_mode:
            logger.info("[BINANCE_FEED] Running in mock simulation mode.")
            while self._running:
                now_ms = int(time.time() * 1000)
                mock_bar = Bar(
                    venue="binance",
                    symbol=self.symbol.upper(),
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
                await asyncio.sleep(1.0)
            return

        url = self.build_stream_url()
        while self._running:
            try:
                logger.info(f"[BINANCE_FEED] Connecting to {url}...")
                async with websockets.connect(url, ping_interval=20, ping_timeout=10) as ws:
                    logger.info("[BINANCE_FEED] WebSocket connected.")
                    self._is_stale = False
                    async for message in ws:
                        if not self._running:
                            break
                        await self.process_message(str(message))
            except Exception as e:
                logger.warning(f"[BINANCE_FEED] Connection error: {e}. Reconnecting in 5s...")
                self._is_stale = True
                await asyncio.sleep(5.0)

    def stop(self) -> None:
        self._running = False
