"""Batch 2 P0 Regression Tests: P0-3 (Tracker/PnL/replay/FX/finite) & P0-6 (Async DB/TG/Killswitch)."""

from __future__ import annotations

import asyncio
import dataclasses
import math
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from edge.bus.schemas import Candidate, JournalAck, Kill, OrderFill, SubScores, VetoDecision, encode
from edge.config import load_config
from edge.risk.pnl_ledger import PnLLedger
from edge.store.db import init_db
from edge.tg.bot import TelegramBridge
from edge.tg.eval_curator import EvalCurator
from edge.tracker.main import TrackerService
from edge.tracker.state_machine import TradeState, TradeStateMachine
from edge.tracker.tracker import TradeTracker
from edge.veto.gates import VetoEngine
from edge.veto.ledger import VetoLedger
from edge.veto.main import VetoService


@pytest.mark.asyncio
async def test_p0_3_auto_tp1_tp2_be_partial_qty_sums_to_100_percent(tmp_path):
    """Auto TP1 (50%) -> TP2 (30%) -> BE_HIT (20%) records exact remaining_qty legs to PnLLedger."""
    db_path = tmp_path / "tp_partial.db"
    db = await init_db(db_path)
    ledger = PnLLedger(db_path=db_path, default_equity_usd=10000.0)
    await ledger.initialize()

    tracker = TradeTracker(db=db, pnl_ledger=ledger)
    sig = {
        "sig_id": "AUTO-PARTIAL-1",
        "ts_utc": 1_763_600_000_000,
        "venue": "binance",
        "pair": "BTC/USDT:USDT",
        "dir": "LONG",
        "strat_id": "S2-SWEEP",
        "entry_lo": 100.0,
        "entry_hi": 100.0,
        "sl": 95.0,
        "initial_sl": 95.0,
        "tp1": 110.0,
        "tp2": 120.0,
        "approved_notional": 1000.0,  # 10.0 qty
        "ttl_s": 600,
    }
    await db.insert_signal(sig)
    await tracker.register_signal(sig)
    await tracker.confirm_fill("AUTO-PARTIAL-1", fill_price=100.0, fill_qty=10.0)

    # TP1 hit -> 50% (5.0 qty) booked at 110.0, remaining_qty becomes 5.0
    tracker._tick_cache["BTC_USDT"] = {
        "price": 110.5,
        "bid": 110.5,
        "ask": 110.5,
        "high_wick": 110.5,
        "low_wick": 100.5,
        "local_recv_ts": int(__import__("time").time() * 1000),
    }
    await tracker.evaluate_active_trades()
    assert tracker._active_trades["AUTO-PARTIAL-1"]["remaining_qty"] == pytest.approx(5.0)

    # TP2 hit -> 30% (3.0 qty) booked at 120.5, remaining_qty becomes 2.0
    tracker._tick_cache["BTC_USDT"].update({
        "price": 120.5,
        "bid": 120.5,
        "ask": 120.5,
        "high_wick": 120.5,
        "low_wick": 111.0,
        "local_recv_ts": int(__import__("time").time() * 1000),
    })
    await tracker.evaluate_active_trades()
    assert tracker._active_trades["AUTO-PARTIAL-1"]["remaining_qty"] == pytest.approx(2.0)

    # Trailed SL (TP1=110.0) hit -> BE_HIT books remaining 20% (2.0 qty)
    tracker._tick_cache["BTC_USDT"].update({
        "price": 109.5,
        "bid": 109.5,
        "ask": 109.5,
        "high_wick": 115.0,
        "low_wick": 109.5,
        "local_recv_ts": int(__import__("time").time() * 1000),
    })
    await tracker.evaluate_active_trades()
    assert "AUTO-PARTIAL-1" not in tracker._active_trades

    async with db.connect() as conn:
        async with conn.execute("SELECT SUM(qty) FROM pnl_ledger WHERE sig_id = 'AUTO-PARTIAL-1'") as cur:
            row = await cur.fetchone()
    assert row is not None and row[0] == pytest.approx(10.0)


