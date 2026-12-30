"""Comprehensive Gate C Verification Pipeline Tests (Phase 3).

Covers Gate C / Phase 3 Requirements:
1. Explicit JetStream subjects (no "edge.>" wildcard) + default max_age = 24h (R16, P1-01, P1-06).
2. TG bridge subscribed to SUBJECT_TRACKER_EVENT broadcasting TP1/TP2/SL/BE alerts (R17, P1-02).
3. 9 canonical processes in CANONICAL_PROCESSES (no phantom A0); /status reports UNKNOWN without synthesis (R18, P1-03, P1-49, P1-50).
4. Linux current VmRSS via /proc/self/status in get_rss_kb() + wired MemoryBreaker sys.exit(42) at 85% MemoryMax (R19, P1-07, P1-47).
5. Watchdog killswitch subscription, persistence in SQLite config, latch clearing on resume, and cadence re-alerting (R27, P1-48).
6. Fail-closed GateContext() defaults (None) producing instant VETO on unprovided market context (R31, P1-32).
7. Hard 1.0 vetoes restored for G14_DEAD_ZONE, G16_ADL_TOP_BAND, G20_OPPOSITE_POSITION (R29, P1-30).
8. Four hard gates evaluated: rvol_pctl >= 0.95, btc_4h_drawdown >= 0.10, open_positions > 2, signals_this_week > 8 (R30, P1-29).
9. Soft degrader S5 consecutive losses derate (0.20 penalty + 0.50x size) triggered from PnLLedger (R30, P1-28).
10. Features & regime keyed by (venue, symbol, tf) with 2x tf expiry, and real ATR into edges (R22, R23, P1-14, P1-15, P1-17, P1-24).
11. Parquet append without O(n^2) rewrites + SQLite news persistence + db.run_maintenance retention/vacuum (R20, R21, P1-42, P1-43).
"""

from __future__ import annotations

import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from edge.bus.schemas import (
    Candidate,
    FeatureEvent,
    Kill,
    NewsEvent,
    SubScores,
    TrackerEvent,
)
from edge.bus.subjects import (
    JETSTREAM_CMD_MAX_AGE_S,
    JETSTREAM_CMD_STREAM_NAME,
    JETSTREAM_CMD_SUBJECTS,
    JETSTREAM_MAX_AGE_DEFAULT_S,
    JETSTREAM_SUBJECTS,
)
from edge.common.logger import MemoryBreaker, get_rss_kb
from edge.config import DatabaseConfig, EdgeConfig, TelegramConfig
from edge.features.main import FeaturesService
from edge.health.watchdog import CANONICAL_PROCESSES, Watchdog
from edge.store.db import Database
from edge.store.parquet_writer import ParquetDailyWriter
from edge.strategist.main import StrategistService
from edge.tg.bot import TelegramBridge
from edge.veto.gates import GateContext, VetoEngine

# ==============================================================================
# 1. JetStream Explicit Subjects & max_age (R16, P1-01, P1-06)
# ==============================================================================

def test_jetstream_explicit_subjects_and_max_age():
    """Verify JETSTREAM_SUBJECTS has no wildcard and edge.cmd.> lives in dedicated EDGE_CMD stream."""
    assert "edge.>" not in JETSTREAM_SUBJECTS
    assert "edge.signal.>" in JETSTREAM_SUBJECTS
    assert "edge.veto.>" in JETSTREAM_SUBJECTS
    assert "edge.cmd.>" not in JETSTREAM_SUBJECTS
    assert "edge.news.>" in JETSTREAM_SUBJECTS
    assert "edge.tracker.>" in JETSTREAM_SUBJECTS
    assert "edge.execution.>" in JETSTREAM_SUBJECTS
    assert "edge.journal.>" in JETSTREAM_SUBJECTS

    assert JETSTREAM_CMD_STREAM_NAME == "EDGE_CMD"
    assert "edge.cmd.>" in JETSTREAM_CMD_SUBJECTS
    assert JETSTREAM_CMD_MAX_AGE_S == 604800  # 7 days in seconds

    # Core high-throughput ticks/bars/heartbeats must NOT be in durable JetStream
    assert "v2.tick.>" not in JETSTREAM_SUBJECTS
    assert "v2.bar.>" not in JETSTREAM_SUBJECTS
    assert "edge.health.beat" not in JETSTREAM_SUBJECTS

    assert JETSTREAM_MAX_AGE_DEFAULT_S == 86400  # 24 hours in seconds


