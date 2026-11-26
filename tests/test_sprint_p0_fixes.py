"""Regression test suite for Sprint-Safe P0 Bug Fixes (1 through 13)."""

from __future__ import annotations

import asyncio
import gc
import json
import math
import sqlite3
import time
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest

from edge.bus.nats_client import AsyncNatsBus
from edge.bus.schemas import (
    Bar,
    Candidate,
    DepthEvent,
    FundingEvent,
    Heartbeat,
    JournalAck,
    LiquidationEvent,
    MarkPriceEvent,
    SubScores,
    Tick,
    VetoDecision,
    decode,
    encode,
)
from edge.bus.subjects import (
    JETSTREAM_SUBJECTS,
    SUBJECT_CMD_RISK_OVERRIDE,
    SUBJECT_JOURNAL_ACK,
    SUBJECT_KILL_FUNNEL,
    get_subject_meta,
)
from edge.common.memory import MemoryManager
from edge.config import DatabaseConfig, EdgeConfig, TelegramConfig, load_config
from edge.features.regime import RegimeClassifier
from edge.health.watchdog import Watchdog
from edge.ingest.binance import BinanceFeed
from edge.ingest.coindcx import CoinDCXFeed
from edge.news.lexer import NewsLexer
from edge.risk.pnl_ledger import PnLLedger
from edge.store.db import Database
from edge.store.parquet_writer import ParquetDailyWriter
from edge.strategies.confluence import compute_adx_pure
from edge.strategist.main import StrategistService
from edge.tg.bot import TelegramBridge
from edge.tracker.main import TrackerService
from edge.tracker.state_machine import TradeState, TradeStateMachine
from edge.tracker.tracker import TradeTracker
from edge.veto.gates import GateContext, VetoEngine
from edge.veto.ledger import VetoLedger
from edge.veto.main import VetoService


def _make_candidate(
    *,
    sig_id: str = "P0-SIG-1",
    venue: str = "coindcx",
    pair: str = "BTC/USDT:USDT",
    direction: str = "LONG",
    strat: str = "S2-SWEEP",
    entry: float = 50000.0,
    sl: float = 49500.0,
    tp1: float = 51000.0,
    tp2: float = 52000.0,
    leverage: float = 1.0,
    notional_inr: float = 1000.0,
) -> Candidate:
    return Candidate(
        sig_id=sig_id,
        ts=int(time.time() * 1000),
        venue=venue,
        pair=pair,
        dir=direction,
        strat=strat,
        ver="3.2",
        entry_lo=entry,
        entry_hi=entry,
        sl=sl,
        tp=[tp1, tp2, 0.0],
        tp_pct=[0.5, 0.3, 0.2],
        risk_pct=0.005,
        notional_inr=notional_inr,
        conf_raw=0.88,
        sub_scores=SubScores(setup=0.90, align=0.88, regime=0.85, rail=0.86, news=0.95),
        ttl_s=300,
        max_hold_h=24,
        reason="Regression test candidate",
        is_futures=True,
        leverage=leverage,
        ev_net=30.0,
        hurdle=15.0,
    )


# ---------------------------------------------------------------------------
# P0-1: MemoryManager.collect_full() must NOT call gc.freeze() repeatedly
# ---------------------------------------------------------------------------
def test_p0_1_memory_manager_collect_full_no_runtime_freeze(monkeypatch: pytest.MonkeyPatch) -> None:
    freeze_calls = 0
    collect_calls: list[int] = []

    def _fake_freeze() -> None:
        nonlocal freeze_calls
        freeze_calls += 1

    def _fake_collect(gen: int = 2) -> int:
        collect_calls.append(gen)
        return 0

    monkeypatch.setattr(gc, "freeze", _fake_freeze)
    monkeypatch.setattr(gc, "collect", _fake_collect)

    mm = MemoryManager()
    mm.collect_full(reason="unit_test")
    mm.collect_full(reason="unit_test_2")

    assert collect_calls == [2, 2]
    assert freeze_calls == 0


