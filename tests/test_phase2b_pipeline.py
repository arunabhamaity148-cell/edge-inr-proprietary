"""Tests for Phase 2B: Live Veto Gates, Cross-Venue Isolation, and Killswitch Persistence.

Covers:
- [P1-4] Live SQLite risk metrics (open_positions, signals_this_week, opposite_position, cluster_risk)
- [P1-4] Market context (btc_4h_drawdown, basis_ann_z, is_counter_trend)
- [P2-3] Effective leverage & ADV ratio currency conversion
- [P1-10] (venue, norm) multi-venue cache isolation and reference feed staleness
- [P1-11] 0.65% OI std floor behavior
- [P1-12] Asset-scoped News Guard and macro blackout classification
- [P1-16] SQLite killswitch persistence and JetStream LAST deliver_policy replay
"""

from __future__ import annotations

import asyncio
import sqlite3
import time
from collections import deque
from unittest.mock import AsyncMock

import pytest

from edge.bus.nats_client import AsyncNatsBus
from edge.bus.schemas import (
    Candidate,
    DepthEvent,
    FeatureEvent,
    FundingEvent,
    Kill,
    MarkPriceEvent,
    NewsEvent,
    SubScores,
    Tick,
    encode,
)
from edge.config import load_config
from edge.veto.gates import VetoEngine
from edge.veto.ledger import VetoLedger
from edge.veto.main import VetoService, _extract_base_asset


@pytest.fixture
def base_candidate() -> Candidate:
    now_ms = int(time.time() * 1000)
    return Candidate(
        sig_id="P2B-TEST-001",
        ts=now_ms,
        venue="coindcx",
        pair="BTC/USDT:USDT",
        dir="LONG",
        strat="S1-BASIS",
        ver="2.0",
        entry_lo=50000.0,
        entry_hi=50100.0,
        sl=49500.0,
        tp=[51500.0, 52500.0, 0.0],
        tp_pct=[0.7, 0.3, 0.0],
        risk_pct=0.01,
        notional_inr=5000.0,  # 5000 USDT for futures
        conf_raw=0.88,
        sub_scores=SubScores(setup=0.90, align=0.88, regime=0.85, rail=0.85, news=0.85),
        ttl_s=300,
        max_hold_h=24,
        reason="Test candidate",
        is_futures=True,
        quote_currency="USDT",
        leverage=5.0,
    )


def test_extract_base_asset():
    assert _extract_base_asset("B-BTC_USDT") == "BTC"
    assert _extract_base_asset("BTCUSDT") == "BTC"
    assert _extract_base_asset("BTC/INR") == "BTC"
    assert _extract_base_asset("SOL_USDT") == "SOL"
    assert _extract_base_asset("ETH/USDT:USDT") == "ETH"


@pytest.mark.asyncio
async def test_p1_4_sqlite_risk_metrics(tmp_path, base_candidate):
    """P1-4: Verify SQLite queries for open_positions, signals_this_week, opposite_position, cluster_risk."""
    db_file = tmp_path / "edge_test.db"
    with sqlite3.connect(str(db_file)) as conn:
        conn.execute(
            """CREATE TABLE signals (
                sig_id TEXT PRIMARY KEY,
                state TEXT,
                pair TEXT,
                dir TEXT,
                approved_risk_pct REAL,
                created_at INTEGER
            );"""
        )
        now_ms = int(time.time() * 1000)
        # 2 open positions
        conn.execute("INSERT INTO signals VALUES ('S1', 'ACTIVE', 'ETH/USDT:USDT', 'LONG', 0.005, ?);", (now_ms - 10000,))
        conn.execute("INSERT INTO signals VALUES ('S2', 'PENDING', 'BTC/USDT:USDT', 'SHORT', 0.008, ?);", (now_ms - 20000,))
        # 1 closed position within last 7 days
        conn.execute("INSERT INTO signals VALUES ('S3', 'CLOSED', 'SOL/USDT:USDT', 'LONG', 0.005, ?);", (now_ms - 100000,))

    cfg = load_config()
    bus = AsyncMock(spec=AsyncNatsBus)
    engine = VetoEngine(cfg)
    ledger = AsyncMock(spec=VetoLedger)
    ledger.db_path = str(db_file)
    svc = VetoService(engine, ledger, bus)

    open_pos, sigs_week, opp_exists, cluster_risk = svc._query_db_risk_metrics(base_candidate.pair, base_candidate.dir)
    assert open_pos == 2
    assert sigs_week == 3
    assert opp_exists is True  # S2 is SHORT on BTC while candidate is LONG
    assert abs(cluster_risk - 0.013) < 1e-4  # 0.005 + 0.008


