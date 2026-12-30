"""S4 shadow-only enforcement and Stage-2 reliability regressions."""

from __future__ import annotations

import time
from unittest.mock import AsyncMock

import numpy as np
import pytest

from edge.bus.schemas import Candidate, SubScores, VetoDecision
from edge.common.health_status import status_from_lag
from edge.config import EdgeConfig, SniperV13Config, TelegramConfig
from edge.execution.coindcx_feasibility import evaluate_coindcx_feasibility, format_feasibility_block
from edge.ingest.binance import BinanceFeed
from edge.strategies.s4_positioning import PositioningFadeScanner
from edge.tg.bot import TelegramBridge
from edge.tracker.main import TrackerService
from edge.tracker.tracker import TradeTracker


def _s4_fixture() -> dict:
    highs = np.full(30, 93800.0)
    lows = np.full(30, 93000.0)
    opens = np.full(30, 93350.0)
    closes = np.full(30, 93400.0)
    vols = np.full(30, 100.0)
    lows[12] = 92400.0
    opens[-1] = 92500.0
    closes[-1] = 92600.0
    highs[-1] = 92700.0
    lows[-1] = 91700.0
    return dict(
        pair="B-BTC_USDT",
        current_px=92600.0,
        funding_z=-2.5,
        highs_15m=highs,
        lows_15m=lows,
        opens_15m=opens,
        closes_15m=closes,
        volumes_15m=vols,
        absorption_ratio=2.40,
        dr=-0.02,
        z_cvd_div=-1.80,
        doi_15m=-0.0030,
        doi_45m=-0.0040,
        oi_valid=True,
        er_16=0.20,
        ts_ms=1_752_552_000_000,
    )


def test_s4_unused_4h_oi_is_recorded_but_does_not_gate() -> None:
    base = _s4_fixture()
    a = PositioningFadeScanner.evaluate(**base, delta_oi_4h_pct=-0.03, sweep_failure=True, schmitt_registry={})
    b = PositioningFadeScanner.evaluate(**base, delta_oi_4h_pct=0.25, sweep_failure=False, schmitt_registry={})
    assert a is not None and b is not None
    assert a.dir == b.dir == "LONG"
    assert "doi_4h=-0.0300" in a.reason
    assert "doi_4h=+0.2500" in b.reason
    assert a.feature_vector[-1] == pytest.approx(-0.03)
    assert b.feature_vector[-1] == pytest.approx(0.25)


def test_s4_still_requires_internal_sweep_or_stall() -> None:
    highs = np.full(30, 93800.0)
    lows = np.full(30, 93000.0)
    opens = np.full(30, 93350.0)
    closes = np.full(30, 93400.0)
    cand = PositioningFadeScanner.evaluate(
        pair="B-BTC_USDT",
        current_px=93400.0,
        funding_z=-2.0,
        delta_oi_4h_pct=0.20,
        sweep_failure=True,
        highs_15m=highs,
        lows_15m=lows,
        opens_15m=opens,
        closes_15m=closes,
        absorption_ratio=2.40,
        dr=-0.02,
        doi_15m=-0.0030,
        oi_valid=True,
        er_16=0.20,
        ts_ms=1_752_552_000_000,
        schmitt_registry={},
    )
    assert cand is None


def _s4_decision() -> VetoDecision:
    cand = Candidate(
        sig_id="S4-LONG-BTC-1",
        ts=int(time.time() * 1000),
        venue="binance",
        pair="BTC_USDT",
        dir="LONG",
        strat="S4-POSN",
        ver="2.0",
        entry_lo=100.0,
        entry_hi=100.1,
        sl=98.0,
        tp=[103.0, 105.0],
        tp_pct=[0.5, 0.5],
        risk_pct=0.005,
        notional_inr=1000.0,
        conf_raw=0.9,
        sub_scores=SubScores(0.92, 0.88, 0.86, 0.90, 0.95),
        ttl_s=600,
        max_hold_h=24,
        reason="shadow",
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


@pytest.mark.asyncio
async def test_telegram_refuses_s4_even_when_flag_enabled() -> None:
    cfg = EdgeConfig(
        telegram=TelegramConfig(enabled=False),
        sniper_v13=SniperV13Config(ab_s4_enabled=True),
    )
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
async def test_strategist_does_not_publish_s4_when_flag_true(monkeypatch) -> None:
    from types import SimpleNamespace

    from edge.bus.schemas import Bar, FeatureEvent
    from edge.config import load_config
    from edge.strategist.main import StrategistService

    cfg = load_config("config/edge.yaml")
    assert cfg.sniper_v13.ab_s4_enabled is True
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

    s4_cand = _s4_decision().candidate
    monkeypatch.setattr(
        "edge.strategist.main.PositioningFadeScanner.evaluate",
        classmethod(lambda cls, **_kw: s4_cand),
    )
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
    shadow_hits = [
        count
        for (_day, strat, stage), count in svc.kill_funnel.snapshot().items()
        if strat == "S4-POSN" and stage == "S4_SHADOW_ONLY"
    ]
    assert shadow_hits and shadow_hits[0] >= 1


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
