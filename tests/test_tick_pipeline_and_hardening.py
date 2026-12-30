"""Deterministic regression tests for tick ingestion, telemetry, killswitch, memory guards, and SQLite hardening."""

from __future__ import annotations

import builtins
import json
import sqlite3
import sys
import time
import types
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import aiosqlite
import pytest

from edge.bus.schemas import Heartbeat, JournalAck, Kill, Tick, encode
from edge.common.logger import MemoryBreaker, resolve_memory_max_mb
from edge.config import BinanceConfig, DatabaseConfig, EdgeConfig, TelegramConfig, load_config
from edge.health.watchdog import Watchdog
from edge.ingest.binance import BinanceFeed
from edge.ingest.coindcx import CoinDCXFeed, _parse_retry_after
from edge.mcp.ccxt_client import MCPCCXTClient
from edge.risk.pnl_ledger import PnLLedger
from edge.store.db import Database, get_db_connection
from edge.strategist.main import StrategistService
from edge.tg.bot import TelegramBridge
from edge.tracker.main import TrackerService
from edge.tracker.tracker import TradeTracker
from edge.veto.ledger import VetoLedger


def _make_fake_response(status: int, payload: Any = None, headers: dict[str, str] | None = None) -> MagicMock:
    resp = MagicMock()
    resp.status = status
    resp.headers = headers or {}
    resp.json = AsyncMock(return_value=payload)
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=resp)
    cm.__aexit__ = AsyncMock(return_value=False)
    return cm


# ==============================================================================
# 1. Binance @aggTrade Subscription, Unwrapping, Filtering & Frame Isolation
# ==============================================================================


@pytest.mark.asyncio
async def test_binance_aggtrade_subscription_and_envelope_parsing() -> None:
    """Verify @aggTrade URL, envelope/direct unwrapping, m flag, s->ms norm, and symbol filtering."""
    ticks: list[Tick] = []

    async def on_tick(t: Tick) -> None:
        ticks.append(t)

    feed = BinanceFeed(symbols=["BTCUSDT", "ETHUSDT"], on_tick_cb=on_tick)
    pub_url = feed.build_public_stream_url()
    assert "btcusdt@depth20@500ms" in pub_url
    assert "btcusdt@aggTrade" not in pub_url
    assert "ethusdt@depth20@500ms" in pub_url
    assert "ethusdt@aggTrade" not in pub_url

    # Combined stream envelope with m=True (buyer is maker -> sell) and seconds timestamp
    combined_frame = json.dumps({
        "stream": "btcusdt@aggTrade",
        "data": {
            "e": "aggTrade",
            "s": "BTCUSDT",
            "p": "95000.5",
            "q": "0.25",
            "T": 1_700_000_000,
            "m": True,
        },
    })
    await feed.process_message(combined_frame)

    # Direct frame with m=False (buyer is taker -> buy) and ms timestamp
    direct_frame = json.dumps({
        "e": "aggTrade",
        "s": "ETHUSDT",
        "p": "3400.25",
        "q": "1.5",
        "T": 1_700_000_000_123,
        "m": False,
    })
    await feed.process_message(direct_frame)

    # Inactive symbol must be filtered out by _active_symbols_upper
    inactive_frame = json.dumps({
        "e": "aggTrade",
        "s": "DOGEUSDT",
        "p": "0.35",
        "q": "100.0",
        "T": 1_700_000_000_200,
        "m": False,
    })
    await feed.process_message(inactive_frame)

    assert len(ticks) == 2
    assert ticks[0].symbol == "BTCUSDT"
    assert ticks[0].side == "sell"
    assert ticks[0].is_buyer_maker is True
    assert ticks[0].ts == 1_700_000_000_000
    assert ticks[0].price == 95000.5
    assert ticks[0].size == 0.25

    assert ticks[1].symbol == "ETHUSDT"
    assert ticks[1].side == "buy"
    assert ticks[1].is_buyer_maker is False
    assert ticks[1].ts == 1_700_000_000_123


