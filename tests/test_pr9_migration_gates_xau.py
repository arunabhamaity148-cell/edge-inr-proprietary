"""PR9: legacy SQLite migration, G06/G16 removal, S3/S5/S6 skip counters, XAU 422 isolation."""

from __future__ import annotations

import logging
import sqlite3
import time
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from edge.bus.schemas import Candidate, SubScores
from edge.config import EdgeConfig
from edge.ingest.coindcx import CoinDCXFeed
from edge.store.db import Database
from edge.strategies.s3_coil import CoilReleaseScanner
from edge.strategies.s5_vwap import S5VWAPScanner
from edge.strategies.s6_orb import S6ORBScanner
from edge.veto.gates import GateContext, VetoEngine


def _candidate() -> Candidate:
    return Candidate(
        sig_id="PR9-CAND",
        ts=int(time.time() * 1000),
        venue="coindcx",
        pair="BTC_USDT",
        dir="LONG",
        strat="S1-BASIS",
        ver="2.0",
        entry_lo=50000.0,
        entry_hi=50100.0,
        sl=49000.0,
        tp=[51500.0, 53000.0],
        tp_pct=[0.5, 0.5],
        risk_pct=0.01,
        notional_inr=10000.0,
        conf_raw=0.95,
        sub_scores=SubScores(0.9, 0.9, 0.9, 0.9, 0.9),
        ttl_s=180,
        max_hold_h=12,
        reason="PR9 gate isolation",
        ev_net=25.0,
        hurdle=15.0,
        is_futures=True,
    )


