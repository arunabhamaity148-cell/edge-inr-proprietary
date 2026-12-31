"""Startup 5-Timeframe REST Kline Bootstrap for Binance USDS-M Futures.

Fetches closed historical klines for configured trading symbols across 5 timeframes:
- 1m: 100 bars
- 5m: 100 bars
- 15m: 100 bars
- 1h: 150 bars
- 4h: 250 bars (guarantees >=200 closed 4H bars for RegimeClassifier EMA200 & 5-bar slope)

Features:
- Strict Anti-Lookahead Filter: drops any kline with close_ts >= now_ms.
- Exact Schema & Symbol Parity: produces canonical edge.bus.schemas.Bar structs.
- Rate-Limit & Fail-Soft: asyncio.Semaphore(5), per-request timeout 8.0s, overall timeout 15.0s,
  bounded exponential backoff on HTTP 429/418.
- Test Isolation Guard: skips live network calls when running in test/backtest or pytest.
"""

from __future__ import annotations

import asyncio
import math
import sys
import time
from typing import Any, Final

import aiohttp

from edge.bus.schemas import Bar
from edge.common.logger import setup_logger

logger = setup_logger("edge.ingest.backfill")

# Required bar counts per timeframe
TIMEFRAME_LIMITS: Final[dict[str, int]] = {
    "1m": 100,
    "5m": 100,
    "15m": 100,
    "1h": 150,
    "4h": 250,
}


def _clean_binance_symbol(sym: str) -> str:
    """Normalize trading pair to Binance USDS-M format (e.g. BTCUSDT)."""
    return sym.split(":", 1)[0].replace("/", "").replace("_", "").replace("-", "").upper()


async def fetch_klines_for_symbol_tf(
    session: aiohttp.ClientSession,
    symbol: str,
    timeframe: str,
    limit: int,
    base_url: str = "https://fapi.binance.com",
    sem: asyncio.Semaphore | None = None,
    now_ms: int | None = None,
    per_request_timeout_s: float = 8.0,
    max_retries: int = 2,
) -> list[Bar]:
    """Fetch closed historical klines for a single symbol and timeframe."""
    if now_ms is None:
        now_ms = int(time.time() * 1000)

    binance_symbol = _clean_binance_symbol(symbol)
    url = f"{base_url.rstrip('/')}/fapi/v1/klines"
    params = {
        "symbol": binance_symbol,
        "interval": timeframe,
        "limit": limit,
    }

    if sem is None:
        sem = asyncio.Semaphore(5)

    bars: list[Bar] = []
    backoff = 1.0

    for attempt in range(max_retries + 1):
        try:
            async with sem:
                timeout = aiohttp.ClientTimeout(total=per_request_timeout_s)
                async with session.get(url, params=params, timeout=timeout) as resp:
                    if resp.status == 200:
                        raw_data = await resp.json()
                        if not isinstance(raw_data, list):
                            logger.warning(
                                f"[BOOTSTRAP] Unexpected klines response format for "
                                f"{binance_symbol} {timeframe}: {type(raw_data)}"
                            )
                            return []

                        for row in raw_data:
                            if not isinstance(row, (list, tuple)) or len(row) < 9:
                                continue
                            open_ts = int(row[0])
                            close_ts = int(row[6])

                            # Strict Anti-Lookahead Filter: drop unclosed bars
                            if close_ts >= now_ms:
                                continue

                            k_o = float(row[1])
                            k_h = float(row[2])
                            k_l = float(row[3])
                            k_c = float(row[4])
                            k_v = float(row[5])
                            k_q = float(row[7])
                            k_tbv = float(row[9]) if len(row) > 9 and row[9] not in (None, "") else 0.0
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
                                and k_tbv >= 0.0
                            ):
                                continue

                            bar = Bar(
                                venue="binance",
                                symbol=binance_symbol,
                                timeframe=timeframe,
                                open_ts=open_ts,
                                close_ts=close_ts,
                                open=k_o,
                                high=k_h,
                                low=k_l,
                                close=k_c,
                                volume=k_v,
                                quote_volume=k_q,
                                trades=int(row[8]),
                                is_closed=True,
                                stale=False,
                                taker_buy_vol=k_tbv,
                            )
                            bars.append(bar)

                        # Sort chronologically (oldest -> newest)
                        bars.sort(key=lambda b: b.open_ts)
                        logger.debug(
                            f"[BOOTSTRAP] Fetched {len(bars)} closed bars for "
                            f"{binance_symbol} {timeframe} (target limit={limit})"
                        )
                        return bars

                    elif resp.status in (429, 418):
                        # Rate-limit backoff
                        retry_after = resp.headers.get("Retry-After")
                        delay = float(retry_after) if retry_after is not None else backoff
                        delay = min(max(delay, 1.0), 3.0)
                        logger.warning(
                            f"[BOOTSTRAP] HTTP {resp.status} on {binance_symbol} {timeframe} "
                            f"(attempt {attempt+1}/{max_retries+1}), backing off {delay:.1f}s"
                        )
                        if attempt < max_retries:
                            await asyncio.sleep(delay)
                            backoff *= 2.0
                            continue
                        return []

                    else:
                        resp_text = await resp.text()
                        logger.warning(
                            f"[BOOTSTRAP] HTTP {resp.status} on {binance_symbol} {timeframe}: {resp_text[:200]}"
                        )
                        return []

        except (TimeoutError, aiohttp.ClientError) as exc:
            logger.warning(
                f"[BOOTSTRAP] Network error fetching {binance_symbol} {timeframe} "
                f"(attempt {attempt+1}/{max_retries+1}): {exc}"
            )
            if attempt < max_retries:
                await asyncio.sleep(backoff)
                backoff *= 2.0
                continue
            return []
        except Exception as exc:
            logger.warning(
                f"[BOOTSTRAP] Unexpected error fetching {binance_symbol} {timeframe}: {exc}",
                exc_info=True,
            )
            return []

    return bars