# ---------------------------------------------------------------------------
# P0-2: SUBJECT_CMD_RISK_OVERRIDE & SUBJECT_KILL_FUNNEL in JetStream map
# ---------------------------------------------------------------------------
def test_p0_2_subject_cmd_risk_override_jetstream_meta() -> None:
    meta = get_subject_meta(SUBJECT_CMD_RISK_OVERRIDE)
    assert meta is not None
    assert meta.jetstream is True
    assert meta.retention_s == 604800

    kf_meta = get_subject_meta(SUBJECT_KILL_FUNNEL)
    assert kf_meta is not None
    assert kf_meta.jetstream is True
    assert "edge.telemetry.>" in JETSTREAM_SUBJECTS


# ---------------------------------------------------------------------------
# P0-3: BinanceFeed !forceOrder@arr filters to _active_symbols_upper
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_p0_3_binance_force_order_filtered_to_active_universe() -> None:
    liqs: list[LiquidationEvent] = []

    async def on_liq(evt: LiquidationEvent) -> None:
        liqs.append(evt)

    feed = BinanceFeed(symbols=["BTC/USDT:USDT", "ETH/USDT:USDT"], on_liq_cb=on_liq)

    # Non-universe symbol as dict envelope
    await feed.process_message(
        json.dumps({
            "stream": "!forceOrder@arr",
            "data": {"e": "forceOrder", "E": 1700000000000, "o": {"s": "PEPEUSDT", "S": "BUY", "p": "0.00001", "q": "1000"}},
        })
    )
    # Non-universe + universe in array frame
    await feed.process_message(
        json.dumps([
            {"e": "forceOrder", "E": 1700000000001, "o": {"s": "SHIBUSDT", "S": "SELL", "p": "0.00002", "q": "500"}},
            {"e": "forceOrder", "E": 1700000000002, "o": {"s": "BTCUSDT", "S": "BUY", "p": "90000.0", "q": "0.5"}},
        ])
    )

    assert len(liqs) == 1
    assert liqs[0].symbol == "BTCUSDT"


# ---------------------------------------------------------------------------
# P0-4: ParquetDailyWriter partitions daily writes by timeframe
# ---------------------------------------------------------------------------
def test_p0_4_parquet_writer_isolates_timeframes(tmp_path) -> None:
    writer = ParquetDailyWriter(base_dir=tmp_path / "parquet", batch_size=10)
    ts_ms = int(datetime(2026, 7, 15, 12, 0, tzinfo=UTC).timestamp() * 1000)

    writer.write_bar("binance", "BTC_USDT", ts_ms, 90000.0, 90100.0, 89900.0, 90050.0, 10.0, timeframe="1m")
    writer.write_bar("binance", "BTC_USDT", ts_ms, 90000.0, 90500.0, 89500.0, 90300.0, 120.0, timeframe="1h")
    writer.write_bar("binance", "BTC_USDT", ts_ms, 89000.0, 91000.0, 88500.0, 90400.0, 500.0, timeframe="4h")
    writer.close()

    p_1m = writer._get_shard_path("binance", "BTC_USDT", datetime(2026, 7, 15, tzinfo=UTC), timeframe="1m")
    p_1h = writer._get_shard_path("binance", "BTC_USDT", datetime(2026, 7, 15, tzinfo=UTC), timeframe="1h")
    p_4h = writer._get_shard_path("binance", "BTC_USDT", datetime(2026, 7, 15, tzinfo=UTC), timeframe="4h")

    assert p_1m != p_1h != p_4h
    assert p_1m.exists() or p_1m.with_suffix(".jsonl").exists()
    assert p_1h.exists() or p_1h.with_suffix(".jsonl").exists()
    assert p_4h.exists() or p_4h.with_suffix(".jsonl").exists()


