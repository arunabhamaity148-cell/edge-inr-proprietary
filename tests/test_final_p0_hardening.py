"""Surgical Production Hardening Regression Tests (P0 #1-#6, P1 #8, P1 #10)."""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from edge.bus.nats_client import AsyncNatsBus
from edge.bus.schemas import (
    Bar,
    Candidate,
    DepthEvent,
    JournalAck,
    SubScores,
    VetoDecision,
    encode,
)
from edge.bus.subjects import (
    JETSTREAM_CMD_MAX_AGE_S,
    JETSTREAM_CMD_STREAM_NAME,
    JETSTREAM_CMD_SUBJECTS,
    JETSTREAM_SUBJECTS,
    SUBJECT_JOURNAL_ACK,
)
from edge.common.logger import MemoryBreaker
from edge.config import DatabaseConfig, EdgeConfig, TelegramConfig, load_config
from edge.ingest.coindcx import CoinDCXFeed
from edge.news.harvester import NewsHarvester
from edge.risk.pnl_ledger import PnLLedger
from edge.store.db import init_db
from edge.store.parquet_writer import ParquetDailyWriter
from edge.strategist.main import StrategistService
from edge.tg.bot import TelegramBridge
from edge.tracker.main import TrackerService
from edge.tracker.state_machine import TradeState
from edge.tracker.tracker import TradeTracker


def _make_candidate(
    *,
    sig_id: str,
    strat: str = "S1-BASIS",
    pair: str = "B-BTC_USDT",
    venue: str = "coindcx",
    direction: str = "LONG",
    entry: float = 50000.0,
    sl: float = 49000.0,
    tp1: float = 51500.0,
    tp2: float = 53000.0,
    tp3: float = 0.0,
    tp_pct: list[float] | None = None,
    notional_inr: float = 5000.0,
) -> Candidate:
    return Candidate(
        sig_id=sig_id,
        ts=int(time.time() * 1000),
        venue=venue,
        pair=pair,
        dir=direction,
        strat=strat,
        ver="3.1",
        entry_lo=entry,
        entry_hi=entry,
        sl=sl,
        tp=[tp1, tp2, tp3],
        tp_pct=tp_pct if tp_pct is not None else [0.70, 0.30, 0.0],
        risk_pct=0.005,
        notional_inr=notional_inr,
        conf_raw=0.85,
        sub_scores=SubScores(setup=0.9, align=0.85, regime=0.85, rail=0.85, news=0.95),
        ttl_s=600,
        max_hold_h=24,
        reason="hardening test",
        inval=["test"],
        is_futures=True,
    )


