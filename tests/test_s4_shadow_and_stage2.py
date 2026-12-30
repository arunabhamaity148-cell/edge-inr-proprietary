"""S4 purge plus Stage-2 reliability regressions."""

from __future__ import annotations

import time
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from edge.bus.schemas import Candidate, SubScores, VetoDecision
from edge.common.health_status import status_from_lag
from edge.config import EdgeConfig, TelegramConfig
from edge.execution.coindcx_feasibility import evaluate_coindcx_feasibility, format_feasibility_block
from edge.ingest.binance import BinanceFeed
from edge.tg.bot import TelegramBridge
from edge.tracker.main import TrackerService
from edge.tracker.tracker import TradeTracker

ROOT = Path(__file__).resolve().parents[1]


def _s4_decision() -> VetoDecision:
    cand = Candidate(
        sig_id="S4-LONG-BTC-1",
        ts=int(time.time() * 1000),
        venue="coindcx",
        pair="BTC/USDT:USDT",
        dir="LONG",
        strat="S4-POSN",
        ver="1.0",
        entry_lo=100.0,
        entry_hi=100.2,
        sl=98.5,
        tp=[102.0, 104.0, 0.0],
        tp_pct=[0.5, 0.5, 0.0],
        risk_pct=0.005,
        notional_inr=5000.0,
        conf_raw=0.90,
        sub_scores=SubScores(setup=0.90, align=0.88, regime=0.86, rail=0.88, news=0.95),
        ttl_s=900,
        max_hold_h=4.0,
        reason="legacy s4 payload",
        is_futures=True,
    )
    return VetoDecision(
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
        approved_notional=1000.0,
        approved_risk_pct=0.005,
    )


def test_s4_scanner_module_is_removed() -> None:
    assert not (ROOT / "edge/strategies/s4_positioning.py").exists()
    text = (ROOT / "edge/strategist/main.py").read_text(encoding="utf-8")
    assert "PositioningFadeScanner" not in text
    assert "s4_positioning" not in text


@pytest.mark.asyncio
async def test_telegram_refuses_s4_payload() -> None:
    cfg = EdgeConfig(telegram=TelegramConfig(enabled=False))
    bridge = TelegramBridge(cfg)
    bridge._send_with_retry = AsyncMock(return_value=True)
    sent = await bridge.broadcast_signal(_s4_decision())
    assert sent is False
    bridge._send_with_retry.assert_not_called()


@pytest.mark.asyncio
async def test_tracker_does_not_register_s4(tmp_path) -> None:
    from edge.bus.schemas import encode
    from edge.store.db import Database

    db = Database(tmp_path / "s4.db")
    await db.init_db()
    tracker = TradeTracker(db=db)
    svc = TrackerService(tracker, db, AsyncMock())
    await svc.on_veto_decision_msg(encode(_s4_decision()))
    assert await db.get_signal("S4-LONG-BTC-1") is None
    assert "S4-LONG-BTC-1" not in tracker._pending_trades


@pytest.mark.asyncio
async def test_strategist_does_not_publish_s4(monkeypatch) -> None:
    from types import SimpleNamespace

    from edge.bus.schemas import Bar, FeatureEvent
    from edge.config import load_config
    from edge.strategist.main import StrategistService

    cfg = load_config("config/edge.yaml")
    bus = SimpleNamespace(publish=AsyncMock())
    svc = StrategistService(config=cfg, bus=bus)
    svc.paused = False
    monkeypatch.setattr(svc, "_process_and_publish_candidate", AsyncMock())

    doge_4h = FeatureEvent(
        venue="binance",
        symbol="DOGEUSDT",
        timeframe="4h",
        ts=1_763_625_600_000,
        close=0.20,
        atr_14=0.01,
        rvol_20=1.2,
        rsi_14=55.0,
        ema_50=0.19,
        ema_200=0.18,
        trend_state="TREND_UP",
        vol_state="VOL_MED",
    )
    svc._latest_features[("binance", "doge_usdt", "4h")] = (1e12, doge_4h)

    monkeypatch.setattr("edge.strategist.main.SweepFailScanner.evaluate", staticmethod(lambda **_kw: None))
    monkeypatch.setattr("edge.strategist.main.CoilReleaseScanner.evaluate", staticmethod(lambda **_kw: None))

    base_ms = 1_763_625_600_000
    for i in range(30):
        bar = Bar(
            venue="binance",
            symbol="DOGEUSDT",
            timeframe="15m",
            open_ts=base_ms + i * 900_000,
            close_ts=base_ms + (i + 1) * 900_000 - 1,
            open=0.200,
            high=0.205,
            low=0.195,
            close=0.200,
            volume=100.0,
            is_closed=True,
        )
        svc._get_bar_ring("binance:doge_usdt:15m").push_bar(bar)

    last = Bar(
        venue="binance",
        symbol="DOGEUSDT",
        timeframe="15m",
        open_ts=base_ms + 29 * 900_000,
        close_ts=base_ms + 30 * 900_000 - 1,
        open=0.200,
        high=0.205,
        low=0.195,
        close=0.200,
        volume=100.0,
        is_closed=True,
    )
    await svc._evaluate_scanners(last, "doge_usdt")
    published = [call.args[0].strat for call in svc._process_and_publish_candidate.await_args_list]
    assert "S4-POSN" not in published


def test_binance_feed_reports_stale_after_timeout() -> None:
    feed = BinanceFeed(symbols=["BTCUSDT"], mock_mode=True)
    feed._last_market_event_ts = time.time() - 120.0
    assert feed.is_stale is True
    feed._last_market_event_ts = time.time()
    assert feed.is_stale is False


def test_heartbeat_status_marks_stale_lag() -> None:
    assert status_from_lag(1_000, 120_000) == "OK"
    assert status_from_lag(180_000, 120_000) == "DEGRADED"


def test_coindcx_card_marks_unverified_and_skip() -> None:
    feas = evaluate_coindcx_feasibility(
        pair="BTC_USDT",
        direction="LONG",
        entry_lo=100.0,
        entry_hi=101.0,
        sl=98.0,
        tp1=104.0,
        tp2=106.0,
        max_chase_px=101.5,
        binance_ref_px=100.5,
        coindcx_px=None,
        ttl_s=300,
    )
    block = format_feasibility_block(feas)
    assert "UNVERIFIED" in block
    assert "SKIP THIS TRADE" in block
    assert "COINDCX_PRICE_UNVERIFIED" in block