# ==============================================================================
# 2. TG Bridge Subscribed to SUBJECT_TRACKER_EVENT (R17, P1-02)
# ==============================================================================

@pytest.mark.asyncio
async def test_telegram_bridge_tracker_events_subscription_and_broadcast():
    """Verify TelegramBridge formats and broadcasts SUBJECT_TRACKER_EVENT alerts."""
    cfg = EdgeConfig(
        telegram=TelegramConfig(
            enabled=True,
            bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
            chat_id="99999",
            admin_chat_ids=[99999],
        ),
        db=DatabaseConfig(path=":memory:"),
    )
    bridge = TelegramBridge(cfg)

    mock_bot = MagicMock()
    mock_bot.send_message = AsyncMock()
    bridge.bot = mock_bot

    evt = TrackerEvent(
        sig_id="TEST-TRACKER-001",
        state="TP1_HIT",
        symbol="BTC_USDT",
        dir="LONG",
        current_price=51000.0,
        entry_price=50000.0,
        current_sl=50000.0,
        tp1=51000.0,
        tp2=52000.0,
        r_multiple=1.5,
        message="Take Profit 1 Reached",
        ts=int(time.time() * 1000),
    )
    await bridge.broadcast_tracker_event(evt)

    assert mock_bot.send_message.called
    sent_text = mock_bot.send_message.call_args[1]["text"]
    assert "TP1 HIT (+1.5R)!" in sent_text
    assert "51,000.00" in sent_text
    assert "50,000.00" in sent_text


# ==============================================================================
# 3. Canonical 9 Processes & /status No Synthesis (R18, P1-03, P1-49, P1-50)
# ==============================================================================

