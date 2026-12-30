"""PR10: auto paper-track, slim Telegram menu, dynamic gate count, alert dedup."""

from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from edge.bus.schemas import Candidate, SubScores, TrackerEvent, VetoDecision
from edge.config import DatabaseConfig, EdgeConfig, TelegramConfig
from edge.store.db import Database
from edge.tg.bot import TelegramBridge, format_tracker_alert
from edge.tg.eval_curator import EvalCurator
from edge.tg.menu import SLIM_BOT_COMMANDS, slim_command_names
from edge.tracker.tracker import TradeTracker
from edge.veto.gates import ACTIVE_HARD_GATES, active_hard_gate_count


def _sig(sig_id: str = "PR10-1") -> dict:
    now_ms = int(time.time() * 1000)
    return {
        "sig_id": sig_id,
        "pair": "BTC_USDT",
        "venue": "coindcx",
        "dir": "LONG",
        "strat_id": "S1-BASIS",
        "entry_lo": 100.0,
        "entry_hi": 102.0,
        "sl": 95.0,
        "tp1": 110.0,
        "tp2": 120.0,
        "tp3": 130.0,
        "ttl_s": 300,
        "ts_utc": now_ms,
        "approved_notional": 1000.0,
    }


def _inject_tick(tracker: TradeTracker, price: float, low: float | None = None, high: float | None = None) -> None:
    now_ms = int(time.time() * 1000)
    entry = {
        "price": price,
        "bid": price,
        "ask": price,
        "high_wick": high if high is not None else price,
        "low_wick": low if low is not None else price,
        "local_recv_ts": now_ms,
        "ts": now_ms,
    }
    tracker._tick_cache["BTCUSDT"] = entry
    tracker._tick_cache["BTC_USDT"] = entry


@pytest.mark.asyncio
async def test_signal_registers_without_ack_and_enters_only_on_zone_touch(tmp_path: Path) -> None:
    db = Database(tmp_path / "auto.db")
    await db.init_db()
    tracker = TradeTracker(db=db)
    await tracker.register_signal(_sig())
    assert "PR10-1" in tracker._pending_trades
    assert "PR10-1" not in dict.keys(tracker._active_trades)

    _inject_tick(tracker, price=99.0, low=98.5, high=99.2)
    await tracker.evaluate_active_trades()
    assert "PR10-1" in tracker._pending_trades

    _inject_tick(tracker, price=101.0, low=100.5, high=101.4)
    await tracker.evaluate_active_trades()
    assert "PR10-1" not in tracker._pending_trades
    assert tracker._active_trades["PR10-1"]["state"] == "ACTIVE"
    assert tracker._active_trades["PR10-1"]["entry_price"] == 101.0


@pytest.mark.asyncio
async def test_ttl_expiry_without_zone_touch_is_not_filled(tmp_path: Path) -> None:
    db = Database(tmp_path / "stale.db")
    await db.init_db()
    tracker = TradeTracker(db=db, nats_client=AsyncMock())
    sig = _sig("PR10-STALE")
    await db.insert_signal({**sig, "entry_price": 101.0, "state": "PENDING", "created_at": sig["ts_utc"]})
    await tracker.register_signal(sig)
    tracker._pending_trades["PR10-STALE"]["expiry_ts"] = int(time.time() * 1000) - 1
    events = await tracker.evaluate_active_trades()
    assert "PR10-STALE" not in tracker._pending_trades
    row = await db.get_signal("PR10-STALE")
    assert row is not None
    assert row["state"] == "STALE"
    assert any(evt.state == "STALE" for evt in events)


@pytest.mark.asyncio
async def test_same_bar_sl_before_tp_and_replay_is_idempotent(tmp_path: Path) -> None:
    db = Database(tmp_path / "sltp.db")
    await db.init_db()
    tracker = TradeTracker(db=db)
    sig = _sig("PR10-SLTP")
    await db.insert_signal({**sig, "entry_price": 101.0, "state": "PENDING", "created_at": sig["ts_utc"]})
    await tracker.register_signal(sig)
    assert await tracker.confirm_fill("PR10-SLTP", fill_price=101.0) is True
    assert await tracker.confirm_fill("PR10-SLTP", fill_price=90.0) is False
    assert tracker._active_trades["PR10-SLTP"]["entry_price"] == 101.0

    _inject_tick(tracker, price=101.0, low=94.0, high=111.0)
    events = await tracker.evaluate_active_trades()
    assert events
    assert events[0].state == "SL_HIT"
    row = await db.get_signal("PR10-SLTP")
    assert row is not None
    assert row["state"] == "SL_HIT"

    tracker2 = TradeTracker(db=db)
    await tracker2.sync_from_db()
    await tracker2.register_signal(sig)
    assert "PR10-SLTP" not in tracker2._pending_trades
    assert "PR10-SLTP" not in tracker2._active_trades