# ---------------------------------------------------------------------------
# P0-5: CoinDCX poll_rest_tickers separates futures RT vs spot ticker
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_p0_5_coindcx_poll_rest_tickers_uses_futures_rt_not_spot() -> None:
    ticks: list[Tick] = []

    async def on_tick(t: Tick) -> None:
        ticks.append(t)

    feed = CoinDCXFeed(pairs=["B-BTC_USDT"], on_tick_cb=on_tick)
    requested_urls: list[str] = []

    class _MockResp:
        def __init__(self, status: int, data: object) -> None:
            self.status = status
            self._data = data
            self.headers: dict[str, str] = {}

        async def json(self):
            return self._data

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

    def _mock_get(url: str):
        requested_urls.append(url)
        if "/current_prices/futures/rt" in url:
            return _MockResp(
                200,
                {
                    "ts": 1700000000000,
                    "prices": {
                        "B-BTC_USDT": {"ls": 95123.5, "mp": 95120.0, "v": 420.0},
                    },
                },
            )
        # Spot endpoint would return a mismatched spot price if hit
        return _MockResp(200, [{"market": "BTCUSDT", "last_price": "11111.0", "volume": "5.0"}])

    mock_session = MagicMock()
    mock_session.closed = False
    mock_session.get = _mock_get
    feed._session = mock_session

    await feed.poll_rest_tickers()
    feed._session = None

    assert len(requested_urls) == 1
    assert "/market_data/v3/current_prices/futures/rt" in requested_urls[0]
    assert len(ticks) == 1
    assert ticks[0].symbol == "B-BTC_USDT"
    assert ticks[0].price == pytest.approx(95123.5)


# ---------------------------------------------------------------------------
# P0-6: Watchdog check_heartbeat_timeouts scoped strictly to CRITICAL_PROCESSES
# ---------------------------------------------------------------------------
def test_p0_6_watchdog_ignores_non_critical_and_stale_aliases() -> None:
    wd = Watchdog()
    now = time.time()
    wd._start_time = now

    for p in wd.CRITICAL_PROCESSES:
        wd.record_heartbeat(Heartbeat(proc=p, ts=int(now * 1000), rss_kb=40000, lag_ms=1, last_bar_ts=0))
    # Legacy alias and non-critical services
    wd.record_heartbeat(Heartbeat(proc="ingest", ts=int(now * 1000), rss_kb=40000, lag_ms=1, last_bar_ts=0))
    wd.record_heartbeat(Heartbeat(proc="P6:news", ts=int(now * 1000), rss_kb=40000, lag_ms=1, last_bar_ts=0))
    wd.record_heartbeat(Heartbeat(proc="P8:tg.bridge", ts=int(now * 1000), rss_kb=40000, lag_ms=1, last_bar_ts=0))
    wd.record_heartbeat(Heartbeat(proc="A8:tracker", ts=int(now * 1000), rss_kb=40000, lag_ms=1, last_bar_ts=0))

    # Only canonical keys stored
    assert "ingest" not in wd._last_heartbeat

    # Advance 150s while refreshing critical processes (not non-critical services)
    t_later = now + 150.0
    for p in wd.CRITICAL_PROCESSES:
        wd._last_heartbeat[p] = t_later - 10.0

    dead = wd.check_heartbeat_timeouts(now=t_later)
    assert dead == []