@pytest.mark.asyncio
async def test_p1_4_market_context_calculations(base_candidate):
    """P1-4: Verify btc_4h_drawdown, basis_ann_z, and is_counter_trend."""
    cfg = load_config()
    bus = AsyncMock(spec=AsyncNatsBus)
    engine = VetoEngine(cfg)
    ledger = AsyncMock(spec=VetoLedger)
    svc = VetoService(engine, ledger, bus)

    now = time.time()
    now_ms = int(now * 1000)
    norm = "btc_usdt"

    # 1. BTC Drawdown
    svc._btc_prices.append((now - 7200.0, 60000.0))  # 2h ago high
    svc._btc_prices.append((now, 54000.0))  # current price (10% drawdown)

    # 2. Basis history (minimum 30 samples required for P0 #3 basis_ann_z)
    svc._basis_history[("coindcx", norm)] = deque([1.0, 1.2, 0.9, 1.1, 1.0, 1.3] * 5, maxlen=500)
    svc._latest_basis_bps[("coindcx", norm)] = 5.0  # high basis spike

    # 3. Counter-trend feature
    feat = FeatureEvent(
        venue="binance",
        symbol="BTCUSDT",
        timeframe="1h",
        ts=now_ms,
        close=50000.0,
        atr_14=600.0,
        rvol_20=2.0,
        rsi_14=45.0,
        ema_50=51000.0,
        ema_200=52000.0,
        trend_state="TREND_DOWN",
        vol_state="VOL_MED",
    )
    svc._latest_features[(norm, "1h")] = feat

    # Prime required ticks/depth
    svc._last_tick_ts[("coindcx", norm)] = now
    svc._latest_price[("coindcx", norm)] = 50000.0
    svc._latest_funding_ann[("coindcx", norm)] = 0.01
    svc._latest_spread_bps[("coindcx", norm)] = 2.0
    svc._latest_depth_notional[("coindcx", norm)] = 100000.0

    ctx = svc._build_context(base_candidate)
    assert ctx.btc_4h_drawdown == pytest.approx(0.10, rel=1e-2)
    # ab_basis_eps_v2 is false, so live z uses eps=2.5. The same spike is only >2 with eps=0.5 shadow.
    assert ctx.basis_ann_z is not None and 0.5 < ctx.basis_ann_z < 2.0
    assert ctx.is_counter_trend is True  # Candidate is LONG but trend is TREND_DOWN


@pytest.mark.asyncio
async def test_p2_3_effective_leverage_and_adv_ratio(base_candidate):
    """P2-3: Real effective leverage and adv_ratio currency conversion."""
    cfg = load_config()
    bus = AsyncMock(spec=AsyncNatsBus)
    engine = VetoEngine(cfg)
    ledger = AsyncMock(spec=VetoLedger)
    svc = VetoService(engine, ledger, bus)

    now = time.time()
    norm = "btc_usdt"
    svc._last_tick_ts[("coindcx", norm)] = now
    svc._latest_price[("coindcx", norm)] = 50000.0
    svc._latest_price["usdt_inr"] = 90.0
    svc._latest_funding_ann[("coindcx", norm)] = 0.01
    svc._latest_basis_bps[("coindcx", norm)] = 1.0
    svc._latest_spread_bps[("coindcx", norm)] = 2.0
    svc._latest_depth_notional[("coindcx", norm)] = 100000.0

    # base_candidate has notional_inr = 5000.0 USDT
    # At 90.0 INR/USDT -> notional_inr = 450,000 INR
    # Config equity_inr = 500,000 INR
    # effective_leverage should be 450,000 / 500,000 = 0.90x (not 5.0x leverage)
    ctx = svc._build_context(base_candidate)
    assert ctx.effective_leverage == pytest.approx(0.90, rel=1e-2)

    # adv_inr = 500,000,000 INR
    # adv_participation_ratio = 450,000 / 500,000,000 = 0.0009
    assert ctx.adv_participation_ratio == pytest.approx(0.0009, rel=1e-2)