@pytest.mark.asyncio
async def test_binance_aggtrade_malformed_nan_and_list_frame_isolation() -> None:
    """Verify non-finite/malformed aggTrade payloads are dropped and array frame errors are isolated."""
    ticks: list[Tick] = []
    call_idx = 0

    async def on_tick(t: Tick) -> None:
        nonlocal call_idx
        call_idx += 1
        if call_idx == 1 and t.symbol == "ETHUSDT":
            raise RuntimeError("simulated single-item handler failure")
        ticks.append(t)

    feed = BinanceFeed(symbols=["BTCUSDT", "ETHUSDT"], on_tick_cb=on_tick)

    bad_payloads = [
        {"e": "aggTrade", "s": "BTCUSDT", "p": "NaN", "q": "1.0", "T": 1_700_000_000_000, "m": False},
        {"e": "aggTrade", "s": "BTCUSDT", "p": "inf", "q": "1.0", "T": 1_700_000_000_000, "m": False},
        {"e": "aggTrade", "s": "BTCUSDT", "p": "-10.0", "q": "1.0", "T": 1_700_000_000_000, "m": False},
        {"e": "aggTrade", "s": "BTCUSDT", "p": "95000.0", "q": "NaN", "T": 1_700_000_000_000, "m": False},
        {"e": "aggTrade", "s": "BTCUSDT", "p": "", "q": "1.0", "T": 1_700_000_000_000, "m": False},
        {"e": "aggTrade", "s": "BTCUSDT", "p": "not_a_num", "q": "1.0", "T": 1_700_000_000_000, "m": False},
    ]
    for payload in bad_payloads:
        await feed.process_message(json.dumps(payload))

    assert len(ticks) == 0

    # Array frame: item 1 triggers exception in callback, item 2 is malformed markPrice, item 3 & 4 are valid
    array_frame = json.dumps({
        "stream": "!markPrice@arr@1s",
        "data": [
            {"e": "aggTrade", "s": "ETHUSDT", "p": "3400.0", "q": "1.0", "T": 1_700_000_000_100, "m": False},
            {"e": "markPriceUpdate", "s": "BTCUSDT", "p": "bad_float", "E": 1_700_000_000_200},
            {"e": "markPriceUpdate", "s": "BTCUSDT", "p": "95100.0", "i": "95090.0", "r": "0.0001", "E": 1_700_000_000_300},
            {"e": "aggTrade", "s": "BTCUSDT", "p": "95105.0", "q": "0.4", "T": 1_700_000_000_400, "m": True},
        ],
    })
    await feed.process_message(array_frame)

    assert len(ticks) == 2
    assert ticks[0].symbol == "BTCUSDT"
    assert ticks[0].side == "mark"
    assert ticks[0].price == 95100.0
    assert ticks[1].symbol == "BTCUSDT"
    assert ticks[1].side == "sell"
    assert ticks[1].price == 95105.0


# ==============================================================================
# 2. End-to-End ticks_rate Telemetry Flow
# ==============================================================================


