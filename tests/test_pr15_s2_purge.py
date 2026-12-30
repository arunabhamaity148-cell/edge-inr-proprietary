"""PR15: S2-SWEEP purge, stale YAML keys, and legacy paper rows."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml

from edge.config import DatabaseConfig, EdgeConfig, TelegramConfig, load_config
from edge.store.db import Database
from edge.tg.bot import TelegramBridge
from edge.tg.menu import slim_command_names
from edge.tracker.tracker import TradeTracker
from edge.veto.gates import active_hard_gate_count

ROOT = Path(__file__).resolve().parents[1]


def test_s2_scanner_file_and_yaml_keys_are_gone() -> None:
    assert not (ROOT / "edge/strategies/s2_sweep.py").exists()
    yaml_text = (ROOT / "config/edge.yaml").read_text(encoding="utf-8")
    for key in (
        "s2_a_t_sniper_min",
        "s2_rvol_tod_min",
        "s2_sweep_min_atr",
        "s2_sweep_max_atr",
    ):
        assert key not in yaml_text
    strategist = (ROOT / "edge/strategist/main.py").read_text(encoding="utf-8")
    assert "SweepFailScanner" not in strategist
    assert "S2-SWEEP" not in strategist
    cfg = load_config("config/edge.yaml")
    assert cfg.edges_2027.s7_cascade_enabled is True
    assert cfg.edges_2027.s8_funding_oi_enabled is False
    assert cfg.edges_2027.s9_inr_flow_enabled is False
    assert cfg.edges_2027.s10_macro_session_enabled is False
    assert cfg.sniper_v13.max_daily_signals == 3
    assert active_hard_gate_count() == 17
    assert slim_command_names() == (
        "status",
        "positions",
        "pnl",
        "why",
        "pause",
        "resume",
        "kill",
        "close",
    )


def test_stale_s2_yaml_keys_are_ignored_with_warning(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    raw = yaml.safe_load((ROOT / "config/edge.yaml").read_text(encoding="utf-8"))
    raw["sniper_v13"]["s2_a_t_sniper_min"] = 0.35
    raw["sniper_v13"]["s2_rvol_tod_min"] = 1.35
    raw["sniper_v13"]["s2_sweep_min_atr"] = 0.15
    raw["sniper_v13"]["s2_sweep_max_atr"] = 0.90
    stale = tmp_path / "edge.yaml"
    stale.write_text(yaml.safe_dump(raw), encoding="utf-8")
    with caplog.at_level(logging.WARNING, logger="edge.config"):
        cfg = load_config(stale)
    assert cfg.sniper_v13.s5_a_t_sniper_min == raw["sniper_v13"]["s5_a_t_sniper_min"]
    assert not hasattr(cfg.sniper_v13, "s2_a_t_sniper_min")
    assert "Ignoring removed S2 config keys" in caplog.text
    assert "s2_rvol_tod_min" in caplog.text


def _legacy_s2_row(**overrides) -> dict:
    now_ms = int(time.time() * 1000)
    row = {
        "sig_id": "S2-SHORT-BCHUSDT-legacy",
        "ts_utc": now_ms,
        "venue": "binance",
        "pair": "BCHUSDT",
        "dir": "SHORT",
        "strat_id": "S2-SWEEP",
        "entry_lo": 183.64,
        "entry_hi": 184.69,
        "entry_price": 184.16,
        "sl": 186.39,
        "initial_sl": 186.39,
        "tp1": 180.73,
        "tp2": 178.67,
        "tp3": 0.0,
        "r_multiple": 0.0,
        "size_pct": 0.005,
        "approved_risk_pct": 0.005,
        "approved_notional": 1000.0,
        "ttl_s": 900,
        "state": "ACTIVE",
        "created_at": now_ms,
    }
    row.update(overrides)
    return row


@pytest.mark.asyncio
async def test_legacy_s2_row_tracks_to_close_and_renders(tmp_path: Path) -> None:
    db = Database(str(tmp_path / "legacy_s2.db"))
    await db.init_schema()
    await db.insert_signal(_legacy_s2_row())

    tracker = TradeTracker(db=db)
    await tracker.sync_from_db()
    assert "S2-SHORT-BCHUSDT-legacy" in tracker._active_trades
    assert tracker._active_trades["S2-SHORT-BCHUSDT-legacy"]["strat_id"] == "S2-SWEEP"

    now_ms = int(time.time() * 1000)
    tick = {
        "price": 186.50,
        "bid": 186.50,
        "ask": 186.50,
        "high_wick": 186.50,
        "low_wick": 186.40,
        "local_recv_ts": now_ms,
        "ts": now_ms,
    }
    tracker._tick_cache["BCHUSDT"] = tick
    events = await tracker.evaluate_active_trades()
    assert events
    assert events[0].state == "SL_HIT"
    closed = await db.get_signal("S2-SHORT-BCHUSDT-legacy")
    assert closed is not None
    assert closed["state"] == "SL_HIT"
    assert closed["strat_id"] == "S2-SWEEP"

    cfg = EdgeConfig(
        telegram=TelegramConfig(
            enabled=True,
            bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
            admin_chat_ids=[99999],
        ),
        db=DatabaseConfig(path=str(tmp_path / "legacy_s2.db")),
    )
    bridge = TelegramBridge(cfg, db=db)

    await db.insert_signal(_legacy_s2_row(sig_id="S2-SHORT-BCHUSDT-open", state="ACTIVE"))
    pos_handler = next(h.callback for h in bridge.dp.message.handlers if h.callback.__name__ == "cmd_positions")
    pos_msg = MagicMock()
    pos_msg.from_user.id = 99999
    pos_msg.chat.id = 99999
    pos_msg.reply = AsyncMock()
    await pos_handler(pos_msg)
    pos_text = pos_msg.reply.call_args[0][0]
    assert "S2-SHORT-BCHUSDT-open" in pos_text
    assert "S2-SWEEP" in pos_text

    pnl_handler = next(h.callback for h in bridge.dp.message.handlers if h.callback.__name__ == "cmd_pnl")
    pnl_msg = MagicMock()
    pnl_msg.from_user.id = 99999
    pnl_msg.chat.id = 99999
    pnl_msg.reply = AsyncMock()
    await pnl_handler(pnl_msg)
    pnl_text = pnl_msg.reply.call_args[0][0]
    assert "Closed <code>1</code>" in pnl_text
