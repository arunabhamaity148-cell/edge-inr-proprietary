"""Regression tests for MTF candle warm-up, feature isolation, and /why 15-pair diagnostics."""

from __future__ import annotations

import sqlite3
import time
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from edge.bus.schemas import Bar, FeatureEvent, encode
from edge.config import DatabaseConfig, EdgeConfig, TelegramConfig, load_config
from edge.ingest.backfill import bootstrap_klines, fetch_klines_for_symbol_tf
from edge.strategist.main import StrategistService
from edge.tg.bot import TelegramBridge
from edge.veto.ledger import VetoLedger


@pytest.mark.asyncio
async def test_backfill_parses_taker_buy_vol_and_prioritizes_htf_order():
    """REST backfill extracts row[9] taker_buy_vol, skips NaN rows, and fetches 4h/1h/15m before 1m."""
    now_ms = 1_763_640_000_000
    requested_order: list[tuple[str, str]] = []

    class _MockResp:
        status = 200

        def __init__(self, tf: str) -> None:
            self._tf = tf

        async def json(self):
            # 12-element Binance kline row including taker_buy_base_vol at index 9 + 1 NaN row
            return [
                [now_ms - 120_000, "100.0", "102.0", "99.0", "101.0", "50.0", now_ms - 60_001, "5050.0", 40, "32.5", "3280.0", "0"],
                [now_ms - 60_000, "101.0", "NaN", "99.0", "100.5", "10.0", now_ms - 1, "1005.0", 10, "5.0", "500.0", "0"],
            ]

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

    mock_session = MagicMock()

    def _mock_get(url, params=None, timeout=None):
        p = params or {}
        requested_order.append((p["symbol"], p["interval"]))
        return _MockResp(p["interval"])

    mock_session.get = _mock_get
    mock_session.closed = False

    bars = await fetch_klines_for_symbol_tf(
        session=mock_session,
        symbol="BTCUSDT",
        timeframe="15m",
        limit=10,
        now_ms=now_ms,
    )
    assert len(bars) == 1
    assert bars[0].taker_buy_vol == pytest.approx(32.5)

    requested_order.clear()
    await bootstrap_klines(
        symbols=["BTCUSDT", "ETHUSDT"],
        timeframes=["1m", "5m", "15m", "1h", "4h"],
        session=mock_session,
        force_fetch=True,
        env="production",
        now_ms=now_ms,
    )
    tfs_requested = [tf for _sym, tf in requested_order]
    assert tfs_requested[:2] == ["4h", "4h"]
    assert tfs_requested[2:4] == ["1h", "1h"]
    assert tfs_requested[4:6] == ["15m", "15m"]
    assert tfs_requested[-2:] == ["1m", "1m"]


@pytest.mark.asyncio
async def test_strategist_get_features_blocks_1m_timeframe_leakage():
    """A 1m FeatureEvent in _latest_features_by_sym must never satisfy 15m/1h/4h get_features() lookups."""
    cfg = load_config()
    svc = StrategistService(AsyncMock(), cfg)
    now_ms = int(time.time() * 1000)

    feat_1m = FeatureEvent(
        venue="binance",
        symbol="BTCUSDT",
        timeframe="1m",
        ts=now_ms,
        close=90000.0,
        atr_14=25.0,
        rvol_20=1.1,
        rsi_14=50.0,
        ema_50=89990.0,
        ema_200=89950.0,
        trend_state="CHOP",
        vol_state="VOL_MED",
    )
    await svc.on_feature_msg(encode(feat_1m))

    assert svc.get_features("btc_usdt", timeframe="1m", venue="binance") is not None
    assert svc.get_features("btc_usdt", timeframe="15m", venue="binance") is None
    assert svc.get_features("btc_usdt", timeframe="1h", venue="binance") is None
    assert svc.get_features("btc_usdt", timeframe="4h", venue="binance") is None