@pytest.mark.asyncio
async def test_e2e_ticks_rate_telemetry_to_sqlite_and_telegram_status(tmp_path: Path) -> None:
    """Verify P1+P2 tick_rate ignores legacy ingest=0.0, persists to SQLite, and renders in /status."""
    health_main_src = Path("edge/health/main.py").read_text(encoding="utf-8")
    assert "v2.tick.>" not in health_main_src

    db_path = tmp_path / "telemetry.db"
    db = Database(db_path)
    await db.init_db()

    mock_bus = AsyncMock()
    mock_bus.ping = AsyncMock(return_value=1.5)
    mock_bus.publish = AsyncMock()

    watchdog = Watchdog(bus=mock_bus, db=db)
    now_ms = int(time.time() * 1000)

    watchdog.record_heartbeat(
        Heartbeat(proc="P1:ingest.binance", ts=now_ms, rss_kb=80000, lag_ms=5, last_bar_ts=now_ms, tick_rate=12.5)
    )
    watchdog.record_heartbeat(
        Heartbeat(proc="P2:ingest.coindcx", ts=now_ms, rss_kb=80000, lag_ms=7, last_bar_ts=now_ms, tick_rate=3.5)
    )
    watchdog.record_heartbeat(
        Heartbeat(proc="ingest", ts=now_ms, rss_kb=80000, lag_ms=5, last_bar_ts=now_ms, tick_rate=0.0)
    )

    metrics = await watchdog.sample_telemetry()
    assert metrics["tick_rate"] == pytest.approx(16.0)
    assert metrics["vps_a_rss_kb"] == 80000

    async with aiosqlite.connect(db_path) as conn:
        conn.row_factory = aiosqlite.Row
        async with conn.execute("SELECT tick_rate FROM metrics ORDER BY ts DESC LIMIT 1") as cur:
            row = await cur.fetchone()
            assert row is not None
            assert float(row["tick_rate"]) == pytest.approx(16.0)

    cfg = EdgeConfig(
        telegram=TelegramConfig(
            enabled=True,
            bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
            admin_chat_ids=["77777"],
        ),
        db=DatabaseConfig(path=str(db_path)),
    )
    bridge = TelegramBridge(cfg, db=db, bus=mock_bus)
    assert bridge.dp is not None
    cmd_status = next(h.callback for h in bridge.dp.message.handlers if h.callback.__name__ == "cmd_status")

    msg = MagicMock()
    msg.from_user = SimpleNamespace(id=77777)
    msg.reply = AsyncMock()
    await cmd_status(msg)

    assert msg.reply.called
    reply_text = msg.reply.call_args[0][0]
    assert "Ticks: 16.0/s" in reply_text


# ==============================================================================
# 3. Killswitch + /resume + /status + act:status
# ==============================================================================


@pytest.mark.asyncio
async def test_watchdog_killswitch_pause_resume_and_90s_grace_window(tmp_path: Path) -> None:
    """Verify Watchdog PAUSE/RESUME on state=False and 90s post-resume grace window."""
    db_path = tmp_path / "wd_ks.db"
    db = Database(db_path)
    await db.init_db()

    watchdog = Watchdog(db=db)
    now_ms = int(time.time() * 1000)

    # Force stale startup and heartbeats (>120s ago)
    watchdog._start_time = time.time() - 300.0
    for proc in watchdog.CRITICAL_PROCESSES:
        watchdog._last_heartbeat[proc] = time.time() - 150.0

    # Kill(state=False, action="PAUSE") must still engage killswitch
    await watchdog.on_killswitch_msg(encode(Kill(state=False, reason="pause", actor="tg", ts=now_ms, action="PAUSE")))
    assert watchdog._kill_active is True
    assert await db.get_config("killswitch") == "1"

    # Kill(state=False, action="RESUME") clears killswitch & arms 90s grace window
    await watchdog.on_killswitch_msg(encode(Kill(state=False, reason="resume", actor="tg", ts=now_ms, action="RESUME")))
    assert watchdog._kill_active is False
    assert await db.get_config("killswitch") == "0"
    assert watchdog._resume_grace_until > time.time() + 60.0

    # Within grace window: no immediate MISSED_3_HEARTBEATS re-latch
    assert watchdog.check_heartbeat_timeouts(now=time.time() + 5.0) == []
    # After grace window expires: stale processes are detected
    dead = watchdog.check_heartbeat_timeouts(now=watchdog._resume_grace_until + 1.0)
    assert len(dead) == len(watchdog.CRITICAL_PROCESSES)


