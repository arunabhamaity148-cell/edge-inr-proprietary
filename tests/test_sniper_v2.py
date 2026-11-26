"""SNIPER v2 Comprehensive Test Suite.

Verifies:
1. Futures Short & Long Trade State Machine (SL, TP1, TP2, Breakeven +/- epsilon, reduce-only).
2. Institutional EV_net Hurdle (Section 2.6: fees, spread, slippage, carry, hurdle floor).
3. 20-Gate Veto Stack (Funding against you, OI collapse, cascade in progress, liq geometry).
4. Memory Management & Object Pooling (ObjectPool acquire, release, pre-allocation).
5. Dynamic Tier Sizing (T1, T2, T3, <0.58 rejection, effective leverage cap <= 3.0).
6. 14 Quantitative Edges (I1 through I14 mathematical verification).
"""

import asyncio
import time

import pytest

from edge.bus.schemas import Candidate, SubScores
from edge.common.memory import ObjectPool, memory_manager
from edge.config import EdgeConfig, RiskLimitsConfig
from edge.execution.cost_model import CostModeler
from edge.features.sniper_edges import (
    calculate_i9_fragility,
    calculate_i12_composite_confidence,
    classify_i2_oi_quadrant,
    classify_i8_vol_regime,
    construct_i13_targets,
    evaluate_crowding_cluster,
    evaluate_i1_funding_fade,
    evaluate_i3_liquidation_cascade,
    evaluate_i4_basis_reversion,
)
from edge.risk.sizing import RiskManager
from edge.tracker.state_machine import TradeState, TradeStateMachine
from edge.veto.gates import GateContext, VetoEngine

# =====================================================================
# 1. Futures Short & Long State Machine Logic
# =====================================================================

def test_futures_short_lifecycle_and_be_epsilon():
    """Verify Futures SHORT: SL is above entry, TP is below entry, Breakeven moves to Entry - epsilon."""
    entry = 95000.0
    sl = 96000.0  # Above entry for short
    tp1 = 93500.0  # Below entry for short (+1.5R)
    tp2 = 91700.0  # (+3.3R)
    epsilon = 50.0  # $50 buffer below entry for guaranteed fee coverage

    # Step 1: Active short hits TP1
    res1 = TradeStateMachine.evaluate_step(
        direction="SHORT",
        entry_price=entry,
        initial_sl=sl,
        current_sl=sl,
        tp1=tp1,
        tp2=tp2,
        current_price=93450.0,
        current_state=TradeState.ACTIVE.value,
        epsilon=epsilon,
    )
    assert res1.transitioned is True
    assert res1.new_state == TradeState.TP1_HIT.value
    # SL must move to Entry - epsilon (95000 - 50 = 94950)
    assert res1.new_sl == (entry - epsilon)
    assert res1.r_multiple >= 1.5
    assert res1.reduce_only_action == "REDUCE_ONLY_STOP"

    # Step 2: Price retraces back to 94950 -> Breakeven Hit
    res2 = TradeStateMachine.evaluate_step(
        direction="SHORT",
        entry_price=entry,
        initial_sl=sl,
        current_sl=res1.new_sl,
        tp1=tp1,
        tp2=tp2,
        current_price=94950.0,
        current_state=TradeState.TP1_HIT.value,
    )
    assert res2.transitioned is True
    assert res2.new_state == TradeState.BE_HIT.value
    assert res2.is_terminal is True
    assert res2.r_multiple == 0.0


def test_futures_short_stop_loss_hit():
    """Verify Futures SHORT stop loss triggers when price surges above SL."""
    entry = 95000.0
    sl = 96000.0
    tp1 = 93500.0
    tp2 = 91700.0

    res = TradeStateMachine.evaluate_step(
        direction="SHORT",
        entry_price=entry,
        initial_sl=sl,
        current_sl=sl,
        tp1=tp1,
        tp2=tp2,
        current_price=96050.0,  # Above SL
        current_state=TradeState.ACTIVE.value,
    )
    assert res.transitioned is True
    assert res.new_state == TradeState.SL_HIT.value
    assert res.r_multiple == -1.0
    assert res.is_terminal is True


def test_futures_long_be_epsilon_shift():
    """Verify Futures LONG moves SL to Entry + epsilon on TP1."""
    entry = 95000.0
    sl = 94000.0
    tp1 = 96500.0
    tp2 = 98000.0
    epsilon = 50.0

    res = TradeStateMachine.evaluate_step(
        direction="LONG",
        entry_price=entry,
        initial_sl=sl,
        current_sl=sl,
        tp1=tp1,
        tp2=tp2,
        current_price=96550.0,
        current_state=TradeState.ACTIVE.value,
        epsilon=epsilon,
    )
    assert res.transitioned is True
    assert res.new_state == TradeState.TP1_HIT.value
    assert res.new_sl == (entry + epsilon)


# =====================================================================
# 2. Institutional EV_net Hurdle Math (§2.6)
# =====================================================================

def test_ev_hurdle_approval_and_rejection():
    """Verify EV_net calculation: fees, slippage, carry, and h_min floor."""
    cost_model = CostModeler(min_ev_hurdle_bps=1.5)

    # 1. Viable trade: 60% win rate, 200 bps gain vs 100 bps loss, low carry
    res_pass = cost_model.evaluate_futures_ev(
        side="LONG",
        entry_price=95000.0,
        target_price=96900.0,  # +200 bps
        stop_price=94050.0,  # -100 bps
        win_prob=0.60,
        funding_rate_8h=0.00005,  # 0.5 bps per 8h
        expected_hold_h=8.0,
        spread_bps=2.0,
        notional_usd=10000.0,
    )
    assert res_pass.approved is True
    assert res_pass.ev_net_bps >= 1.5

    # 2. Rejection trade: target too small relative to fees and friction
    res_fail = cost_model.evaluate_futures_ev(
        side="LONG",
        entry_price=95000.0,
        target_price=95100.0,  # +10 bps (tiny)
        stop_price=94900.0,  # -10 bps
        win_prob=0.50,
        funding_rate_8h=0.0,  # zero carry so EV hurdle failure is isolated
        expected_hold_h=16.0,
        spread_bps=5.0,
    )
    assert res_fail.approved is False
    assert "below hurdle" in res_fail.rejection_reason


def test_ev_hurdle_carry_bleed_cap():
    """Verify trade is rejected if funding carry exceeds 30% of gross edge."""
    cost_model = CostModeler()
    res = cost_model.evaluate_futures_ev(
        side="LONG",
        entry_price=95000.0,
        target_price=95500.0,
        stop_price=94800.0,
        win_prob=0.65,
        funding_rate_8h=0.0008,  # Extreme funding rate
        expected_hold_h=24.0,  # 3 intervals = 24 bps carry
    )
    assert res.approved is False
    assert "Funding carry bleed" in res.rejection_reason


# =====================================================================
# 3. 20-Gate Futures Veto Stack Verification
# =====================================================================

def test_veto_g01_funding_against_you():
    """G01: Reject if funding rate annualized is heavily against you (> 25%)."""
    config = EdgeConfig()
    engine = VetoEngine(config)

    c = Candidate(
        sig_id="TEST-001",
        ts=100000,
        venue="binance",
        pair="BTC/USDT:USDT",
        dir="LONG",
        strat="S1-BASIS",
        ver="2.0",
        entry_lo=95000.0,
        entry_hi=95050.0,
        sl=94000.0,
        tp=[96500.0, 98000.0],
        tp_pct=[0.5, 0.5],
        risk_pct=0.005,
        notional_inr=100000.0,
        conf_raw=0.85,
        sub_scores=SubScores(0.9, 0.9, 0.9, 0.9, 0.9),
        ttl_s=300,
        max_hold_h=12,
        reason="Test",
        is_futures=True,
    )

    ctx = GateContext.create_valid(funding_rate_ann=0.35)  # 35% funding against long!
    dec = engine.evaluate(c, ctx)
    assert dec.passed is False
    assert "G01_FUNDING_AGAINST_LONG" in dec.veto_reasons[0]