@pytest.mark.asyncio
async def test_strategist_bootstrap_warms_s5_s6_and_seeds_mtf_features(monkeypatch: pytest.MonkeyPatch):
    """bootstrap_and_replay silently warms S5 VWAP, S6 ORB, and 4h/1h/15m FeatureEvents with zero emissions."""
    cfg = load_config()
    bus = AsyncMock()
    svc = StrategistService(bus, cfg)

    # Anchor UTC day at 2026-07-15 08:30 UTC (after 08:00-08:30 UTC London OR, with >= 8 intraday 15m bars)
    anchor_dt = datetime(2026, 7, 15, 8, 30, tzinfo=UTC)
    anchor_ms = int(anchor_dt.timestamp() * 1000)

    bars_4h = [
        Bar(
            venue="binance",
            symbol="XAUUSDT",
            timeframe="4h",
            open_ts=anchor_ms - (220 - i) * 14_400_000,
            close_ts=anchor_ms - (220 - i) * 14_400_000 + 14_399_999,
            open=2600.0 + i * 0.5,
            high=2605.0 + i * 0.5,
            low=2598.0 + i * 0.5,
            close=2602.0 + i * 0.5,
            volume=500.0,
            is_closed=True,
            taker_buy_vol=280.0,
        )
        for i in range(220)
    ]
    bars_1h = [
        Bar(
            venue="binance",
            symbol="XAUUSDT",
            timeframe="1h",
            open_ts=anchor_ms - (35 - i) * 3_600_000,
            close_ts=anchor_ms - (35 - i) * 3_600_000 + 3_599_999,
            open=2700.0 + i * 0.2,
            high=2703.0 + i * 0.2,
            low=2698.0 + i * 0.2,
            close=2701.0 + i * 0.2,
            volume=200.0,
            is_closed=True,
            taker_buy_vol=110.0,
        )
        for i in range(35)
    ]
    # 34 x 15m bars ending at 08:30 UTC (bars at 07:00 and 07:15 UTC form London OR with OR_30m >= 1.10 * ATR15)
    bars_15m = [
        Bar(
            venue="binance",
            symbol="XAUUSDT",
            timeframe="15m",
            open_ts=anchor_ms - (34 - i) * 900_000,
            close_ts=anchor_ms - (34 - i) * 900_000 + 899_999,
            open=2710.0,
            high=2718.0 if 28 <= i <= 29 else 2714.0,
            low=2704.0 if 28 <= i <= 29 else 2708.0,
            close=2712.0,
            volume=100.0,
            is_closed=True,
            taker_buy_vol=62.0,
        )
        for i in range(34)
    ]

    async def _fake_bootstrap_klines(**_kwargs):
        return {
            ("XAUUSDT", "15m"): bars_15m,
            ("XAUUSDT", "1h"): bars_1h,
            ("XAUUSDT", "4h"): bars_4h,
        }

    monkeypatch.setattr("edge.strategist.main.bootstrap_klines", _fake_bootstrap_klines)

    await svc.bootstrap_and_replay(symbols=["XAU/USDT:USDT"], timeframes=["15m", "1h", "4h"], env="paper")

    # Zero candidate emissions during silent bootstrap
    assert bus.publish.call_count == 0

    # S5 warmed up from intraday bars on 2026-07-15 (>= 8 bars, closes_17 populated, atr_15 > 0)
    s5_state = svc.s5_scanner._get_state("XAUUSDT")
    assert s5_state.date_utc == "2026-07-15"
    assert s5_state.bar_count >= 8
    assert len(s5_state.closes_17) == 17
    assert s5_state.atr_15 > 0.0

    # S6 London OR armed from 07:00-07:30 UTC bars
    s6_london = svc.s6_scanner._get_state("XAUUSDT", "LONDON")
    assert s6_london.day_key == "2026-07-15"
    assert s6_london.armed is True
    assert s6_london.or_bars == 2

    # 4h, 1h, and 15m FeatureEvents seeded immediately
    feat_4h = svc.get_features("xau_usdt", timeframe="4h", venue="binance")
    feat_1h = svc.get_features("xau_usdt", timeframe="1h", venue="binance")
    feat_15m = svc.get_features("xau_usdt", timeframe="15m", venue="binance")
    assert feat_4h is not None and feat_4h.trend_state == "TREND_UP"
    assert feat_1h is not None and feat_1h.trend_state == "TREND_UP"
    assert feat_15m is not None and feat_15m.atr_14 > 0.0


@pytest.mark.asyncio
async def test_tg_why_covers_all_15_pairs_beyond_300_veto_rows(tmp_path):
    """/why covers all 15 configured pairs and retains rejects beyond the latest 300 BTC rows."""
    db_file = tmp_path / "why_15.db"
    now_ms = int(time.time() * 1000)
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
        # Older XAU reject followed by 350 noisy BTC rejects
        conn.execute(
            "INSERT INTO veto_log (ts, rule_id, severity, detail, blocked_sig, conf_final, veto_hash) "
            "VALUES (?, 'G11_MISSING_DATA_SPREAD', 'HARD', '[XAUUSDT] Missing spread/depth', 'S2-LONG-XAUUSDT-1', 0.0, 'x1')",
            (now_ms - 120_000,),
        )
        conn.executemany(
            "INSERT INTO veto_log (ts, rule_id, severity, detail, blocked_sig, conf_final, veto_hash) "
            "VALUES (?, 'LOW_SCORE_REJECT (Score: 0.62)', 'SOFT', '[BTCUSDT] Score 0.62 due to G11 Spread (-0.15)', 'S2-LONG-BTCUSDT-1', 0.62, 'b1')",
            [(now_ms - 60_000 + i,) for i in range(350)],
        )

    cfg_yaml = load_config()
    cfg = EdgeConfig(
        telegram=TelegramConfig(
            enabled=True,
            bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
            admin_chat_ids=["10001"],
        ),
        db=DatabaseConfig(path=str(db_file)),
        binance=cfg_yaml.binance,
        coindcx=cfg_yaml.coindcx,
    )
    bridge = TelegramBridge(cfg, ledger=VetoLedger(db_file))
    cmd_why = next(h.callback for h in bridge.dp.message.handlers if h.callback.__name__ == "cmd_why")

    msg = MagicMock()
    msg.from_user.id = 10001
    msg.reply = AsyncMock()
    await cmd_why(msg)

    reply_text = msg.reply.call_args[0][0]
    for sym in ("BTC", "ETH", "SOL", "XRP", "DOGE", "LINK", "ADA", "XAU", "BNB", "UNI", "AAVE", "LTC", "BCH", "AVAX", "NEAR"):
        assert f"• {sym}/INR:" in reply_text
    assert "• XAU/INR: NO SIGNAL. Reason: [HARD_VETO] Fail-Closed: Missing spread/depth." in reply_text
    assert "• NEAR/INR: NO SIGNAL. Reason: Waiting for enough data to evaluate. (No recent reject recorded)" in reply_text
