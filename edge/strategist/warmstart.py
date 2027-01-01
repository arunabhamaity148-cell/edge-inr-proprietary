"""Strategist warm-start helpers. Public Binance REST only. No trading calls."""

from __future__ import annotations

import json
import math
import os
import time
from collections import deque
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import aiohttp

from edge.bus.schemas import Bar

S7_STATE_PATH = Path("/var/lib/edge/state/s7_cascade.json")
S7_BUCKET_MAXLEN = 120
S7_FRESH_GAP_S = 30 * 60
TAKER_5M_LIMIT = 501  # one extra so a dropped open bar still leaves ~500 closed bars
BASIS_1M_LIMIT = 500
OI_HIST_LIMIT = 300
FUNDING_LIMIT = 100


def kline_weight(limit: int) -> int:
    """Binance USD-M kline request weight for a given LIMIT."""
    if limit < 100:
        return 1
    if limit < 500:
        return 2
    if limit <= 1000:
        return 5
    return 10


def warmstart_request_weight(symbol_count: int, *, swing_1h: bool) -> int:
    """IP request weight for one warm start, including the existing kline bootstrap.

    fundingRate and openInterestHist are documented weight 0. premiumIndex without
    a symbol is weight 10. Mark and index 1m klines use the kline weight table.
    """
    n = max(0, int(symbol_count))
    one_h = 10 if swing_1h else kline_weight(150)
    per_symbol_klines = (
        kline_weight(100)  # 1m
        + kline_weight(TAKER_5M_LIMIT)  # 5m
        + kline_weight(100)  # 15m
        + one_h
        + kline_weight(250)  # 4h
    )
    basis = n * (kline_weight(BASIS_1M_LIMIT) + kline_weight(BASIS_1M_LIMIT))
    return n * per_symbol_klines + 10 + basis


def rebuild_taker_5m(bars: Iterable[Bar], maxlen: int = 500) -> deque[tuple[float, float]]:
    """Rebuild the S7 taker buffer from closed 5m bars, oldest first."""
    buf: deque[tuple[float, float]] = deque(maxlen=maxlen)
    ordered = sorted(bars, key=lambda bar: int(bar.close_ts))
    for bar in ordered[-maxlen:]:
        buf.append((float(getattr(bar, "taker_buy_vol", 0.0) or 0.0), float(bar.volume)))
    return buf


def parse_funding_rates(payload: Any) -> list[float]:
    """Parse GET /fapi/v1/fundingRate rows into finite funding rates, oldest first."""
    if not isinstance(payload, list):
        return []
    rows: list[tuple[int, float]] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        try:
            rate = float(item.get("fundingRate"))
            ts = int(item.get("fundingTime") or 0)
        except (TypeError, ValueError):
            continue
        if math.isfinite(rate):
            rows.append((ts, rate))
    rows.sort(key=lambda row: row[0])
    return [rate for _ts, rate in rows]


def parse_premium_index(payload: Any) -> dict[str, dict[str, float]]:
    """Parse premiumIndex object or array into symbol -> funding, next time, basis."""
    rows = payload if isinstance(payload, list) else [payload]
    out: dict[str, dict[str, float]] = {}
    for item in rows:
        if not isinstance(item, dict):
            continue
        symbol = str(item.get("symbol") or "").upper()
        if not symbol:
            continue
        try:
            rate = float(item.get("lastFundingRate"))
            next_ts = float(item.get("nextFundingTime") or 0.0)
            mark = float(item.get("markPrice"))
            index = float(item.get("indexPrice"))
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(rate) and math.isfinite(mark) and math.isfinite(index) and index > 0.0):
            continue
        out[symbol] = {
            "funding_rate": rate,
            "next_funding_ts": next_ts,
            "basis_bps": ((mark - index) / index) * 10000.0,
            "mark_price": mark,
            "index_price": index,
        }
    return out


