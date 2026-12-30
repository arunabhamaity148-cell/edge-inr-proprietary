"""Regression tests for Full Repo A-to-Z Deep Re-Audit fixes."""

from __future__ import annotations

import json
import math
import sqlite3
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from edge.bus.nats_client import AsyncNatsBus
from edge.bus.schemas import Bar, Candidate, DepthEvent, SubScores, Tick, encode
from edge.config import DatabaseConfig, EdgeConfig, TelegramConfig, load_config
from edge.execution.cost_model import compute_hybrid_atr_hurdle, resolve_tier_floor_pct
from edge.features.sniper_edges import construct_i13_targets
from edge.ingest.binance import BinanceFeed
from edge.ingest.coindcx import CoinDCXFeed
from edge.strategies.confluence import compute_adx_pure
from edge.strategies.s6_orb import S6ORBScanner
from edge.strategist.main import StrategistService
from edge.tg.bot import TelegramBridge
from edge.veto.gates import VetoEngine
from edge.veto.ledger import VetoLedger
from edge.veto.main import VetoService


def test_i13_targets_resolves_tick_size_from_registry():
    """construct_i13_targets resolves InstrumentRegistry.resolve() and aligns to tick_size."""
    btc = construct_i13_targets(
        direction="LONG",
        entry=90000.0,
        sl=89500.0,
        atr_val=400.0,
        tp1_r=1.5,
        tp2_r=3.0,
        symbol="BTCUSDT",
    )
    assert btc["valid"] is True
    assert btc["tp1"] == 90750.0
    assert btc["tp2"] == 91500.0

    doge = construct_i13_targets(
        direction="LONG",
        entry=0.15000,
        sl=0.14500,
        atr_val=0.00400,
        tp1_r=1.5,
        tp2_r=3.0,
        symbol="DOGEUSDT",
    )
    assert doge["valid"] is True
    assert doge["tp1"] == pytest.approx(0.1575, abs=1e-5)
    assert doge["tp2"] == pytest.approx(0.1650, abs=1e-5)


@pytest.mark.asyncio
async def test_veto_counts_tp1_and_tp2_hit_as_open_positions(tmp_path):
    """Positions in TP1_HIT or TP2_HIT are still open and must count toward risk & cluster caps."""
    db_file = tmp_path / "tp_open.db"
    now_ms = int(time.time() * 1000)
    with sqlite3.connect(str(db_file)) as conn:
        conn.execute(
            """CREATE TABLE signals (
                sig_id TEXT PRIMARY KEY,
                state TEXT,
                pair TEXT,
                dir TEXT,
                approved_risk_pct REAL,
                created_at INTEGER
            );"""
        )
        conn.execute("INSERT INTO signals VALUES ('SIG-1', 'TP1_HIT', 'SOL/USDT:USDT', 'LONG', 0.005, ?);", (now_ms,))
        conn.execute("INSERT INTO signals VALUES ('SIG-2', 'TP2_HIT', 'BTC/USDT:USDT', 'SHORT', 0.004, ?);", (now_ms,))
        conn.execute("INSERT INTO signals VALUES ('SIG-3', 'CLOSED', 'ETH/USDT:USDT', 'LONG', 0.005, ?);", (now_ms,))

    cfg = load_config()
    bus = AsyncMock(spec=AsyncNatsBus)
    engine = VetoEngine(cfg)
    ledger = AsyncMock(spec=VetoLedger)
    ledger.db_path = str(db_file)
    svc = VetoService(engine, ledger, bus)

    open_pos, sigs_week, opp_exists, cluster_risk = svc._query_db_risk_metrics("BTC/USDT:USDT", "LONG")
    assert open_pos == 2
    assert sigs_week == 3
    assert opp_exists is True
    assert cluster_risk == pytest.approx(0.009, rel=1e-4)

    open_risks = await svc._query_open_position_risks()
    assert open_risks is not None
    assert len(open_risks) == 2
    assert {r.pair for r in open_risks} == {"SOL/USDT:USDT", "BTC/USDT:USDT"}


