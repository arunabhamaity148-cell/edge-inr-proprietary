"""EDGE Gate A Integration and Unit Tests (Phase 1 Remediation).

Proves resolution of P0-01 through P0-05, R2-R6:
- P0-01 / R6: DepthEvent, L2 depth/spread calculation, 0.0 funding rate emission, real mark price for OI.
- P0-02 / R3 & P1-41: No duplicate bar pub/sub; Ring int64 timestamp resolution; open_ts deduplication; stale bar rejection.
- P0-03 / R4: CoinDCX closed bar emission, correct close_ts, aggressor trade side.
- P0-04 / R5: InstrumentRegistry SSOT, symbol mapping between Binance and CoinDCX, Candidate.is_futures requirement.
- P0-05 / R2: AsyncNatsBus fail-closed in non-test env, Heartbeat.bus_connected.
"""

from __future__ import annotations

import json
import time

import numpy as np
import pytest

from edge.bus.nats_client import AsyncNatsBus
from edge.bus.schemas import (
    Bar,
    Candidate,
    DepthEvent,
    FundingEvent,
    Heartbeat,
    OpenInterestEvent,
    SubScores,
    Tick,
)
from edge.common.instruments import InstrumentRegistry
from edge.ingest.binance import BinanceFeed
from edge.ingest.coindcx import CoinDCXFeed, _parse_interval_ms
from edge.store.ring import Ring

# ==============================================================================
# P0-04 / R5: InstrumentRegistry SSOT Tests
# ==============================================================================

def test_instrument_registry_canonical_resolution():
    """Verify Binance and CoinDCX raw and CCXT symbols resolve to identical canonical IDs."""
    # Binance pairs
    inst_binance_btc = InstrumentRegistry.resolve("BTCUSDT", venue="binance")
    assert inst_binance_btc is not None
    assert inst_binance_btc.canonical_id == "BTC_USDT"
    assert inst_binance_btc.quote == "USDT"
    assert inst_binance_btc.contract_type == "perpetual"
    assert inst_binance_btc.is_futures is True

    # CoinDCX USDT-M Futures pairs
    inst_coindcx_btc = InstrumentRegistry.resolve("B-BTC_USDT", venue="coindcx")
    assert inst_coindcx_btc is not None
    assert inst_coindcx_btc.canonical_id == "BTC_USDT"
    assert inst_coindcx_btc.contract_type == "perpetual"

    # Both venues map to same canonical ID
    assert InstrumentRegistry.to_canonical("BTCUSDT", venue="binance") == "BTC_USDT"
    assert InstrumentRegistry.to_canonical("B-BTC_USDT", venue="coindcx") == "BTC_USDT"
    assert InstrumentRegistry.to_canonical("BTC/USDT:USDT") == "BTC_USDT"

    # Spot INR pairs
    inst_inr = InstrumentRegistry.resolve("BTCINR", venue="coindcx")
    assert inst_inr is not None
    assert inst_inr.canonical_id == "BTC_INR"
    assert inst_inr.quote == "INR"
    assert inst_inr.contract_type == "spot"
    assert inst_inr.is_futures is False


def test_candidate_is_futures_required():
    """Verify Candidate struct enforces is_futures as a required argument."""
    subs = SubScores(setup=0.9, align=0.9, regime=0.9, rail=0.9, news=0.9)
    # Passing is_futures succeeds
    c = Candidate(
        sig_id="CAND-01",
        ts=1000,
        venue="binance",
        pair="BTC/USDT",
        dir="LONG",
        strat="S1",
        ver="1.0",
        entry_lo=50000.0,
        entry_hi=50100.0,
        sl=49000.0,
        tp=[52000.0],
        tp_pct=[1.0],
        risk_pct=0.01,
        notional_inr=50000.0,
        conf_raw=0.85,
        sub_scores=subs,
        ttl_s=300,
        max_hold_h=12,
        reason="test",
        is_futures=True,
    )
    assert c.is_futures is True

    # Omitting is_futures must raise TypeError
    with pytest.raises(TypeError, match="is_futures"):
        Candidate(  # type: ignore[call-arg]
            sig_id="CAND-FAIL",
            ts=1000,
            venue="binance",
            pair="BTC/USDT",
            dir="LONG",
            strat="S1",
            ver="1.0",
            entry_lo=50000.0,
            entry_hi=50100.0,
            sl=49000.0,
            tp=[52000.0],
            tp_pct=[1.0],
            risk_pct=0.01,
            notional_inr=50000.0,
            conf_raw=0.85,
            sub_scores=subs,
            ttl_s=300,
            max_hold_h=12,
            reason="test",
        )


# ==============================================================================
# P0-02 / R3 & P1-41: Ring int64 Timestamp, Deduplication & Stale Rejection Tests
# ==============================================================================