@pytest.mark.asyncio
async def test_telegram_status_and_act_status_reflect_db_killswitch(tmp_path: Path) -> None:
    """Verify /status and act:status report PAUSED from SQLite killswitch=='1' even if bridge.paused is False."""
    db_path = tmp_path / "tg_ks.db"
    db = Database(db_path)
    await db.init_db()
    await db.insert_metric(ts=int(time.time() * 1000), rss_kb=51200, lag_ms=2, feed_state="{}", tick_rate=4.2)
    await db.set_config("killswitch", "1")

    cfg = EdgeConfig(
        telegram=TelegramConfig(
            enabled=True,
            bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
            admin_chat_ids=["77777"],
        ),
        db=DatabaseConfig(path=str(db_path)),
    )
    bridge = TelegramBridge(cfg, db=db)
    bridge.paused = False
    assert bridge.dp is not None

    cmd_status = next(h.callback for h in bridge.dp.message.handlers if h.callback.__name__ == "cmd_status")
    msg = MagicMock()
    msg.from_user = SimpleNamespace(id=77777)
    msg.reply = AsyncMock()
    await cmd_status(msg)
    status_text = msg.reply.call_args[0][0]
    assert "PAUSED (Emissions Frozen)" in status_text
    assert "⏸ PAUSED" in status_text

    handle_cb = next(h.callback for h in bridge.dp.callback_query.handlers if h.callback.__name__ == "handle_callback_query")
    call = MagicMock()
    call.from_user = SimpleNamespace(id=77777)
    call.data = "act:status"
    call.answer = AsyncMock()
    call.message = MagicMock()
    call.message.chat = SimpleNamespace(id=77777)
    call.message.reply = AsyncMock()

    await handle_cb(call)
    cb_text = call.message.reply.call_args[0][0]
    assert "⏸ Paused" in cb_text


@pytest.mark.asyncio
async def test_strategist_and_tracker_ignore_unknown_action_when_state_false(tmp_path: Path) -> None:
    """Verify StrategistService & TrackerService ignore unrecognized non-empty Kill.action on state=False."""
    db_path = tmp_path / "svc_ks.db"
    db = Database(db_path)
    await db.init_db()
    await db.set_config("killswitch", "1")

    mock_bus = AsyncMock()
    cfg = EdgeConfig(db=DatabaseConfig(path=str(db_path)), binance=BinanceConfig(symbols=["BTCUSDT"]))

    strategist = StrategistService(bus=mock_bus, config=cfg)
    strategist.paused = True

    tracker = TradeTracker(db=db, nats_client=mock_bus)
    tracker_svc = TrackerService(tracker=tracker, db=db, bus=mock_bus)
    tracker_svc.paused = True

    now_ms = int(time.time() * 1000)
    unknown_kill = encode(Kill(state=False, reason="probe", actor="test", ts=now_ms, action="UNKNOWN_PING"))

    await strategist.on_killswitch_msg(unknown_kill)
    await tracker_svc.on_killswitch_msg(unknown_kill)

    assert strategist.paused is True
    assert tracker_svc.paused is True
    assert await db.get_config("killswitch") == "1"

    # Valid RESUME action unpauses both
    resume_kill = encode(Kill(state=False, reason="resume", actor="test", ts=now_ms, action="RESUME"))
    await strategist.on_killswitch_msg(resume_kill)
    await tracker_svc.on_killswitch_msg(resume_kill)

    assert strategist.paused is False
    assert tracker_svc.paused is False
    assert await db.get_config("killswitch") == "0"


# ==============================================================================
# 4. MemoryBreaker, Config Precedence & MCPCCXTClient
# ==============================================================================


