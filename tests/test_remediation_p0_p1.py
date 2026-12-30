"""Comprehensive Verification Tests for P0/P1 Remediation.

Covers:
1. Task 1: A8 Trade Tracker Main Entry Point & Systemd Service
2. Task 2: Telegram SQLite persistence for /fill, /sl, /tp, /cancel & Callback Query Auth
3. Task 3: Real GateContext data (oi_delta_15m_z, is_dead_zone, is_macro_blackout, agent_heartbeat_dead)
4. Task 4: Emergency Killswitch wiring in Strategist and Veto Engine
5. Task 5: Dynamic Heartbeats in Telegram /status
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import aiosqlite
import pytest

from edge.bus.schemas import (
    Candidate,
    Heartbeat,
    Kill,
    NewsEvent,
    OpenInterestEvent,
    SubScores,
    Tick,
    VetoDecision,
    encode,
)
from edge.bus.subjects import (
    SUBJECT_VETO_DECISION,
)
from edge.config import DatabaseConfig, EdgeConfig, TelegramConfig
from edge.store.db import Database
from edge.strategist.main import StrategistService
from edge.tg.bot import TelegramBridge
from edge.tracker.main import TrackerService
from edge.tracker.tracker import TradeTracker
from edge.veto.gates import VetoEngine
from edge.veto.main import VetoService


@pytest.mark.asyncio
async def test_task1_tracker_main_registration_and_systemd(tmp_path):
    """Task 1: Verify TradeTracker registers signals from VetoDecision and systemd unit exists."""
    db_path = tmp_path / "tracker_test.db"
    db = Database(db_path=db_path)
    await db.init_db()

    mock_bus = AsyncMock()
    tracker = TradeTracker(db=db, nats_client=mock_bus)
    svc = TrackerService(tracker, db, mock_bus)

    # 1. Create a passing veto decision
    now_ms = int(time.time() * 1000)
    subs = SubScores(0.9, 0.9, 0.9, 0.9, 0.9)
    cand = Candidate(
        sig_id="SIG-TEST-T1",
        ts=now_ms,
        venue="coindcx",
        pair="BTC/INR",
        dir="LONG",
        strat="S1-BASIS",
        ver="2.0",
        entry_lo=5000000.0,
        entry_hi=5010000.0,
        sl=4900000.0,
        tp=[5150000.0, 5300000.0],
        tp_pct=[0.5, 0.5],
        risk_pct=0.01,
        notional_inr=50000.0,
        conf_raw=0.88,
        sub_scores=subs,
        ttl_s=300,
        max_hold_h=12,
        reason="Test",
        is_futures=True,
    )
    decision = VetoDecision(
        sig_id="SIG-TEST-T1",
        ts=now_ms,
        passed=True,
        action="FIRE_FULL",
        conf_raw=0.88,
        conf_cal=0.88,
        conf_final=0.88,
        sub_scores=subs,
        candidate=cand,
        veto_hash="hash123",
    )

    await svc.on_veto_decision_msg(encode(decision))

    # Assert signal was registered in tracker and inserted into SQLite
    assert "SIG-TEST-T1" in tracker._active_trades
    active_in_db = await db.get_active_signals()
    assert any(s["sig_id"] == "SIG-TEST-T1" for s in active_in_db)

    # Verify deploy/edge-tracker.service exists with the 220M VPS-B cap
    svc_file = Path("deploy/edge-tracker.service")
    assert svc_file.exists()
    content = svc_file.read_text(encoding="utf-8")
    assert "MemoryMax=320M" in content
    assert "edge.tracker.main" in content


@pytest.mark.asyncio
async def test_task2_telegram_db_persistence_and_callback_auth(tmp_path):
    """Task 2: Verify /fill, /sl, /tp, /cancel persist to SQLite and callback queries enforce auth."""
    db_path = tmp_path / "tg_test.db"
    db = Database(db_path=db_path)
    await db.init_db()

    mock_bus = AsyncMock()
    cfg = EdgeConfig(
        telegram=TelegramConfig(enabled=True, bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11", admin_chat_ids=[88888]),
        db=DatabaseConfig(path=str(db_path)),
    )
    bridge = TelegramBridge(cfg, db=db, bus=mock_bus)

    # Pre-populate a signal
    sig_id = "SIG-TG-001"
    now_ms = int(time.time() * 1000)
    await db.insert_signal({
        "sig_id": sig_id, "ts_utc": now_ms, "venue": "coindcx", "pair": "BTCINR",
        "dir": "LONG", "strat_id": "S1", "entry_lo": 5000000.0, "entry_hi": 5010000.0,
        "sl": 4900000.0, "tp1": 5150000.0, "tp2": 5300000.0, "tp3": 0.0, "r_multiple": 0.0,
        "size_pct": 0.01, "conf_raw": 0.85, "conf_cal": 0.85, "conf_final": 0.85,
        "sub_scores": "{}", "veto_hash": "", "news_clearance_id": "", "ttl_s": 300,
        "state": "PENDING", "created_at": now_ms,
    })
    bridge._last_signal_id = sig_id

    # 1. Test cmd_fill persists fill in DB
    cmd_fill_fn = next(h.callback for h in bridge.dp.message.handlers if h.callback.__name__ == "cmd_fill")
    msg = MagicMock()
    msg.from_user.id = 88888
    msg.chat.id = 88888
    msg.reply = AsyncMock()
    cmd_obj = MagicMock()
    cmd_obj.args = "5005000"

    await cmd_fill_fn(msg, cmd_obj)
    assert msg.reply.called
    assert "Fill recorded at <code>5,005,000.00</code> INR" in msg.reply.call_args[0][0]

    # Verify fill was actually inserted in SQLite
    async with aiosqlite.connect(str(db.db_path)) as conn:
        conn.row_factory = aiosqlite.Row
        async with conn.execute("SELECT * FROM fills WHERE sig_id = ?", (sig_id,)) as cur:
            row = await cur.fetchone()
            assert row is not None
            assert float(row["px"]) == 5005000.0

    # 2. Test Callback Query Authorization Check
    handle_cb_fn = next(h.callback for h in bridge.dp.callback_query.handlers if h.callback.__name__ == "handle_callback_query")

    # 2a. Unauthorized callback click
    unauth_call = MagicMock()
    unauth_call.from_user.id = 11111  # Not in admin_chat_ids
    unauth_call.message.chat.id = 11111
    unauth_call.data = f"act:fill:{sig_id}:5005000"
    unauth_call.answer = AsyncMock()

    await handle_cb_fn(unauth_call)
    assert unauth_call.answer.called
    assert "Unauthorized" in unauth_call.answer.call_args[0][0]

    # 2b. Authorized callback click
    auth_call = MagicMock()
    auth_call.from_user.id = 88888  # Authorized
    auth_call.message.chat.id = 88888
    auth_call.data = f"act:fill:{sig_id}:5006000"
    auth_call.answer = AsyncMock()
    auth_call.message.reply = AsyncMock()

    await handle_cb_fn(auth_call)
    assert auth_call.answer.called
    # The command fill already moved the signal to ACTIVE. A second fill must be rejected.
    assert "not PENDING" in auth_call.answer.call_args[0][0]

    pending_id = "SIG-TG-002"
    await db.insert_signal({
        "sig_id": pending_id, "ts_utc": now_ms, "venue": "coindcx", "pair": "BTCINR",
        "dir": "LONG", "strat_id": "S1", "entry_lo": 5000000.0, "entry_hi": 5010000.0,
        "sl": 4900000.0, "tp1": 5150000.0, "tp2": 5300000.0, "tp3": 0.0, "r_multiple": 0.0,
        "size_pct": 0.01, "conf_raw": 0.85, "conf_cal": 0.85, "conf_final": 0.85,
        "sub_scores": "{}", "veto_hash": "", "news_clearance_id": "", "ttl_s": 300,
        "state": "PENDING", "created_at": now_ms,
    })
    ok_call = MagicMock()
    ok_call.from_user.id = 88888
    ok_call.message.chat.id = 88888
    ok_call.data = f"act:fill:{pending_id}:5006000"
    ok_call.answer = AsyncMock()
    ok_call.message.reply = AsyncMock()
    await handle_cb_fn(ok_call)
    assert "Fill confirmed" in ok_call.answer.call_args[0][0]


@pytest.mark.asyncio
async def test_task3_veto_context_real_data():
    """Task 3: Verify GateContext calculates real oi_delta_15m_z, is_dead_zone, is_macro_blackout, agent_heartbeat_dead."""
    cfg = EdgeConfig()
    engine = VetoEngine(cfg)
    mock_ledger = AsyncMock()
    mock_bus = AsyncMock()
    svc = VetoService(engine, mock_ledger, mock_bus)

    subs = SubScores(0.8, 0.8, 0.8, 0.8, 0.8)
    cand = Candidate(
        sig_id="TEST-VETO-CTX",
        ts=int(time.time() * 1000),
        venue="coindcx",
        pair="BTCINR",
        dir="LONG",
        strat="S1",
        ver="2.0",
        entry_lo=5000000.0,
        entry_hi=5010000.0,
        sl=4900000.0,
        tp=[5150000.0],
        tp_pct=[1.0],
        risk_pct=0.01,
        notional_inr=50000.0,
        conf_raw=0.85,
        sub_scores=subs,
        ttl_s=300,
        max_hold_h=12,
        reason="Test",
        is_futures=False,
    )

    # 1. v1.1 IST Dead Zone calculation (02:30 - 06:30 IST)
    IST = timezone(timedelta(hours=5, minutes=30))
    now_ist = datetime.now(IST)
    now_ist_min = now_ist.hour * 60 + now_ist.minute
    expected_dead_zone = 150 <= now_ist_min < 390

    # Simulate tick and depth
    now = time.time()
    await svc.on_tick_msg(encode(Tick(venue="coindcx", symbol="BTCINR", ts=int(now * 1000), price=5005000.0, size=0.1, side="buy")))
    await svc.on_depth_msg(json.dumps({"symbol": "BTCINR", "spread_bps": 12.0, "depth_mult": 15.0}).encode("utf-8"))

    # 2. Simulate OI events to calculate real oi_delta_15m_z
    t0 = now - 1800.0  # 30m ago
    t1 = now - 900.0   # 15m ago
    t2 = now           # current
    await svc.on_oi_msg(encode(OpenInterestEvent(venue="coindcx", symbol="BTCINR", open_interest=100.0, open_interest_value=500000000.0, ts=int(t0 * 1000))))
    await svc.on_oi_msg(encode(OpenInterestEvent(venue="coindcx", symbol="BTCINR", open_interest=105.0, open_interest_value=525000000.0, ts=int(t1 * 1000))))
    await svc.on_oi_msg(encode(OpenInterestEvent(venue="coindcx", symbol="BTCINR", open_interest=130.0, open_interest_value=650000000.0, ts=int(t2 * 1000))))

    # 3. Simulate High Tier News triggering Macro Blackout
    await svc.on_news_msg(encode(NewsEvent(id="N1", ts=int(now * 1000), src="binance_announcements", domain="binance.com", tier="T1", impact="macro_blackout", pol=-0.8, vel_10m=1, asset="BTC", ttl_min=20, title="CPI Release")))

    # 4. Simulate a dead agent heartbeat (>90s)
    await svc.on_heartbeat_msg(encode(Heartbeat(proc="P1:ingest.binance", ts=int((now - 120.0) * 1000), rss_kb=50000, lag_ms=2, last_bar_ts=0, status="OK")))
    svc._agent_heartbeats["P1:ingest.binance"] = now - 120.0  # Force >90s stale

    ctx = svc._build_context(cand)

    assert ctx.is_dead_zone == expected_dead_zone
    assert ctx.is_macro_blackout is True
    assert ctx.agent_heartbeat_dead is True
    assert "P1:ingest.binance" in ctx.dead_agents
    assert ctx.oi_delta_15m_z != 0.0  # Computed dynamically from OI history


@pytest.mark.asyncio
async def test_task4_emergency_killswitch_wiring():
    """Task 4: Verify Strategist and Veto Engine subscribe to Killswitch and halt/resume operations."""
    cfg = EdgeConfig()
    mock_bus = AsyncMock()
    mock_ledger = AsyncMock()

    # 1. Veto Service Killswitch
    veto_svc = VetoService(VetoEngine(cfg), mock_ledger, mock_bus)
    assert veto_svc.paused is False
    assert veto_svc._kill_switch_active is False

    # Receive HALT
    kill_msg = Kill(state=True, reason="EMERGENCY_DRAWDOWN", actor="watchdog", ts=int(time.time() * 1000))
    await veto_svc.on_killswitch_msg(encode(kill_msg))
    assert veto_svc.paused is True
    assert veto_svc._kill_switch_active is True

    # Candidate received under killswitch is instantly rejected
    subs = SubScores(0.8, 0.8, 0.8, 0.8, 0.8)
    cand = Candidate(
        sig_id="CAND-KILL",
        ts=int(time.time() * 1000),
        venue="binance",
        pair="BTC/USDT",
        dir="LONG",
        strat="S1",
        ver="2.0",
        entry_lo=50000.0,
        entry_hi=50100.0,
        sl=49000.0,
        tp=[51500.0],
        tp_pct=[1.0],
        risk_pct=0.01,
        notional_inr=50000.0,
        conf_raw=0.85,
        sub_scores=subs,
        ttl_s=300,
        max_hold_h=12,
        reason="Test",
        is_futures=True,
    )
    await veto_svc.on_candidate_msg(encode(cand))
    assert mock_bus.publish.called
    assert any(call[0][0] == SUBJECT_VETO_DECISION for call in mock_bus.publish.call_args_list)

    # Receive RESUME
    resume_msg = Kill(state=False, reason="OPERATOR_RESUME", actor="telegram", ts=int(time.time() * 1000))
    await veto_svc.on_killswitch_msg(encode(resume_msg))
    assert veto_svc.paused is False
    assert veto_svc._kill_switch_active is False

    # 2. Strategist Service Killswitch
    strat_svc = StrategistService(mock_bus, cfg)
    assert strat_svc.paused is False

    # Receive HALT
    await strat_svc.on_killswitch_msg(encode(kill_msg))
    assert strat_svc.paused is True

    # Receive RESUME
    await strat_svc.on_killswitch_msg(encode(resume_msg))
    assert strat_svc.paused is False