# ---------------------------------------------------------------------------
# P0-7: tg/main.py exits/stops heartbeats when polling dies
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_p0_7_tg_main_fatal_poll_failure_stops_heartbeats_and_raises(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from edge.tg import main as tg_main

    db_file = tmp_path / "tg_fail.db"
    cfg = EdgeConfig(
        env="test",
        db=DatabaseConfig(path=str(db_file)),
        telegram=TelegramConfig(enabled=True, bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11", chat_id="1"),
    )
    fake_bus = MagicMock()
    fake_bus.connect = AsyncMock()
    fake_bus.subscribe = AsyncMock()
    fake_bus.publish = AsyncMock()
    fake_bus.close = AsyncMock()

    fake_bridge = MagicMock()
    fake_bridge.bot = MagicMock()
    fake_bridge.dp = MagicMock()
    fake_bridge.on_heartbeat_msg = AsyncMock()
    fake_bridge.start_polling = AsyncMock(side_effect=RuntimeError("Telegram Unauthorized 401"))
    fake_bridge.stop = AsyncMock()

    monkeypatch.setattr(tg_main, "load_config", lambda: cfg)
    monkeypatch.setattr(tg_main, "AsyncNatsBus", lambda **_kw: fake_bus)
    monkeypatch.setattr(tg_main, "TelegramBridge", lambda *_a, **_kw: fake_bridge)
    monkeypatch.setattr(tg_main, "MemoryBreaker", lambda **_kw: SimpleNamespace(check_or_exit=lambda: None))

    with pytest.raises(RuntimeError, match="Telegram Unauthorized 401"):
        await asyncio.wait_for(tg_main.main(), timeout=3.0)

    fake_bridge.stop.assert_awaited()
    fake_bus.close.assert_awaited()


# ---------------------------------------------------------------------------
# P0-8: AsyncNatsBus updates drifted JetStream stream & responds to requests
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_p0_8_nats_client_update_stream_on_drift_and_msg_respond() -> None:
    bus = AsyncNatsBus(env="test")
    mock_js = MagicMock()
    mock_js.stream_info = AsyncMock(
        return_value=SimpleNamespace(
            config=SimpleNamespace(subjects=["edge.signal.>"], max_bytes=1024, max_age=60)
        )
    )
    mock_js.update_stream = AsyncMock()
    mock_js.add_stream = AsyncMock()
    bus.js = mock_js

    await bus._ensure_stream()
    assert mock_js.update_stream.await_count == 2
    updated_names = [call.kwargs["name"] for call in mock_js.update_stream.await_args_list]
    assert updated_names == ["EDGE", "EDGE_CMD"]
    mock_js.add_stream.assert_not_awaited()

    # Live subscribe callback calls msg.respond(bytes) when handler returns bytes
    captured_cb = {}

    class _MockNC:
        is_connected = True

        async def subscribe(self, subject, cb=None, queue=None):
            captured_cb[subject] = cb
            return MagicMock()

    bus.nc = _MockNC()  # type: ignore[assignment]

    async def _pos_handler(_raw: bytes) -> bytes:
        return b'[{"sig_id":"S1"}]'

    await bus.subscribe("edge.tracker.positions", _pos_handler)
    msg = MagicMock()
    msg.data = b""
    msg.reply = "_INBOX.12345"
    msg.respond = AsyncMock()
    msg.ack = AsyncMock()

    await captured_cb["edge.tracker.positions"](msg)
    msg.respond.assert_awaited_once_with(b'[{"sig_id":"S1"}]')
    msg.ack.assert_not_awaited()

    # In-memory request-reply path
    in_mem_bus = AsyncNatsBus(env="test")
    await in_mem_bus.connect()
    await in_mem_bus.subscribe("edge.tracker.positions", _pos_handler)
    reply_bytes = await in_mem_bus.request("edge.tracker.positions", b"")
    assert reply_bytes == b'[{"sig_id":"S1"}]'


# ---------------------------------------------------------------------------
# P0-9: Strategist venue-keyed _bar_rings & remote kill_funnel NATS flush
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_p0_9_strategist_venue_ring_isolation_and_remote_kill_funnel(tmp_path) -> None:
    cfg = EdgeConfig(env="test", db=DatabaseConfig(path=str(tmp_path / "missing_remote.db")))
    bus = AsyncNatsBus(env="test")
    await bus.connect()

    strat_svc = StrategistService(bus, cfg)
    now_ms = int(time.time() * 1000)

    b_bin = Bar(venue="binance", symbol="BTCUSDT", timeframe="15m", open_ts=now_ms - 900_000, close_ts=now_ms - 1, open=90000, high=90100, low=89900, close=90050, volume=10, is_closed=True)
    b_dcx = Bar(venue="coindcx", symbol="B-BTC_USDT", timeframe="15m", open_ts=now_ms - 900_000, close_ts=now_ms - 1, open=90200, high=90300, low=90100, close=90250, volume=5, is_closed=True)
    await strat_svc._process_bar(b_bin, silent_mode=True)
    await strat_svc._process_bar(b_dcx, silent_mode=True)

    assert strat_svc._get_bar_ring("binance:btc_usdt:15m").n == 1
    assert strat_svc._get_bar_ring("coindcx:btc_usdt:15m").n == 1
    assert float(strat_svc._get_bar_ring("binance:btc_usdt:15m").tail(1)[0, 4]) == pytest.approx(90050.0)
    assert float(strat_svc._get_bar_ring("coindcx:btc_usdt:15m").tail(1)[0, 4]) == pytest.approx(90250.0)

    # Remote kill-funnel flush over NATS to VetoService DB
    gate_db_path = tmp_path / "gate.db"
    gate_db = Database(gate_db_path)
    await gate_db.init_schema()
    veto_svc = VetoService(VetoEngine(cfg), VetoLedger(gate_db_path), bus)
    await bus.subscribe(SUBJECT_KILL_FUNNEL, veto_svc.on_kill_funnel_msg)

    strat_svc.kill_funnel.record("S2-SWEEP", "STRAT_EV_HURDLE")
    flushed_remote = await strat_svc.flush_kill_funnel()
    assert flushed_remote == 1
    await asyncio.sleep(0.05)

    flushed_gate = await veto_svc.flush_kill_funnel()
    assert flushed_gate >= 1
    rows = await gate_db.get_kill_funnel()
    assert any(r["gate_or_stage"] == "STRAT_EV_HURDLE" and r["count"] == 1 for r in rows)


# ---------------------------------------------------------------------------
# P0-10: Tracker auto-exit PnL, TP* JournalAck, sub_scores, tp2>0, TG delay cancel
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_p0_10_tracker_and_tg_fixes(tmp_path) -> None:
    db_path = tmp_path / "tracker_p0_10.db"
    db = Database(db_path)
    await db.init_schema()
    pnl_ledger = PnLLedger(db_path=db_path, default_equity_usd=10000.0)
    await pnl_ledger.initialize()

    bus = AsyncNatsBus(env="test")
    await bus.connect()
    tracker = TradeTracker(db=db, nats_client=bus, pnl_ledger=pnl_ledger)
    svc = TrackerService(tracker=tracker, db=db, bus=bus, pnl_ledger=pnl_ledger)

    cand = _make_candidate(sig_id="P0-10-SL", entry=50000.0, sl=49000.0, tp1=51500.0, tp2=0.0, notional_inr=1000.0)
    dec = VetoDecision(
        sig_id=cand.sig_id,
        ts=cand.ts,
        passed=True,
        action="FIRE_T1",
        conf_raw=0.88,
        conf_cal=0.88,
        conf_final=0.88,
        sub_scores=cand.sub_scores,
        candidate=cand,
        size_multiplier=1.0,
        approved_notional=1000.0,
        approved_risk_pct=0.005,
    )
    await svc.on_veto_decision_msg(encode(dec))

    # SubScores must be serialized cleanly (not "{}")
    db_sig = await db.get_signal(cand.sig_id)
    assert db_sig is not None
    parsed_subs = json.loads(db_sig["sub_scores"])
    assert parsed_subs["setup"] == pytest.approx(0.90)

    # Confirm fill -> trigger SL_HIT -> pnl_ledger.record_trade() must fire
    await svc.on_journal_ack_msg(encode(JournalAck(sig_id=cand.sig_id, action="FILL", price=50000.0, qty=0.02, ts=int(time.time() * 1000))))
    now_ms = int(time.time() * 1000)
    tracker._tick_cache["BTC_USDT"] = {
        "price": 48900.0, "bid": 48900.0, "ask": 48900.0,
        "high_wick": 50000.0, "low_wick": 48900.0, "local_recv_ts": now_ms, "ts": now_ms,
    }
    events = await tracker.evaluate_active_trades()
    assert any(e.state == TradeState.SL_HIT.value for e in events)
    assert pnl_ledger.consecutive_losses == 1

    # TP2 == 0.0 must NOT trigger false TP2_HIT from TP1_HIT
    res_tp2_zero = TradeStateMachine.evaluate_step(
        direction="LONG",
        entry_price=50000.0,
        initial_sl=49000.0,
        current_sl=50075.0,
        tp1=51500.0,
        tp2=0.0,
        current_price=51600.0,
        current_state=TradeState.TP1_HIT.value,
    )
    assert res_tp2_zero.transitioned is False

    # TP1 JournalAck handled cleanly + /tp resolves base quantity
    cand2 = _make_candidate(sig_id="P0-10-TP", entry=50000.0, sl=49000.0, tp1=51500.0, tp2=53000.0, notional_inr=5000.0)
    dec2 = VetoDecision(
        sig_id=cand2.sig_id, ts=cand2.ts, passed=True, action="FIRE_T1",
        conf_raw=0.88, conf_cal=0.88, conf_final=0.88, sub_scores=cand2.sub_scores,
        candidate=cand2, size_multiplier=1.0, approved_notional=5000.0, approved_risk_pct=0.005,
    )
    await svc.on_veto_decision_msg(encode(dec2))
    await svc.on_journal_ack_msg(encode(JournalAck(sig_id=cand2.sig_id, action="FILL", price=50000.0, qty=0.1, ts=now_ms)))
    await svc.on_journal_ack_msg(encode(JournalAck(sig_id=cand2.sig_id, action="TP1", price=51500.0, qty=0.05, tp_stage=1, ts=now_ms)))
    assert tracker._active_trades[cand2.sig_id]["state"] == "TP1_HIT"
    assert tracker._active_trades[cand2.sig_id]["current_sl"] > 50000.0
    assert pnl_ledger.consecutive_losses == 0  # Profitable TP1 resets consecutive losses

    # Telegram /tp resolves base qty (5000 / 50000 = 0.1 * 0.5 = 0.05)
    tg_cfg = EdgeConfig(
        env="test",
        db=DatabaseConfig(path=str(db_path)),
        telegram=TelegramConfig(enabled=True, bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11", chat_id="1", admin_chat_ids=["1"], post_close_delay_sec=1),
    )
    bridge = TelegramBridge(tg_cfg, db=db, bus=bus)
    cmd_tp = next(h.callback for h in bridge.dp.message.handlers if h.callback.__name__ == "cmd_tp")
    msg = MagicMock()
    msg.from_user.id = 1
    msg.reply = AsyncMock()
    cmd_obj = MagicMock()
    cmd_obj.args = f"{cand2.sig_id} 1 51500"
    await cmd_tp(msg, cmd_obj)

    async with db.connect() as conn:
        cur = await conn.execute("SELECT qty FROM fills WHERE sig_id = ? ORDER BY id DESC LIMIT 1;", (cand2.sig_id,))
        fill_row = await cur.fetchone()
        assert fill_row is not None
        assert float(fill_row[0]) == pytest.approx(0.05)

    # broadcast_signal delay invalidation clears PENDING state and emits CANCEL JournalAck
    cand3 = _make_candidate(sig_id="P0-10-DELAY", entry=50000.0, sl=49500.0, tp1=51000.0, tp2=52000.0)
    dec3 = VetoDecision(
        sig_id=cand3.sig_id, ts=cand3.ts, passed=True, action="FIRE_T1",
        conf_raw=0.88, conf_cal=0.88, conf_final=0.88, sub_scores=cand3.sub_scores,
        candidate=cand3, size_multiplier=1.0, approved_notional=1000.0, approved_risk_pct=0.005,
    )
    await svc.on_veto_decision_msg(encode(dec3))
    assert cand3.sig_id in tracker._pending_trades

    acks_received: list[JournalAck] = []

    async def _on_ack(raw: bytes) -> None:
        acks_received.append(decode(raw, JournalAck))

    await bus.subscribe(SUBJECT_JOURNAL_ACK, _on_ack)
    bridge.record_market_price("BTC/USDT:USDT", 49400.0, venue="coindcx")  # Breached SL!
    sent = await bridge.broadcast_signal(dec3)
    assert sent is False
    await asyncio.sleep(0.05)
    assert any(a.sig_id == cand3.sig_id and a.action == "CANCEL" for a in acks_received)


# ---------------------------------------------------------------------------
# P0-11: compute_adx_pure returns NaN fail-closed; 4H < 200 bars guards strategies
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_p0_11_adx_nan_and_4h_under_200_bars_guard() -> None:
    # Insufficient bars -> NaN
    assert math.isnan(compute_adx_pure([100.0] * 28, [99.0] * 28, [99.5] * 28, period=14))

    # RegimeClassifier < 200 bars -> is_ready=False
    reg = RegimeClassifier.classify(np.full(199, 50000.0), np.ones(10))
    assert reg.is_ready is False

    # Strategist with only 50 4H bars (< 200) must not emit regime-dependent candidates
    cfg = load_config()
    bus = AsyncMock()
    svc = StrategistService(bus, cfg)
    now_ms = int(time.time() * 1000)

    for i in range(50):
        b4 = Bar(
            venue="binance", symbol="BTCUSDT", timeframe="4h",
            open_ts=now_ms - (50 - i) * 14_400_000, close_ts=now_ms - (50 - i) * 14_400_000 + 14_399_999,
            open=50000.0, high=50100.0, low=49900.0, close=50050.0, volume=100.0, is_closed=True,
        )
        await svc._process_bar(b4, silent_mode=True)

    # Feed 40 15m bars with a synthetic sweep pattern
    for i in range(40):
        b15 = Bar(
            venue="binance", symbol="BTCUSDT", timeframe="15m",
            open_ts=now_ms - (40 - i) * 900_000, close_ts=now_ms - (40 - i) * 900_000 + 899_999,
            open=50000.0, high=50050.0, low=49950.0, close=50000.0, volume=100.0, is_closed=True,
        )
        await svc._process_bar(b15, silent_mode=False)

    assert svc.get_features("btc_usdt", timeframe="4h", venue="binance") is None
    assert bus.publish.call_count == 0


# ---------------------------------------------------------------------------
# P0-12: Veto G11 unconfigured CoinDCX, G19 last_beat=None, async DB fail-closed, clock_skew/oi/G07
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_p0_12_veto_g11_g19_async_db_and_gate_checks(tmp_path) -> None:
    cfg = load_config()  # coindcx.pairs has BTC/ETH/SOL/XRP only; XAU is Binance-only
    bus = AsyncMock(spec=AsyncNatsBus)
    engine = VetoEngine(cfg)
    ledger = AsyncMock(spec=VetoLedger)
    ledger.db_path = None
    svc = VetoService(engine, ledger, bus)

    now = time.time()
    now_ms = int(now * 1000)

    # 1. Binance depth for XAUUSDT must NOT leak to CoinDCX XAU candidate
    await svc.on_tick_msg(encode(Tick(venue="coindcx", symbol="B-XAU_USDT", ts=now_ms, price=2600.0, size=1.0, side="buy")))
    await svc.on_tick_msg(encode(Tick(venue="binance", symbol="XAUUSDT", ts=now_ms, price=2600.0, size=1.0, side="buy")))
    await svc.on_depth_msg(encode(DepthEvent(ts=now_ms, venue="binance", sym="XAUUSDT", spread_bps=1.0, depth_05pct_notional=1_000_000.0)))
    await svc.on_funding_msg(encode(FundingEvent(venue="binance", symbol="XAUUSDT", funding_rate=0.0001, funding_timestamp=now_ms, next_funding_timestamp=now_ms + 28_800_000, funding_rate_ann=0.05, mark_price=2600.0, ts=now_ms)))
    await svc.on_mark_msg(encode(MarkPriceEvent(venue="binance", symbol="XAUUSDT", mark_price=2600.0, index_price=2600.0, basis_bps=0.0, ts=now_ms)))

    xau_cand = _make_candidate(sig_id="XAU-G11", venue="coindcx", pair="XAU/USDT:USDT", entry=2600.0, sl=2550.0, tp1=2680.0, tp2=2750.0)
    ctx_xau = svc._build_context(xau_cand)
    assert ctx_xau.spread_bps is None
    assert ctx_xau.depth_mult_05pct is None
    dec_xau = engine.evaluate(xau_cand, ctx_xau)
    assert dec_xau.passed is False
    assert any("G11_MISSING_DATA" in r for r in dec_xau.veto_reasons)

    # 2. G19 fails closed when critical agent has last_beat is None past > 90s startup grace
    svc._start_time = now - 120.0
    svc._agent_heartbeats = {"P1:ingest.binance": now}  # Other 4 critical procs never reported
    ctx_hb = svc._build_context(xau_cand)
    assert ctx_hb.agent_heartbeat_dead is True
    assert "P3:features" in ctx_hb.dead_agents
    assert "P4:strategist" in ctx_hb.dead_agents

    # 3. _query_open_position_risks uses async DB and fails closed (None) on missing DB
    ledger.db_path = str(tmp_path / "missing_veto.db")
    assert await svc._query_open_position_risks() is None
    # Corrupt / missing table DB also returns None
    bad_db = tmp_path / "no_table.db"
    with sqlite3.connect(str(bad_db)) as conn:
        conn.execute("CREATE TABLE dummy (id INTEGER);")
    ledger.db_path = str(bad_db)
    assert await svc._query_open_position_risks() is None

    # 4. VetoEngine clock_skew_s None/exceeded & oi_delta_15m_z None/NaN fail closed
    dec_skew_none = engine.evaluate(xau_cand, GateContext.create_valid(clock_skew_s=None))
    assert not dec_skew_none.passed
    assert "G19_CLOCK_SKEW_MISSING" in dec_skew_none.penalties

    dec_skew_high = engine.evaluate(xau_cand, GateContext.create_valid(clock_skew_s=3.5))
    assert not dec_skew_high.passed
    assert "G19_CLOCK_SKEW_EXCEEDED" in dec_skew_high.penalties

    dec_oi_nan = engine.evaluate(xau_cand, GateContext.create_valid(oi_delta_15m_z=float("nan")))
    assert not dec_oi_nan.passed
    assert "FAIL_CLOSED_OI" in dec_oi_nan.penalties

    # 5. G07 uses effective_leverage when candidate.leverage defaults to 1.0
    ledger.db_path = None
    svc._start_time = now
    await svc.on_depth_msg(encode(DepthEvent(ts=now_ms, venue="coindcx", sym="B-BTC_USDT", spread_bps=2.0, depth_05pct_notional=10_000_000.0)))
    await svc.on_tick_msg(encode(Tick(venue="coindcx", symbol="B-BTC_USDT", ts=now_ms, price=50000.0, size=1.0, side="buy")))
    await svc.on_funding_msg(encode(FundingEvent(venue="coindcx", symbol="B-BTC_USDT", funding_rate=0.0001, funding_timestamp=now_ms, next_funding_timestamp=now_ms + 28_800_000, funding_rate_ann=0.05, mark_price=50000.0, ts=now_ms)))
    await svc.on_mark_msg(encode(MarkPriceEvent(venue="coindcx", symbol="B-BTC_USDT", mark_price=50000.0, index_price=50000.0, basis_bps=0.0, ts=now_ms)))
    # 50,000 USD * 90 = 4,500,000 INR vs 500,000 equity -> 9.0x effective_leverage -> d_liq = 50000 * (1/9 - 0.005) = 5305 -> 5.3x d_sl (<8x)
    high_notional_cand = _make_candidate(sig_id="G07-EFF-LEV", venue="coindcx", pair="BTC/USDT:USDT", entry=50000.0, sl=49000.0, leverage=1.0, notional_inr=50000.0)
    ctx_g07 = svc._build_context(high_notional_cand)
    assert ctx_g07.effective_leverage == pytest.approx(9.0)
    assert ctx_g07.liq_distance_sl_mult is not None and ctx_g07.liq_distance_sl_mult < 8.0


# ---------------------------------------------------------------------------
# P0-13: NewsLexer 15-pair coverage, BCH before BTC, tightened liquidation regex
# ---------------------------------------------------------------------------
def test_p0_13_news_lexer_15_pairs_bch_order_and_liquidation_regex() -> None:
    assert NewsLexer.analyze("Bitcoin Cash (BCH) upgrades block size limit").asset == "BCH"
    assert NewsLexer.analyze("Bitcoin surges past $95,000").asset == "BTC"
    assert NewsLexer.analyze("XAU gold rally accelerates on macro uncertainty").asset == "XAU"
    assert NewsLexer.analyze("Uniswap UNI governance proposal passes").asset == "UNI"
    assert NewsLexer.analyze("AAVE lending TVL hits new monthly high").asset == "AAVE"
    assert NewsLexer.analyze("Litecoin LTC halving cycle analysis").asset == "LTC"
    assert NewsLexer.analyze("Avalanche AVAX subnet activity rises").asset == "AVAX"
    assert NewsLexer.analyze("NEAR Protocol launches sharding upgrade").asset == "NEAR"
    assert NewsLexer.analyze("Crypto market approaches key resistance near $100k").asset == "GLOBAL"

    # Normal trading liquidations must NOT trigger structural_adverse
    assert NewsLexer.analyze("$200M in Bitcoin short liquidations hit derivatives exchanges").is_structural_adverse is False
    assert NewsLexer.analyze("BTC liquidation heatmap shows cluster below support").is_structural_adverse is False

    # Corporate/exchange liquidation proceedings MUST trigger structural_adverse
    assert NewsLexer.analyze("Crypto exchange enters liquidation proceedings amid insolvency").is_structural_adverse is True
    assert NewsLexer.analyze("Bankruptcy liquidation of lender freezes user funds").is_structural_adverse is True