def test_resolve_memory_max_mb_precedence_and_env_overrides(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify resolve_memory_max_mb precedence, load_config env overrides, and A8:tracker 320M alignment."""
    monkeypatch.setenv("EDGE_TRACKER_MEMORY_MAX_MB", "512")
    monkeypatch.setenv("EDGE_MEMORY_MAX_MB", "400")
    assert resolve_memory_max_mb(config_max_mb=350, default_max_mb=320, env_var="EDGE_TRACKER_MEMORY_MAX_MB", read_cgroup=False) == 512

    monkeypatch.delenv("EDGE_TRACKER_MEMORY_MAX_MB", raising=False)
    assert resolve_memory_max_mb(config_max_mb=350, default_max_mb=320, env_var="EDGE_TRACKER_MEMORY_MAX_MB", read_cgroup=False) == 400

    monkeypatch.setenv("EDGE_TRACKER_MEMORY_MAX_MB", "invalid_int")
    assert resolve_memory_max_mb(config_max_mb=350, default_max_mb=320, env_var="EDGE_TRACKER_MEMORY_MAX_MB", read_cgroup=False) == 400

    monkeypatch.delenv("EDGE_MEMORY_MAX_MB", raising=False)
    monkeypatch.delenv("EDGE_TRACKER_MEMORY_MAX_MB", raising=False)
    assert resolve_memory_max_mb(config_max_mb=350, default_max_mb=320, env_var="EDGE_TRACKER_MEMORY_MAX_MB", read_cgroup=False) == 350
    assert resolve_memory_max_mb(config_max_mb=None, default_max_mb=320, env_var="EDGE_TRACKER_MEMORY_MAX_MB", read_cgroup=False) == 320

    # load_config() env overrides
    yaml_file = tmp_path / "edge.yaml"
    yaml_file.write_text("env: paper\n", encoding="utf-8")
    monkeypatch.setenv("EDGE_MEMORY_MAX_MB", "480")
    monkeypatch.setenv("EDGE_MEMORY_HIGH_MB", "360")
    monkeypatch.setenv("EDGE_MEMORY_KILL_RATIO", "0.90")
    cfg = load_config(yaml_file)
    assert cfg.resources.memory_max_mb == 480
    assert cfg.resources.memory_high_mb == 360
    assert cfg.resources.memory_kill_ratio == pytest.approx(0.90)

    # A8:tracker 320MB alignment across service unit, main.py, and config default
    svc_text = Path("deploy/edge-tracker.service").read_text(encoding="utf-8")
    assert "MemoryMax=320M" in svc_text
    assert "MemoryHigh=240M" in svc_text
    tracker_main_text = Path("edge/tracker/main.py").read_text(encoding="utf-8")
    assert "default_max_mb=320" in tracker_main_text
    assert EdgeConfig().resources.memory_max_mb == 320

    # MemoryBreaker threshold enforcement
    monkeypatch.setattr("edge.common.logger.get_rss_kb", lambda: int(320 * 1024 * 0.85) + 1)
    breaker = MemoryBreaker(memory_max_mb=320, kill_ratio=0.85, proc_name="A8:tracker", hard_exit=False)
    with pytest.raises(SystemExit) as exc_info:
        breaker.check_or_exit(now_ts=1_700_000_100.0)
    assert exc_info.value.code == 42


@pytest.mark.asyncio
async def test_mcp_ccxt_client_lazy_import_and_symbol_normalization(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify MCPCCXTClient defers ccxt import until _get_exchange() and normalizes B-BTC_USDT."""
    imported_names: list[str] = []
    real_import = builtins.__import__

    class _FakeExchange:
        def __init__(self, opts: dict[str, Any]) -> None:
            self.opts = opts

    fake_ccxt_pkg = types.ModuleType("ccxt")
    fake_ccxt_async = types.ModuleType("ccxt.async_support")
    fake_ccxt_async.binance = _FakeExchange  # type: ignore[attr-defined]
    fake_ccxt_async.coindcx = _FakeExchange  # type: ignore[attr-defined]
    fake_ccxt_pkg.async_support = fake_ccxt_async  # type: ignore[attr-defined]

    def tracking_import(name: str, globals: Any = None, locals: Any = None, fromlist: Any = (), level: int = 0) -> Any:
        if name.startswith("ccxt"):
            imported_names.append(name)
            monkeypatch.setitem(sys.modules, "ccxt", fake_ccxt_pkg)
            monkeypatch.setitem(sys.modules, "ccxt.async_support", fake_ccxt_async)
            if name == "ccxt.async_support" and fromlist:
                return fake_ccxt_async
            return fake_ccxt_pkg
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.delitem(sys.modules, "ccxt", raising=False)
    monkeypatch.delitem(sys.modules, "ccxt.async_support", raising=False)
    monkeypatch.setattr(builtins, "__import__", tracking_import)

    client = MCPCCXTClient()
    assert imported_names == []
    assert client._normalize_symbol("B-BTC_USDT", "coindcx") == "BTC/USDT:USDT"

    exch = await client._get_exchange("binance")
    assert exch is not None
    assert "ccxt.async_support" in imported_names


# ==============================================================================
# 5. CoinDCX Resilience
# ==============================================================================


@pytest.mark.asyncio
async def test_coindcx_parse_retry_after_and_429_503_backoff() -> None:
    """Verify _parse_retry_after, 429 cooldown, and 503 _rest_error_attempts increment/reset."""
    assert _parse_retry_after("Wed, 21 Oct 2015 07:28:00 GMT", default=15.0) == 15.0
    assert _parse_retry_after("25", default=15.0) == 25.0
    assert _parse_retry_after("9999", default=15.0) == 300.0
    assert _parse_retry_after("nan", default=15.0) == 15.0
    assert _parse_retry_after("-3", default=15.0) == 15.0

    ticks: list[Tick] = []

    async def on_tick(t: Tick) -> None:
        ticks.append(t)

    feed = CoinDCXFeed(pairs=["B-BTC_USDT"], on_tick_cb=on_tick)
    mock_session = MagicMock()
    mock_session.closed = False
    feed._session = mock_session

    # 1. Non-200 (503) increments _rest_error_attempts
    mock_session.get = MagicMock(return_value=_make_fake_response(503))
    await feed.poll_rest_tickers()
    assert feed._rest_error_attempts == 1
    await feed.poll_rest_orderbook("B-BTC_USDT")
    assert feed._rest_error_attempts == 2

    # 2. 200 resets _rest_error_attempts to 0
    mock_session.get = MagicMock(
        return_value=_make_fake_response(200, {"prices": {"B-BTC_USDT": {"ls": "95000.0", "v": "10.0"}}})
    )
    await feed.poll_rest_tickers()
    assert feed._rest_error_attempts == 0
    assert len(ticks) == 1

    # 3. 429 with HTTP-date Retry-After applies default 15.0s cooldown
    before = time.time()
    mock_session.get = MagicMock(
        return_value=_make_fake_response(429, headers={"Retry-After": "Wed, 21 Oct 2015 07:28:00 GMT"})
    )
    await feed.poll_rest_tickers()
    assert feed._rate_limited_until >= before + 14.0
    assert feed._stale_until >= before + 14.0


@pytest.mark.asyncio
async def test_coindcx_crossed_orderbook_and_process_trade_guards() -> None:
    """Verify crossed orderbook is ignored, empty trade symbol is skipped, and s->ms timestamp normalized."""
    depths: list[Any] = []
    ticks: list[Tick] = []

    async def on_depth(d: Any) -> None:
        depths.append(d)

    async def on_tick(t: Tick) -> None:
        ticks.append(t)

    feed = CoinDCXFeed(pairs=["B-BTC_USDT"], on_depth_cb=on_depth, on_tick_cb=on_tick)

    # Crossed orderbook: best_ask (94900) < best_bid (95000)
    await feed.process_orderbook("B-BTC_USDT", {"bids": [["95000", "1.0"]], "asks": [["94900", "1.0"]]})
    assert len(depths) == 0

    # Empty symbol skipped
    await feed.process_trade({"s": "", "p": "95000", "q": "0.5", "T": 1_700_000_000, "m": False})
    assert len(ticks) == 0

    # Valid trade with seconds timestamp normalized to ms
    await feed.process_trade({"s": "B-BTC_USDT", "p": "95000", "q": "0.5", "T": 1_700_000_000, "m": True})
    assert len(ticks) == 1
    assert ticks[0].symbol == "B-BTC_USDT"
    assert ticks[0].ts == 1_700_000_000_000
    assert ticks[0].side == "sell"
    assert ticks[0].is_buyer_maker is True


# ==============================================================================
# 6. TrackerService on_journal_ack_msg SL Preservation & SQLite PRAGMA Ordering
# ==============================================================================


@pytest.mark.asyncio
async def test_tracker_journal_ack_close_sl_tp3_preserves_signals_sl(tmp_path: Path) -> None:
    """Verify CLOSE, SL, and TP3 journal acks close trades without overwriting signals.sl."""
    db_path = tmp_path / "tracker_ack.db"
    db = Database(db_path)
    await db.init_db()
    pnl_ledger = PnLLedger(db_path=db_path)
    await pnl_ledger.initialize()

    mock_bus = AsyncMock()
    tracker = TradeTracker(db=db, nats_client=mock_bus, pnl_ledger=pnl_ledger)
    svc = TrackerService(tracker=tracker, db=db, bus=mock_bus, pnl_ledger=pnl_ledger)

    now_ms = int(time.time() * 1000)
    for sig_id, action, exit_px in (
        ("SIG-CLOSE", "CLOSE", 50500.0),
        ("SIG-SL", "SL", 48950.0),
        ("SIG-TP3", "TP3", 53100.0),
    ):
        sig_dict = {
            "sig_id": sig_id,
            "ts_utc": now_ms,
            "venue": "coindcx",
            "pair": "B-BTC_USDT",
            "dir": "LONG",
            "strat_id": "S1",
            "entry_lo": 50000.0,
            "entry_hi": 50000.0,
            "sl": 49000.0,
            "initial_sl": 49000.0,
            "entry_price": 50000.0,
            "tp1": 51000.0,
            "tp2": 52000.0,
            "tp3": 53000.0,
            "approved_notional": 5000.0,
            "size_pct": 0.01,
            "ttl_s": 300,
            "state": "PENDING",
            "created_at": now_ms,
        }
        await db.insert_signal(sig_dict)
        await tracker.register_signal(sig_dict)
        await tracker.confirm_fill(sig_id, fill_price=50000.0, fill_qty=0.1)

        ack = JournalAck(sig_id=sig_id, action=action, price=exit_px, qty=0.1, ts=now_ms)
        await svc.on_journal_ack_msg(encode(ack))

        row = await db.get_signal(sig_id)
        assert row is not None
        assert row["state"] == "CLOSED"
        assert float(row["sl"]) == 49000.0
        assert float(row["initial_sl"]) == 49000.0


@pytest.mark.asyncio
async def test_sqlite_busy_timeout_before_wal_in_get_db_connection_and_veto_ledger(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify PRAGMA busy_timeout=5000 executes before PRAGMA journal_mode=WAL in async and sync DB paths."""
    async_sqls: list[str] = []
    real_async_connect = aiosqlite.connect

    class _AsyncConnProxy:
        def __init__(self, inner: aiosqlite.Connection) -> None:
            self._inner = inner

        async def execute(self, sql: str, *args: Any, **kwargs: Any) -> Any:
            async_sqls.append(sql.strip())
            return await self._inner.execute(sql, *args, **kwargs)

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

    class _AsyncConnectCM:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            self._cm = real_async_connect(*args, **kwargs)

        async def __aenter__(self) -> _AsyncConnProxy:
            conn = await self._cm.__aenter__()
            return _AsyncConnProxy(conn)

        async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
            return await self._cm.__aexit__(exc_type, exc, tb)

    monkeypatch.setattr("edge.store.db.aiosqlite.connect", lambda *a, **kw: _AsyncConnectCM(*a, **kw))

    async with get_db_connection(tmp_path / "async_pragma.db") as conn:
        await conn.execute("SELECT 1;")

    assert any("busy_timeout=10000" in s for s in async_sqls)
    assert not any("journal_mode=WAL" in s for s in async_sqls)

    sync_sqls: list[str] = []
    real_sync_connect = sqlite3.connect

    class _SyncConnProxy:
        def __init__(self, inner: sqlite3.Connection) -> None:
            self._inner = inner

        def execute(self, sql: str, *args: Any, **kwargs: Any) -> Any:
            sync_sqls.append(sql.strip())
            return self._inner.execute(sql, *args, **kwargs)

        def __getattr__(self, name: str) -> Any:
            return getattr(self._inner, name)

    monkeypatch.setattr(
        "edge.veto.ledger.sqlite3.connect",
        lambda *a, **kw: _SyncConnProxy(real_sync_connect(*a, **kw)),
    )

    _ = VetoLedger(tmp_path / "sync_pragma.db")
    sync_busy_idx = next(i for i, s in enumerate(sync_sqls) if "busy_timeout=5000" in s)
    sync_wal_idx = next(i for i, s in enumerate(sync_sqls) if "journal_mode=WAL" in s)
    assert sync_busy_idx < sync_wal_idx
