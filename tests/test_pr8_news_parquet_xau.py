"""PR8: news persistence, parquet path/fail-soft, CoinDCX futures XAU endpoints."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from edge.ingest.coindcx import CoinDCXFeed, _futures_resolution, _normalize_candle_payload
from edge.store.db import Database
from edge.store.parquet_writer import ParquetDailyWriter, resolve_parquet_base_dir


@pytest.mark.asyncio
async def test_news_event_persists_ttl_min(tmp_path: Path) -> None:
    db = Database(tmp_path / "edge.db")
    await db.init_db()
    await db.insert_news_event(
        event_id="NE-PR8",
        ts=int(time.time() * 1000),
        src="coindesk_rss",
        domain="coindesk.com",
        tier="T2",
        pol=-0.1,
        impact="noise",
        action="HOLD",
        ttl_s=900,
        ttl_min=15,
        vel_10m=2,
        asset="GLOBAL",
        summary="persist me",
        raw="persist me",
    )
    async with db.connect() as conn:
        async with conn.execute(
            "SELECT id, ttl_min, ttl_s, vel_10m, summary FROM news_events WHERE id = ?",
            ("NE-PR8",),
        ) as cur:
            row = await cur.fetchone()
    assert row is not None
    assert row[0] == "NE-PR8"
    assert row[1] == 15
    assert row[2] == 900
    assert row[3] == 2
    assert row[4] == "persist me"


def test_parquet_dir_defaults_absolute_and_honors_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("EDGE_PARQUET_DIR", raising=False)
    assert resolve_parquet_base_dir() == Path("/var/lib/edge/parquet")
    monkeypatch.setenv("EDGE_PARQUET_DIR", str(tmp_path / "pq"))
    assert resolve_parquet_base_dir() == (tmp_path / "pq").resolve()


def test_parquet_write_permission_error_is_fail_soft(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    writer = ParquetDailyWriter(base_dir=tmp_path / "parquet", batch_size=1)

    def _boom(*_a, **_k):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(writer, "_get_shard_path", _boom)
    writer.write_bar("binance", "AAVEUSDT", int(time.time() * 1000), 1, 1, 1, 1, 1, timeframe="1m")
    with caplog.at_level(logging.WARNING, logger="edge.parquet"):
        writer.flush_all()
        writer.flush_all()
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING and "[PARQUET] Write failed" in r.message]
    assert len(warnings) == 1
    assert writer._writes_disabled is True


def test_futures_candle_payload_and_resolution() -> None:
    assert _futures_resolution("1m") == "1"
    rows = _normalize_candle_payload(
        {"s": "ok", "data": [{"open": 1, "high": 2, "low": 0.5, "close": 1.5, "volume": 3, "time": 1}]}
    )
    assert len(rows) == 1
    assert _normalize_candle_payload([{"open": 1}])[0]["open"] == 1


@pytest.mark.asyncio
async def test_xau_futures_uses_v3_orderbook_and_candlesticks() -> None:
    feed = CoinDCXFeed(pairs=["B-XAU_USDT"], mock_mode=False)
    captured: list[tuple[str, dict | None]] = []

    class _Resp:
        status = 200

        async def json(self):
            url = captured[-1][0]
            if "orderbook" in url:
                return {"asks": {"3561": "1.0"}, "bids": {"3560": "1.0"}}
            return {
                "s": "ok",
                "data": [
                    {
                        "open": 3560.0,
                        "high": 3561.0,
                        "low": 3559.0,
                        "close": 3560.5,
                        "volume": 1.0,
                        "time": int((time.time() - 120) * 1000),
                    }
                ],
            }

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

    mock_session = MagicMock()
    mock_session.closed = False

    def _get(url, params=None):
        captured.append((url, params))
        return _Resp()

    mock_session.get = _get
    feed._session = mock_session

    depths = []

    async def _on_depth(evt):
        depths.append(evt)

    bars = []

    async def _on_bar(bar):
        bars.append(bar)

    feed.on_depth_cb = _on_depth
    feed.on_bar_cb = _on_bar
    await feed.poll_rest_orderbook("B-XAU_USDT")
    await feed.poll_rest_candles("B-XAU_USDT", "1m")

    assert any(url.endswith("/market_data/v3/orderbook/B-XAU_USDT-futures/50") for url, _ in captured)
    candle_calls = [(url, params) for url, params in captured if url.endswith("/market_data/candlesticks")]
    assert candle_calls
    assert candle_calls[0][1]["pair"] == "B-XAU_USDT"
    assert candle_calls[0][1]["pcode"] == "f"
    assert candle_calls[0][1]["resolution"] == "1"
    assert depths and depths[0].sym == "B-XAU_USDT"
    assert bars and bars[0].symbol == "B-XAU_USDT"