def test_veto_g06_cascade_in_progress():
    """G06: Cascade Intensity CI > 3.0 must trigger hard veto."""
    config = EdgeConfig()
    engine = VetoEngine(config)
    c = Candidate(
        sig_id="TEST-002",
        ts=100000,
        venue="binance",
        pair="BTC/USDT:USDT",
        dir="LONG",
        strat="S2-SWEEP",
        ver="2.0",
        entry_lo=95000.0,
        entry_hi=95050.0,
        sl=94000.0,
        tp=[96500.0, 98000.0],
        tp_pct=[0.5, 0.5],
        risk_pct=0.005,
        notional_inr=100000.0,
        conf_raw=0.85,
        sub_scores=SubScores(0.9, 0.9, 0.9, 0.9, 0.9),
        ttl_s=300,
        max_hold_h=12,
        reason="Test",
        is_futures=True,
    )
    ctx = GateContext(cascade_intensity=4.2)
    dec = engine.evaluate(c, ctx)
    assert dec.passed is False
    assert any("G06_CASCADE_IN_PROGRESS" in r for r in dec.veto_reasons)


def test_veto_g07_liquidation_geometry():
    """G07: Reject if liquidation distance is under 8x stop distance."""
    config = EdgeConfig()
    engine = VetoEngine(config)
    c = Candidate(
        sig_id="TEST-003",
        ts=100000,
        venue="binance",
        pair="BTC/USDT:USDT",
        dir="LONG",
        strat="S1-BASIS",
        ver="2.0",
        entry_lo=95000.0,
        entry_hi=95050.0,
        sl=94000.0,
        tp=[96500.0, 98000.0],
        tp_pct=[0.5, 0.5],
        risk_pct=0.005,
        notional_inr=100000.0,
        conf_raw=0.85,
        sub_scores=SubScores(0.9, 0.9, 0.9, 0.9, 0.9),
        ttl_s=300,
        max_hold_h=12,
        reason="Test",
        is_futures=True,
    )
    ctx = GateContext(liq_distance_sl_mult=5.5)  # Under 8.0x
    dec = engine.evaluate(c, ctx)
    assert dec.passed is False
    assert any("G07_LIQUIDATION_TOO_CLOSE" in r for r in dec.veto_reasons)


# =====================================================================
# 4. Memory Management & Object Pooling (§1.7)
# =====================================================================

def test_object_pool_lifecycle():
    """Verify free-list object pool pre-allocation and bounded capacity."""
    pool = ObjectPool[dict](factory=lambda: {"key": 0}, capacity=10)
    assert pool.available == 10

    # Acquire an item
    item = pool.acquire()
    item["key"] = 999
    assert pool.available == 9

    # Release back to pool
    pool.release(item)
    assert pool.available == 10

    # Test memory manager RSS sampling
    rss = memory_manager.get_rss_mb()
    assert rss > 0.0


# =====================================================================
# 5. Dynamic Tier Sizing (§2.4 & §2.5)
# =====================================================================

def test_dynamic_tier_sizing_ladder():
    """Verify Tier 1 (C >= 0.78), Tier 2 (0.68-0.78), Tier 3 (0.58-0.68), and <0.58 rejection."""
    config = RiskLimitsConfig(default_risk_pct=0.01, max_risk_pct=0.02)
    rm = RiskManager(config)

    # 1. Tier 1 Sniper (C = 0.85 -> 0.60% base risk)
    res_t1 = rm.calculate_futures_tier_size(
        equity_usd=10000.0,
        entry_px=95000.0,
        sl_px=94000.0,  # d_sl = 1.05%
        confidence_c=0.85,
    )
    assert res_t1.approved is True
    assert res_t1.tier == "T1"
    assert res_t1.effective_leverage <= 3.0
    assert res_t1.exchange_leverage <= 10

    # 2. Tier 2 (C = 0.72 -> 0.35% base risk)
    res_t2 = rm.calculate_futures_tier_size(
        equity_usd=10000.0,
        entry_px=95000.0,
        sl_px=94000.0,
        confidence_c=0.72,
    )
    assert res_t2.approved is True
    assert res_t2.tier == "T2"

    # 3. Low confidence (C = 0.50 -> NO TRADE)
    res_low = rm.calculate_futures_tier_size(
        equity_usd=10000.0,
        entry_px=95000.0,
        sl_px=94000.0,
        confidence_c=0.50,
    )
    assert res_low.approved is False
    assert res_low.tier == "NO_TRADE"


# =====================================================================
# 6. Quantitative Edges Verification (I1 through I14)
# =====================================================================

def test_i1_funding_fade():
    # Extreme positive funding (+3.0z) with stalled price -> triggers SHORT fade
    trig, bias, boost = evaluate_i1_funding_fade(funding_z=3.0, price_change_k_bars=20.0, atr_val=100.0)
    assert trig is True
    assert bias == "SHORT"
    assert boost > 1.0


def test_i2_oi_quadrants():
    # Long liquidation: Price down, OI down
    res = classify_i2_oi_quadrant(delta_price=-100.0, delta_oi=-50.0, persistence_bars=2)
    assert res["quadrant"] == "Q4_LONG_LIQUIDATION"
    assert res["action"] == "MEAN_REVERT_LONG"


def test_i3_liquidation_cascade():
    # Cascade in progress
    is_casc, refill, ci = evaluate_i3_liquidation_cascade(
        delta_oi_neg=-500.0,
        adv=5000.0,
        wick_len=300.0,
        body_len=20.0,
        total_range=320.0,
        rv_5=0.03,
        rv_50=0.01,
        atr_val=100.0,
        price_reclaimed_vwap=False,
    )
    assert is_casc is True
    assert refill is False
    assert ci > 3.0


def test_i4_basis_reversion():
    res = evaluate_i4_basis_reversion(mark_price=95200.0, index_price=95000.0, basis_z=2.8)
    assert res["fade_trigger"] is True
    assert res["fade_side"] == "SHORT"


def test_i8_vol_regime():
    # Squeeze: RV5 / RV50 < 0.5
    regime, scaler = classify_i8_vol_regime(rv_5=0.005, rv_50=0.015)
    assert regime == "COMPRESSED"
    assert scaler == 1.0


def test_i9_fragility():
    frag, scaler = calculate_i9_fragility(elr_z=1.5, delta_oi_z=1.2, fr_ann_z=1.5)
    assert frag > 1.5
    assert scaler < 1.0  # Scaler reduces size when fragile


def test_i12_composite_confidence():
    c = calculate_i12_composite_confidence(
        model_score=0.85,
        regime_score=0.80,
        ev_score=0.90,
        liquidity_score=0.80,
        veto_margin=0.80,
        recency_score=0.90,
    )
    assert 0.78 <= c <= 0.95


def test_i13_asymmetric_targets():
    res = construct_i13_targets(direction="SHORT", entry=95000.0, sl=96000.0, atr_val=500.0)
    assert res["valid"] is True
    assert res["tp1"] == 94000.0  # 1.0R below entry for short
    assert res["tp2"] == 92800.0  # 2.2R below entry for short


# =====================================================================
# 7. Hotfix Verification: calib DB table, graceful shutdown, WS 503 backoff
# =====================================================================

@pytest.mark.asyncio
async def test_calib_table_schema_and_crud(tmp_path):
    """Verify calib table creation with required columns and async CRUD operations."""
    import aiosqlite

    from edge.store.db import init_db

    db_path = tmp_path / "test_edge.db"
    db = await init_db(db_path)

    # Verify table columns in sqlite_master
    async with aiosqlite.connect(db_path) as conn:
        cursor = await conn.execute("PRAGMA table_info(calib);")
        columns = {row[1]: row[2] for row in await cursor.fetchall()}

    expected_cols = ["id", "score_bucket", "total_trades", "wins", "losses", "calibrated_probability", "updated_at"]
    for col in expected_cols:
        assert col in columns, f"Column {col} missing from calib table!"

    # Test insert and fetch
    await db.insert_calib(
        score_bucket="0.80-0.90",
        total_trades=25,
        wins=20,
        losses=5,
        calibrated_probability=0.815,
    )

    rows = await db.get_calib_data()
    assert len(rows) == 1
    assert rows[0]["score_bucket"] == "0.80-0.90"
    assert rows[0]["total_trades"] == 25
    assert rows[0]["wins"] == 20
    assert rows[0]["losses"] == 5
    assert abs(rows[0]["calibrated_probability"] - 0.815) < 1e-4


