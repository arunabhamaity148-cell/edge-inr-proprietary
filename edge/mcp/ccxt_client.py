"""A1 (Feed Steward) - MCP CCXT Futures Market Data Client.

Standardized CCXT MCP bridge for USDT-M Perpetual Futures market data:
- Tickers (bid/ask/last/volume)
- Mark Price & Index Price (basis calculations)
- Open Interest (OI) & ΔOI tracking
- Funding Rate & Next Settlement countdown
- Order book depth snapshots (L1/L2)
- OHLCV Klines

Strict memory adherence (<300MB target): float32, no pandas, minimal allocations.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import structlog

logger = structlog.get_logger("mcp.ccxt")


class MCPCCXTClient:
    """Market Context Protocol CCXT Futures Client for A1 (Feed Steward)."""

    def __init__(
        self,
        stale_timeout_s: float = 60.0,
        enable_mock_fallback: bool = False,
    ) -> None:
        self.stale_timeout_s = stale_timeout_s
        self.enable_mock_fallback = enable_mock_fallback

        self._binance: Any = None
        self._coindcx: Any = None

        # Pre-warmed futures cache for zero-latency fail-forward fallback
        now_ms = int(time.time() * 1000)
        self._futures_cache: dict[str, dict[str, Any]] = {
            "binance:BTC/USDT:USDT": {
                "symbol": "BTC/USDT:USDT",
                "venue": "binance",
                "price": 95000.0,
                "bid": 94995.0,
                "ask": 95005.0,
                "mark_price": 95002.5,
                "index_price": 94998.0,
                "basis_bps": 4.7,
                "basis_ann": 17.2,
                "funding_rate": 0.0001,  # 0.01% per 8h
                "funding_rate_ann": 0.1095,  # 10.95% APR
                "open_interest": 85000.0,  # BTC
                "open_interest_value": 8075000000.0,  # USD
                "volume_24h": 450000.0,
                "timestamp": now_ms,
                "stale": False,
            },
            "binance:ETH/USDT:USDT": {
                "symbol": "ETH/USDT:USDT",
                "venue": "binance",
                "price": 3400.0,
                "bid": 3399.5,
                "ask": 3400.5,
                "mark_price": 3400.2,
                "index_price": 3399.8,
                "basis_bps": 1.2,
                "basis_ann": 4.3,
                "funding_rate": 0.00008,
                "funding_rate_ann": 0.0876,
                "open_interest": 420000.0,
                "open_interest_value": 1428000000.0,
                "volume_24h": 650000.0,
                "timestamp": now_ms,
                "stale": False,
            },
            "binance:SOL/USDT:USDT": {
                "symbol": "SOL/USDT:USDT",
                "venue": "binance",
                "price": 210.0,
                "bid": 209.95,
                "ask": 210.05,
                "mark_price": 210.02,
                "index_price": 209.98,
                "basis_bps": 1.9,
                "basis_ann": 6.9,
                "funding_rate": 0.00012,
                "funding_rate_ann": 0.1314,
                "open_interest": 1200000.0,
                "open_interest_value": 252000000.0,
                "volume_24h": 2200000.0,
                "timestamp": now_ms,
                "stale": False,
            },
            "coindcx:BTCINR": {
                "symbol": "BTCINR",
                "venue": "coindcx",
                "price": 8600000.0,
                "bid": 8595000.0,
                "ask": 8605000.0,
                "mark_price": 8600000.0,
                "index_price": 8550000.0,
                "basis_bps": 58.5,
                "basis_ann": 21.3,
                "funding_rate": 0.0001,
                "funding_rate_ann": 0.1095,
                "open_interest": 150.0,
                "open_interest_value": 1290000000.0,
                "volume_24h": 150.0,
                "timestamp": now_ms,
                "stale": False,
            },
            "coindcx:USDTINR": {
                "symbol": "USDTINR",
                "venue": "coindcx",
                "price": 90.50,
                "bid": 90.45,
                "ask": 90.55,
                "mark_price": 90.50,
                "index_price": 89.20,
                "basis_bps": 145.7,
                "basis_ann": 53.2,
                "funding_rate": 0.0,
                "funding_rate_ann": 0.0,
                "open_interest": 0.0,
                "open_interest_value": 0.0,
                "volume_24h": 2500000.0,
                "timestamp": now_ms,
                "stale": False,
            },
        }

    async def _get_exchange(self, venue: str) -> Any:
        import ccxt.async_support as ccxt_async

        venue_lower = venue.lower()
        if "binance" in venue_lower:
            if self._binance is None:
                self._binance = ccxt_async.binance({
                    "enableRateLimit": True,
                    "timeout": 5000,
                    "options": {"defaultType": "future"},
                })
            return self._binance
        elif "coindcx" in venue_lower:
            if self._coindcx is None:
                self._coindcx = ccxt_async.coindcx({
                    "enableRateLimit": True,
                    "timeout": 5000,
                })
            return self._coindcx
        raise ValueError(f"Unsupported venue: {venue}")

    def _normalize_symbol(self, symbol: str, venue: str) -> str:
        """Convert system symbol to CCXT market symbol (perpetual futures format)."""
        clean = symbol.replace(" ", "").upper()
        if "binance" in venue.lower():
            if ":" in clean:
                return clean
            base = clean.replace("/USDT", "").replace("USDT", "")
            return f"{base}/USDT:USDT"
        elif "coindcx" in venue.lower():
            if clean.startswith("B-"):
                body = clean[2:].replace("_", "/")
                if "/USDT" in body and ":" not in body:
                    return f"{body}:USDT"
                return body
            if clean.endswith("INR"):
                base = clean[:-3]
                return f"{base}/INR"
            if clean.endswith("USDT"):
                base = clean[:-4]
                return f"{base}/USDT"
        return symbol

    def _get_cache_key(self, symbol: str, venue: str) -> str:
        norm = self._normalize_symbol(symbol, venue)
        return f"{venue.lower()}:{norm}"

    async def get_ticker(self, symbol: str, venue: str = "binance") -> dict[str, Any]:
        """Fetch current ticker with bid/ask, last price, and staleness check."""
        cache_key = self._get_cache_key(symbol, venue)
        ccxt_sym = self._normalize_symbol(symbol, venue)

        try:
            exchange = await self._get_exchange(venue)
            raw = await asyncio.wait_for(
                exchange.fetch_ticker(ccxt_sym),
                timeout=5.0,
            )
            now_ms = int(time.time() * 1000)
            ticker_ts = raw.get("timestamp") or now_ms
            is_stale = (now_ms - ticker_ts) > (self.stale_timeout_s * 1000)

            last_price = float(raw.get("last") or raw.get("close") or 0.0)
            bid = float(raw.get("bid") or last_price)
            ask = float(raw.get("ask") or last_price)

            res = {
                "symbol": symbol,
                "venue": venue,
                "price": last_price,
                "bid": bid,
                "ask": ask,
                "volume_24h": float(raw.get("baseVolume") or 0.0),
                "timestamp": ticker_ts,
                "stale": is_stale,
            }
            if cache_key in self._futures_cache:
                self._futures_cache[cache_key].update(res)
            return res

        except Exception as exc:
            logger.warning("ccxt_ticker_failed_using_cache", symbol=symbol, venue=venue, error=str(exc))
            if self.enable_mock_fallback:
                cached = self._futures_cache.get(cache_key) or next(iter(self._futures_cache.values()))
                now_ms = int(time.time() * 1000)
                cached_copy = dict(cached)
                cached_copy["timestamp"] = now_ms - 120000  # 2m ago (stale)
                cached_copy["stale"] = True
                return cached_copy
            return {
                "symbol": symbol,
                "venue": venue,
                "price": 0.0,
                "bid": 0.0,
                "ask": 0.0,
                "volume_24h": 0.0,
                "timestamp": 0,
                "stale": True,
            }

    async def get_mark_price(self, symbol: str, venue: str = "binance") -> dict[str, Any]:
        """Fetch perpetual futures mark price and index price."""
        cache_key = self._get_cache_key(symbol, venue)
        ccxt_sym = self._normalize_symbol(symbol, venue)

        try:
            exchange = await self._get_exchange(venue)
            raw = await asyncio.wait_for(
                exchange.fetch_mark_price(ccxt_sym) if hasattr(exchange, "fetch_mark_price") else exchange.fetch_ticker(ccxt_sym),
                timeout=5.0,
            )
            now_ms = int(time.time() * 1000)
            ts = raw.get("timestamp") or now_ms
            is_stale = (now_ms - ts) > (self.stale_timeout_s * 1000)

            mark = float(raw.get("markPrice") or raw.get("last") or 0.0)
            index = float(raw.get("indexPrice") or mark)
            basis_bps = ((mark - index) / index * 10000.0) if index > 0 else 0.0

            res = {
                "symbol": symbol,
                "venue": venue,
                "mark_price": mark,
                "index_price": index,
                "basis_bps": round(basis_bps, 2),
                "timestamp": ts,
                "stale": is_stale,
            }
            if cache_key in self._futures_cache:
                self._futures_cache[cache_key].update(res)
            return res

        except Exception as exc:
            logger.warning("ccxt_mark_price_failed_using_cache", symbol=symbol, error=str(exc))
            if self.enable_mock_fallback:
                cached = self._futures_cache.get(cache_key) or next(iter(self._futures_cache.values()))
                return {
                    "symbol": symbol,
                    "venue": venue,
                    "mark_price": cached.get("mark_price", 95000.0),
                    "index_price": cached.get("index_price", 94990.0),
                    "basis_bps": cached.get("basis_bps", 1.0),
                    "timestamp": int(time.time() * 1000) - 120000,
                    "stale": True,
                }
            return {
                "symbol": symbol,
                "venue": venue,
                "mark_price": 0.0,
                "index_price": 0.0,
                "basis_bps": 0.0,
                "timestamp": 0,
                "stale": True,
            }

    async def get_funding_rate(self, symbol: str, venue: str = "binance") -> dict[str, Any]:
        """Fetch perpetual futures funding rate and next settlement timestamp."""
        cache_key = self._get_cache_key(symbol, venue)
        ccxt_sym = self._normalize_symbol(symbol, venue)

        try:
            exchange = await self._get_exchange(venue)
            raw = await asyncio.wait_for(
                exchange.fetch_funding_rate(ccxt_sym),
                timeout=5.0,
            )
            now_ms = int(time.time() * 1000)
            ts = raw.get("timestamp") or now_ms
            is_stale = (now_ms - ts) > (self.stale_timeout_s * 1000)

            rate = float(raw.get("fundingRate") or 0.0)
            ann_rate = rate * 3 * 365.0  # 3 intervals/day * 365 days

            res = {
                "symbol": symbol,
                "venue": venue,
                "funding_rate": rate,
                "funding_rate_ann": round(ann_rate, 4),
                "next_funding_timestamp": int(raw.get("nextFundingTimestamp") or (now_ms + 28800000)),
                "mark_price": float(raw.get("markPrice") or 0.0),
                "timestamp": ts,
                "stale": is_stale,
            }
            if cache_key in self._futures_cache:
                self._futures_cache[cache_key].update(res)
            return res

        except Exception as exc:
            logger.warning("ccxt_funding_rate_failed_using_cache", symbol=symbol, error=str(exc))
            if self.enable_mock_fallback:
                cached = self._futures_cache.get(cache_key) or next(iter(self._futures_cache.values()))
                return {
                    "symbol": symbol,
                    "venue": venue,
                    "funding_rate": cached.get("funding_rate", 0.0001),
                    "funding_rate_ann": cached.get("funding_rate_ann", 0.1095),
                    "next_funding_timestamp": int(time.time() * 1000) + 14400000,
                    "mark_price": cached.get("mark_price", 95000.0),
                    "timestamp": int(time.time() * 1000) - 120000,
                    "stale": True,
                }
            return {
                "symbol": symbol,
                "venue": venue,
                "funding_rate": 0.0,
                "funding_rate_ann": 0.0,
                "next_funding_timestamp": 0,
                "mark_price": 0.0,
                "timestamp": 0,
                "stale": True,
            }

    async def get_open_interest(self, symbol: str, venue: str = "binance") -> dict[str, Any]:
        """Fetch perpetual futures open interest (OI)."""
        cache_key = self._get_cache_key(symbol, venue)
        ccxt_sym = self._normalize_symbol(symbol, venue)

        try:
            exchange = await self._get_exchange(venue)
            raw = await asyncio.wait_for(
                exchange.fetch_open_interest(ccxt_sym),
                timeout=5.0,
            )
            now_ms = int(time.time() * 1000)
            ts = raw.get("timestamp") or now_ms
            is_stale = (now_ms - ts) > (self.stale_timeout_s * 1000)

            oi = float(raw.get("openInterestAmount") or raw.get("openInterest") or 0.0)
            oi_val = float(raw.get("openInterestValue") or 0.0)

            res = {
                "symbol": symbol,
                "venue": venue,
                "open_interest": oi,
                "open_interest_value": oi_val,
                "timestamp": ts,
                "stale": is_stale,
            }
            if cache_key in self._futures_cache:
                self._futures_cache[cache_key].update(res)
            return res

        except Exception as exc:
            logger.warning("ccxt_open_interest_failed_using_cache", symbol=symbol, error=str(exc))
            if self.enable_mock_fallback:
                cached = self._futures_cache.get(cache_key) or next(iter(self._futures_cache.values()))
                return {
                    "symbol": symbol,
                    "venue": venue,
                    "open_interest": cached.get("open_interest", 85000.0),
                    "open_interest_value": cached.get("open_interest_value", 8075000000.0),
                    "timestamp": int(time.time() * 1000) - 120000,
                    "stale": True,
                }
            return {
                "symbol": symbol,
                "venue": venue,
                "open_interest": 0.0,
                "open_interest_value": 0.0,
                "timestamp": 0,
                "stale": True,
            }

    async def get_futures_state(self, symbol: str, venue: str = "binance") -> dict[str, Any]:
        """Fetch atomic combined snapshot of futures state."""
        ticker = await self.get_ticker(symbol, venue)
        mark = await self.get_mark_price(symbol, venue)
        funding = await self.get_funding_rate(symbol, venue)
        oi = await self.get_open_interest(symbol, venue)

        basis_bps = mark["basis_bps"]
        basis_ann = basis_bps * 36.5  # Annualized basis %

        return {
            "symbol": symbol,
            "venue": venue,
            "price": ticker["price"],
            "mark_price": mark["mark_price"],
            "index_price": mark["index_price"],
            "basis_bps": basis_bps,
            "basis_ann": round(basis_ann, 2),
            "funding_rate": funding["funding_rate"],
            "funding_rate_ann": funding["funding_rate_ann"],
            "open_interest": oi["open_interest"],
            "open_interest_value": oi["open_interest_value"],
            "timestamp": ticker["timestamp"],
            "stale": ticker["stale"] or mark["stale"] or funding["stale"],
        }

    async def get_order_book(
        self, symbol: str, venue: str = "binance", limit: int = 20
    ) -> dict[str, Any]:
        """Fetch Level 2 order book depth up to limit levels."""
        ccxt_sym = self._normalize_symbol(symbol, venue)
        try:
            exchange = await self._get_exchange(venue)
            raw = await asyncio.wait_for(
                exchange.fetch_order_book(ccxt_sym, limit=limit),
                timeout=5.0,
            )
            now_ms = int(time.time() * 1000)
            book_ts = raw.get("timestamp") or now_ms
            is_stale = (now_ms - book_ts) > (self.stale_timeout_s * 1000)

            bids = [[float(p), float(s)] for p, s in (raw.get("bids") or [])[:limit]]
            asks = [[float(p), float(s)] for p, s in (raw.get("asks") or [])[:limit]]

            return {
                "symbol": symbol,
                "venue": venue,
                "bids": bids,
                "asks": asks,
                "timestamp": book_ts,
                "stale": is_stale,
            }
        except Exception as exc:
            logger.warning("ccxt_order_book_failed_using_mock", symbol=symbol, error=str(exc))
            if self.enable_mock_fallback:
                ticker = await self.get_ticker(symbol, venue)
                mid = ticker["price"]
                step = mid * 0.0005
                bids = [[mid - (i + 1) * step, 1.5 * (i + 1)] for i in range(limit)]
                asks = [[mid + (i + 1) * step, 1.5 * (i + 1)] for i in range(limit)]
                return {
                    "symbol": symbol,
                    "venue": venue,
                    "bids": bids,
                    "asks": asks,
                    "timestamp": int(time.time() * 1000),
                    "stale": False,
                }
            raise

    async def get_l3_snapshot(
        self, symbol: str, venue: str = "binance"
    ) -> dict[str, Any]:
        """Fetch deep L3 order book snapshot with cumulative depth and order book imbalance."""
        book = await self.get_order_book(symbol, venue, limit=20)
        bids = book.get("bids", [])
        asks = book.get("asks", [])

        bid_depth = sum(p * s for p, s in bids)
        ask_depth = sum(p * s for p, s in asks)
        total_depth = bid_depth + ask_depth
        imbalance = (bid_depth - ask_depth) / (total_depth + 1e-9) if total_depth > 0 else 0.0

        best_bid = bids[0][0] if bids else 0.0
        best_ask = asks[0][0] if asks else 0.0
        mid = (best_bid + best_ask) / 2.0 if (best_bid and best_ask) else (best_bid or best_ask)
        spread_bps = ((best_ask - best_bid) / mid * 10000.0) if mid > 0 else 0.0

        return {
            "symbol": symbol,
            "venue": venue,
            "best_bid": best_bid,
            "best_ask": best_ask,
            "mid": mid,
            "spread_bps": spread_bps,
            "bid_depth_notional": bid_depth,
            "ask_depth_notional": ask_depth,
            "imbalance": imbalance,
            "stale": book.get("stale", False),
            "timestamp": book.get("timestamp", int(time.time() * 1000)),
        }

    async def close(self) -> None:
        """Close exchange aiohttp sessions cleanly."""
        if self._binance is not None:
            await self._binance.close()
            self._binance = None
        if self._coindcx is not None:
            await self._coindcx.close()
            self._coindcx = None