@pytest.mark.asyncio
async def test_tp_alerts_dedup_across_restart(tmp_path: Path) -> None:
    db = Database(tmp_path / "alert.db")
    await db.init_db()
    cfg = EdgeConfig(
        telegram=TelegramConfig(enabled=False, chat_id="1", admin_chat_ids=["1"]),
        db=DatabaseConfig(path=str(tmp_path / "alert.db")),
    )
    bridge = TelegramBridge(cfg, db=db)
    evt = TrackerEvent(
        sig_id="PR10-TP1",
        state="TP1_HIT",
        symbol="BTC_USDT",
        dir="LONG",
        current_price=110.0,
        entry_price=101.0,
        current_sl=101.0,
        tp1=110.0,
        tp2=120.0,
        r_multiple=1.5,
        message="TP1",
        ts=int(time.time() * 1000),
    )
    assert await bridge.broadcast_tracker_event(evt) is False
    assert await db.is_tracker_alert_sent("PR10-TP1", "TP1_HIT") is True
    bridge.bot = MagicMock()
    bridge.bot.send_message = AsyncMock()
    assert await bridge.broadcast_tracker_event(evt) is True
    bridge.bot.send_message.assert_not_called()


def test_slim_menu_and_dynamic_gate_count() -> None:
    names = slim_command_names()
    assert names == ("status", "positions", "pnl", "why", "pause", "resume", "kill", "close")
    assert "fill" not in names
    assert "start" not in names
    assert len(SLIM_BOT_COMMANDS) == 8
    assert "G06" not in ACTIVE_HARD_GATES
    assert "G16" not in ACTIVE_HARD_GATES
    assert active_hard_gate_count() == 17
    assert active_hard_gate_count() != 20


def test_card_escapes_special_characters_and_labels_paper() -> None:
    cfg = EdgeConfig()
    curator = EvalCurator(cfg)
    cand = Candidate(
        sig_id="SIG<1>&x",
        ts=int(time.time() * 1000),
        venue="coindcx",
        pair="BTC/<USDT>&X",
        dir="LONG",
        strat="S1-BASIS",
        ver="2.0",
        entry_lo=100.0,
        entry_hi=101.0,
        sl=95.0,
        tp=[110.0, 120.0, 0.0],
        tp_pct=[0.5, 0.5, 0.0],
        risk_pct=0.01,
        notional_inr=1000.0,
        conf_raw=0.9,
        sub_scores=SubScores(0.9, 0.9, 0.9, 0.9, 0.9),
        ttl_s=180,
        max_hold_h=12,
        reason="escape <me> & you",
        is_futures=True,
    )
    dec = VetoDecision(
        sig_id=cand.sig_id,
        ts=cand.ts,
        passed=True,
        action="FIRE_T1",
        conf_raw=0.9,
        conf_cal=0.9,
        conf_final=0.9,
        sub_scores=cand.sub_scores,
        candidate=cand,
        size_multiplier=1.0,
    )
    card = curator.curate(dec).formatted_text
    assert "BTC/&lt;USDT&gt;&amp;X" in card
    assert "SIG&lt;1&gt;&amp;x" in card
    assert "<USDT>" not in card
    assert "Paper track at card prices" in card

    alert = format_tracker_alert(
        TrackerEvent(
            sig_id="SIG<1>",
            state="SL_HIT",
            symbol="BTC/<USDT>",
            dir="LONG",
            current_price=95.0,
            entry_price=100.0,
            current_sl=95.0,
            tp1=110.0,
            tp2=120.0,
            r_multiple=-1.0,
            message="sl",
            ts=1,
        )
    )
    assert "BTC/&lt;USDT&gt;" in alert
    assert "card prices" in alert
    assert "Approx fee/slippage" in alert
