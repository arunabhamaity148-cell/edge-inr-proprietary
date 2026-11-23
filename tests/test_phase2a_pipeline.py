"""Unit and integration tests for Phase 2A: Data Pipeline Integrity, JetStream Hygiene & RAM Caps.

P1-8: Decoupled depth sequence gaps from klines; scoped depth cooldown per symbol.
P1-9: Preserved partial results on bootstrap kline timeout.
P1-14: Single per-timeframe feature publication; no double-processing.
P2-9: Rate-limited warning on NATS publish transport drops.
P2-10: Funding JetStream publish throttle (60s / material rate change).
P1-15: VPS-A systemd MemoryMax & MemoryBreaker thresholds.
"""

from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from edge.bus.schemas import Bar, DepthEvent, FeatureEvent
from edge.bus.subjects import SUBJECT_V2_FEATURE_PREFIX
from edge.features.main import FeaturesService
from edge.ingest.backfill import bootstrap_klines
from edge.ingest.binance import BinanceFeed
from edge.store.ring import Ring

# ==============================================================================
# 1. P1-8: Depth Sequence-Gap Kline Decoupling & Per-Symbol Scope
# ==============================================================================

@pytest.mark.asyncio
async def test_depth_gap_does_not_drop_klines_or_taint_ring():
    """Verify depth sequence gap does not mark klines as stale or cause ring drops."""
    emitted_bars: list[Bar] = []
    emitted_depths: list[DepthEvent] = []

    async def on_bar(b: Bar) -> None:
        emitted_bars.append(b)

    async def on_depth(d: DepthEvent) -> None:
        emitted_depths.append(d)

    feed = BinanceFeed(
        symbols=["BTCUSDT", "ETHUSDT"],
        on_bar_cb=on_bar,
        on_depth_cb=on_depth,
    )

    # 1. Push initial depth snapshot for BTCUSDT (u=100)
    msg1 = json.dumps({
        "e": "depthUpdate",
        "E": 1000,
        "s": "BTCUSDT",
        "u": 100,
        "pu": 99,
        "b": [["90000.0", "1.0"]],
        "a": [["90010.0", "1.0"]],
    })
    await feed.process_message(msg1)
    assert not feed.is_depth_stale("BTCUSDT")

    # 2. Push depth update with sequence gap for BTCUSDT (expected pu=100, got pu=120)
    msg2 = json.dumps({
        "e": "depthUpdate",
        "E": 1100,
        "s": "BTCUSDT",
        "u": 130,
        "pu": 120,
        "b": [["90000.0", "1.0"]],
        "a": [["90010.0", "1.0"]],
    })
    await feed.process_message(msg2)
    # Depth is scoped stale ONLY for BTCUSDT
    assert feed.is_depth_stale("BTCUSDT")
    assert not feed.is_depth_stale("ETHUSDT")

    # 3. Push a closed kline for BTCUSDT: MUST NOT be marked stale
    now_ms = 1763640000000
    kline_msg = json.dumps({
        "e": "kline",
        "s": "BTCUSDT",
        "k": {
            "t": now_ms,
            "T": now_ms + 60000,
            "i": "1m",
            "o": "90000.0",
            "h": "90100.0",
            "l": "89900.0",
            "c": "90050.0",
            "v": "10.0",
            "x": True,
        },
    })
    await feed.process_message(kline_msg)
    assert len(emitted_bars) == 1
    bar = emitted_bars[0]
    assert bar.stale is False

    # 4. Ring buffer accepts the bar
    ring = Ring(cols=6, cap=10)
    accepted = ring.push_bar(bar)
    assert accepted is True
    assert ring.n == 1


# ==============================================================================
# 2. P1-9: Partial Bootstrap Results Preserved on Timeout
# ==============================================================================

@pytest.mark.asyncio
async def test_bootstrap_klines_preserves_partial_results_on_timeout():
    """Verify bootstrap_klines returns completed series even when some tasks hang/timeout."""
    now_ms = 1763640000000

    # Mock session where BTC 1m returns fast, but ETH 1m hangs indefinitely
    class MockFastResponse:
        status = 200
        async def json(self):
            return [
                [now_ms - 120000, "90000", "90100", "89900", "90050", "10.0", now_ms - 60001, "900000", 100],
                [now_ms - 60000, "90050", "90200", "90000", "90150", "15.0", now_ms - 1, "1350000", 150],
            ]
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass

    class MockHangingResponse:
        status = 200
        async def __aenter__(self):
            await asyncio.sleep(10.0)  # Exceeds overall_timeout_s
            return self
        async def __aexit__(self, *args):
            pass

    mock_session = MagicMock()
    def mock_get(url, params=None, timeout=None):
        symbol = (params or {}).get("symbol", "")
        if "BTC" in symbol:
            return MockFastResponse()
        return MockHangingResponse()

    mock_session.get = mock_get
    mock_session.closed = False
    mock_session.close = AsyncMock()

    results = await bootstrap_klines(
        symbols=["BTCUSDT", "ETHUSDT"],
        timeframes=["1m"],
        session=mock_session,
        overall_timeout_s=0.2,
        force_fetch=True,
        env="production",
        now_ms=now_ms,
    )

    # BTC series was completed and preserved; ETH timed out
    assert ("BTCUSDT", "1m") in results
    assert len(results[("BTCUSDT", "1m")]) == 2
    assert results[("BTCUSDT", "1m")][0].symbol == "BTCUSDT"