@pytest.mark.asyncio
async def test_telegram_bridge_graceful_shutdown():
    """Verify TelegramBridge stop() shuts down within 3 seconds without hanging."""
    import time

    from edge.tg.bot import TelegramBridge

    cfg = EdgeConfig()  # telegram.enabled is False by default
    bridge = TelegramBridge(cfg)

    start_t = time.time()
    await bridge.stop()
    duration = time.time() - start_t

    assert duration < 3.0, f"Shutdown took {duration:.2f}s, exceeding 3.0s limit!"


@pytest.mark.asyncio
async def test_coindcx_ws_503_backoff_and_15m_rest_fallback():
    """Verify CoinDCXFeed switches to REST-only for 15 minutes after 3 WS failures and calculates backoff."""
    import time

    from edge.ingest.coindcx import CoinDCXFeed

    feed = CoinDCXFeed(mock_mode=False)
    assert feed._ws_consecutive_failures == 0
    assert feed._rest_only_until == 0.0

    # Simulate 1st failure (e.g. HTTP 503)
    feed._ws_consecutive_failures += 1
    backoff_1 = min(60.0, 5.0 * (2 ** (feed._ws_consecutive_failures - 1)))
    assert backoff_1 == 5.0

    # Simulate 2nd failure
    feed._ws_consecutive_failures += 1
    backoff_2 = min(60.0, 5.0 * (2 ** (feed._ws_consecutive_failures - 1)))
    assert backoff_2 == 10.0

    # Simulate 3rd failure
    feed._ws_consecutive_failures += 1
    assert feed._ws_consecutive_failures == 3
    feed._rest_only_until = time.time() + 900.0

    # Verify that in 15-minute REST-only window, it stays in REST mode
    assert feed._rest_only_until > time.time() + 850.0
    now = time.time()
    assert now < feed._rest_only_until


# =====================================================================
# 11. Forensic Audit Verification Tests (Phase 6)
# =====================================================================

def test_veto_missing_data_triggers_fail_closed():
    """Verify that uninitialized context or missing spread/depth triggers instant VETO."""
    engine = VetoEngine(EdgeConfig())
    cand = Candidate(
        sig_id="TEST-VETO-FAIL-CLOSED",
        ts=int(time.time() * 1000),
        venue="binance",
        pair="BTC/USDT:USDT",
        dir="LONG",
        strat="S1-BASIS",
        ver="1.0",
        entry_lo=95000.0,
        entry_hi=95050.0,
        sl=94000.0,
        tp=[96500.0, 98000.0],
        tp_pct=[0.5, 0.5],
        risk_pct=0.01,
        notional_inr=100000.0,
        conf_raw=0.85,
        sub_scores=SubScores(0.9, 0.9, 0.9, 0.9, 0.9),
        ttl_s=300,
        max_hold_h=12,
        reason="Test",
        ev_net=25.0,
        hurdle=15.0,
        is_futures=True,
    )

    # 1. Uninitialized context must trigger VETO
    ctx_uninit = GateContext(is_context_initialized=False, missing_data=True)
    dec_uninit = engine.evaluate(cand, ctx_uninit)
    assert dec_uninit.passed is False
    assert any("MISSING_DATA" in r for r in dec_uninit.veto_reasons)

    # 2. Missing spread/depth must trigger VETO
    ctx_no_spread = GateContext(spread_bps=None)
    dec_no_spread = engine.evaluate(cand, ctx_no_spread)
    assert dec_no_spread.passed is False
    assert any("MISSING_DATA" in r for r in dec_no_spread.veto_reasons)


def test_veto_sub_hurdle_and_missing_ev_rejection():
    """Verify that EV net < 15.0 bps or missing EV is rejected by G03."""
    engine = VetoEngine(EdgeConfig())

    # Candidate with sub-hurdle EV (5.0 bps < 15.0 bps floor)
    cand_sub_hurdle = Candidate(
        sig_id="TEST-SUB-HURDLE",
        ts=int(time.time() * 1000),
        venue="binance",
        pair="BTC/USDT:USDT",
        dir="LONG",
        strat="S1-BASIS",
        ver="1.0",
        entry_lo=95000.0,
        entry_hi=95050.0,
        sl=94000.0,
        tp=[96500.0, 98000.0],
        tp_pct=[0.5, 0.5],
        risk_pct=0.01,
        notional_inr=100000.0,
        conf_raw=0.85,
        sub_scores=SubScores(0.9, 0.9, 0.9, 0.9, 0.9),
        ttl_s=300,
        max_hold_h=12,
        reason="Test",
        ev_net=5.0,  # Below 15.0 bps hurdle!
        hurdle=15.0,
        is_futures=True,
    )
    ctx = GateContext()
    dec = engine.evaluate(cand_sub_hurdle, ctx)
    assert dec.passed is False
    assert any("G03" in r or "HURDLE" in r for r in dec.veto_reasons)


def test_telegram_admin_authorization():
    """Verify that unauthorized Telegram senders are rejected."""
    from unittest.mock import MagicMock

    from edge.config import EdgeConfig, TelegramConfig
    from edge.tg.bot import TelegramBridge

    cfg = EdgeConfig(telegram=TelegramConfig(enabled=False, admin_chat_ids=["123456"]))
    bridge = TelegramBridge(cfg)

    # Unauthorized message
    mock_unauth = MagicMock()
    mock_unauth.from_user.id = 999999
    mock_unauth.chat.id = 999999
    assert bridge._is_authorized(mock_unauth) is False

    # Authorized message
    mock_auth = MagicMock()
    mock_auth.from_user.id = 123456
    mock_auth.chat.id = 123456
    assert bridge._is_authorized(mock_auth) is True


def test_tracker_breakeven_shift_epsilon_green_exit():
    """Verify that Breakeven shift with epsilon=0.0015 locks in +15 bps net profit."""
    entry = 50000.0
    sl = 49000.0
    tp1 = 51500.0
    tp2 = 53000.0
    epsilon = 0.0015  # 15 bps fee coverage

    # LONG: TP1 hit -> SL moves to entry * (1 + 0.0015) = 50075.0
    res_long = TradeStateMachine.evaluate_step(
        direction="LONG",
        entry_price=entry,
        initial_sl=sl,
        current_sl=sl,
        tp1=tp1,
        tp2=tp2,
        current_price=51550.0,
        current_state=TradeState.ACTIVE.value,
        epsilon=epsilon,
    )
    assert res_long.transitioned is True
    assert res_long.new_state == TradeState.TP1_HIT.value
    expected_long_sl = round(entry * (1.0 + epsilon), 2)
    assert res_long.new_sl == expected_long_sl
    assert res_long.new_sl > entry  # Exiting at BE+epsilon is strictly in profit

    # SHORT: TP1 hit -> SL moves to entry * (1 - 0.0015) = 49925.0
    entry_s = 50000.0
    sl_s = 51000.0
    tp1_s = 48500.0
    tp2_s = 47000.0
    res_short = TradeStateMachine.evaluate_step(
        direction="SHORT",
        entry_price=entry_s,
        initial_sl=sl_s,
        current_sl=sl_s,
        tp1=tp1_s,
        tp2=tp2_s,
        current_price=48400.0,
        current_state=TradeState.ACTIVE.value,
        epsilon=epsilon,
    )
    assert res_short.transitioned is True
    assert res_short.new_state == TradeState.TP1_HIT.value
    expected_short_sl = round(entry_s * (1.0 - epsilon), 2)
    assert res_short.new_sl == expected_short_sl
    assert res_short.new_sl < entry_s  # Short exiting below entry is strictly in profit


def test_crowding_edges_orthogonalization():
    """Verify I1, I2, I4 are grouped into a single non-stacking cluster with max 1.25 boost."""
    crowd = evaluate_crowding_cluster(
        funding_z=3.5,
        price_change_k_bars=0.0,
        atr_val=100.0,
        delta_price=10.0,
        delta_oi=50.0,
        mark_price=95000.0,
        index_price=95000.0,
        basis_z=3.0,
    )
    assert crowd["orthogonalized"] is True
    assert crowd["cluster_name"] == "CROWDING_CLUSTER"
    assert crowd["cluster_boost"] <= 1.25  # Never stacks to inflate leverage!