def parse_oi_hist(payload: Any) -> list[tuple[float, float]]:
    """Parse openInterestHist rows into (ts_ms, sumOpenInterest), oldest first."""
    if not isinstance(payload, list):
        return []
    rows: list[tuple[float, float]] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        try:
            ts = float(item.get("timestamp") or 0.0)
            oi = float(item.get("sumOpenInterest"))
        except (TypeError, ValueError):
            continue
        if ts > 0.0 and math.isfinite(oi) and oi > 0.0:
            rows.append((ts, oi))
    rows.sort(key=lambda row: row[0])
    return rows


def basis_from_mark_index(mark_rows: Any, index_rows: Any) -> list[float]:
    """Align mark and index kline closes and return basis bps, oldest first."""
    def _closes(rows: Any) -> dict[int, float]:
        out: dict[int, float] = {}
        if not isinstance(rows, list):
            return out
        for row in rows:
            if not isinstance(row, (list, tuple)) or len(row) < 5:
                continue
            try:
                open_ts = int(row[0])
                close = float(row[4])
            except (TypeError, ValueError):
                continue
            if math.isfinite(close) and close > 0.0:
                out[open_ts] = close
        return out

    marks = _closes(mark_rows)
    indexes = _closes(index_rows)
    basis: list[float] = []
    for open_ts in sorted(set(marks) & set(indexes)):
        index_px = indexes[open_ts]
        basis.append(((marks[open_ts] - index_px) / index_px) * 10000.0)
    return basis


def save_s7_state(path: Path, buckets: dict[str, deque[float]], last_liq_ts: float, now_ms: int | None = None) -> None:
    """Atomically persist S7 liquidation buckets and the last liquidation timestamp."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "saved_at_ms": int(now_ms if now_ms is not None else time.time() * 1000),
        "last_liq_ts": float(last_liq_ts),
        "buckets": {key: [float(v) for v in values] for key, values in buckets.items()},
    }
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)


def load_s7_state(path: Path, now_ms: int | None = None) -> tuple[dict[str, list[float]], float, int, str]:
    """Load S7 state if fresh. Returns buckets, last_liq_ts, gap_s, status.

    status is one of: restored, missing, stale, corrupt.
    A corrupt or stale file never raises.
    """
    now = int(now_ms if now_ms is not None else time.time() * 1000)
    if not path.is_file():
        return {}, 0.0, 0, "missing"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return {}, 0.0, 0, "corrupt"
        saved_at = int(raw.get("saved_at_ms") or 0)
        last_liq = float(raw.get("last_liq_ts") or 0.0)
        buckets_raw = raw.get("buckets")
        if saved_at <= 0 or not isinstance(buckets_raw, dict) or not math.isfinite(last_liq):
            return {}, 0.0, 0, "corrupt"
        gap_s = max(0, int((now - saved_at) / 1000))
        if gap_s > S7_FRESH_GAP_S:
            return {}, 0.0, gap_s, "stale"
        buckets: dict[str, list[float]] = {}
        for key, values in buckets_raw.items():
            if not isinstance(values, list):
                return {}, 0.0, gap_s, "corrupt"
            cleaned: list[float] = []
            for value in values:
                number = float(value)
                if not math.isfinite(number) or number < 0.0:
                    return {}, 0.0, gap_s, "corrupt"
                cleaned.append(number)
            buckets[str(key)] = cleaned[-S7_BUCKET_MAXLEN:]
        zeros = gap_s // 300
        if zeros:
            for key, values in buckets.items():
                buckets[key] = (values + [0.0] * zeros)[-S7_BUCKET_MAXLEN:]
        return buckets, last_liq, gap_s, "restored"
    except Exception:
        return {}, 0.0, 0, "corrupt"


async def _get_json(session: aiohttp.ClientSession, url: str, params: dict[str, Any]) -> Any:
    timeout = aiohttp.ClientTimeout(total=8.0)
    async with session.get(url, params=params, timeout=timeout) as resp:
        if resp.status != 200:
            return None
        return await resp.json()