@pytest.mark.asyncio
async def test_p1_10_venue_cache_isolation():
    """P1-10: (venue, norm) caches are strictly isolated between Binance and CoinDCX."""
    cfg = load_config()
    bus = AsyncMock(spec=AsyncNatsBus)
    engine = VetoEngine(cfg)
    ledger = AsyncMock(spec=VetoLedger)
    svc = VetoService(engine, ledger, bus)

    now = time.time()
    now_ms = int(now * 1000)

    # Ingest CoinDCX tick & depth
    await svc.on_tick_msg(encode(Tick(venue="coindcx", symbol="BTC/USDT:USDT", price=50000.0, size=1.0, side="buy", ts=now_ms)))
    await svc.on_depth_msg(encode(DepthEvent(ts=now_ms, venue="coindcx", sym="BTC/USDT:USDT", spread_bps=3.0, depth_05pct_notional=150000.0)))
    await svc.on_funding_msg(encode(FundingEvent(venue="coindcx", symbol="BTC/USDT:USDT", funding_rate=0.0001, funding_timestamp=now_ms, next_funding_timestamp=now_ms + 28800000, funding_rate_ann=0.1095, mark_price=50000.0, ts=now_ms)))
    await svc.on_mark_msg(encode(MarkPriceEvent(venue="coindcx", symbol="BTC/USDT:USDT", mark_price=50010.0, index_price=50000.0, basis_bps=2.0, ts=now_ms)))

    # Ingest Binance tick with differing data
    await svc.on_tick_msg(encode(Tick(venue="binance", symbol="BTCUSDT", price=49990.0, size=2.0, side="buy", ts=now_ms)))
    await svc.on_depth_msg(encode(DepthEvent(ts=now_ms, venue="binance", sym="BTCUSDT", spread_bps=1.0, depth_05pct_notional=800000.0)))

    norm = "btc_usdt"
    assert svc._latest_price[("coindcx", norm)] == 50000.0
    assert svc._latest_price[("binance", norm)] == 49990.0

    assert svc._latest_spread_bps[("coindcx", norm)] == 3.0
    assert svc._latest_spread_bps[("binance", norm)] == 1.0

    assert svc._latest_depth_notional[("coindcx", norm)] == 150000.0
    assert svc._latest_depth_notional[("binance", norm)] == 800000.0


@pytest.mark.asyncio
async def test_p1_10_stale_binance_feed_triggers_veto_on_futures(base_candidate):
    """P1-10: Fresh CoinDCX ticks cannot mask a dead Binance reference feed from G19."""
    cfg = load_config()
    bus = AsyncMock(spec=AsyncNatsBus)
    engine = VetoEngine(cfg)
    ledger = AsyncMock(spec=VetoLedger)
    svc = VetoService(engine, ledger, bus)

    now = time.time()
    norm = "btc_usdt"

    # CoinDCX tick is brand new
    svc._last_tick_ts[("coindcx", norm)] = now
    svc._latest_price[("coindcx", norm)] = 50000.0
    svc._latest_funding_ann[("coindcx", norm)] = 0.01
    svc._latest_basis_bps[("coindcx", norm)] = 1.0
    svc._latest_spread_bps[("coindcx", norm)] = 2.0
    svc._latest_depth_notional[("coindcx", norm)] = 100000.0

    # But Binance reference feed is 75 seconds old (> 60s)
    svc._last_tick_ts[("binance", norm)] = now - 75.0

    ctx = svc._build_context(base_candidate)
    assert ctx.feed_age_s is not None and ctx.feed_age_s >= 75.0
    decision = engine.evaluate(base_candidate, ctx)
    assert decision.passed is False
    assert any("G19_FEED_STALE" in r for r in decision.veto_reasons)


