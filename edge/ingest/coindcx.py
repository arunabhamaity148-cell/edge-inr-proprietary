"""EDGE/INR CoinDCX Ingestion Engine.

Blueprint §1.5:
- Spot market stream for INR execution universe: BTC/INR, ETH/INR, USDT/INR, XRP/INR, SOL/INR, ADA/INR.
- REST candle and ticker polling fallback when WS disconnects.
- Stale-mask propagation on feed timeouts.
- Mock simulation mode for offline environments.
"""

import asyncio
import json
import logging
import time
from typing import Any, Callable, Coroutine
import aiohttp
import websockets

from edge.bus.schemas import Bar, Tick
from edge.common.errors import fail_closed

logger = logging.getLogger("edge.ingest.coindcx")


class CoinDCXFeed:
    """Manages CoinDCX spot WebSocket feeds and REST polling fallback."""

    WS_URL = "wss://stream.coindcx.com"
    REST_URL = "https://api.coindcx.com"

    DEFAULT_PAIRS = ["BTCINR", "ETHINR", "USDTINR", "XRPINR", "SOLINR", "ADAINR"]

    def __init__(
        self,
        pairs: list[str] | None = None,
        on_bar_cb: Callable[[Bar], Coroutine[Any, Any, None]] | None = None,
        on_tick_cb: Callable[[Tick], Coroutine[Any, Any, None]] | None = None,
        mock_mode: bool = False,
    ):
        self.pairs = pairs or self.DEFAULT_PAIRS
        self.on_bar_cb = on_bar_cb
        self.on_tick_cb = on_tick_cb
        self.mock_mode = mock_mode
        self._running: bool = False
        self._last_event_ts: float = time.time()
        self._ws_consecutive_failures: int = 0
        self._rest_only_until: float = 0.0
        self._rest_fallback_interval: float = 15.0

    @fail_closed(default_return=None)
    async def process_trade(self, trade_data: dict[str, Any]) -> None:
        """Process real-time trade event into a Tick struct."""
        symbol = trade_data.get("s", "").upper()
        price = float(trade_data.get("p", 0.0))
        size = float(trade_data.get("q", 0.0))
        ts = int(trade_data.get("T", time.time() * 1000))
        side = "buy" if trade_data.get("m", False) else "sell"

        self._last_event_ts = time.time()
        if self.on_tick_cb:
            tick = Tick(
                venue="coindcx",
                symbol=symbol,
                ts=ts,
                price=price,
                size=size,
                side=side,
            )
            await self.on_tick_cb(tick)

    @fail_closed(default_return=None)
    async def poll_rest_candles(self, pair: str, interval: str = "1m") -> None:
        """REST fallback to retrieve candles if WebSocket drops."""
        url = f"{self.REST_URL}/market_data/candles"
        params = {"pair": pair, "interval": interval, "limit": 5}
        async with aiohttp.ClientSession() as session:
            async with session.get(url, params=params, timeout=5.0) as resp:
                if resp.status == 200:
                    candles = await resp.json()
                    for c in candles:
                        bar = Bar(
                            venue="coindcx",
                            symbol=pair.upper(),
                            timeframe=interval,
                            open_ts=int(c.get("time", 0)),
                            close_ts=int(c.get("time", 0)) + 60000,
                            open=float(c.get("open", 0.0)),
                            high=float(c.get("high", 0.0)),
                            low=float(c.get("low", 0.0)),
                            close=float(c.get("close", 0.0)),
                            volume=float(c.get("volume", 0.0)),
                            is_closed=True,
                            stale=False,
                        )
                        if self.on_bar_cb:
                            await self.on_bar_cb(bar)

    async def run(self) -> None:
        """Main WebSocket loop with REST fallback."""
        self._running = True

        if self.mock_mode:
            logger.info("[COINDCX_FEED] Running in mock simulation mode.")
            while self._running:
                now_ms = int(time.time() * 1000)
                for pair in self.pairs:
                    mock_tick = Tick(
                        venue="coindcx",
                        symbol=pair.upper(),
                        ts=now_ms,
                        price=5400000.0 if "BTC" in pair else 88.5,
                        size=0.1,
                        side="buy",
                    )
                    if self.on_tick_cb:
                        await self.on_tick_cb(mock_tick)
                await asyncio.sleep(2.0)
            return

        while self._running:
            now = time.time()
            # If 3 consecutive WS failures occurred, operate in REST-only mode for 15 minutes
            if now < self._rest_only_until:
                try:
                    for p in self.pairs:
                        await self.poll_rest_candles(p, "1m")
                except Exception as rest_err:
                    logger.debug(f"[COINDCX_FEED] REST polling error during backoff: {rest_err}")
                await asyncio.sleep(self._rest_fallback_interval)
                continue

            try:
                logger.info(f"[COINDCX_FEED] Connecting to {self.WS_URL}...")
                async with websockets.connect(self.WS_URL, ping_interval=20, ping_timeout=10) as ws:
                    # Successful connection: reset consecutive failure counters
                    self._ws_consecutive_failures = 0
                    sub_payload = {"event": "join", "channels": [f"{p.lower()}@trades" for p in self.pairs]}
                    await ws.send(json.dumps(sub_payload))

                    async for msg in ws:
                        if not self._running:
                            break
                        data = json.loads(msg)
                        if data.get("event") == "trade":
                            await self.process_trade(data.get("data", {}))
            except Exception as e:
                self._ws_consecutive_failures += 1
                err_str = str(e)
                is_503 = "503" in err_str or "server rejected WebSocket connection" in err_str or "503 Service Unavailable" in err_str

                # Reduce log level from WARNING to DEBUG on HTTP 503 or repeated drop to save disk space
                if is_503 or self._ws_consecutive_failures > 1:
                    logger.debug(
                        f"[COINDCX_FEED] WS connection failed ({self._ws_consecutive_failures}/3): {e}. "
                        "Initiating REST fallback..."
                    )
                else:
                    logger.warning(f"[COINDCX_FEED] WS connection dropped: {e}. Initiating REST fallback...")

                # Immediate REST polling fallback
                try:
                    for p in self.pairs:
                        await self.poll_rest_candles(p, "1m")
                except Exception as rest_err:
                    logger.debug(f"[COINDCX_FEED] REST fallback error: {rest_err}")

                # If failed 3 consecutive times, enter 15-minute REST-only mode
                if self._ws_consecutive_failures >= 3:
                    self._rest_only_until = time.time() + 900.0  # 15 minutes REST only
                    logger.info(
                        f"[COINDCX_FEED] CoinDCX WS failed {self._ws_consecutive_failures} consecutive times (HTTP 503/blocked). "
                        "Switching to REST API polling ONLY for next 15 minutes to stop connection spam."
                    )
                    await asyncio.sleep(self._rest_fallback_interval)
                else:
                    # Exponential backoff: 5s, 10s, 20s... (capped at 60s)
                    backoff_delay = min(60.0, 5.0 * (2 ** (self._ws_consecutive_failures - 1)))
                    await asyncio.sleep(backoff_delay)

    def stop(self) -> None:
        self._running = False
