"""PR13: live /positions R, suggested size, and MFE init backoff."""

from __future__ import annotations

import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from edge.config import DatabaseConfig, EdgeConfig, TelegramConfig
from edge.store.db import Database
from edge.strategist.main import StrategistService
from edge.tg.bot import TelegramBridge


async def _bridge(tmp_path) -> tuple[TelegramBridge, Database]:
    db_path = tmp_path / "pos.db"
    db = Database(str(db_path))
    await db.init_schema()
    cfg = EdgeConfig(
        telegram=TelegramConfig(enabled=True, bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11", admin_chat_ids=[99999]),
        db=DatabaseConfig(path=str(db_path)),
    )
    return TelegramBridge(cfg, db=db), db


async def _positions_reply(bridge: TelegramBridge) -> str:
    handler = next(h.callback for h in bridge.dp.message.handlers if h.callback.__name__ == "cmd_positions")
    msg = MagicMock()
    msg.from_user.id = 99999
    msg.chat.id = 99999
    msg.reply = AsyncMock()
    await handler(msg)
    return msg.reply.call_args[0][0]


def _active_signal(**overrides) -> dict:
    now_ms = int(time.time() * 1000)
    row = {
        "sig_id": "S2-SHORT-BCHUSDT-1",
        "ts_utc": now_ms,
        "venue": "binance",
        "pair": "BCH/USDT",
        "dir": "SHORT",
        "strat_id": "S2-SWEEP",
        "entry_lo": 183.64,
        "entry_hi": 184.69,
        "entry_price": 184.16,
        "sl": 186.39,
        "initial_sl": 186.39,
        "tp1": 180.73,
        "tp2": 178.67,
        "r_multiple": 0.0,
        "size_pct": 0.005,
        "approved_risk_pct": 0.005,
        "state": "ACTIVE",
        "created_at": now_ms,
    }
    row.update(overrides)
    return row


@pytest.mark.asyncio
async def test_positions_short_live_r_and_suggested_size(tmp_path) -> None:
    bridge, db = await _bridge(tmp_path)
    await db.insert_signal(_active_signal())
    bridge.record_market_price("BCHUSDT", 184.32, venue="binance")
    reply = await _positions_reply(bridge)
    assert "R: <code>-0.07R</code>" in reply
    assert "Suggested risk: <code>0.50%</code>" in reply
    assert "0.0%" not in reply
    assert "STALE" not in reply
    assert "-0.09%" in reply or "-0.08%" in reply


@pytest.mark.asyncio
async def test_positions_long_live_r(tmp_path) -> None:
    bridge, db = await _bridge(tmp_path)
    await db.insert_signal(
        _active_signal(
            sig_id="LONG-1",
            dir="LONG",
            pair="BTC/USDT",
            entry_lo=100.0,
            entry_hi=100.0,
            entry_price=100.0,
            sl=98.0,
            initial_sl=98.0,
            tp1=103.0,
            tp2=105.0,
        )
    )
    bridge.record_market_price("BTCUSDT", 101.0, venue="binance")
    reply = await _positions_reply(bridge)
    assert "R: <code>+0.50R</code>" in reply
    assert "+1.00%" in reply


@pytest.mark.asyncio
async def test_positions_marks_stale_tick(tmp_path) -> None:
    bridge, db = await _bridge(tmp_path)
    await db.insert_signal(_active_signal())
    bridge.record_market_price("BCHUSDT", 184.32, venue="binance")
    for key in list(bridge._latest_mid_ts):
        bridge._latest_mid_ts[key] = time.time() - 90.0
    reply = await _positions_reply(bridge)
    assert "STALE" in reply
    assert "R: <code>-0.07R</code>" in reply


@pytest.mark.asyncio
async def test_positions_zero_size_falls_back_to_suggested_risk(tmp_path) -> None:
    bridge, db = await _bridge(tmp_path)
    await db.insert_signal(_active_signal(size_pct=0.0, approved_risk_pct=0.0))
    bridge.record_market_price("BCHUSDT", 184.32, venue="binance")
    reply = await _positions_reply(bridge)
    assert "Suggested risk:" in reply
    assert "0.0%" not in reply


def test_mfe_init_backs_off_and_warns_once(monkeypatch, caplog) -> None:
    calls = {"n": 0}

    class Boom:
        def __init__(self, path: str) -> None:
            calls["n"] += 1
            raise OSError("readonly database")

    monkeypatch.setattr("edge.strategist.main.MfeMaeTracker", Boom)
    svc = StrategistService(bus=MagicMock(), config=EdgeConfig(db=DatabaseConfig(path="/tmp/edge-mfe-test.db")))
    with caplog.at_level("WARNING"):
        assert svc._get_mfe_tracker() is None
        assert svc._get_mfe_tracker() is None
        assert svc._get_mfe_tracker() is None
    assert calls["n"] == 1
    warnings = [rec for rec in caplog.records if "MFE_MAE" in rec.message]
    assert len(warnings) == 1
    assert "/tmp/edge-mfe-test.db" in warnings[0].message
    assert "user=" in warnings[0].message