@pytest.mark.asyncio
async def test_legacy_news_events_without_action_migrates_and_persists(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_news.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE news_events (
            id TEXT PRIMARY KEY,
            ts INTEGER NOT NULL,
            src TEXT,
            domain TEXT,
            tier TEXT,
            impact TEXT,
            pol REAL,
            asset TEXT,
            ttl_s INTEGER,
            summary TEXT
        );
        """
    )
    conn.commit()
    conn.close()

    db = Database(db_path)
    await db.init_schema()
    await db.init_schema()

    async with db.connect() as migrated:
        async with migrated.execute("PRAGMA table_info(news_events);") as cur:
            cols = {str(row[1]) for row in await cur.fetchall()}
    assert {"action", "ttl_min", "vel_10m", "raw"}.issubset(cols)

    await db.insert_news_event(
        event_id="NE-PR9",
        ts=int(time.time() * 1000),
        src="coindesk_rss",
        domain="coindesk.com",
        tier="T2",
        pol=-0.2,
        impact="noise",
        action="HOLD",
        ttl_s=900,
        ttl_min=15,
        vel_10m=1,
        asset="GLOBAL",
        summary="legacy migrate",
        raw="legacy migrate",
    )
    async with db.connect() as check:
        async with check.execute(
            "SELECT id, action, ttl_min, vel_10m, raw FROM news_events WHERE id = ?",
            ("NE-PR9",),
        ) as cur:
            row = await cur.fetchone()
    assert row is not None
    assert row[0] == "NE-PR9"
    assert row[1] == "HOLD"
    assert row[2] == 15
    assert row[3] == 1
    assert row[4] == "legacy migrate"


@pytest.mark.asyncio
async def test_legacy_signals_veto_log_and_kill_funnel_gain_writer_columns(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy_core.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE signals (sig_id TEXT PRIMARY KEY, ts_utc INTEGER NOT NULL);")
    conn.execute(
        "CREATE TABLE veto_log (id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, rule_id TEXT NOT NULL);"
    )
    conn.execute("CREATE TABLE kill_funnel (date_utc TEXT NOT NULL, strategy TEXT NOT NULL);")
    conn.commit()
    conn.close()

    db = Database(db_path)
    await db.init_schema()
    async with db.connect() as migrated:
        async with migrated.execute("PRAGMA table_info(signals);") as cur:
            signal_cols = {str(row[1]) for row in await cur.fetchall()}
        async with migrated.execute("PRAGMA table_info(veto_log);") as cur:
            veto_cols = {str(row[1]) for row in await cur.fetchall()}
        async with migrated.execute("PRAGMA table_info(kill_funnel);") as cur:
            funnel_cols = {str(row[1]) for row in await cur.fetchall()}
    assert {"initial_sl", "entry_price", "cohort", "tp_pct", "approved_notional"}.issubset(signal_cols)
    assert {"severity", "detail", "blocked_sig", "cohort"}.issubset(veto_cols)
    assert {"gate_or_stage", "count", "updated_at"}.issubset(funnel_cols)


def test_g06_and_g16_removal_does_not_change_other_gates() -> None:
    engine = VetoEngine(EdgeConfig())
    cand = _candidate()

    baseline = engine.evaluate(cand, GateContext.create_valid())
    with_dead_inputs = engine.evaluate(
        cand,
        GateContext.create_valid(cascade_intensity=4.2, adl_top_band_active=True),
    )
    assert baseline.passed is True
    assert with_dead_inputs.passed is True
    assert baseline.penalties == with_dead_inputs.penalties
    assert baseline.veto_reasons == with_dead_inputs.veto_reasons
    assert "G06_CASCADE_IN_PROGRESS" not in with_dead_inputs.penalties
    assert "G16_ADL_TOP_BAND" not in with_dead_inputs.penalties

    missing_spread = engine.evaluate(cand, GateContext.create_valid(spread_bps=None))
    assert missing_spread.passed is False
    assert "G11_MISSING_DATA_SPREAD" in missing_spread.veto_reasons

    killed = engine.evaluate(cand, GateContext.create_valid(kill_switch_active=True))
    assert killed.passed is False
    assert killed.penalties["G18_LOSS_LIMIT"] == 1.0

    opposite = engine.evaluate(cand, GateContext.create_valid(opposite_position_exists=True))
    assert opposite.passed is False
    assert opposite.penalties["G20_OPPOSITE_POSITION"] == 1.0

    liq = engine.evaluate(cand, GateContext.create_valid(liq_distance_sl_mult=5.0))
    assert liq.passed is False
    assert "G07_LIQUIDATION_TOO_CLOSE" in liq.penalties


def test_s3_s5_s6_skip_callbacks_record_actual_reject_reasons() -> None:
    s3_reasons: list[str] = []
    assert CoilReleaseScanner.evaluate(pair="BTCUSDT", skip_cb=s3_reasons.append) is None
    assert s3_reasons == ["S3_SKIP_MISSING_BARS"]

    from edge.bus.schemas import Bar

    s5_reasons: list[str] = []
    scanner5 = S5VWAPScanner()
    unclosed = Bar(
        venue="binance",
        symbol="BTCUSDT",
        timeframe="15m",
        open_ts=1,
        close_ts=2,
        open=1.0,
        high=1.0,
        low=1.0,
        close=1.0,
        volume=1.0,
        is_closed=False,
    )
    assert scanner5.on_bar_15m(pair="BTCUSDT", bar=unclosed, skip_cb=s5_reasons.append) is None
    assert s5_reasons == ["S5_SKIP_UNCLOSED"]

    bad_bar = Bar(
        venue="binance",
        symbol="BTCUSDT",
        timeframe="15m",
        open_ts=1,
        close_ts=2,
        open=0.0,
        high=1.0,
        low=1.0,
        close=1.0,
        volume=1.0,
        is_closed=True,
    )
    s6_reasons: list[str] = []
    scanner6 = S6ORBScanner()
    assert scanner6.on_bar_15m(pair="BTCUSDT", bar=bad_bar, atr_15=1.0, skip_cb=s6_reasons.append) is None
    assert s6_reasons == ["S6_SKIP_BAD_BAR"]


@pytest.mark.asyncio
async def test_xau_422_uses_futures_url_backs_off_and_logs_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    feed = CoinDCXFeed(pairs=["B-XAU_USDT"], mock_mode=False)
    captured: list[str] = []

    class _Resp:
        status = 422

        async def json(self):
            return {"code": 422, "message": "Invalid pair B-XAU_USDT"}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_a):
            return False

    mock_session = MagicMock()
    mock_session.closed = False

    def _get(url, params=None):
        captured.append(url)
        return _Resp()

    mock_session.get = _get
    feed._session = mock_session

    with caplog.at_level(logging.WARNING, logger="edge.ingest.coindcx"):
        await feed.poll_rest_orderbook("B-XAU_USDT")
        await feed.poll_rest_orderbook("B-XAU_USDT")
        await feed.poll_rest_candles("B-XAU_USDT", "1m")

    assert captured
    assert all("/market_data/orderbook" not in url or "/market_data/v3/orderbook/" in url for url in captured)
    assert all("/market_data/candles?" not in url and not url.endswith("/market_data/candles") for url in captured)
    assert any(url.endswith("/market_data/v3/orderbook/B-XAU_USDT-futures/50") for url in captured)
    warnings = [r.message for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "B-XAU_USDT" in warnings[0]
    assert "No synthetic book or candles" in warnings[0]
    assert feed._pair_in_backoff("B-XAU_USDT")