async def bootstrap_klines(
    symbols: list[str],
    timeframes: list[str] | None = None,
    base_url: str = "https://fapi.binance.com",
    env: str = "paper",
    overall_timeout_s: float = 45.0,
    per_request_timeout_s: float = 8.0,
    max_concurrency: int = 8,
    force_fetch: bool = False,
    session: aiohttp.ClientSession | None = None,
    now_ms: int | None = None,
    limit_overrides: dict[str, int] | None = None,
) -> dict[tuple[str, str], list[Bar]]:
    """Fetch 5-TF historical klines for configured trading symbols.

    Returns:
        dict mapping (symbol, timeframe) -> list[Bar] sorted chronologically.
    """
    # Test Isolation Guard: Skip live HTTP calls in test/backtest unless forced or mocked session given
    is_test_env = env in ("test", "backtest") or "pytest" in sys.modules
    if is_test_env and not force_fetch and session is None:
        logger.info("[BOOTSTRAP] Test environment detected; skipping live REST kline bootstrap.")
        return {}

    if timeframes is None:
        timeframes = list(TIMEFRAME_LIMITS.keys())

    if now_ms is None:
        now_ms = int(time.time() * 1000)

    sem = asyncio.Semaphore(max_concurrency)
    close_session_at_end = False
    if session is None:
        session = aiohttp.ClientSession()
        close_session_at_end = True

    results: dict[tuple[str, str], list[Bar]] = {}

    try:
        tasks = []
        task_keys: list[tuple[str, str]] = []

        tf_priority = {"4h": 0, "1h": 1, "15m": 2, "5m": 3, "1m": 4}
        ordered_tfs = sorted(timeframes, key=lambda t: (tf_priority.get(t, 99), t))
        clean_syms = [_clean_binance_symbol(sym) for sym in symbols]

        for tf in ordered_tfs:
            limit = TIMEFRAME_LIMITS.get(tf, 100)
            if limit_overrides and tf in limit_overrides:
                limit = int(limit_overrides[tf])
            for clean_sym in clean_syms:
                tasks.append(
                    fetch_klines_for_symbol_tf(
                        session=session,
                        symbol=clean_sym,
                        timeframe=tf,
                        limit=limit,
                        base_url=base_url,
                        sem=sem,
                        now_ms=now_ms,
                        per_request_timeout_s=per_request_timeout_s,
                    )
                )
                task_keys.append((clean_sym, tf))

        if not tasks:
            return {}

        logger.info(
            f"[BOOTSTRAP] Launching REST bootstrap for {len(symbols)} symbols x "
            f"{len(timeframes)} TFs ({len(tasks)} requests, concurrency={max_concurrency})..."
        )

        async def _run_fetch(k: tuple[str, str], coro: Any) -> None:
            try:
                res = await coro
                if isinstance(res, list):
                    results[k] = res
                else:
                    results[k] = []
            except Exception as e:
                logger.warning(f"[BOOTSTRAP] Task failed for {k}: {e}")
                results[k] = []

        task_objs = [asyncio.create_task(_run_fetch(k, t)) for k, t in zip(task_keys, tasks)]
        _done, pending = await asyncio.wait(task_objs, timeout=overall_timeout_s)

        if pending:
            logger.warning(
                f"[BOOTSTRAP] Overall bootstrap timed out after {overall_timeout_s:.1f}s "
                f"({len(pending)} pending tasks cancelled); continuing boot with {len(results)} completed series."
            )
            for p in pending:
                p.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

        total_bars = sum(len(b) for b in results.values())
        logger.info(
            f"[BOOTSTRAP] Bootstrap complete: loaded {total_bars} closed bars across {len(results)} series."
        )

    except Exception as exc:
        logger.warning(f"[BOOTSTRAP] Bootstrap encountered unexpected error: {exc}", exc_info=True)
    finally:
        if close_session_at_end and session is not None and not session.closed:
            await session.close()

    return results