# ---------------------------------------------------------------------------
# P0 #1: CoinDCXFeed provides live orderbook/depth for configured pairs on WS
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_p0_1_coindcx_ws_subscribes_orderbook_and_polls_depth_in_parallel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pairs = ["B-BTC_USDT", "B-ETH_USDT", "B-SOL_USDT", "B-XRP_USDT"]
    depths: list[DepthEvent] = []

    async def _on_depth(evt: DepthEvent) -> None:
        depths.append(evt)

    feed = CoinDCXFeed(pairs=pairs, on_depth_cb=_on_depth, mock_mode=False)
    feed._orderbook_poll_interval = 0.02

    sent_frames: list[dict[str, Any]] = []
    polled_pairs: list[str] = []

    async def _fake_poll_rest_orderbook(pair: str) -> None:
        polled_pairs.append(pair)
        await feed.process_orderbook(pair, {"bids": [["100.0", "50.0"]], "asks": [["100.1", "50.0"]]})

    monkeypatch.setattr(feed, "poll_rest_orderbook", _fake_poll_rest_orderbook)

    class _FakeWS:
        def __init__(self) -> None:
            self._frames = [
                json.dumps({
                    "event": "orderbook",
                    "channel": "B-BTC_USDT@orderbook",
                    "data": {"bids": [["95000", "2.0"]], "asks": [["95010", "2.0"]]},
                }),
                json.dumps({
                    "event": "trade",
                    "data": {"s": "B-ETH_USDT", "p": "3200", "q": "1.0", "T": int(time.time() * 1000), "m": False},
                }),
            ]

        async def send(self, payload: str) -> None:
            sent_frames.append(json.loads(payload))

        def __aiter__(self) -> _FakeWS:
            return self

        async def __anext__(self) -> str:
            if not self._frames:
                await asyncio.sleep(0.05)
                feed.stop()
                raise StopAsyncIteration
            await asyncio.sleep(0.01)
            return self._frames.pop(0)

    class _FakeConnectCtx:
        async def __aenter__(self) -> _FakeWS:
            return _FakeWS()

        async def __aexit__(self, *_args: object) -> bool:
            return False

    monkeypatch.setattr("edge.ingest.coindcx.websockets.connect", lambda *_a, **_kw: _FakeConnectCtx())

    await feed.run()

    join_msg = next(m for m in sent_frames if m.get("event") == "join")
    for p in pairs:
        assert f"{p.lower()}@trades" in join_msg["channels"]
        assert f"{p.lower()}@orderbook" in join_msg["channels"]

    # Both WS orderbook and parallel REST poll emitted DepthEvents covering all 4 pairs
    assert {d.sym for d in depths} == set(pairs)
    assert set(polled_pairs).issubset(set(pairs))
    assert len(polled_pairs) >= 3  # B-BTC_USDT may be satisfied by WS orderbook or REST poll


# ---------------------------------------------------------------------------
# P0 #2: Bootstrap seam drain respects self.paused (silent_mode=self.paused)
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_p0_2_strategist_bootstrap_seam_drain_respects_paused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = load_config()
    bus = MagicMock()
    bus.publish = AsyncMock()
    svc = StrategistService(bus, cfg)

    now_ms = int(time.time() * 1000)
    hist_bar = Bar(
        venue="binance",
        symbol="BTCUSDT",
        timeframe="15m",
        open_ts=now_ms - 1_800_000,
        close_ts=now_ms - 900_000,
        open=95000.0,
        high=95100.0,
        low=94900.0,
        close=95050.0,
        volume=10.0,
        is_closed=True,
    )
    live_bar = Bar(
        venue="binance",
        symbol="BTCUSDT",
        timeframe="15m",
        open_ts=now_ms - 900_000,
        close_ts=now_ms,
        open=95050.0,
        high=95200.0,
        low=95000.0,
        close=95150.0,
        volume=12.0,
        is_closed=True,
    )

    monkeypatch.setattr(
        "edge.strategist.main.bootstrap_klines",
        AsyncMock(return_value={("BTCUSDT", "15m"): [hist_bar]}),
    )

    calls: list[tuple[int, bool]] = []

    async def _spy_process_bar(bar: Bar, silent_mode: bool = False) -> None:
        calls.append((bar.close_ts, silent_mode))

    monkeypatch.setattr(svc, "_process_bar", _spy_process_bar)

    # Restarted while paused: drained live seam bar MUST use silent_mode=True
    svc.paused = True
    svc._pending_live_bars.append(live_bar)
    await svc.bootstrap_and_replay(symbols=["BTCUSDT"], timeframes=["15m"], env="test")

    assert (hist_bar.close_ts, True) in calls
    assert (live_bar.close_ts, True) in calls
    assert (live_bar.close_ts, False) not in calls

    # When NOT paused: drained live seam bar MUST use silent_mode=False
    calls.clear()
    svc.paused = False
    svc._pending_live_bars.append(live_bar)
    await svc.bootstrap_and_replay(symbols=["BTCUSDT"], timeframes=["15m"], env="test")
    assert (live_bar.close_ts, False) in calls