@pytest.mark.asyncio
async def test_p1_11_oi_delta_std_floor_065():
    """P1-11: 0.65% rolling std floor prevents false vetoes on routine quiet-market drift."""
    cfg = load_config()
    bus = AsyncMock(spec=AsyncNatsBus)
    engine = VetoEngine(cfg)
    ledger = AsyncMock(spec=VetoLedger)
    svc = VetoService(engine, ledger, bus)

    now = time.time()
    norm = "btc_usdt"

    # Routine quiet market with 0.2% drift over 15m
    # Synthetic samples every 300s
    svc._oi_history[norm] = [
        (now - 1200.0, 10000.0),
        (now - 900.0, 10005.0),
        (now - 600.0, 10010.0),
        (now - 300.0, 10015.0),
        (now, 10020.0),  # +0.20%
    ]

    base_cand = Candidate(
        sig_id="OI-TEST-001",
        ts=int(now * 1000),
        venue="coindcx",
        pair="BTC/USDT:USDT",
        dir="LONG",
        strat="S1-BASIS",
        ver="2.0",
        entry_lo=50000.0,
        entry_hi=50100.0,
        sl=49500.0,
        tp=[51500.0, 52500.0, 0.0],
        tp_pct=[0.7, 0.3, 0.0],
        risk_pct=0.01,
        notional_inr=5000.0,
        conf_raw=0.88,
        sub_scores=SubScores(setup=0.90, align=0.88, regime=0.85, rail=0.85, news=0.85),
        ttl_s=300,
        max_hold_h=24,
        reason="OI Test",
        is_futures=True,
    )
    svc._last_tick_ts[("coindcx", norm)] = now
    svc._latest_price[("coindcx", norm)] = 50000.0
    svc._latest_funding_ann[("coindcx", norm)] = 0.01
    svc._latest_basis_bps[("coindcx", norm)] = 1.0
    svc._latest_spread_bps[("coindcx", norm)] = 2.0
    svc._latest_depth_notional[("coindcx", norm)] = 100000.0

    ctx = svc._build_context(base_cand)
    # 0.20% drift / 0.65 floor = 0.31 z-score (far below 3.0 hard spike)
    assert ctx.oi_delta_15m_z is not None
    assert ctx.oi_delta_15m_z < 1.0
    assert ctx.oi_delta_15m_z > 0.0