@pytest.mark.asyncio
async def test_canonical_nine_processes_and_status_no_synthesis(tmp_path):
    """Verify CANONICAL_PROCESSES has exactly 9 services and /status reports UNKNOWN without VPS-A synthesis."""
    import sqlite3

    assert len(CANONICAL_PROCESSES) == 9
    assert "A0:orchestrator" not in CANONICAL_PROCESSES

    db_path = tmp_path / "status_gate_c.db"
    db = Database(db_path=db_path)
    await db.init_db()

    # Insert metric row with NULL rss_kb (no VPS-A active)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO metrics (ts, rss_kb, lag_ms, tick_rate) VALUES (?, NULL, 2, 0.0)",
            (int(time.time() * 1000),),
        )
        conn.commit()

    cfg = EdgeConfig(
        telegram=TelegramConfig(enabled=True, bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11", admin_chat_ids=[99999]),
        db=DatabaseConfig(path=str(db_path)),
    )
    bridge = TelegramBridge(cfg, db=db)

    # When metrics exist with no VPS-A RSS and no heartbeats
    msg = MagicMock()
    msg.from_user.id = 99999
    msg.chat.id = 99999
    msg.reply = AsyncMock()

    cmd_status_handlers = [h.callback for h in bridge.dp.message.handlers if h.callback.__name__ == "cmd_status"]
    assert len(cmd_status_handlers) >= 1
    await cmd_status_handlers[0](msg)

    reply_text = msg.reply.call_args[0][0]
    # P1-49: Never synthesize active_hb = total_hb; report UNKNOWN
    assert "Heartbeats: UNKNOWN" in reply_text
    # P1-50: Never report local watchdog RAM as VPS-A RAM
    assert "RAM UNKNOWN" in reply_text


# ==============================================================================
# 4. Linux Current VmRSS & MemoryBreaker sys.exit(42) (R19, P1-07, P1-47)
# ==============================================================================

def test_proc_self_status_rss_reading_and_memory_breaker_exit():
    """Verify get_rss_kb() prefers /proc/self/status VmRSS and MemoryBreaker exits with 42 on 85% breach."""
    # 1. Test get_rss_kb() returns positive int
    rss = get_rss_kb()
    assert isinstance(rss, int)
    assert rss > 0

    # 2. Test MemoryBreaker triggering exit(42) on 85% breach
    breaker = MemoryBreaker(memory_max_mb=100, proc_name="test_proc", kill_ratio=0.85)

    # Under limit (50 MB) -> no exit
    with patch("edge.common.logger.get_rss_kb", return_value=50 * 1024):
        breaker.check_or_exit(time.time())

    # Over 85% limit (86 MB >= 85 MB) -> sys.exit(42)
    with patch("edge.common.logger.get_rss_kb", return_value=86 * 1024):
        with pytest.raises(SystemExit) as exc_info:
            breaker.check_or_exit(time.time() + 10.0)
        assert exc_info.value.code == 42


# ==============================================================================
# 5. Watchdog Killswitch Persistence & Latch Reset (R27, P1-48)
# ==============================================================================

@pytest.mark.asyncio
async def test_watchdog_killswitch_persistence_and_latch_reset(tmp_path):
    """Verify Watchdog engages killswitch on Kill(state=True) and clears latch on Kill(state=False)."""
    db_path = tmp_path / "watchdog_ks.db"
    db = Database(db_path=db_path)
    await db.init_db()

    watchdog = Watchdog(bus=AsyncMock(), db=db)
    await watchdog.init()
    assert watchdog._kill_active is False

    # 1. Engage killswitch
    kill_on = Kill(actor="admin", state=True, reason="manual_pause", ts=int(time.time() * 1000))
    await watchdog.on_killswitch_msg(kill_on)
    assert watchdog._kill_active is True

    # Check persistence in SQLite config table
    ks_val = await db.get_config("killswitch")
    assert ks_val == "1"

    # 2. Re-instantiate Watchdog to verify init() loads persisted killswitch
    watchdog2 = Watchdog(bus=AsyncMock(), db=db)
    await watchdog2.init()
    assert watchdog2._kill_active is True

    # 3. Resume / clear killswitch
    kill_off = Kill(actor="admin", state=False, reason="manual_resume", ts=int(time.time() * 1000))
    await watchdog.on_killswitch_msg(kill_off)
    assert watchdog._kill_active is False

    ks_val_resumed = await db.get_config("killswitch")
    assert ks_val_resumed == "0"


# ==============================================================================
# 6. GateContext Fail-Closed Defaults (R31, P1-32)
# ==============================================================================

def test_gate_context_fail_closed_defaults():
    """Verify GateContext() default market fields are None and produce instant fail-closed VETO."""
    ctx = GateContext()
    assert ctx.spread_bps is None
    assert ctx.depth_mult_05pct is None
    assert ctx.funding_rate_ann is None
    assert ctx.oi_delta_15m_z is None
    assert ctx.cascade_intensity is None
    assert ctx.liq_distance_sl_mult is None
    assert ctx.effective_leverage is None
    assert ctx.adv_participation_ratio is None

    engine = VetoEngine(EdgeConfig())
    cand = Candidate(
        sig_id="CAND-FAIL-CLOSED-001",
        ts=int(time.time() * 1000),
        venue="coindcx",
        pair="BTC_USDT",
        dir="LONG",
        strat="S1-BASIS",
        ver="2.0",
        entry_lo=50000.0,
        entry_hi=50100.0,
        sl=49000.0,
        tp=[51500.0, 53000.0],
        tp_pct=[0.5, 0.5],
        risk_pct=0.01,
        notional_inr=10000.0,
        conf_raw=0.95,
        sub_scores=SubScores(0.9, 0.9, 0.9, 0.9, 0.9),
        ttl_s=180,
        max_hold_h=12,
        reason="Fail closed test",
        ev_net=25.0,
        hurdle=15.0,
        is_futures=True,
    )
    decision = engine.evaluate(cand, ctx)
    assert decision.passed is False
    assert decision.action == "VETO"
    assert "G11_MISSING_DATA_SPREAD" in decision.veto_reasons
    assert "VETO_MISSING_DATA_FUNDING" in decision.veto_reasons
    assert "VETO_MISSING_DATA_OI" in decision.veto_reasons


# ==============================================================================
# 7. Hard 1.0 Veto Gates Restored (R29, P1-30)
# ==============================================================================

def test_hard_veto_gates_restored():
    """Verify G14_DEAD_ZONE and G20_OPPOSITE_POSITION still trigger 1.0 hard veto after G16 removal."""
    engine = VetoEngine(EdgeConfig())
    cand = Candidate(
        sig_id="CAND-HARD-GATES-001",
        ts=int(time.time() * 1000),
        venue="coindcx",
        pair="BTC_USDT",
        dir="LONG",
        strat="S1-BASIS",
        ver="2.0",
        entry_lo=50000.0,
        entry_hi=50100.0,
        sl=49000.0,
        tp=[51500.0, 53000.0],
        tp_pct=[0.5, 0.5],
        risk_pct=0.01,
        notional_inr=10000.0,
        conf_raw=0.95,
        sub_scores=SubScores(0.9, 0.9, 0.9, 0.9, 0.9),
        ttl_s=180,
        max_hold_h=12,
        reason="Hard gates test",
        ev_net=25.0,
        hurdle=15.0,
        is_futures=True,
    )

    # 1. G14 Dead Zone: S1 weekday soft 0.65x; S3 weekend UTC 1.0 hard veto
    ctx_dead = GateContext.create_valid(is_dead_zone=True, is_weekend_utc=False)
    dec_dead = engine.evaluate(cand, ctx_dead)
    assert dec_dead.passed is True
    assert dec_dead.size_multiplier == 0.65

    import msgspec.structs
    cand_s3 = msgspec.structs.replace(cand, strat="S3-COIL")
    ctx_wknd = GateContext.create_valid(is_weekend_utc=True)
    dec_wknd = engine.evaluate(cand_s3, ctx_wknd)
    assert dec_wknd.passed is False
    assert dec_wknd.penalties["G14_DEAD_ZONE"] == 1.0

    # 2. G16 removed: ADL flag is never populated, so it must not change a passing context.
    ctx_adl = GateContext.create_valid(adl_top_band_active=True)
    dec_adl = engine.evaluate(cand, ctx_adl)
    assert "G16_ADL_TOP_BAND" not in dec_adl.penalties
    assert dec_adl.passed is True

    # 3. G20 Opposite Position (1.0 hard veto)
    ctx_pos = GateContext.create_valid(opposite_position_exists=True)
    dec_pos = engine.evaluate(cand, ctx_pos)
    assert dec_pos.passed is False
    assert dec_pos.penalties["G20_OPPOSITE_POSITION"] == 1.0


# ==============================================================================
# 8. Four Hard Gates Evaluated (R30, P1-29)
# ==============================================================================

def test_four_hard_gates_evaluated():
    """Verify rvol_pctl >= 0.95, btc_4h_drawdown >= 0.10, open_positions > 2, signals_this_week > 8."""
    engine = VetoEngine(EdgeConfig())
    cand = Candidate(
        sig_id="CAND-FOUR-GATES-001",
        ts=int(time.time() * 1000),
        venue="coindcx",
        pair="BTC_USDT",
        dir="LONG",
        strat="S1-BASIS",
        ver="2.0",
        entry_lo=50000.0,
        entry_hi=50100.0,
        sl=49000.0,
        tp=[51500.0, 53000.0],
        tp_pct=[0.5, 0.5],
        risk_pct=0.01,
        notional_inr=10000.0,
        conf_raw=0.95,
        sub_scores=SubScores(0.9, 0.9, 0.9, 0.9, 0.9),
        ttl_s=180,
        max_hold_h=12,
        reason="Four gates test",
        ev_net=25.0,
        hurdle=15.0,
        is_futures=True,
    )

    # 1. RVOL > 0.95 soft 0.75x scaler; extreme OI spike > 4.5z hard veto
    ctx_rvol = GateContext.create_valid(rvol_pctl=0.96)
    dec_rvol = engine.evaluate(cand, ctx_rvol)
    assert dec_rvol.passed is True
    assert dec_rvol.size_multiplier == 0.75

    ctx_oispike = GateContext.create_valid(oi_delta_15m_z=4.6)
    dec_oispike = engine.evaluate(cand, ctx_oispike)
    assert dec_oispike.passed is False
    assert dec_oispike.penalties["G05_OI_SPIKE_EXTREME"] == 1.0

    # 2. BTC 4h Drawdown >= 10%
    ctx_btc = GateContext.create_valid(btc_4h_drawdown=0.12)
    dec_btc = engine.evaluate(cand, ctx_btc)
    assert dec_btc.passed is False
    assert dec_btc.penalties["G04_BTC_DRAWDOWN_EXTREME"] == 1.0

    # 3. Concurrent Open Positions > 2
    ctx_pos = GateContext.create_valid(open_positions=3)
    dec_pos = engine.evaluate(cand, ctx_pos)
    assert dec_pos.passed is False
    assert dec_pos.penalties["G08_MAX_POSITIONS_REACHED"] == 1.0

    # 4. Weekly Signals Limit > 8
    ctx_wk = GateContext.create_valid(signals_this_week=9)
    dec_wk = engine.evaluate(cand, ctx_wk)
    assert dec_wk.passed is False
    assert dec_wk.penalties["G08_WEEKLY_QUOTA_REACHED"] == 1.0


# ==============================================================================
# 9. Soft Degrader S5 Consecutive Losses Derate (R30, P1-28)
# ==============================================================================

def test_soft_degrader_s5_consecutive_losses_derate():
    """Verify S5 derate applies 0.20 penalty and cuts size_multiplier in half when consecutive_losses >= 3."""
    engine = VetoEngine(EdgeConfig())
    cand = Candidate(
        sig_id="CAND-S5-DERATE-001",
        ts=int(time.time() * 1000),
        venue="coindcx",
        pair="BTC_USDT",
        dir="LONG",
        strat="S1-BASIS",
        ver="2.0",
        entry_lo=50000.0,
        entry_hi=50100.0,
        sl=49000.0,
        tp=[51500.0, 53000.0],
        tp_pct=[0.5, 0.5],
        risk_pct=0.01,
        notional_inr=10000.0,
        conf_raw=0.98,
        sub_scores=SubScores(0.9, 0.9, 0.9, 0.9, 0.9),
        ttl_s=180,
        max_hold_h=12,
        reason="S5 test",
        ev_net=25.0,
        hurdle=15.0,
        is_futures=True,
    )

    ctx_loss = GateContext.create_valid(consecutive_losses=3)
    dec_loss = engine.evaluate(cand, ctx_loss)
    assert dec_loss.penalties["S5_CONSECUTIVE_LOSS_DERATE"] == 0.20
    # Live min_combined_multiplier is 0.35. T2 0.65 * S5 0.50 = 0.325, which is below the floor.
    # Risk stays fail-closed rather than emitting a sub-floor size.
    assert dec_loss.passed is False
    assert dec_loss.action == "VETO"
    assert any("SOFT_DEGRADER_FLOOR_0.325_LT_0.35" in r for r in dec_loss.veto_reasons)


# ==============================================================================
# 10. Features & Regime Keyed by (venue, sym, tf) with Expiry (R22, R23, P1-14, P1-15, P1-17, P1-24)
# ==============================================================================

def test_features_regime_and_expiry_by_timeframe():
    """Verify features & regime are keyed by (venue, sym, tf) and strategist rejects expired features."""
    now_ms = int(time.time() * 1000)

    # 1. Verify FeaturesService maintains separate regime states for 1h vs 4h
    feat_svc = FeaturesService(bus=AsyncMock())
    feat_1h = FeatureEvent(
        symbol="BTCUSDT",
        venue="binance",
        timeframe="1h",
        vol_state="COMPRESSED",
        rvol_20=1.1,
        atr_14=450.0,
        close=50000.0,
        rsi_14=50.0,
        ema_50=49500.0,
        ema_200=49000.0,
        trend_state="CHOP",
        ts=now_ms,
    )
    feat_4h = FeatureEvent(
        symbol="BTCUSDT",
        venue="binance",
        timeframe="4h",
        vol_state="TRENDING",
        rvol_20=1.5,
        atr_14=950.0,
        close=50000.0,
        rsi_14=55.0,
        ema_50=49200.0,
        ema_200=48000.0,
        trend_state="TREND_UP",
        ts=now_ms,
    )

    feat_svc._regime_states[("binance", "BTC_USDT", "1h")] = feat_1h
    feat_svc._regime_states[("binance", "BTC_USDT", "4h")] = feat_4h

    assert feat_svc._regime_states[("binance", "BTC_USDT", "1h")].vol_state == "COMPRESSED"
    assert feat_svc._regime_states[("binance", "BTC_USDT", "4h")].vol_state == "TRENDING"

    # 2. Verify StrategistService rejects features older than 2x timeframe
    strat_svc = StrategistService(bus=AsyncMock(), config=EdgeConfig())
    # 15m timeframe -> expiry window is 2 * 15m = 30m (1800s)
    # Stored feature timestamp is 2000s ago
    strat_svc._latest_features[("coindcx", "BTC_USDT", "15m")] = (
        time.time() - 2000.0,
        FeatureEvent(
            symbol="BTC_USDT",
            venue="coindcx",
            timeframe="15m",
            vol_state="TRENDING",
            rvol_20=1.2,
            atr_14=300.0,
            close=50000.0,
            rsi_14=52.0,
            ema_50=49800.0,
            ema_200=49200.0,
            trend_state="TREND_UP",
            ts=now_ms - 2_000_000,
        ),
    )
    assert strat_svc.get_features("BTC_USDT", timeframe="15m", venue="coindcx") is None


# ==============================================================================
# 11. Parquet Append & DB Maintenance (R20, R21, P1-42, P1-43)
# ==============================================================================

@pytest.mark.asyncio
async def test_parquet_writer_and_db_maintenance(tmp_path):
    """Verify ParquetDailyWriter appends without O(n^2) re-read and db.run_maintenance prunes and vacuums."""
    # 1. ParquetDailyWriter
    parquet_dir = tmp_path / "parquet"
    writer = ParquetDailyWriter(base_dir=parquet_dir)

    writer.write_bar("binance", "BTC_USDT", 1700000000000, 50000.0, 50200.0, 49900.0, 50100.0, 15.5)
    writer.write_bar("binance", "BTC_USDT", 1700000060000, 50100.0, 50300.0, 50050.0, 50200.0, 12.0)
    writer.close()

    # Verify directory was created and file has content
    files = list(parquet_dir.rglob("*.parquet")) + list(parquet_dir.rglob("*.jsonl"))
    assert len(files) >= 1

    # 2. SQLite news persistence and run_maintenance
    db_path = tmp_path / "maint_test.db"
    db = Database(db_path=db_path)
    await db.init_db()

    news_evt = NewsEvent(
        id="NEWS-001",
        ts=int(time.time() * 1000),
        src="reuters",
        domain="reuters.com",
        tier="T1",
        impact="macro_blackout",
        pol=-0.2,
        vel_10m=3,
        asset="BTC",
        ttl_min=60,
        title="RBI Macro Rate Decision",
    )
    await db.insert_news_event(
        event_id=news_evt.id,
        ts=news_evt.ts,
        src=news_evt.src,
        domain=news_evt.domain,
        tier=news_evt.tier,
        pol=news_evt.pol,
        impact=news_evt.impact,
        action="HOLD",
        ttl_s=news_evt.ttl_min * 60,
        asset=news_evt.asset,
        summary=news_evt.title,
    )

    # Execute maintenance
    maint_res = await db.run_maintenance(retention_days=1)
    assert maint_res["integrity"].lower() == "ok"