@pytest.mark.asyncio
async def test_veto_g11_thin_notional_depth_below_100_usd_not_treated_as_mult():
    """DepthEvent with $50 notional must compute 0.05x depth_mult (and VETO G11), not 50x."""
    cfg = load_config()
    bus = AsyncMock(spec=AsyncNatsBus)
    engine = VetoEngine(cfg)
    ledger = AsyncMock(spec=VetoLedger)
    svc = VetoService(engine, ledger, bus)

    now_ms = int(time.time() * 1000)
    await svc.on_tick_msg(encode(Tick(venue="binance", symbol="BTCUSDT", ts=now_ms, price=90000.0, size=1.0, side="buy")))
    await svc.on_depth_msg(
        encode(
            DepthEvent(
                ts=now_ms,
                venue="binance",
                sym="BTCUSDT",
                spread_bps=2.0,
                depth_05pct_notional=50.0,
                best_bid=89990.0,
                best_ask=90010.0,
                mid=90000.0,
            )
        )
    )
    cand = Candidate(
        sig_id="THIN-001",
        ts=now_ms,
        venue="binance",
        pair="BTC/USDT:USDT",
        dir="LONG",
        strat="S2-SWEEP",
        ver="3.2",
        entry_lo=89990.0,
        entry_hi=90010.0,
        sl=89000.0,
        tp=[91500.0, 93000.0, 0.0],
        tp_pct=[0.5, 0.3, 0.2],
        risk_pct=0.005,
        notional_inr=1000.0,
        conf_raw=0.90,
        sub_scores=SubScores(setup=0.9, align=0.9, regime=0.9, rail=0.9, news=0.95),
        ttl_s=300,
        max_hold_h=24,
        reason="Thin book test",
        is_futures=True,
        ev_net=30.0,
        hurdle=15.0,
    )
    ctx = svc._build_context(cand)
    assert ctx.depth_mult_05pct == pytest.approx(0.05, abs=1e-3)
    decision = engine.evaluate(cand, ctx)
    assert decision.passed is False
    assert any("G11_THIN_DEPTH" in r for r in decision.veto_reasons)


@pytest.mark.asyncio
async def test_veto_ignores_non_finite_tick_prices():
    """Non-finite tick prices must not enter _latest_price or _btc_prices."""
    cfg = load_config()
    svc = VetoService(VetoEngine(cfg), AsyncMock(spec=VetoLedger), AsyncMock(spec=AsyncNatsBus))
    now_ms = int(time.time() * 1000)
    await svc.on_tick_msg(encode(Tick(venue="binance", symbol="BTCUSDT", ts=now_ms, price=float("nan"), size=1.0, side="buy")))
    await svc.on_tick_msg(encode(Tick(venue="binance", symbol="BTCUSDT", ts=now_ms, price=float("inf"), size=1.0, side="buy")))
    assert "btc_usdt" not in svc._latest_price
    assert len(svc._btc_prices) == 0


def test_s6_orb_and_adx_reject_non_finite_bars():
    """S6 ORB rejects NaN/inf highs/lows without poisoning session; compute_adx_pure handles NaN."""
    scanner = S6ORBScanner()
    bad_bar = Bar(
        venue="binance",
        symbol="BTCUSDT",
        timeframe="15m",
        open_ts=1763625600000,  # 08:00 UTC
        close_ts=1763626499999,
        open=90000.0,
        high=float("nan"),
        low=89900.0,
        close=90050.0,
        volume=10.0,
        is_closed=True,
    )
    assert scanner.on_bar_15m(pair="BTCUSDT", bar=bad_bar, atr_15=100.0) is None
    assert ("BTCUSDT", "LONDON") not in scanner._sessions

    adx = compute_adx_pure([100.0] * 35, [99.0] * 34 + [float("nan")], [99.5] * 35, period=14)
    assert math.isnan(adx)


@pytest.mark.asyncio
async def test_binance_and_coindcx_depth_sub_dollar_precision_and_nan_guard():
    """DepthEvent.mid preserves sub-$1 precision and rejects non-finite frames."""
    binance_depths: list[DepthEvent] = []
    binance_bars: list[Bar] = []

    async def on_b_depth(d: DepthEvent) -> None:
        binance_depths.append(d)

    async def on_b_bar(b: Bar) -> None:
        binance_bars.append(b)

    bf = BinanceFeed(symbols=["DOGEUSDT"], on_depth_cb=on_b_depth, on_bar_cb=on_b_bar)
    await bf.process_message(
        json.dumps({
            "e": "depthUpdate",
            "E": 1000,
            "s": "DOGEUSDT",
            "u": 10,
            "pu": 9,
            "b": [["0.15340", "10000"]],
            "a": [["0.15350", "10000"]],
        })
    )
    assert len(binance_depths) == 1
    assert binance_depths[0].mid == pytest.approx(0.15345, abs=1e-6)

    # Non-finite depth & kline must be rejected
    await bf.process_message(
        json.dumps({
            "e": "depthUpdate",
            "E": 1001,
            "s": "DOGEUSDT",
            "u": 11,
            "pu": 10,
            "b": [["NaN", "10000"]],
            "a": [["0.15350", "10000"]],
        })
    )
    await bf.process_message(
        json.dumps({
            "e": "kline",
            "s": "DOGEUSDT",
            "k": {"t": 1000, "T": 2000, "i": "15m", "o": "0.15", "h": "NaN", "l": "0.14", "c": "0.15", "v": "10", "x": True},
        })
    )
    assert len(binance_depths) == 1
    assert len(binance_bars) == 0

    # CoinDCX sub-$1 depth mid precision & 429 handling on orderbook
    dcx_depths: list[DepthEvent] = []

    async def on_d_depth(d: DepthEvent) -> None:
        dcx_depths.append(d)

    cf = CoinDCXFeed(pairs=["B-DOGE_USDT"], on_depth_cb=on_d_depth)
    await cf.process_orderbook("B-DOGE_USDT", {"bids": [["0.15340", "10000"]], "asks": [["0.15350", "10000"]]})
    assert len(dcx_depths) == 1
    assert dcx_depths[0].mid == pytest.approx(0.15345, abs=1e-6)

    class _Mock429Resp:
        status = 429
        headers = {"Retry-After": "12"}
        async def __aenter__(self):
            return self
        async def __aexit__(self, *args):
            pass

    mock_session = MagicMock()
    mock_session.closed = False
    mock_session.get = MagicMock(return_value=_Mock429Resp())
    cf._session = mock_session
    await cf.poll_rest_orderbook("B-DOGE_USDT")
    assert cf._rate_limited_until > time.time()