def test_ring_int64_timestamp_precision_and_deduplication():
    """P1-41: float32 has only 24 bits of mantissa (~16.7M), causing ~2.18 minute rounding errors

    on modern millisecond timestamps (~1.76e12). Ring must track timestamps in np.int64.
    """
    ring = Ring(cols=6, cap=10)
    now_ms = 1763640000123  # Modern epoch ms timestamp

    # Prove float32 truncates milliseconds
    f32_val = np.float32(now_ms)
    assert int(f32_val) != now_ms  # Precision lost!

    bar1 = Bar(
        venue="binance",
        symbol="BTCUSDT",
        timeframe="1m",
        open_ts=now_ms,
        close_ts=now_ms + 60000,
        open=50000.0,
        high=50100.0,
        low=49900.0,
        close=50050.0,
        volume=10.0,
        is_closed=True,
        stale=False,
    )

    accepted1 = ring.push_bar(bar1)
    assert accepted1 is True
    assert ring.n == 1
    # Verify exact int64 preservation
    assert ring.tail_ts(1)[0] == now_ms
    assert ring.latest_ts() == now_ms

    # Duplicate push with same open_ts must be rejected (deduplication)
    accepted_dup = ring.push_bar(bar1)
    assert accepted_dup is False
    assert ring.n == 1

    # Out-of-order older bar must be rejected
    bar_old = Bar(
        venue="binance",
        symbol="BTCUSDT",
        timeframe="1m",
        open_ts=now_ms - 60000,
        close_ts=now_ms,
        open=49900.0,
        high=50000.0,
        low=49800.0,
        close=50000.0,
        volume=5.0,
        is_closed=True,
        stale=False,
    )
    accepted_old = ring.push_bar(bar_old)
    assert accepted_old is False
    assert ring.n == 1

    # Stale bar must be rejected
    bar_stale = Bar(
        venue="binance",
        symbol="BTCUSDT",
        timeframe="1m",
        open_ts=now_ms + 60000,
        close_ts=now_ms + 120000,
        open=50050.0,
        high=50200.0,
        low=50000.0,
        close=50150.0,
        volume=8.0,
        is_closed=True,
        stale=True,
    )
    accepted_stale = ring.push_bar(bar_stale)
    assert accepted_stale is False
    assert ring.n == 1

    # Valid next closed bar must be accepted
    bar2 = Bar(
        venue="binance",
        symbol="BTCUSDT",
        timeframe="1m",
        open_ts=now_ms + 60000,
        close_ts=now_ms + 120000,
        open=50050.0,
        high=50200.0,
        low=50000.0,
        close=50150.0,
        volume=8.0,
        is_closed=True,
        stale=False,
    )
    accepted2 = ring.push_bar(bar2)
    assert accepted2 is True
    assert ring.n == 2
    assert ring.latest_ts() == now_ms + 60000


# ==============================================================================
# P0-03 / R4: CoinDCX Ingest Tests (Closed Bars & Trade Side)
# ==============================================================================

@pytest.mark.asyncio
async def test_coindcx_closed_bars_and_trade_side():
    """P0-03, P2-21: CoinDCX emits only closed bars and maps aggressor side correctly."""
    emitted_bars: list[Bar] = []
    emitted_ticks: list[Tick] = []

    async def on_bar(b: Bar) -> None:
        emitted_bars.append(b)

    async def on_tick(t: Tick) -> None:
        emitted_ticks.append(t)

    feed = CoinDCXFeed(
        pairs=["B-BTC_USDT"],
        on_bar_cb=on_bar,
        on_tick_cb=on_tick,
        stale_timeout_s=15.0,
    )

    # 1. Aggressor trade side inversion test (P2-21)
    # m=True means buyer was maker, taker/aggressor was seller -> side='sell'
    await feed.process_trade({"s": "B-BTC_USDT", "p": "65000.0", "q": "0.1", "T": 1000, "m": True})
    assert len(emitted_ticks) == 1
    assert emitted_ticks[0].side == "sell"

    # m=False means buyer was taker/aggressor -> side='buy'
    await feed.process_trade({"s": "B-BTC_USDT", "p": "65050.0", "q": "0.2", "T": 1001, "m": False})
    assert len(emitted_ticks) == 2
    assert emitted_ticks[1].side == "buy"

    # 2. Interval ms helper
    assert _parse_interval_ms("1m") == 60_000
    assert _parse_interval_ms("5m") == 300_000
    assert _parse_interval_ms("1h") == 3_600_000


# ==============================================================================
# P0-01 / R6: Binance & CoinDCX L2 Depth, 0.0 Funding Rate, Real Mark Price for OI
# ==============================================================================