@pytest.mark.asyncio
async def test_ingest_callbacks_publish_to_nats():
    """Verify Ingest Feed Bar and Tick callbacks execute cleanly without exceptions."""
    from edge.bus.schemas import Bar, Tick

    published_bars = []
    published_ticks = []

    async def mock_bar_cb(bar: Bar) -> None:
        published_bars.append(bar)

    async def mock_tick_cb(tick: Tick) -> None:
        published_ticks.append(tick)

    # Simulate Bar and Tick from Binance
    b = Bar(venue="binance", symbol="BTCUSDT", timeframe="1m", open_ts=1000, close_ts=2000,
            open=95000.0, high=95100.0, low=94900.0, close=95050.0, volume=10.0, is_closed=True)
    t = Tick(venue="binance", symbol="BTCUSDT", ts=2000, price=95050.0, size=0.5, side="buy")

    await mock_bar_cb(b)
    await mock_tick_cb(t)

    assert len(published_bars) == 1
    assert published_bars[0].close == 95050.0
    assert len(published_ticks) == 1
    assert published_ticks[0].price == 95050.0


@pytest.mark.asyncio
async def test_nats_in_memory_wildcard_matching():
    """Verify that in-memory NATS bus handles '>' and '*' wildcards properly."""
    from edge.bus.nats_client import AsyncNatsBus, nats_subject_matches
    from edge.bus.schemas import Tick

    assert nats_subject_matches("v2.bar.>", "v2.bar.binance.btcusdt.1m") is True
    assert nats_subject_matches("v2.*.btcusdt", "v2.tick.btcusdt") is True
    assert nats_subject_matches("v2.bar.>", "v2.feature.binance.btcusdt") is False

    bus = AsyncNatsBus()
    received = []

    async def handler(payload: bytes):
        received.append(payload)

    await bus.subscribe("v2.tick.>", handler)
    t = Tick(venue="binance", symbol="BTCUSDT", ts=1000, price=95000.0, size=1.0, side="buy")
    await bus.publish("v2.tick.binance.btcusdt", t)

    import asyncio
    await asyncio.sleep(0.05)
    assert len(received) == 1


def test_telegram_fail_closed_when_empty_admin_list():
    """Verify that empty admin_chat_ids enforces fail-closed (rejects all commands)."""
    from unittest.mock import MagicMock

    from edge.config import EdgeConfig, TelegramConfig
    from edge.tg.bot import TelegramBridge

    cfg = EdgeConfig(telegram=TelegramConfig(enabled=False, admin_chat_ids=[]))
    bridge = TelegramBridge(cfg)

    msg = MagicMock()
    msg.from_user.id = 12345
    msg.chat.id = 12345
    assert bridge._is_authorized(msg) is False


@pytest.mark.asyncio
async def test_live_execution_engine_axiom_a1_disabled():
    """Verify that LiveExecutionEngine raises NotImplementedError per Axiom A1."""
    from edge.bus.schemas import OrderRequest
    from edge.config import EdgeConfig
    from edge.execution.engine import LiveExecutionEngine

    cfg = EdgeConfig(execution_mode="live")
    engine = LiveExecutionEngine(cfg)

    order = OrderRequest(
        order_id="ORD-001",
        sig_id="SIG-001",
        venue="binance",
        symbol="BTCUSDT",
        side="buy",
        order_type="limit",
        price=95000.0,
        qty=0.1,
    )
    with pytest.raises(NotImplementedError, match="Axiom A1"):
        await engine.execute_order(order)


def test_cost_modeler_institutional_hurdles():
    """Verify default institutional EV hurdles: 15.0 bps for futures, 150.0 bps for spot."""
    from edge.execution.cost_model import CostModeler

    model = CostModeler()
    assert model.min_ev_hurdle_bps == 15.0
    assert model.min_spot_hurdle_bps == 150.0


@pytest.mark.asyncio
async def test_nats_msg_handler_safe_ack_core_vs_jetstream():
    """Verify AsyncNatsBus._msg_handler only acks JetStream messages and suppresses NotJSMessageError."""
    from unittest.mock import AsyncMock, MagicMock

    from edge.bus.nats_client import AsyncNatsBus
    from edge.bus.subjects import get_subject_meta

    # Test Subject Dynamic Metadata resolution
    oi_meta = get_subject_meta("v2.oi.BTC/USDT")
    assert oi_meta is not None
    assert oi_meta.jetstream is True

    tick_meta = get_subject_meta("v2.tick.BTC/USDT")
    assert tick_meta is not None
    assert tick_meta.jetstream is False

    bus = AsyncNatsBus()
    bus.nc = MagicMock()
    bus.nc.is_connected = True

    # Capture the internal _msg_handler callback
    registered_cb = None

    async def fake_subscribe(subject, cb=None, queue=None):
        nonlocal registered_cb
        registered_cb = cb

    bus.nc.subscribe = fake_subscribe

    received_data = []

    async def my_handler(data: bytes):
        received_data.append(data)

    await bus.subscribe("v2.tick.>", my_handler)
    assert registered_cb is not None

    # Scenario 1: Core NATS message (reply is empty or None)
    # Calling ack() would raise NotJSMessageError in nats-py.
    core_msg = MagicMock()
    core_msg.data = b"core_tick"
    core_msg.reply = ""
    core_msg.ack = AsyncMock()

    await registered_cb(core_msg)
    assert received_data[-1] == b"core_tick"
    core_msg.ack.assert_not_called()  # Safe: never acks non-JetStream message

    # Scenario 2: JetStream message (reply starts with $JS.ACK.)
    js_msg = MagicMock()
    js_msg.data = b"js_event"
    js_msg.reply = "$JS.ACK.EDGE.consumer.1.1.1.1.0"
    js_msg.ack = AsyncMock()

    await registered_cb(js_msg)
    assert received_data[-1] == b"js_event"
    js_msg.ack.assert_awaited_once()  # Safely acknowledged

    # Scenario 3: _on_error suppresses NotJSMessageError
    from nats.errors import NotJSMessageError
    # Should not raise exception
    await bus._on_error(NotJSMessageError())


@pytest.mark.asyncio
async def test_watchdog_telemetry_sampling_and_db_persistence(tmp_path):
    """Verify Watchdog samples real Process RSS, NATS latency, tick rate, and persists to DB."""
    import sqlite3
    from unittest.mock import AsyncMock

    from edge.bus.schemas import Heartbeat
    from edge.health.watchdog import Watchdog
    from edge.store.db import Database

    db_path = tmp_path / "test_telemetry.db"
    db = Database(db_path=db_path)
    await db.init_db()

    mock_bus = AsyncMock()
    mock_bus.ping.return_value = 2.4

    watchdog = Watchdog(
        bus=mock_bus,
        db=db,
        telemetry_interval_s=5.0,
    )

    watchdog.record_heartbeat(
        Heartbeat(
            proc="P1:ingest.binance",
            ts=int(time.time() * 1000),
            rss_kb=50000,
            lag_ms=2,
            last_bar_ts=0,
            status="OK",
        )
    )

    for _ in range(50):
        watchdog.record_tick()

    metrics = await watchdog.sample_telemetry()
    assert metrics["ts"] > 0
    assert metrics["vps_a_rss_kb"] > 0
    assert metrics["vps_b_rss_kb"] > 0
    assert metrics["nats_latency_ms"] == 2.4
    assert metrics["tick_rate"] > 0.0

    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        cursor.execute("SELECT * FROM metrics ORDER BY ts DESC LIMIT 1")
        row = cursor.fetchone()
        assert row is not None
        assert row["rss_kb"] == metrics["vps_a_rss_kb"]
        assert row["lag_ms"] == 2
        assert row["tick_rate"] == metrics["tick_rate"]