# ---------------------------------------------------------------------------
# P0 #3: ParquetDailyWriter lazy polars, no persistent writers, MemoryBreaker flush
# ---------------------------------------------------------------------------
def test_p0_3_parquet_writer_no_eager_polars_no_pinned_writers_and_breaker_flush(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Importing ParquetDailyWriter when pyarrow is present does not import polars
    code = (
        "import sys, types\n"
        "pa = types.ModuleType('pyarrow')\n"
        "pq = types.ModuleType('pyarrow.parquet')\n"
        "pa.parquet = pq\n"
        "sys.modules['pyarrow'] = pa\n"
        "sys.modules['pyarrow.parquet'] = pq\n"
        "polars_imported = []\n"
        "class _BlockPolars:\n"
        "    def find_spec(self, fullname, *args, **kwargs):\n"
        "        if fullname == 'polars' or fullname.startswith('polars.'):\n"
        "            polars_imported.append(fullname)\n"
        "sys.meta_path.insert(0, _BlockPolars())\n"
        "import edge.store.parquet_writer as pw\n"
        "assert pw.HAVE_PYARROW is True\n"
        "assert pw.HAVE_POLARS is False\n"
        "assert 'polars' not in sys.modules\n"
        "assert polars_imported == []\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=15)
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"

    # 2. PyArrow flush writes chunk files and closes ParquetWriter immediately (zero pinned handles)
    import edge.store.parquet_writer as pw_mod

    opened_writers: list[tuple[Path, bool]] = []

    class _FakePQWriter:
        def __init__(self, path: Path, schema: Any, compression: str = "zstd") -> None:
            _ = schema
            assert compression == "zstd"
            self.path = Path(path)
            self.path.write_bytes(b"PAR1")
            self.closed = False
            opened_writers.append((self.path, False))

        def write_table(self, _table: Any) -> None:
            self.path.write_bytes(b"PAR1DATA")

        def close(self) -> None:
            self.closed = True
            for idx, (p, _c) in enumerate(opened_writers):
                if p == self.path:
                    opened_writers[idx] = (p, True)

    fake_pa = SimpleNamespace(
        schema=lambda cols: cols,
        int64=lambda: "int64",
        string=lambda: "string",
        float32=lambda: "float32",
        bool_=lambda: "bool",
        Table=SimpleNamespace(from_pylist=lambda rows, schema=None: rows),
    )
    fake_pq = SimpleNamespace(ParquetWriter=_FakePQWriter)
    monkeypatch.setattr(pw_mod, "HAVE_PYARROW", True)
    monkeypatch.setattr(pw_mod, "pa", fake_pa, raising=False)
    monkeypatch.setattr(pw_mod, "pq", fake_pq, raising=False)

    parquet_dir = tmp_path / "parquet"
    writer = ParquetDailyWriter(base_dir=parquet_dir, batch_size=2)
    base_ts = 1_764_000_000_000
    for i in range(4):
        writer.write_bar("binance", "BTCUSDT", base_ts + i * 60_000, 100.0, 101.0, 99.0, 100.5 + i, 10.0, timeframe="1m")

    assert writer._writers == {}
    assert len(opened_writers) == 2
    assert all(closed for _p, closed in opened_writers)
    chunk_files = sorted(parquet_dir.rglob("*.parquet"))
    assert len(chunk_files) == 2

    # 3. Unflushed buffered bars flush/close cleanly before MemoryBreaker exits
    unflushed_dir = tmp_path / "breaker_parquet"
    breaker_writer = ParquetDailyWriter(base_dir=unflushed_dir, batch_size=1000)
    breaker_writer.write_bar("coindcx", "B-ETH_USDT", base_ts, 3200.0, 3210.0, 3190.0, 3205.0, 5.0, timeframe="15m")
    assert list(unflushed_dir.rglob("*.parquet")) == []

    monkeypatch.setattr("edge.common.logger.get_rss_kb", lambda: 999_999)
    exit_codes: list[int] = []
    monkeypatch.setattr(os, "_exit", lambda code_val: exit_codes.append(code_val))

    breaker = MemoryBreaker(memory_max_mb=100, kill_ratio=0.85, proc_name="P1:test", hard_exit=True)
    breaker.check_or_exit(now_ts=time.time() + 10.0)

    assert exit_codes == [42]
    flushed_files = list(unflushed_dir.rglob("*.parquet")) + list(unflushed_dir.rglob("*.jsonl"))
    assert len(flushed_files) == 1
    assert breaker_writer._writers == {}


# ---------------------------------------------------------------------------
# P0 #4: Dedicated EDGE_CMD JetStream stream with 7-day (604800s) retention
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_p0_4_edge_cmd_stream_split_and_7day_retention() -> None:
    assert "edge.cmd.>" not in JETSTREAM_SUBJECTS
    assert JETSTREAM_CMD_STREAM_NAME == "EDGE_CMD"
    assert JETSTREAM_CMD_SUBJECTS == ["edge.cmd.>"]
    assert JETSTREAM_CMD_MAX_AGE_S == 604800

    bus = AsyncNatsBus(env="test")
    mock_js = MagicMock()

    async def _stream_info(name: str) -> Any:
        if name == "EDGE":
            return SimpleNamespace(
                config=SimpleNamespace(subjects=[*JETSTREAM_SUBJECTS, "edge.cmd.>"], max_bytes=1024, max_age=86400)
            )
        from nats.js.errors import NotFoundError

        raise NotFoundError()

    mock_js.stream_info = AsyncMock(side_effect=_stream_info)
    mock_js.update_stream = AsyncMock()
    mock_js.add_stream = AsyncMock()
    bus.js = mock_js

    await bus._ensure_stream()

    mock_js.update_stream.assert_awaited_once()
    assert mock_js.update_stream.await_args.kwargs["name"] == "EDGE"
    assert "edge.cmd.>" not in mock_js.update_stream.await_args.kwargs["subjects"]

    mock_js.add_stream.assert_awaited_once()
    cmd_kwargs = mock_js.add_stream.await_args.kwargs
    assert cmd_kwargs["name"] == "EDGE_CMD"
    assert cmd_kwargs["subjects"] == ["edge.cmd.>"]
    assert cmd_kwargs["max_age"] == 604800


# ---------------------------------------------------------------------------
# P0 #5: tp_pct persistence, 2-tranche TP2 auto-close, /close mid fallback
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_p0_5_two_tranche_autoclose_tp2_and_close_live_mid_fallback(tmp_path: Path) -> None:
    db_path = tmp_path / "p0_5.db"
    db = await init_db(db_path)
    ledger = PnLLedger(db_path=db_path, default_equity_usd=10000.0)
    await ledger.initialize()

    bus = AsyncNatsBus(env="test")
    await bus.connect()
    tracker = TradeTracker(db=db, nats_client=bus, pnl_ledger=ledger)
    svc = TrackerService(tracker=tracker, db=db, bus=bus, pnl_ledger=ledger)

    # 1. S1-BASIS (70/30 2-tranche): persists tp_pct & auto-closes at TP2 with zero ghost qty
    cand_s1 = _make_candidate(
        sig_id="S1-TWO-TRANCHE",
        strat="S1-BASIS",
        entry=50000.0,
        sl=49000.0,
        tp1=51500.0,
        tp2=53000.0,
        tp3=0.0,
        tp_pct=[0.70, 0.30, 0.0],
        notional_inr=5000.0,  # 0.10 qty
    )
    dec_s1 = VetoDecision(
        sig_id=cand_s1.sig_id,
        ts=cand_s1.ts,
        passed=True,
        action="FIRE_T1",
        conf_raw=0.85,
        conf_cal=0.85,
        conf_final=0.85,
        sub_scores=cand_s1.sub_scores,
        candidate=cand_s1,
        size_multiplier=1.0,
        approved_notional=5000.0,
        approved_risk_pct=0.005,
    )
    await svc.on_veto_decision_msg(encode(dec_s1))
    row_s1 = await db.get_signal(cand_s1.sig_id)
    assert row_s1 is not None
    assert json.loads(row_s1["tp_pct"]) == [0.7, 0.3, 0.0]

    await tracker.confirm_fill(cand_s1.sig_id, fill_price=50000.0, fill_qty=0.10)
    now_ms = int(time.time() * 1000)

    # Hit TP1 -> books 70% (0.07 qty), 0.03 remains
    tracker._tick_cache["BTC_USDT"] = {
        "price": 51600.0,
        "bid": 51600.0,
        "ask": 51600.0,
        "high_wick": 51600.0,
        "low_wick": 50050.0,
        "local_recv_ts": now_ms,
        "ts": now_ms,
    }
    ev1 = await tracker.evaluate_active_trades()
    assert any(e.state == TradeState.TP1_HIT.value for e in ev1)
    assert tracker._active_trades[cand_s1.sig_id]["remaining_qty"] == pytest.approx(0.03)

    # Hit TP2 -> auto-closes trade (CLOSED, removed from _active_trades, 0.03 booked = 100% total)
    tracker._tick_cache["BTC_USDT"].update({
        "price": 53100.0,
        "bid": 53100.0,
        "ask": 53100.0,
        "high_wick": 53100.0,
        "low_wick": 51600.0,
        "local_recv_ts": int(time.time() * 1000),
    })
    ev2 = await tracker.evaluate_active_trades()
    assert any(e.state == TradeState.CLOSED.value for e in ev2)
    assert cand_s1.sig_id not in tracker._active_trades
    closed_row = await db.get_signal(cand_s1.sig_id)
    assert closed_row is not None and closed_row["state"] == "CLOSED"

    async with db.connect() as conn:
        cur = await conn.execute("SELECT SUM(qty) FROM pnl_ledger WHERE sig_id = ?", (cand_s1.sig_id,))
        tot_qty_row = await cur.fetchone()
    assert tot_qty_row is not None and tot_qty_row[0] == pytest.approx(0.10)

    # 2. S6-ORB manual /tp 2 via TelegramBridge closes at TP2 and books 40%
    cand_s6 = _make_candidate(
        sig_id="S6-TWO-TRANCHE",
        strat="S6-ORB",
        entry=50000.0,
        sl=49000.0,
        tp1=51500.0,
        tp2=53000.0,
        tp3=0.0,
        tp_pct=[0.60, 0.40, 0.0],
        notional_inr=5000.0,
    )
    dec_s6 = VetoDecision(
        sig_id=cand_s6.sig_id,
        ts=cand_s6.ts,
        passed=True,
        action="FIRE_T1",
        conf_raw=0.85,
        conf_cal=0.85,
        conf_final=0.85,
        sub_scores=cand_s6.sub_scores,
        candidate=cand_s6,
        size_multiplier=1.0,
        approved_notional=5000.0,
        approved_risk_pct=0.005,
    )
    await svc.on_veto_decision_msg(encode(dec_s6))
    await tracker.confirm_fill(cand_s6.sig_id, fill_price=50000.0, fill_qty=0.10)
    await svc.on_journal_ack_msg(encode(JournalAck(sig_id=cand_s6.sig_id, action="TP1", price=51500.0, tp_stage=1, ts=now_ms)))
    assert tracker._active_trades[cand_s6.sig_id]["remaining_qty"] == pytest.approx(0.04)
    await svc.on_journal_ack_msg(encode(JournalAck(sig_id=cand_s6.sig_id, action="TP2", price=53000.0, tp_stage=2, ts=now_ms)))
    assert cand_s6.sig_id not in tracker._active_trades
    s6_row = await db.get_signal(cand_s6.sig_id)
    assert s6_row is not None and s6_row["state"] == "CLOSED"

    # 3. /close with price == 0.0 falls back to live/cached mid price instead of current_sl
    cand_close = _make_candidate(
        sig_id="CLOSE-MID-1",
        strat="S1-BASIS",
        entry=50000.0,
        sl=49000.0,
        tp1=51500.0,
        tp2=53000.0,
        notional_inr=5000.0,
    )
    dec_close = VetoDecision(
        sig_id=cand_close.sig_id,
        ts=cand_close.ts,
        passed=True,
        action="FIRE_T1",
        conf_raw=0.85,
        conf_cal=0.85,
        conf_final=0.85,
        sub_scores=cand_close.sub_scores,
        candidate=cand_close,
        size_multiplier=1.0,
        approved_notional=5000.0,
        approved_risk_pct=0.005,
    )
    await svc.on_veto_decision_msg(encode(dec_close))
    await tracker.confirm_fill(cand_close.sig_id, fill_price=50000.0, fill_qty=0.10)
    tracker._tick_cache["BTC_USDT"] = {
        "price": 50600.0,
        "bid": 50590.0,
        "ask": 50610.0,
        "local_recv_ts": int(time.time() * 1000),
    }
    await svc.on_journal_ack_msg(encode(JournalAck(sig_id=cand_close.sig_id, action="CLOSE", price=0.0, ts=now_ms)))

    async with db.connect() as conn:
        cur = await conn.execute("SELECT exit_px FROM pnl_ledger WHERE sig_id = ?", (cand_close.sig_id,))
        exit_row = await cur.fetchone()
    assert exit_row is not None
    assert float(exit_row[0]) == pytest.approx(50600.0)  # Cached mid, NOT sl=49000.0!

    # TelegramBridge /close resolves live mid into published JournalAck
    tg_cfg = EdgeConfig(
        env="test",
        db=DatabaseConfig(path=str(db_path)),
        telegram=TelegramConfig(
            enabled=True,
            bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
            admin_chat_ids=["10001"],
        ),
    )
    published_acks: list[JournalAck] = []
    mock_bus = MagicMock()
    mock_bus.publish = AsyncMock(side_effect=lambda subj, payload: published_acks.append(payload) if subj == SUBJECT_JOURNAL_ACK else None)
    bridge = TelegramBridge(tg_cfg, db=db, bus=mock_bus)
    bridge.record_market_price("B-BTC_USDT", 50750.0, venue="coindcx")

    cmd_close = next(h.callback for h in bridge.dp.message.handlers if h.callback.__name__ == "cmd_close")
    msg = MagicMock()
    msg.from_user.id = 10001
    msg.reply = AsyncMock()
    cmd_obj = MagicMock()
    cmd_obj.args = cand_close.sig_id
    await cmd_close(msg, cmd_obj)

    assert published_acks[-1].action == "CLOSE"
    assert published_acks[-1].price == pytest.approx(50750.0)

    # S5-VWAP (70/30) persisted in signals and auto-closes at TP2
    cand_s5 = _make_candidate(
        sig_id="S5-TWO-TRANCHE",
        strat="S5-VWAP",
        entry=50000.0,
        sl=49000.0,
        tp1=51500.0,
        tp2=53000.0,
        tp3=0.0,
        tp_pct=[0.70, 0.30, 0.0],
        notional_inr=5000.0,
    )
    dec_s5 = VetoDecision(
        sig_id=cand_s5.sig_id,
        ts=cand_s5.ts,
        passed=True,
        action="FIRE_T1",
        conf_raw=0.85,
        conf_cal=0.85,
        conf_final=0.85,
        sub_scores=cand_s5.sub_scores,
        candidate=cand_s5,
        size_multiplier=1.0,
        approved_notional=5000.0,
        approved_risk_pct=0.005,
    )
    await svc.on_veto_decision_msg(encode(dec_s5))
    await tracker.confirm_fill(cand_s5.sig_id, fill_price=50000.0, fill_qty=0.10)
    await svc.on_journal_ack_msg(encode(JournalAck(sig_id=cand_s5.sig_id, action="TP1", price=51500.0, tp_stage=1, ts=now_ms)))
    await svc.on_journal_ack_msg(encode(JournalAck(sig_id=cand_s5.sig_id, action="TP2", price=53000.0, tp_stage=2, ts=now_ms)))
    assert cand_s5.sig_id not in tracker._active_trades
    s5_row = await db.get_signal(cand_s5.sig_id)
    assert s5_row is not None and s5_row["state"] == "CLOSED"


# ---------------------------------------------------------------------------
# P0 #6: install.sh excludes .ssh/ and data/ from rsync --delete
# ---------------------------------------------------------------------------
def test_p0_6_install_sh_rsync_excludes_ssh_and_data() -> None:
    install_text = Path("install.sh").read_text(encoding="utf-8")
    m = re.search(r"rsync\s+-av\s+--delete.*?/opt/edge/", install_text, re.DOTALL)
    assert m is not None
    rsync_cmd = m.group(0)
    assert "--exclude='.ssh/'" in rsync_cmd
    assert "--exclude='data/'" in rsync_cmd


# ---------------------------------------------------------------------------
# P1 #8: NewsHarvester._parse_feed_titles rejects raw HTML <title> pages
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_p1_8_news_harvester_rejects_html_error_titles_and_preserves_staleness(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cf_html = (
        "<!DOCTYPE html><html><head><title>Just a moment...</title></head>"
        "<body><h1>Checking your browser before accessing coindesk.com</h1></body></html>"
    )
    bad_gw_html = "<html><head><title>502 Bad Gateway</title></head><body>nginx</body></html>"
    assert NewsHarvester._parse_feed_titles(cf_html) == []
    assert NewsHarvester._parse_feed_titles(bad_gw_html) == []

    events = []

    async def _on_evt(evt: Any) -> None:
        events.append(evt)

    harvester = NewsHarvester(on_event_cb=_on_evt, mock_mode=False)
    stale_ts = time.time() - 500.0
    harvester._last_successful_poll_ts = stale_ts

    class _FakeResp:
        status = 200

        async def text(self) -> str:
            return cf_html

        async def __aenter__(self) -> _FakeResp:
            return self

        async def __aexit__(self, *_args: object) -> bool:
            return False

    class _FakeSession:
        def __init__(self, **_kw: object) -> None:
            _ = _kw

        def get(self, _url: str) -> _FakeResp:
            return _FakeResp()

        async def __aenter__(self) -> _FakeSession:
            return self

        async def __aexit__(self, *_args: object) -> bool:
            return False

    monkeypatch.setattr("edge.news.harvester.aiohttp.ClientSession", _FakeSession)

    await harvester._poll_feeds()
    assert events == []
    assert harvester._last_successful_poll_ts == stale_ts


# ---------------------------------------------------------------------------
# P1 #10: AsyncNatsBus._on_disconnected sets is_connected=False for /status
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_p1_10_nats_on_disconnected_updates_is_connected_and_tg_status(tmp_path: Path) -> None:
    db_path = tmp_path / "status.db"
    db = await init_db(db_path)
    await db.insert_metric(ts=int(time.time() * 1000), rss_kb=50000, lag_ms=5, feed_state="LIVE")

    bus = AsyncNatsBus(env="test")
    bus.is_connected = True
    await bus._on_disconnected()
    assert bus.is_connected is False

    cfg = EdgeConfig(
        env="test",
        db=DatabaseConfig(path=str(db_path)),
        telegram=TelegramConfig(
            enabled=True,
            bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
            admin_chat_ids=["10001"],
        ),
    )
    bridge = TelegramBridge(cfg, db=db, bus=bus)
    cmd_status = next(h.callback for h in bridge.dp.message.handlers if h.callback.__name__ == "cmd_status")
    msg = MagicMock()
    msg.from_user.id = 10001
    msg.reply = AsyncMock()

    await cmd_status(msg)
    assert "NATS Tunnel: Disconnected" in msg.reply.call_args[0][0]

    await bus._on_reconnected()
    assert bus.is_connected is True
    msg.reply.reset_mock()
    await cmd_status(msg)
    assert "NATS Tunnel: Connected" in msg.reply.call_args[0][0]


def test_tracker_main_import_no_circular_import() -> None:
    """Verify edge.tracker.main imports cleanly in a fresh Python process without circular imports."""
    proc = subprocess.run(
        [sys.executable, "-c", "import edge.tracker.main"],
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert proc.returncode == 0, f"stdout={proc.stdout}\nstderr={proc.stderr}"
