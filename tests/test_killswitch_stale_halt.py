"""Stale JetStream halt replay must not re-freeze a cleared killswitch."""

from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from edge.bus.schemas import Kill, encode
from edge.config import DatabaseConfig, EdgeConfig, TelegramConfig
from edge.health.watchdog import Watchdog
from edge.store.db import Database, stale_halt_superseded
from edge.tg.bot import TelegramBridge
from edge.veto.gates import VetoEngine
from edge.veto.ledger import VetoLedger
from edge.veto.main import VetoService


@pytest.mark.asyncio
async def test_stale_halt_superseded_only_when_db_cleared_later(tmp_path: Path) -> None:
    db = Database(tmp_path / "ks.db")
    await db.init_db()
    halt_ts = int(time.time() * 1000) - 5_000
    await db.set_config("killswitch", "1")
    assert await stale_halt_superseded(db.db_path, halt_ts) is False

    await db.set_config("killswitch", "0")
    assert await stale_halt_superseded(db.db_path, halt_ts) is True
    assert await stale_halt_superseded(db.db_path, int(time.time() * 1000) + 10_000) is False
    assert await stale_halt_superseded(tmp_path / "missing.db", halt_ts) is False


@pytest.mark.asyncio
async def test_replayed_halt_does_not_relatch_cleared_killswitch(tmp_path: Path) -> None:
    db_path = tmp_path / "replay.db"
    db = Database(db_path)
    await db.init_db()
    halt = Kill(state=True, reason="readonly_db", actor="watchdog", ts=int(time.time() * 1000) - 2_000, action="KILL")
    await db.set_config("killswitch", "0")

    cfg = EdgeConfig(db=DatabaseConfig(path=str(db_path)))
    veto = VetoService(VetoEngine(cfg), VetoLedger(str(db_path)), AsyncMock())
    await veto.on_killswitch_msg(encode(halt))
    assert veto.paused is False
    assert await db.get_config("killswitch") == "0"

    watchdog = Watchdog(db=db)
    await watchdog.on_killswitch_msg(encode(halt))
    assert watchdog._kill_active is False
    assert await db.get_config("killswitch") == "0"

    bridge = TelegramBridge(
        EdgeConfig(
            telegram=TelegramConfig(enabled=False),
            db=DatabaseConfig(path=str(db_path)),
        ),
        db=db,
    )
    bridge.paused = False
    await bridge.on_killswitch_msg(encode(halt))
    assert bridge.paused is False


@pytest.mark.asyncio
async def test_newer_halt_still_fail_closed(tmp_path: Path) -> None:
    db = Database(tmp_path / "newhalt.db")
    await db.init_db()
    await db.set_config("killswitch", "0")
    halt = Kill(state=True, reason="fresh", actor="watchdog", ts=int(time.time() * 1000) + 1_000, action="KILL")
    watchdog = Watchdog(db=db)
    await watchdog.on_killswitch_msg(encode(halt))
    assert watchdog._kill_active is True
    assert await db.get_config("killswitch") == "1"


@pytest.mark.asyncio
async def test_status_reports_local_pause_when_db_is_clear(tmp_path: Path) -> None:
    db_path = tmp_path / "status.db"
    db = Database(db_path)
    await db.init_db()
    await db.insert_metric(ts=int(time.time() * 1000), rss_kb=51200, lag_ms=2, feed_state="{}", tick_rate=1.0)
    await db.set_config("killswitch", "0")
    cfg = EdgeConfig(
        telegram=TelegramConfig(enabled=True, bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11", admin_chat_ids=["77777"]),
        db=DatabaseConfig(path=str(db_path)),
    )
    bridge = TelegramBridge(cfg, db=db)
    bridge.paused = True
    cmd_status = next(h.callback for h in bridge.dp.message.handlers if h.callback.__name__ == "cmd_status")
    msg = MagicMock()
    msg.from_user = SimpleNamespace(id=77777)
    msg.reply = AsyncMock()
    await cmd_status(msg)
    text = msg.reply.call_args[0][0]
    assert "PAUSED (Emissions Frozen)" in text
    assert "local_pause=1" in text
    assert "DB=0" in text