def test_cost_model_15_pair_default_tier_floors():
    """resolve_tier_floor_pct & compute_hybrid_atr_hurdle cover v1.1 tiers without risk_cfg."""
    assert resolve_tier_floor_pct("XAUUSDT") == pytest.approx(0.0025)
    assert resolve_tier_floor_pct("BNBUSDT") == pytest.approx(0.0075)
    assert resolve_tier_floor_pct("UNIUSDT") == pytest.approx(0.0085)
    assert resolve_tier_floor_pct("AAVEUSDT") == pytest.approx(0.0085)
    assert compute_hybrid_atr_hurdle("XAUUSDT", "1h", atr_val=None, entry_price=2600.0, risk_cfg=None) == pytest.approx(0.0025)


@pytest.mark.asyncio
async def test_tg_why_word_boundary_no_uni_false_positive_and_tp_validation(tmp_path):
    """'/why' must not match UNI against UNINITIALIZED; '/tp' must reject non-positive/NaN prices."""
    db_file = tmp_path / "tg_why_test.db"
    with sqlite3.connect(str(db_file)) as conn:
        conn.execute(
            """CREATE TABLE veto_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts INTEGER NOT NULL,
                rule_id TEXT NOT NULL,
                severity TEXT NOT NULL,
                detail TEXT NOT NULL,
                blocked_sig TEXT NOT NULL,
                conf_final REAL,
                veto_hash TEXT,
                cohort TEXT DEFAULT ''
            );"""
        )
        conn.execute(
            "INSERT INTO veto_log (ts, rule_id, severity, detail, blocked_sig, conf_final, veto_hash) "
            "VALUES (?, 'VETO_MISSING_DATA_UNINITIALIZED_CONTEXT', 'HARD', '[BTC/USDT:USDT] Action: VETO', 'S2-LONG-BTCUSDT-1', 0.0, 'abc')",
            (int(time.time() * 1000),),
        )

    cfg = EdgeConfig(
        telegram=TelegramConfig(
            enabled=True,
            bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
            admin_chat_ids=["99999"],
        ),
        db=DatabaseConfig(path=str(db_file)),
        binance=load_config().binance,
    )
    bridge = TelegramBridge(cfg, ledger=VetoLedger(db_file))

    msg_why = MagicMock()
    msg_why.from_user.id = 99999
    msg_why.reply = AsyncMock()
    why_cb = next(h.callback for h in bridge.dp.message.handlers if h.callback.__name__ == "cmd_why")
    await why_cb(msg_why)
    why_text = msg_why.reply.call_args[0][0]
    uni_line = next(line for line in why_text.splitlines() if "UNI/USDT" in line)
    assert "Scanning — no qualifying setup triggered recently." in uni_line

    # /tp rejects negative and NaN prices
    tp_cb = next(h.callback for h in bridge.dp.message.handlers if h.callback.__name__ == "cmd_tp")
    msg_tp = MagicMock()
    msg_tp.from_user.id = 99999
    msg_tp.reply = AsyncMock()
    await tp_cb(msg_tp, SimpleNamespace(args="SIG-1 1 -100"))
    assert "Invalid price format" in msg_tp.reply.call_args[0][0]
    await tp_cb(msg_tp, SimpleNamespace(args="SIG-1 1 nan"))
    assert "Invalid price format" in msg_tp.reply.call_args[0][0]


def test_strategist_fallback_fx_positive():
    """StrategistService.get_usdt_inr_rate falls back safely to 90.0 if config FX is invalid."""
    cfg = load_config()
    svc = StrategistService(AsyncMock(spec=AsyncNatsBus), cfg)
    assert svc.get_usdt_inr_rate() == 90.0