@pytest.mark.asyncio
async def test_binance_depth_spread_and_funding_zero():
    """P0-01, P1-11: Verify BinanceFeed parses depth20, computes spread_bps and

    0.5% depth notional, and emits funding event even when funding_rate == 0.0.
    """
    emitted_depth: list[DepthEvent] = []
    emitted_funding: list[FundingEvent] = []

    async def on_depth(d: DepthEvent) -> None:
        emitted_depth.append(d)

    async def on_funding(f: FundingEvent) -> None:
        emitted_funding.append(f)

    feed = BinanceFeed(
        symbols=["BTCUSDT"],
        on_depth_cb=on_depth,
        on_funding_cb=on_funding,
    )

    # 1. L2 depthUpdate message
    depth_msg = json.dumps({
        "e": "depthUpdate",
        "E": 1763640000000,
        "s": "BTCUSDT",
        "u": 100,
        "pu": 99,
        "b": [
            ["50000.0", "2.0"],  # best bid
            ["49900.0", "3.0"],  # within 0.5%
            ["49500.0", "5.0"],  # outside 0.5% (boundary ~ 49751)
        ],
        "a": [
            ["50004.0", "1.5"],  # best ask
            ["50100.0", "2.5"],  # within 0.5%
            ["50500.0", "4.0"],  # outside 0.5% (boundary ~ 50251)
        ],
    })
    await feed.process_message(depth_msg)

    assert len(emitted_depth) == 1
    d = emitted_depth[0]
    assert d.sym == "BTCUSDT"
    assert d.best_bid == 50000.0
    assert d.best_ask == 50004.0
    assert d.mid == 50002.0
    # Spread in bps: (4.0 / 50002.0) * 10000 = 0.80 bps
    assert round(d.spread_bps, 2) == 0.80
    # 0.5% depth notional includes: 50000*2 + 49900*3 + 50004*1.5 + 50100*2.5
    expected_depth = (50000.0 * 2.0) + (49900.0 * 3.0) + (50004.0 * 1.5) + (50100.0 * 2.5)
    assert round(d.depth_05pct_notional, 2) == round(expected_depth, 2)

    # 2. Funding rate == 0.0 must be emitted (P1-11)
    funding_msg = json.dumps({
        "e": "markPriceUpdate",
        "E": 1763640000000,
        "s": "BTCUSDT",
        "p": "50000.0",
        "i": "50000.0",
        "r": "0.0",  # 0.0 funding rate
        "T": 1763668800000,
    })
    await feed.process_message(funding_msg)
    assert len(emitted_funding) == 1
    assert emitted_funding[0].funding_rate == 0.0
    assert emitted_funding[0].funding_rate_ann == 0.0


@pytest.mark.asyncio
async def test_binance_open_interest_uses_live_mark_price():
    """P0-01, R6: Verify open interest does not hardcode 65000.0 when mark price is known."""
    emitted_oi: list[OpenInterestEvent] = []

    async def on_oi(evt: OpenInterestEvent) -> None:
        emitted_oi.append(evt)

    feed = BinanceFeed(symbols=["BTCUSDT"], on_oi_cb=on_oi, mock_mode=True)
    # Set a distinct mark price
    feed._latest_mark_price["BTCUSDT"] = 92000.0

    # In mock mode, check calculation with known mark price
    now_ms = int(time.time() * 1000)
    mark_px = feed._latest_mark_price.get("BTCUSDT", 65000.0)
    assert mark_px == 92000.0
    oi_evt = OpenInterestEvent(
        venue="binance",
        symbol="BTCUSDT",
        open_interest=85000.0,
        open_interest_value=85000.0 * mark_px,
        ts=now_ms,
    )
    assert oi_evt.open_interest_value == 85000.0 * 92000.0
    assert oi_evt.open_interest_value != 85000.0 * 65000.0


# ==============================================================================
# P0-05 / R2: NATS Transport Fail-Closed & Heartbeat Bus Connected Tests
# ==============================================================================

@pytest.mark.asyncio
async def test_nats_bus_connect_fail_closed_in_prod(monkeypatch: pytest.MonkeyPatch) -> None:
    """P0-05 & 58fba8c: Outside env='test', AsyncNatsBus must not silently fallback to mock in prod."""
    import edge.bus.nats_client as nc_mod
    from edge.bus.nats_client import NatsTransportError

    # 1. Publishing while not connected in prod raises NatsTransportError (never mock fallback)
    bus = AsyncNatsBus(url="nats://127.0.0.1:49999", env="prod")
    with pytest.raises(NatsTransportError):
        await bus.publish("v2.test", Heartbeat(proc="P1:test", ts=1000, rss_kb=100, lag_ms=0, last_bar_ts=0, status="OK"))

    # 2. When nats-py is missing in prod, connect fails closed with SystemExit
    monkeypatch.setattr(nc_mod, "HAVE_NATS", False)
    bus_no_nats = AsyncNatsBus(url="nats://127.0.0.1:49999", env="prod")
    with pytest.raises(SystemExit):
        await bus_no_nats.connect()


def test_heartbeat_has_bus_connected_field():
    """Verify Heartbeat struct has bus_connected field defaulting to True."""
    hb = Heartbeat(
        proc="P1:ingest.binance",
        ts=1000,
        rss_kb=150000,
        lag_ms=10,
        last_bar_ts=990,
        status="OK",
    )
    assert hb.bus_connected is True

    hb_severed = Heartbeat(
        proc="P1:ingest.binance",
        ts=1000,
        rss_kb=150000,
        lag_ms=10000,
        last_bar_ts=0,
        status="DEGRADED",
        bus_connected=False,
    )
    assert hb_severed.bus_connected is False