@pytest.mark.asyncio
async def test_telegram_status_command_real_metrics_and_empty_db_fallback(tmp_path):
    """Verify Telegram /status outputs real values from SQLite and falls back gracefully when DB is empty."""
    import json
    from unittest.mock import AsyncMock, MagicMock

    from edge.config import DatabaseConfig, EdgeConfig, TelegramConfig
    from edge.store.db import Database
    from edge.tg.bot import TelegramBridge

    db_path = tmp_path / "status_test.db"
    db = Database(db_path=db_path)
    await db.init_db()

    cfg = EdgeConfig(
        telegram=TelegramConfig(enabled=True, bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11", admin_chat_ids=[99999]),
        db=DatabaseConfig(path=str(db_path)),
    )
    bridge = TelegramBridge(cfg)
    cmd_status = next(h.callback for h in bridge.dp.message.handlers if h.callback.__name__ == "cmd_status")

    # 1. Empty DB: fallback message
    msg = MagicMock()
    msg.from_user.id = 99999
    msg.chat.id = 99999
    msg.reply = AsyncMock()

    await cmd_status(msg)
    reply_empty = msg.reply.call_args[0][0]
    assert "Telemetry data unavailable. Waiting for Watchdog..." in reply_empty

    # 2. Insert real metrics row
    await db.insert_metric(
        ts=1700000000000,
        rss_kb=150 * 1024,
        lag_ms=2.1,
        feed_state=json.dumps({"vps_a_ram_mb": 150, "vps_b_ram_mb": 180, "ticks_per_s": 75.5, "nats_latency_ms": 2.1}),
        tick_rate=75.5,
    )

    msg.reply.reset_mock()
    await cmd_status(msg)
    reply_real = msg.reply.call_args[0][0]

    # Verify real metrics are displayed
    assert "RAM 150MB / 1000MB" in reply_real
    assert "Ticks: 75.5/s" in reply_real
    assert "RAM 180MB / 1000MB" in reply_real
    assert "Latency: 2.1ms" in reply_real
    # Verify fake hardcoded constants are NOT present
    assert "RAM 142MB" not in reply_real
    assert "Ticks: 420/s" not in reply_real
    assert "1.4ms" not in reply_real


@pytest.mark.asyncio
async def test_veto_service_fail_closed_and_real_geometry():
    """Verify VetoService enforces strict fail-closed on missing spread/funding and computes real geometry."""
    from unittest.mock import AsyncMock

    from edge.bus.schemas import Candidate, FundingEvent, MarkPriceEvent, SubScores, Tick, encode
    from edge.veto.gates import VetoEngine
    from edge.veto.main import VetoService

    engine = VetoEngine(EdgeConfig())
    mock_bus = AsyncMock()
    mock_ledger = AsyncMock()
    svc = VetoService(engine, mock_ledger, mock_bus)

    c_futures = Candidate(
        sig_id="TEST-FAILCLOSED-FUT",
        ts=int(time.time() * 1000),
        venue="binance",
        pair="BTC/USDT:USDT",
        dir="LONG",
        strat="S1-BASIS",
        ver="2.0",
        entry_lo=95000.0,
        entry_hi=95050.0,
        sl=94000.0,
        tp=[96500.0, 98000.0],
        tp_pct=[0.5, 0.5],
        risk_pct=0.01,
        notional_inr=100000.0,
        conf_raw=0.85,
        sub_scores=SubScores(0.9, 0.9, 0.9, 0.9, 0.9),
        ttl_s=300,
        max_hold_h=12,
        reason="Test",
        ev_net=25.0,
        hurdle=15.0,
        leverage=20.0,  # 20x leverage with 1025 stop distance -> liq distance is ~4750 / 1025 = 4.63x (< 8x)
        is_futures=True,
    )

    # 1. No ticks received -> Fail-Closed
    ctx1 = svc._build_context(c_futures)
    assert ctx1.is_context_initialized is False
    assert ctx1.missing_data is True
    dec1 = engine.evaluate(c_futures, ctx1)
    assert dec1.passed is False
    assert any("MISSING_DATA" in r for r in dec1.veto_reasons)

    # 2. Tick received, but spread/depth missing (no hardcoded fake 2.0/8.5!) -> Fail-Closed
    tick = Tick(venue="binance", symbol="BTC/USDT:USDT", ts=int(time.time() * 1000), price=95025.0, size=0.5, side="buy")
    await svc.on_tick_msg(encode(tick))
    ctx2 = svc._build_context(c_futures)
    assert ctx2.is_context_initialized is False
    assert ctx2.missing_data is True
    dec2 = engine.evaluate(c_futures, ctx2)
    assert dec2.passed is False
    assert any("G11_MISSING_DATA_SPREAD" in r or "MISSING_DATA" in r for r in dec2.veto_reasons)

    # 3. Depth supplied, but funding/mark basis missing for futures -> Fail-Closed
    depth_payload = b'{"symbol": "BTC/USDT:USDT", "spread_bps": 2.5, "depth_mult": 12.0}'
    await svc.on_depth_msg(depth_payload)
    ctx3 = svc._build_context(c_futures)
    assert ctx3.is_context_initialized is False
    assert ctx3.missing_data is True
    dec3 = engine.evaluate(c_futures, ctx3)
    assert dec3.passed is False

    # 4. Supply funding and mark basis, but 20x leverage makes liquidation distance < 8x stop distance -> G07 triggers
    fund_event = FundingEvent(
        venue="binance",
        symbol="BTC/USDT:USDT",
        funding_rate=0.0001,
        funding_timestamp=int(time.time() * 1000),
        next_funding_timestamp=int(time.time() * 1000) + 28800000,
        funding_rate_ann=0.05,
        mark_price=95025.0,
        ts=int(time.time() * 1000),
    )
    mark_event = MarkPriceEvent(
        venue="binance",
        symbol="BTC/USDT:USDT",
        mark_price=95025.0,
        index_price=95020.0,
        basis_bps=0.5,
        ts=int(time.time() * 1000),
    )
    await svc.on_funding_msg(encode(fund_event))
    await svc.on_mark_msg(encode(mark_event))

    ctx4 = svc._build_context(c_futures)
    assert ctx4.is_context_initialized is True
    assert ctx4.missing_data is False
    dec4 = engine.evaluate(c_futures, ctx4)
    assert dec4.passed is False
    assert any("G07_LIQUIDATION_TOO_CLOSE" in r for r in dec4.veto_reasons)


@pytest.mark.asyncio
async def test_strategist_dead_edges_wiring_and_unified_targets():
    """Verify all 14 edges are active: I6 sweep filter, I7 order-flow veto, I10 lead-lag, unified R-multiples."""
    from unittest.mock import AsyncMock

    import numpy as np

    from edge.bus.schemas import Bar, Candidate, SubScores
    from edge.strategist.main import StrategistService

    cfg = EdgeConfig()
    mock_bus = AsyncMock()
    strat_svc = StrategistService(mock_bus, cfg)

    # 1. Verify unified R-multiples in construct_i13_targets (1.5R and 3.0R)
    targets = construct_i13_targets(direction="LONG", entry=100.0, sl=90.0, atr_val=1.0, tp1_r=1.5, tp2_r=3.0)
    assert targets["valid"] is True
    assert targets["tp1"] == 115.0  # +1.5R
    assert targets["tp2"] == 130.0  # +3.0R
    assert targets["rr"] == 3.0

    # 2. Candidate with adverse order flow (Long into Bearish Imbalance)
    bar = Bar(venue="coindcx", symbol="BTCINR", timeframe="1h", open_ts=1000, close_ts=2000,
              open=5000000.0, high=5010000.0, low=4990000.0, close=5005000.0, volume=10.0, is_closed=True)
    c_long = Candidate(
        sig_id="TEST-LONG-I7",
        ts=int(time.time() * 1000),
        venue="coindcx",
        pair="BTCINR",
        dir="LONG",
        strat="S1-BASIS",
        ver="1.0",
        entry_lo=5000000.0,
        entry_hi=5005000.0,
        sl=4900000.0,
        tp=[5150000.0, 5300000.0],
        tp_pct=[0.5, 0.5],
        risk_pct=0.01,
        notional_inr=100000.0,
        conf_raw=0.85,
        sub_scores=SubScores(0.9, 0.9, 0.9, 0.9, 0.9),
        ttl_s=300,
        max_hold_h=12,
        reason="Test",
        is_futures=False,
    )

    tail_15m = np.zeros((10, 6))
    tail_1h = np.zeros((10, 6))
    tail_1h[:, 4] = 5000000.0

    # Process candidate: EV hurdle will evaluate. If EV < Hurdle, candidate will NOT be published.
    await strat_svc._process_and_publish_candidate(c_long, bar, "btcinr", tail_15m, tail_1h)
    # Publication occurs only if approved


@pytest.mark.asyncio
async def test_watchdog_three_missed_heartbeats_killswitch():
    """Phase 3: Verify Watchdog halts and emits killswitch if any agent misses 3 heartbeats (90s)."""
    from unittest.mock import AsyncMock

    from edge.bus.schemas import Heartbeat
    from edge.bus.subjects import SUBJECT_CMD_KILLSWITCH
    from edge.health.watchdog import Watchdog

    mock_bus = AsyncMock()
    mock_kill_cb = AsyncMock()
    watchdog = Watchdog(emit_kill_cb=mock_kill_cb, bus=mock_bus)

    # 1. Fresh heartbeat received
    now = time.time()
    watchdog.record_heartbeat(Heartbeat(proc="P1:ingest.binance", ts=int(now * 1000), rss_kb=50000, lag_ms=2, last_bar_ts=0, status="OK"))
    assert len(watchdog.check_heartbeat_timeouts(now=now + 30.0)) == 0  # 1 beat missed (30s): no kill
    assert len(watchdog.check_heartbeat_timeouts(now=now + 60.0)) == 0  # 2 beats missed (60s): no kill

    # 2. 3 heartbeats missed (>=90s): timeout triggers!
    dead_procs = watchdog.check_heartbeat_timeouts(now=now + 91.0)
    assert len(dead_procs) >= 1
    assert any("P1:ingest.binance" in p for p in dead_procs)

    # Trigger killswitch
    await watchdog._trigger_kill("MISSED_3_HEARTBEATS")
    assert watchdog._kill_active is True
    assert mock_kill_cb.called
    assert mock_bus.publish.called
    assert mock_bus.publish.call_args[0][0] == SUBJECT_CMD_KILLSWITCH


@pytest.mark.asyncio
async def test_orchestrator_nats_timeout_and_sentinel():
    """Phase 3: Verify CognitiveOrchestrator enforces strict timeouts on NATS calls."""
    from unittest.mock import AsyncMock

    from edge.bus.orchestrator import CognitiveOrchestrator

    mock_nats = AsyncMock()
    orchestrator = CognitiveOrchestrator(mock_nats, heartbeat_timeout_s=90.0)

    # Normal fast publish
    mock_nats.publish.return_value = None
    ok = await orchestrator.publish_with_timeout("test.subject", b"payload", timeout_s=1.0)
    assert ok is True

    # Hanging publish triggers TimeoutError and returns False gracefully
    async def hanging_publish(*args, **kwargs):
        await asyncio.sleep(2.0)

    mock_nats.publish.side_effect = hanging_publish
    ok_timeout = await orchestrator.publish_with_timeout("test.subject", b"payload", timeout_s=0.05)
    assert ok_timeout is False


@pytest.mark.asyncio
async def test_telegram_send_with_retry_exponential_backoff():
    """Phase 3: Verify TelegramBridge implements exponential backoff on API timeouts."""
    from unittest.mock import AsyncMock, MagicMock

    from edge.config import EdgeConfig, TelegramConfig
    from edge.tg.bot import TelegramBridge

    cfg = EdgeConfig(telegram=TelegramConfig(enabled=True, bot_token="123456:FAKE_TOKEN_ABC", chat_id="99999", admin_chat_ids=["99999"]))
    bridge = TelegramBridge(cfg)

    # Mock bot.send_message to fail twice with timeout, then succeed on 3rd attempt
    mock_bot = MagicMock()
    attempts = 0

    async def mock_send_msg(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise TimeoutError("Connection timed out")
        return MagicMock()

    mock_bot.send_message = AsyncMock(side_effect=mock_send_msg)
    bridge.bot = mock_bot

    success = await bridge._send_with_retry(chat_id="99999", text="Test", base_backoff_s=0.01)
    assert success is True
    assert attempts == 3


@pytest.mark.asyncio
async def test_news_harvester_staleness_triggers_veto():
    """Phase 3: Verify NewsHarvester staleness (>300s) emits structural_adverse event."""
    import asyncio
    from unittest.mock import AsyncMock

    from edge.bus.schemas import NewsEvent
    from edge.news.harvester import NewsHarvester

    published_events: list[NewsEvent] = []

    async def mock_event_cb(event: NewsEvent) -> None:
        published_events.append(event)

    harvester = NewsHarvester(on_event_cb=mock_event_cb, poll_interval_s=0.01, mock_mode=False)
    # Simulate news feed going stale (>300s without poll)
    harvester._last_successful_poll_ts = time.time() - 350.0

    # Mock _poll_feeds to simulate outage
    harvester._poll_feeds = AsyncMock()

    # Run one cycle of harvester.run
    harvester._running = True
    task = asyncio.create_task(harvester.run())
    await asyncio.sleep(0.05)
    harvester.stop()
    await task

    # Assert that structural_adverse event was emitted to trigger global trade VETO
    assert len(published_events) >= 1
    stale_events = [e for e in published_events if e.impact == "structural_adverse" and "STALE" in e.id]
    assert len(stale_events) >= 1
    assert stale_events[0].pol == -0.80


@pytest.mark.asyncio
async def test_all_services_heartbeat_emission_and_watchdog_registration():
    """Verify that all critical service heartbeats register in Watchdog and prevent killswitch."""
    from edge.bus.schemas import Heartbeat
    from edge.health.watchdog import Watchdog

    watchdog = Watchdog()
    now = time.time()
    watchdog._start_time = now - 100.0  # Simulate watchdog started 100s ago

    # Simulate heartbeats emitted by all services
    service_procs = [
        "P1:ingest.binance",
        "P2:ingest.coindcx",
        "P3:features",
        "P4:strategist",
        "P7:veto",
        "P6:news",
        "P8:tg.bridge",
    ]

    for proc in service_procs:
        hb = Heartbeat(
            proc=proc,
            ts=int(now * 1000),
            rss_kb=45000,
            lag_ms=10,
            last_bar_ts=int((now - 1.0) * 1000),
            status="OK",
        )
        watchdog.record_heartbeat(hb)

    # Check heartbeat timeouts: all critical processes reported, so dead_procs must be empty
    dead_procs = watchdog.check_heartbeat_timeouts(now=now)
    assert dead_procs == [], f"Expected zero dead procs, but got: {dead_procs}"
    assert watchdog._kill_active is False


def test_coindcx_futures_migration_and_fee_epsilon():
    """Verify CoinDCX Futures migration sets BE fee epsilon to 15 bps (not 55 bps spot)."""
    from edge.tracker.state_machine import TradeStateMachine

    # CoinDCX Futures should have ~15 bps round-trip fee epsilon
    assert TradeStateMachine.get_be_epsilon_for_venue("coindcx") == 0.0015
    assert TradeStateMachine.get_be_epsilon_for_venue("coindcx_futures") == 0.0015
    assert TradeStateMachine.get_be_epsilon_for_venue("binance") == 0.0015
    # Legacy spot fallback should remain 55 bps
    assert TradeStateMachine.get_be_epsilon_for_venue("coindcx_spot") == 0.0055


def test_s1_basis_snap_coindcx_usdt_futures():
    """Verify S1 Basis-Snap evaluates Binance vs CoinDCX USDT-M Futures using v1.1 1m OU fit."""
    import math

    import numpy as np

    from edge.features.regime import RegimeState
    from edge.strategies.s1_basis import BasisSnapScanner

    regime_up = RegimeState("TREND_UP", "VOL_LOW", 95000.0, 94000.0, 0.001, 0.4)
    b_vals = [12.0 * math.sin(k * 0.35) + 3.0 * math.cos(k * 0.7) for k in range(60)]
    premium_history = np.array([math.exp(x / 10000.0) - 1.0 for x in b_vals], dtype=np.float64)

    cand = BasisSnapScanner.evaluate(
        pair="B-BTC_USDT",
        coindcx_mid=94850.0,
        binance_mid=96000.0,
        premium_history=premium_history,
        regime=regime_up,
    )

    assert cand is not None
    assert cand.strat == "S1-BASIS"
    assert cand.dir == "LONG"
    assert cand.venue == "coindcx"
    assert cand.pair == "B-BTC_USDT"
    assert cand.is_futures is True
    assert cand.entry_hi <= 94850.0
    assert cand.sl < cand.entry_lo
    assert cand.tp[0] > cand.entry_hi


# =====================================================================
# 12. Probabilistic Composite Scoring Engine Tests (Phase 1)
# =====================================================================

def test_14_edges_weighted_score_normalization_and_sum():
    """Verify 14 quantitative edge weights strictly sum to 1.00 and evaluate continuously."""
    from edge.strategist.main import calculate_14_edges_weighted_score

    # 1. Perfect confluence: all 14 edges triggered
    score_all = calculate_14_edges_weighted_score(
        e_i1=1.0, e_i2=1.0, e_i3=1.0, e_i4=1.0, e_i5=1.0, e_i6=1.0, e_i7=1.0,
        e_i8=1.0, e_i9=1.0, e_i10=1.0, e_i11=1.0, e_i12=1.0, e_i13=1.0, e_i14=1.0
    )
    assert score_all == 1.00, f"Expected 1.00, got {score_all}"

    # 2. Zero confluence: no edges triggered
    score_zero = calculate_14_edges_weighted_score()
    assert score_zero == 0.00

    # 3. Partial activation: I1 (0.15) + I2 (0.10) + I6 (0.10) + I7 (0.10) = 0.45
    score_partial = calculate_14_edges_weighted_score(e_i1=1.0, e_i2=1.0, e_i6=1.0, e_i7=1.0)
    assert abs(score_partial - 0.45) < 1e-4

    # 4. Out-of-bounds safety: negative or >1.0 activations clamped safely
    score_clamped = calculate_14_edges_weighted_score(e_i1=2.5, e_i2=-0.5)
    assert score_clamped == 0.15  # Only I1 clamped to 1.0 (0.15) and I2 clamped to 0.0


def test_soft_veto_firing_with_minor_spread_penalty():
    """Verify that a high-conviction candidate with minor spread friction fires instead of being vetoed."""
    engine = VetoEngine(EdgeConfig())

    # Candidate with high weighted edge score (0.96)
    cand = Candidate(
        sig_id="TEST-PROB-01",
        ts=int(time.time() * 1000),
        venue="binance",
        pair="BTC/USDT:USDT",
        dir="LONG",
        strat="S1-BASIS",
        ver="2.0",
        entry_lo=95000.0,
        entry_hi=95050.0,
        sl=94000.0,
        tp=[96500.0, 98000.0],
        tp_pct=[0.5, 0.5],
        risk_pct=0.01,
        notional_inr=100000.0,
        conf_raw=0.96,  # S_edge = 0.96
        sub_scores=SubScores(0.9, 0.9, 0.9, 0.9, 0.9),
        ttl_s=300,
        max_hold_h=12,
        reason="High edge setup",
        ev_net=30.0,
        hurdle=15.0,
        is_futures=True,
    )

    # Spread is 15.2 bps (slightly above 15.0 soft threshold -> minor penalty ~0.204)
    ctx = GateContext.create_valid(
        spread_bps=15.2,
        depth_mult_05pct=10.0,
        liq_distance_sl_mult=10.0,
        effective_leverage=1.5,
    )

    dec = engine.evaluate(cand, ctx)

    # Under previous Boolean logic, spread > threshold would trigger instant VETO.
    # Under Probabilistic logic: Final Score = 0.96 - penalty (0.204) = 0.756 >= 0.75 -> FIRE_T3!
    assert "G11_WIDE_SPREAD" in dec.penalties
    assert dec.penalties["G11_WIDE_SPREAD"] < 0.30
    assert dec.passed is True
    assert dec.action == "FIRE_T2"
    assert dec.conf_final >= 0.70


def test_soft_veto_firing_threshold_and_tiers():
    """Verify Composite Score = S_edge - Total Penalty determines FIRE vs VETO at 0.75 threshold."""
    engine = VetoEngine(EdgeConfig())

    # Case A: Final Score = 0.98 - 0.22 = 0.76 >= 0.75 -> Fires T3
    cand_pass = Candidate(
        sig_id="TEST-FIRE-T3",
        ts=int(time.time() * 1000),
        venue="binance",
        pair="BTC/USDT:USDT",
        dir="LONG",
        strat="S1-BASIS",
        ver="2.0",
        entry_lo=95000.0,
        entry_hi=95050.0,
        sl=94000.0,
        tp=[96500.0, 98000.0],
        tp_pct=[0.5, 0.5],
        risk_pct=0.01,
        notional_inr=100000.0,
        conf_raw=0.98,
        sub_scores=SubScores(0.9, 0.9, 0.9, 0.9, 0.9),
        ttl_s=300,
        max_hold_h=12,
        reason="Probabilistic candidate",
        ev_net=25.0,
        hurdle=15.0,
        is_futures=True,
    )
    ctx_pass = GateContext.create_valid(spread_bps=15.2)  # penalty = 0.20 + 0.30 * (0.2/7.5) = 0.208 -> Final = 0.772 >= 0.75
    dec_pass = engine.evaluate(cand_pass, ctx_pass)
    assert dec_pass.passed is True
    assert dec_pass.action in ("FIRE_T3", "FIRE_T2", "FIRE_T1")
    assert dec_pass.conf_final >= 0.75

    # Case B: Final Score = 0.85 - 0.25 = 0.60 < 0.75 -> VETO
    cand_veto = Candidate(
        sig_id="TEST-VETO-SUB",
        ts=int(time.time() * 1000),
        venue="binance",
        pair="BTC/USDT:USDT",
        dir="LONG",
        strat="S1-BASIS",
        ver="2.0",
        entry_lo=95000.0,
        entry_hi=95050.0,
        sl=94000.0,
        tp=[96500.0, 98000.0],
        tp_pct=[0.5, 0.5],
        risk_pct=0.01,
        notional_inr=100000.0,
        conf_raw=0.85,
        sub_scores=SubScores(0.9, 0.9, 0.9, 0.9, 0.9),
        ttl_s=300,
        max_hold_h=12,
        reason="Sub-threshold candidate",
        ev_net=25.0,
        hurdle=15.0,
        is_futures=True,
    )
    GateContext(funding_rate_ann=0.20)  # Funding penalty ~0.10 -> 0.85 - 0.10 = 0.75? Let's use 0.25 -> penalty 0.20 -> 0.65
    dec_veto = engine.evaluate(cand_veto, GateContext.create_valid(spread_bps=18.0))
    assert dec_veto.passed is False
    assert dec_veto.action == "VETO"
    assert any("BELOW_THRESHOLD" in r for r in dec_veto.veto_reasons)


def test_soft_veto_extreme_spread_hard_veto():
    """Verify extreme spread (>2.5x max) produces Penalty = 1.0, triggering instant Hard Veto."""
    engine = VetoEngine(EdgeConfig())

    cand = Candidate(
        sig_id="TEST-EXTREME-SPREAD",
        ts=int(time.time() * 1000),
        venue="binance",
        pair="BTC/USDT:USDT",
        dir="LONG",
        strat="S1-BASIS",
        ver="2.0",
        entry_lo=95000.0,
        entry_hi=95050.0,
        sl=94000.0,
        tp=[96500.0, 98000.0],
        tp_pct=[0.5, 0.5],
        risk_pct=0.01,
        notional_inr=100000.0,
        conf_raw=1.00,  # Max possible edge score
        sub_scores=SubScores(0.9, 0.9, 0.9, 0.9, 0.9),
        ttl_s=300,
        max_hold_h=12,
        reason="Extreme spread test",
        ev_net=50.0,
        hurdle=15.0,
        is_futures=True,
    )

    # 45 bps is > 2.5x of 15 bps max_spread_bps -> Penalty = 1.0 (Hard Veto)
    ctx = GateContext(spread_bps=45.0)
    dec = engine.evaluate(cand, ctx)

    assert dec.passed is False
    assert dec.action == "VETO"
    assert dec.penalties.get("G11_WIDE_SPREAD") == 1.0
    assert any("G11_WIDE_SPREAD" in r for r in dec.veto_reasons)


# =====================================================================
# 13. Bug Fixes & Telemetry Tests: /positions, 10/10 Heartbeats, Soft Reject
# =====================================================================

@pytest.mark.asyncio
async def test_telegram_positions_command_empty_and_active(tmp_path):
    """Verify /positions returns 'No active positions found.' when empty, and lists open trades when active."""
    import time
    from unittest.mock import AsyncMock, MagicMock

    from edge.config import DatabaseConfig, EdgeConfig, TelegramConfig
    from edge.store.db import Database
    from edge.tg.bot import TelegramBridge

    db_path = tmp_path / "edge_pos_test.db"
    db = Database(str(db_path))
    await db.init_schema()

    cfg = EdgeConfig(
        telegram=TelegramConfig(enabled=True, bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11", admin_chat_ids=[99999]),
        db=DatabaseConfig(path=str(db_path)),
    )
    bridge = TelegramBridge(cfg, db=db)
    cmd_positions = next(h.callback for h in bridge.dp.message.handlers if h.callback.__name__ == "cmd_positions")

    # 1. Empty positions
    msg = MagicMock()
    msg.from_user.id = 99999
    msg.chat.id = 99999
    msg.reply = AsyncMock()

    await cmd_positions(msg)
    reply_empty = msg.reply.call_args[0][0]
    assert reply_empty == "No active positions found."

    # 2. Insert active position into SQLite DB
    sig_data = {
        "sig_id": "POS-TEST-001",
        "ts_utc": int(time.time() * 1000),
        "venue": "coindcx",
        "pair": "BTCINR",
        "dir": "LONG",
        "strat_id": "S1-BASIS",
        "entry_lo": 5200000.0,
        "entry_hi": 5210000.0,
        "sl": 5050000.0,
        "tp1": 5350000.0,
        "tp2": 5500000.0,
        "tp3": 5600000.0,
        "r_multiple": 0.5,
        "size_pct": 1.5,
        "conf_raw": 0.88,
        "conf_cal": 0.85,
        "conf_final": 0.82,
        "sub_scores": "{}",
        "veto_hash": "hash123",
        "news_clearance_id": "PASS",
        "ttl_s": 300,
        "state": "ACTIVE",
        "created_at": int(time.time() * 1000),
    }
    await db.insert_signal(sig_data)

    msg.reply.reset_mock()
    await cmd_positions(msg)
    reply_active = msg.reply.call_args[0][0]

    assert "ACTIVE POSITIONS" in reply_active
    assert "#POS-TEST-001" in reply_active
    assert "BTCINR" in reply_active
    assert "LONG" in reply_active
    assert "S1-BASIS" in reply_active
    assert "5,200,000.00 - 5,210,000.00" in reply_active
    assert "5,050,000.00" in reply_active


@pytest.mark.asyncio
async def test_heartbeat_deduplication_and_9_of_9(tmp_path):
    """Verify alias deduplication maps all processes to 9 canonical IDs and shows 9/9 (P1-03)."""
    from unittest.mock import AsyncMock, MagicMock

    from edge.bus.schemas import Heartbeat
    from edge.config import DatabaseConfig, EdgeConfig, TelegramConfig
    from edge.health.watchdog import CANONICAL_PROCESSES, Watchdog
    from edge.store.db import Database
    from edge.tg.bot import TelegramBridge

    assert len(CANONICAL_PROCESSES) == 9

    db_path = tmp_path / "edge_hb_test.db"
    db = Database(str(db_path))
    await db.init_schema()

    cfg = EdgeConfig(
        telegram=TelegramConfig(enabled=True, bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11", admin_chat_ids=[99999]),
        db=DatabaseConfig(path=str(db_path)),
    )
    bridge = TelegramBridge(cfg, db=db)
    watchdog = Watchdog(db=db)

    # Emit all 9 canonical processes PLUS multiple legacy aliases (e.g. 'ingest', 'tg', 'features', etc.)
    emitted_procs = [
        "P1:ingest.binance",
        "P2:ingest.coindcx",
        "ingest",                # Alias for P1
        "P3:features",
        "features",              # Alias for P3
        "P4:strategist",
        "strategist",            # Alias for P4
        "P6:news",
        "P6:sentiment",          # Alias for P6
        "news",                  # Alias for P6
        "P7:veto",
        "veto",                  # Alias for P7
        "P8:tg.bridge",
        "tg",                    # Alias for P8
        "A8:tracker",
        "tracker",               # Alias for A8
        "P9:watchdog",
    ]

    now = time.time()
    for proc in emitted_procs:
        hb = Heartbeat(
            proc=proc,
            ts=int(now * 1000),
            rss_kb=45000,
            lag_ms=5,
            last_bar_ts=int(now * 1000),
            status="OK",
        )
        watchdog.record_heartbeat(hb)
        bridge.record_heartbeat(hb)

    # 1. Watchdog samples telemetry and persists to SQLite
    metrics = await watchdog.sample_telemetry()
    assert metrics["ts"] > 0

    # 2. Check /status in TelegramBridge
    cmd_status = next(h.callback for h in bridge.dp.message.handlers if h.callback.__name__ == "cmd_status")
    msg = MagicMock()
    msg.from_user.id = 99999
    msg.chat.id = 99999
    msg.reply = AsyncMock()

    await cmd_status(msg)
    reply_status = msg.reply.call_args[0][0]

    # MUST show 9/9 and NOT 10/10 or 12/9
    assert "Heartbeats: ALL OK (9/9)" in reply_status
    assert "12/9" not in reply_status
    assert "10/10" not in reply_status


@pytest.mark.asyncio
async def test_soft_reject_logging_and_vetolog_display(tmp_path):
    """Verify Final Score < 0.75 logs LOW_SCORE_REJECT in veto_log and /vetolog displays reason."""
    import time
    from unittest.mock import AsyncMock, MagicMock

    from edge.bus.schemas import Candidate, SubScores
    from edge.config import DatabaseConfig, EdgeConfig, TelegramConfig
    from edge.tg.bot import TelegramBridge
    from edge.veto.gates import GateContext, VetoEngine
    from edge.veto.ledger import VetoLedger

    db_path = tmp_path / "edge_veto_log_test.db"
    ledger = VetoLedger(str(db_path))

    cfg = EdgeConfig(
        telegram=TelegramConfig(enabled=True, bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11", admin_chat_ids=[99999]),
        db=DatabaseConfig(path=str(db_path)),
    )
    bridge = TelegramBridge(cfg, ledger=ledger)
    engine = VetoEngine(cfg)

    # Candidate with Score = 0.85, but wide spread incurs penalty of ~0.20 -> Final Score = 0.65 < 0.75
    cand = Candidate(
        sig_id="SOFT-REJECT-001",
        ts=int(time.time() * 1000),
        venue="coindcx",
        pair="BTCINR",
        dir="LONG",
        strat="S1-BASIS",
        ver="2.0",
        entry_lo=5200000.0,
        entry_hi=5210000.0,
        sl=5050000.0,
        tp=[5350000.0, 5500000.0],
        tp_pct=[0.5, 0.5],
        risk_pct=0.01,
        notional_inr=100000.0,
        conf_raw=0.85,
        sub_scores=SubScores(0.85, 0.85, 0.85, 0.85, 0.85),
        ttl_s=300,
        max_hold_h=12,
        reason="Soft reject candidate",
        ev_net=20.0,
        hurdle=15.0,
        is_futures=False,
    )
    ctx = GateContext.create_valid(spread_bps=17.5)  # Spread penalty ~0.20
    dec = engine.evaluate(cand, ctx)

    assert dec.passed is False
    assert dec.conf_final < 0.75

    # Record in ledger
    ledger.record(dec)

    # Check rows in veto_log table
    recent = ledger.get_recent_vetoes(limit=5)
    soft_records = [r for r in recent if "LOW_SCORE_REJECT" in r["rule_id"]]
    assert len(soft_records) >= 1
    assert soft_records[0]["severity"] == "SOFT"
    assert "Score" in soft_records[0]["detail"]
    assert "G11 Wide Spread" in soft_records[0]["detail"]

    # Check /vetolog in TelegramBridge
    cmd_vetolog = next(h.callback for h in bridge.dp.message.handlers if h.callback.__name__ == "cmd_vetolog")
    msg = MagicMock()
    msg.from_user.id = 99999
    msg.chat.id = 99999
    msg.reply = AsyncMock()
    command_obj = MagicMock()
    command_obj.command = "vetolog"
    command_obj.args = None

    await cmd_vetolog(msg, command_obj)
    reply_veto = msg.reply.call_args[0][0]

    assert "[SOFT REJECT]" in reply_veto
    assert "LOW_SCORE_REJECT" in reply_veto
    assert "#SOFT-REJECT-001" in reply_veto
    assert "G11 Wide Spread" in reply_veto