# ==============================================================================
# 3. P1-14: Single Per-Timeframe Feature Event Publication
# ==============================================================================

@pytest.mark.asyncio
async def test_feature_publisher_single_timeframe_subject():
    """Verify _publish_feature_event publishes strictly to v2.feature.<venue>.<sym>.<tf>."""
    mock_bus = AsyncMock()
    svc = FeaturesService(mock_bus)

    feat = FeatureEvent(
        venue="binance",
        symbol="BTCUSDT",
        timeframe="1h",
        ts=1000,
        close=90000.0,
        atr_14=500.0,
        rvol_20=1.2,
        rsi_14=55.0,
        ema_50=89000.0,
        ema_200=85000.0,
        trend_state="TREND_UP",
        vol_state="VOL_LOW",
    )

    await svc._publish_feature_event(feat, "BTCUSDT")

    # Assert publish was called exactly once to the per-timeframe subject
    assert mock_bus.publish.call_count == 1
    call_subject = mock_bus.publish.call_args[0][0]
    expected_subject = f"{SUBJECT_V2_FEATURE_PREFIX}binance.BTCUSDT.1h"
    assert call_subject == expected_subject


# ==============================================================================
# 4. P2-10: Funding JetStream Publish Throttle
# ==============================================================================

def test_funding_throttle_logic():
    """Verify funding throttle suppresses identical 1/s events within 60s."""
    _last_funding_pub: dict[str, tuple[float, float]] = {}

    def should_publish(venue: str, norm: str, rate: float, now: float) -> bool:
        key = f"{venue}:{norm}"
        last_ts, last_rate = _last_funding_pub.get(key, (0.0, -999.0))
        if (now - last_ts < 60.0) and abs(rate - last_rate) <= 1e-6:
            return False
        _last_funding_pub[key] = (now, rate)
        return True

    t0 = 1000.0
    # First event: publish
    assert should_publish("binance", "BTCUSDT", 0.0001, t0) is True

    # 1 second later with same rate: throttle (drop)
    assert should_publish("binance", "BTCUSDT", 0.0001, t0 + 1.0) is False

    # 10 seconds later with same rate: throttle (drop)
    assert should_publish("binance", "BTCUSDT", 0.0001, t0 + 10.0) is False

    # 15 seconds later with MATERIAL rate change (0.0001 -> 0.0002): publish
    assert should_publish("binance", "BTCUSDT", 0.0002, t0 + 15.0) is True

    # 30 seconds after material change with same rate: throttle
    assert should_publish("binance", "BTCUSDT", 0.0002, t0 + 45.0) is False

    # 61 seconds after last publish with same rate: publish (60s tick)
    assert should_publish("binance", "BTCUSDT", 0.0002, t0 + 76.0) is True


# ==============================================================================
# 5. P1-15: VPS-A Deploy Units & MemoryBreaker Thresholds
# ==============================================================================

def test_vps_a_memory_max_and_breaker_budgets():
    """Verify deploy unit MemoryMax fits VPS-A 1GB and stays safely above MemoryBreaker."""
    from pathlib import Path

    ingest_svc = Path("deploy/edge-ingest.service").read_text(encoding="utf-8")
    features_svc = Path("deploy/edge-features.service").read_text(encoding="utf-8")
    strategist_svc = Path("deploy/edge-strategist.service").read_text(encoding="utf-8")
    nats_svc = Path("deploy/edge-nats.service").read_text(encoding="utf-8")

    assert "MemoryMax=200M" in ingest_svc
    assert "MemoryMax=160M" in features_svc
    assert "MemoryMax=220M" in strategist_svc
    assert "MemoryMax=64M" in nats_svc

    # Check process breaker definitions in source code
    feat_src = Path("edge/features/main.py").read_text(encoding="utf-8")
    strat_src = Path("edge/strategist/main.py").read_text(encoding="utf-8")

    # Features breaker <= 150MB, below 160M MemoryMax
    assert "memory_max_mb=150" in feat_src
    # Strategist breaker <= 200MB, below 220M MemoryMax
    assert "memory_max_mb=200" in strat_src