@pytest.mark.asyncio
async def test_p0_3_manual_sl_after_tp1_uses_remaining_qty_and_rejects_rejected_fill(tmp_path):
    """Manual /sl after /tp1 only books remaining 50%, REJECTED OrderFill is dropped, and settled replay is blocked."""
    db_path = tmp_path / "manual_sl.db"
    db = await init_db(db_path)
    ledger = PnLLedger(db_path=db_path, default_equity_usd=10000.0)
    await ledger.initialize()

    tracker = TradeTracker(db=db, pnl_ledger=ledger)
    svc = TrackerService(tracker=tracker, db=db, bus=None, pnl_ledger=ledger)

    sig = {
        "sig_id": "MAN-SL-1",
        "ts_utc": 1_763_600_000_000,
        "venue": "binance",
        "pair": "ETH/USDT:USDT",
        "dir": "LONG",
        "strat_id": "S2-SWEEP",
        "entry_lo": 2000.0,
        "entry_hi": 2000.0,
        "sl": 1900.0,
        "initial_sl": 1900.0,
        "tp1": 2200.0,
        "tp2": 2400.0,
        "approved_notional": 20000.0,  # 10.0 qty
        "ttl_s": 600,
    }
    await db.insert_signal(sig)
    await tracker.register_signal(sig)

    # REJECTED OrderFill must NOT activate PENDING trade
    rej_fill = OrderFill(
        order_id="O-REJ",
        sig_id="MAN-SL-1",
        symbol="ETHUSDT",
        venue="binance",
        fill_price=2000.0,
        fill_qty=10.0,
        status="REJECTED",
    )
    await svc.on_execution_fill_msg(encode(rej_fill))
    assert "MAN-SL-1" in tracker._pending_trades
    assert not dict.__contains__(tracker._active_trades, "MAN-SL-1")

    # Valid FILL confirms 10.0 qty
    ok_fill = OrderFill(
        order_id="O-OK",
        sig_id="MAN-SL-1",
        symbol="ETHUSDT",
        venue="binance",
        fill_price=2000.0,
        fill_qty=10.0,
        status="FILLED",
    )
    await svc.on_execution_fill_msg(encode(ok_fill))
    assert "MAN-SL-1" in tracker._active_trades

    # Manual /tp1 books 5.0 qty
    await svc.on_journal_ack_msg(encode(JournalAck(sig_id="MAN-SL-1", action="TP1", tp_stage=1, price=2200.0, ts=100)))
    # Manual /sl closes remaining 5.0 qty (NOT 10.0!)
    await svc.on_journal_ack_msg(encode(JournalAck(sig_id="MAN-SL-1", action="SL", price=2003.0, ts=200)))

    async with db.connect() as conn:
        async with conn.execute("SELECT SUM(qty) FROM pnl_ledger WHERE sig_id = 'MAN-SL-1'") as cur:
            row = await cur.fetchone()
    assert row is not None and row[0] == pytest.approx(10.0)

    # Replaying register_signal for already-CLOSED DB signal must be ignored
    await tracker.register_signal(sig)
    assert "MAN-SL-1" not in tracker._pending_trades


@pytest.mark.asyncio
async def test_p0_3_inr_conversion_and_non_finite_guards(tmp_path):
    """PnLLedger converts INR-denominated symbols via usdt_inr and rejects NaN/<=0; StateMachine fails closed."""
    db_path = tmp_path / "inr_pnl.db"
    await init_db(db_path)
    ledger = PnLLedger(db_path=db_path, default_equity_usd=10000.0, default_usdt_inr=90.0)
    await ledger.initialize()

    rec = await ledger.record_trade(
        sig_id="INR-1",
        venue="coindcx",
        symbol="BTC/INR",
        direction="LONG",
        entry_px=900_000.0,
        exit_px=909_000.0,  # +9,000 INR -> +100 USD at fx=90
        qty=1.0,
        usdt_inr=90.0,
    )
    assert rec["net_pnl_usd"] == pytest.approx(100.0)

    with pytest.raises(ValueError):
        await ledger.record_trade(
            sig_id="BAD-NAN",
            venue="binance",
            symbol="BTCUSDT",
            direction="LONG",
            entry_px=float("nan"),
            exit_px=100.0,
            qty=1.0,
        )

    bad_res = TradeStateMachine.evaluate_step(
        direction="LONG",
        entry_price=100.0,
        initial_sl=95.0,
        current_sl=95.0,
        tp1=110.0,
        tp2=120.0,
        current_price=float("nan"),
        current_state=TradeState.ACTIVE.value,
    )
    assert bad_res.transitioned is False
    assert math.isclose(bad_res.r_multiple, 0.0)