@pytest.mark.asyncio
async def test_p1_12_asset_scoped_news_guard(base_candidate):
    """P1-12: Adverse news on SOL must not block BTC; macro blackout only triggers on macro-impact."""
    cfg = load_config()
    bus = AsyncMock(spec=AsyncNatsBus)
    engine = VetoEngine(cfg)
    ledger = AsyncMock(spec=VetoLedger)
    svc = VetoService(engine, ledger, bus)

    now = time.time()
    now_ms = int(now * 1000)
    norm = "btc_usdt"
    svc._last_tick_ts[("coindcx", norm)] = now
    svc._latest_price[("coindcx", norm)] = 50000.0
    svc._latest_funding_ann[("coindcx", norm)] = 0.01
    svc._latest_basis_bps[("coindcx", norm)] = 1.0
    svc._latest_spread_bps[("coindcx", norm)] = 2.0
    svc._latest_depth_notional[("coindcx", norm)] = 100000.0

    # 1. Adverse news on SOL
    sol_news = NewsEvent(
        id="NEWS-001",
        ts=now_ms,
        src="binance_announcements",
        domain="binance.com",
        tier="T1",
        impact="structural_adverse",
        pol=-0.8,
        vel_10m=5,
        asset="SOL",
        ttl_min=60,
    )
    await svc.on_news_msg(encode(sol_news))

    # Evaluating BTC candidate -> should NOT be blocked by SOL news
    ctx_btc = svc._build_context(base_candidate)
    assert ctx_btc.has_structural_adverse_news is False
    assert ctx_btc.is_macro_blackout is False

    # Evaluating SOL candidate -> MUST be blocked
    sol_cand = Candidate(
        sig_id="SOL-TEST-001",
        ts=now_ms,
        venue="coindcx",
        pair="SOL/USDT:USDT",
        dir="LONG",
        strat="S1-BASIS",
        ver="2.0",
        entry_lo=150.0,
        entry_hi=151.0,
        sl=145.0,
        tp=[160.0, 165.0, 0.0],
        tp_pct=[0.7, 0.3, 0.0],
        risk_pct=0.01,
        notional_inr=5000.0,
        conf_raw=0.88,
        sub_scores=SubScores(setup=0.90, align=0.88, regime=0.85, rail=0.85, news=0.85),
        ttl_s=300,
        max_hold_h=24,
        reason="SOL Test",
        is_futures=True,
    )
    svc._last_tick_ts[("coindcx", "sol_usdt")] = now
    svc._latest_price[("coindcx", "sol_usdt")] = 150.0
    svc._latest_funding_ann[("coindcx", "sol_usdt")] = 0.01
    svc._latest_basis_bps[("coindcx", "sol_usdt")] = 1.0
    svc._latest_spread_bps[("coindcx", "sol_usdt")] = 2.0
    svc._latest_depth_notional[("coindcx", "sol_usdt")] = 100000.0

    ctx_sol = svc._build_context(sol_cand)
    assert ctx_sol.has_structural_adverse_news is True

    # 2. Macro event with macro_blackout impact -> triggers blackout for ALL assets
    macro_news = NewsEvent(
        id="NEWS-002",
        ts=now_ms,
        src="reuters",
        domain="reuters.com",
        tier="T1",
        impact="macro_blackout",
        pol=0.0,
        vel_10m=12,
        asset="GLOBAL",
        ttl_min=60,
    )
    await svc.on_news_msg(encode(macro_news))
    ctx_macro_btc = svc._build_context(base_candidate)
    assert ctx_macro_btc.is_macro_blackout is True


@pytest.mark.asyncio
async def test_p1_16_killswitch_sqlite_persistence_and_replay(tmp_path):
    """P1-16: Killswitch state persists to SQLite and reloads on startup, and NATS deliver_policy=last replays."""
    db_file = tmp_path / "edge_killswitch.db"
    cfg = load_config()
    bus = AsyncNatsBus(env="test")
    await bus.connect()

    engine = VetoEngine(cfg)
    ledger = AsyncMock(spec=VetoLedger)
    ledger.db_path = str(db_file)
    svc1 = VetoService(engine, ledger, bus)

    # Trigger HALT killswitch message
    kill_msg = Kill(state=True, reason="Emergency market halt", actor="human", ts=int(time.time() * 1000))
    await svc1.on_killswitch_msg(encode(kill_msg))
    assert svc1._kill_switch_active is True
    assert svc1.paused is True

    # Verify SQLite config table has killswitch = '1'
    with sqlite3.connect(str(db_file)) as conn:
        cur = conn.execute("SELECT v FROM config WHERE k = 'killswitch';")
        row = cur.fetchone()
        assert row is not None
        assert row[0] == "1"

    # Simulate new VetoService startup reading persisted SQLite state
    svc2 = VetoService(engine, ledger, bus)
    assert svc2._kill_switch_active is False
    await svc2.load_killswitch_state()
    assert svc2._kill_switch_active is True
    assert svc2.paused is True

    # Test in-memory NATS deliver_policy="last" replay
    replayed_msgs = []

    async def _on_kill(data: bytes):
        replayed_msgs.append(data)

    await bus.publish("edge.cmd.killswitch", kill_msg)
    await bus.subscribe("edge.cmd.killswitch", _on_kill, deliver_policy="last")
    await asyncio.sleep(0.05)
    assert len(replayed_msgs) >= 1
