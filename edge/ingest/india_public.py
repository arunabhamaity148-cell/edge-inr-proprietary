"""Optional public pollers for S8 and S9. Started only when those flags are on.

Free endpoints only. Failures log a rate-limited WARNING and publish nothing.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Awaitable, Callable
from typing import Any

import aiohttp

from edge.bus.schemas import FundingEvent, InrFlowEvent, OpenInterestEvent
from edge.strategies.s9_inr_flow import compute_metrics

logger = logging.getLogger("edge.ingest.india")

DELTA_TICKER = "https://api.india.delta.exchange/v2/tickers/{sym}"
COINDCX_FUTURES_RT = "https://public.coindcx.com/market_data/v3/current_prices/futures/rt"
COINDCX_TICKER = "https://api.coindcx.com/exchange/ticker"
COINDCX_CONV = "https://api.coindcx.com/api/v1/derivatives/futures/data/conversions"
FRANKFURTER = "https://api.frankfurter.app/latest?from=USD&to=INR"

Publish = Callable[[str, Any], Awaitable[None]]


class IndiaPublicPoller:
    def __init__(
        self,
        symbols: list[str],
        publish: Publish,
        *,
        s8_enabled: bool,
        s9_enabled: bool,
    ) -> None:
        self.symbols = symbols
        self.publish = publish
        self.s8_enabled = s8_enabled
        self.s9_enabled = s9_enabled
        self._running = False
        self._last_warn: dict[str, float] = {}
        self._prem_hist: list[tuple[float, float]] = []
        self._session: aiohttp.ClientSession | None = None

    def stop(self) -> None:
        self._running = False

    async def close(self) -> None:
        self.stop()
        if self._session is not None and not self._session.closed:
            await self._session.close()

    async def run(self) -> None:
        self._running = True
        self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=8.0))
        try:
            while self._running:
                if self.s8_enabled:
                    await self._poll_s8()
                if self.s9_enabled:
                    await self._poll_s9()
                await asyncio.sleep(60.0 if self.s8_enabled else 300.0)
        except asyncio.CancelledError:
            raise
        finally:
            await self.close()

    async def _poll_s8(self) -> None:
        now_ms = int(time.time() * 1000)
        await self._poll_delta(now_ms)
        await self._poll_coindcx_funding(now_ms)

    async def _poll_delta(self, now_ms: int) -> None:
        assert self._session is not None
        for raw in self.symbols:
            base = _base(raw)
            if base == "XAU":
                continue
            url = DELTA_TICKER.format(sym=f"{base}USD")
            try:
                async with self._session.get(url) as resp:
                    if resp.status != 200:
                        self._warn(f"delta_{base}", f"[INDIA] Delta ticker HTTP {resp.status} for {base}")
                        continue
                    payload = await resp.json()
            except Exception as exc:
                self._warn(f"delta_{base}", f"[INDIA] Delta ticker error for {base}: {exc}")
                continue
            result = payload.get("result") if isinstance(payload, dict) else None
            if not isinstance(result, dict):
                self._warn(f"delta_{base}", f"[INDIA] Delta ticker missing result for {base}")
                continue
            fr = _delta_funding_decimal(result.get("funding_rate"))
            oi_usd = _finite(result.get("oi_value_usd"))
            mark = _finite(result.get("mark_price")) or 0.0
            if fr is None:
                self._warn(f"delta_fr_{base}", f"[INDIA] Delta funding missing for {base}")
                continue
            await self.publish(
                f"v2.funding.delta.{base.lower()}usdt",
                FundingEvent(
                    venue="delta",
                    symbol=f"{base}USDT",
                    funding_rate=fr,
                    funding_timestamp=now_ms,
                    next_funding_timestamp=0,
                    funding_rate_ann=fr * 3.0 * 365.0,
                    mark_price=mark,
                    ts=now_ms,
                ),
            )
            if oi_usd is not None and oi_usd > 0.0:
                await self.publish(
                    f"v2.oi.delta.{base.lower()}usdt",
                    OpenInterestEvent(
                        venue="delta",
                        symbol=f"{base}USDT",
                        open_interest=oi_usd,
                        open_interest_value=oi_usd,
                        ts=now_ms,
                    ),
                )

    async def _poll_coindcx_funding(self, now_ms: int) -> None:
        assert self._session is not None
        try:
            async with self._session.get(COINDCX_FUTURES_RT) as resp:
                if resp.status != 200:
                    self._warn("cdx_rt", f"[INDIA] CoinDCX futures RT HTTP {resp.status}")
                    return
                payload = await resp.json()
        except Exception as exc:
            self._warn("cdx_rt", f"[INDIA] CoinDCX futures RT error: {exc}")
            return
        prices = payload.get("prices") if isinstance(payload, dict) else None
        if not isinstance(prices, dict):
            self._warn("cdx_rt", "[INDIA] CoinDCX futures RT missing prices")
            return
        for raw in self.symbols:
            base = _base(raw)
            row = prices.get(f"B-{base}_USDT")
            if not isinstance(row, dict):
                continue
            fr = _finite(row.get("efr"))
            if fr is None:
                fr = _finite(row.get("fr"))
            if fr is None:
                self._warn(f"cdx_fr_{base}", f"[INDIA] CoinDCX funding missing for {base}")
                continue
            await self.publish(
                f"v2.funding.coindcx.{base.lower()}usdt",
                FundingEvent(
                    venue="coindcx",
                    symbol=f"{base}USDT",
                    funding_rate=fr,
                    funding_timestamp=now_ms,
                    next_funding_timestamp=0,
                    funding_rate_ann=fr * 3.0 * 365.0,
                    mark_price=_finite(row.get("mp")) or 0.0,
                    ts=now_ms,
                ),
            )

    async def _poll_s9(self) -> None:
        assert self._session is not None
        now = time.time()
        now_ms = int(now * 1000)
        usdt = await self._usdt_inr_mid()
        fx = await self._frankfurter()
        conv = await self._conversion()
        if usdt is None or fx is None or conv is None:
            self._warn("s9", "[INDIA] S9 source missing or stale; publishing nothing")
            return
        prem_ago = None
        cutoff = now - 24 * 3600
        for ts, prem in self._prem_hist:
            if ts <= cutoff:
                prem_ago = prem
        metrics = compute_metrics(usdt, fx, conv, prem_ago)
        if metrics is None:
            self._warn("s9", "[INDIA] S9 metrics could not be computed")
            return
        prem, roc, gap = metrics
        self._prem_hist.append((now, prem))
        self._prem_hist = [(ts, p) for ts, p in self._prem_hist if now - ts <= 26 * 3600][-400:]
        await self.publish(
            "v2.inrflow",
            InrFlowEvent(
                ts=now_ms,
                usdt_inr_mid=usdt,
                usd_inr_fx=fx,
                conv_price=conv,
                usdt_prem_pct=prem,
                prem_roc_24h=roc,
                conv_gap_pct=gap,
                stale=False,
            ),
        )

    async def _usdt_inr_mid(self) -> float | None:
        assert self._session is not None
        try:
            async with self._session.get(COINDCX_TICKER) as resp:
                if resp.status != 200:
                    return None
                rows = await resp.json()
        except Exception:
            return None
        if not isinstance(rows, list):
            return None
        for row in rows:
            if isinstance(row, dict) and str(row.get("market", "")).upper() == "USDTINR":
                bid = _finite(row.get("bid"))
                ask = _finite(row.get("ask"))
                last = _finite(row.get("last_price"))
                if bid and ask and bid > 0 and ask > 0:
                    return 0.5 * (bid + ask)
                return last
        return None

    async def _frankfurter(self) -> float | None:
        assert self._session is not None
        try:
            async with self._session.get(FRANKFURTER) as resp:
                if resp.status != 200:
                    return None
                payload = await resp.json()
        except Exception:
            return None
        rates = payload.get("rates") if isinstance(payload, dict) else None
        if not isinstance(rates, dict):
            return None
        return _finite(rates.get("INR"))

    async def _conversion(self) -> float | None:
        assert self._session is not None
        try:
            async with self._session.get(COINDCX_CONV) as resp:
                if resp.status != 200:
                    return None
                rows = await resp.json()
        except Exception:
            return None
        if not isinstance(rows, list):
            return None
        for row in rows:
            if isinstance(row, dict) and str(row.get("symbol", "")).upper() == "USDTINR":
                return _finite(row.get("conversion_price"))
        return None

    def _warn(self, key: str, msg: str) -> None:
        now = time.time()
        if now - self._last_warn.get(key, 0.0) >= 300.0:
            self._last_warn[key] = now
            logger.warning(msg)


def _base(symbol: str) -> str:
    s = symbol.upper().replace("/", "").replace(":", "")
    if s.endswith("USDT"):
        s = s[:-4]
    return s


def _finite(val: Any) -> float | None:
    try:
        out = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(out):
        return None
    return out


def _delta_funding_decimal(val: Any) -> float | None:
    """Delta India funding_rate is quoted in percent (0.01 means 0.01%). UNCALIBRATED unit map."""
    raw = _finite(val)
    if raw is None:
        return None
    return raw / 100.0