@pytest.mark.asyncio
async def test_p0_6_async_db_queries_callback_len_equity_usd_and_delay_pause(tmp_path, monkeypatch):
    """Verify Veto async DB risk query, <=64B callback_data, equity_usd=equity_inr/fx, and delay pause check."""
    cfg = load_config("config/edge.yaml")
    cfg = dataclasses.replace(
        cfg,
        db=dataclasses.replace(cfg.db, path=str(tmp_path / "p06.db")),
        risk=dataclasses.replace(cfg.risk, equity_inr=900_000.0, default_usdt_inr=90.0),
        telegram=dataclasses.replace(cfg.telegram, post_close_delay_sec=1),
    )
    db = await init_db(cfg.db.path)

    # 1. EvalCurator: equity_usd == 10,000 USD and callback_data <= 64 bytes even with long sig_id
    curator = EvalCurator(cfg)
    long_sig_id = "S6-NEWYORK-SHORT-AVAXUSDT_USDT-1763625600000123456789"
    cand = Candidate(
        sig_id=long_sig_id,
        ts=1_763_625_600_000,
        venue="binance",
        pair="AVAX/USDT:USDT",
        dir="SHORT",
        strat="S6-ORB",
        ver="1.0",
        entry_lo=25.0,
        entry_hi=25.0,
        sl=26.0,
        tp=[23.2, 22.8, 0.0],
        tp_pct=[0.6, 0.4, 0.0],
        risk_pct=0.01,
        notional_inr=1000.0,
        conf_raw=0.85,
        sub_scores=SubScores(setup=0.85, align=0.85, regime=0.85, rail=0.85, news=0.95),
        ttl_s=600,
        max_hold_h=12,
        reason="test",
        inval=["none"],
        feature_vector=[1.0],
        is_futures=True,
    )
    dec = VetoDecision(
        sig_id=long_sig_id,
        ts=1_763_625_600_000,
        passed=True,
        action="SIGNAL",
        conf_raw=0.85,
        conf_cal=0.85,
        conf_final=0.85,
        sub_scores=cand.sub_scores,
        candidate=cand,
        approved_notional=1000.0,
        approved_risk_pct=0.01,
    )
    curated = curator.curate(dec)
    assert curated.inline_keyboard is not None
    for row in curated.inline_keyboard.inline_keyboard:
        for btn in row:
            assert btn.callback_data is not None
            assert len(btn.callback_data.encode("utf-8")) <= 64
    assert "0.1x" in curated.formatted_text  # 1000 / 10000 == 0.1x (not 5555.56)

    # 2. Veto async DB risk metrics works cleanly on event loop
    ledger = VetoLedger(db_path=cfg.db.path)
    bus = SimpleNamespace(publish=AsyncMock())
    veto_svc = VetoService(VetoEngine(cfg), ledger, bus)
    open_pos, _week_cnt, _opp, _risk = await veto_svc._query_db_risk_metrics_async("AVAX/USDT:USDT", "SHORT")
    assert open_pos == 0

    # 3. TelegramBridge: pause arriving during T+15s delay aborts broadcast & preserves _last_signal_id
    bridge = TelegramBridge(cfg, ledger=ledger, db=db, bus=bus)
    bridge._force_delay_in_test = True

    async def _pause_during_sleep(_s: float) -> None:
        await bridge.on_killswitch_msg(encode(Kill(state=True, reason="test", actor="op", ts=1, action="PAUSE")))

    monkeypatch.setattr(asyncio, "sleep", _pause_during_sleep)
    sent = await bridge.broadcast_signal(dec)
    assert sent is False
    assert bridge._last_signal_id is None

    # 4. tg/main.py & tracker/main.py wire SUBJECT_CMD_KILLSWITCH with deliver_policy="last"
    assert 'deliver_policy="last"' in Path("edge/tg/main.py").read_text(encoding="utf-8")
    assert 'deliver_policy="last"' in Path("edge/tracker/main.py").read_text(encoding="utf-8")
