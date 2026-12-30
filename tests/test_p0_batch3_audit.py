"""Batch 3 P0 Regression Tests: P0-4 (News/Veto USDT) & P0-7 (Fail-closed Math/Regime/Edges)."""

from __future__ import annotations

import math
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import numpy as np
import pytest

from edge.bus.schemas import Bar, Candidate, NewsEvent, SubScores, encode
from edge.config import load_config
from edge.execution.cost_model import CostModeler
from edge.features.indicators import (
    bollinger_bandwidth,
    bollinger_bandwidth_percentile,
    realized_volatility,
    robust_zscore,
    rvol,
    vwap,
)
from edge.features.main import FeaturesService
from edge.features.regime import RegimeState
from edge.features.sniper_edges import (
    classify_i8_vol_regime,
    evaluate_i1_funding_fade,
    evaluate_i14_adl_tilt,
)
from edge.news.harvester import NewsHarvester
from edge.news.lexer import NewsLexer
from edge.risk.sizing import RiskManager
from edge.strategies.s6_orb import S6ORBScanner
from edge.veto.gates import VetoEngine
from edge.veto.ledger import VetoLedger
from edge.veto.main import VetoService


@pytest.mark.asyncio
async def test_p0_4_news_lexer_harvester_and_veto_usdt_adverse(tmp_path):
    """Verify PAXG/XAUT -> XAU, USDT adverse news blocks USDT futures, bounded FIFO dedupe, non-empty poll refresh."""
    assert NewsLexer.analyze("PAXG bridge exploit hits tokenized gold").asset == "XAU"
    assert NewsLexer.analyze("XAUT tether gold halts withdrawals").asset == "XAU"

    # FIFO bounded eviction: adding > 10,000 hashes evicts only oldest without clear() wipe
    harvester = NewsHarvester(mock_mode=False)
    first_hash = harvester._compute_hash("First critical headline")
    for i in range(10005):
        title = "First critical headline" if i == 0 else f"Headline number {i}"
        await harvester.process_headline(title=title, src="rss", domain="coindesk.com")
    assert len(harvester._seen_hashes) == 10000
    assert first_hash not in harvester._seen_hashes
    assert harvester._compute_hash("Headline number 10004") in harvester._seen_hashes

    # Empty RSS 200 payload must NOT refresh _last_successful_poll_ts
    harvester._last_successful_poll_ts = 100.0

    class _FakeResp:
        status = 200

        async def text(self) -> str:
            return "<html><body>Access denied</body></html>"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

    class _FakeSession:
        def __init__(self, **_kwargs):
            pass

        def get(self, _url: str):
            return _FakeResp()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

    import edge.news.harvester as hmod

    orig_session = hmod.aiohttp.ClientSession
    hmod.aiohttp.ClientSession = _FakeSession
    try:
        await harvester._poll_feeds()
    finally:
        hmod.aiohttp.ClientSession = orig_session
    assert harvester._last_successful_poll_ts == 100.0

    # VetoService blocks USDT-settled futures on USDT structural adverse news
    cfg = load_config("config/edge.yaml")
    ledger = VetoLedger(db_path=tmp_path / "p04.db")
    bus = SimpleNamespace(publish=AsyncMock())
    veto_svc = VetoService(VetoEngine(cfg), ledger, bus)

    usdt_news = NewsEvent(
        id="NE-USDT-DEPEG",
        ts=int(time.time() * 1000),
        src="coindesk",
        domain="coindesk.com",
        tier="T1",
        impact="structural_adverse",
        pol=-0.90,
        vel_10m=3,
        asset="USDT",
        ttl_min=15,
        title="USDT depeg risk warning",
        raw="USDT depeg risk warning",
    )
    await veto_svc.on_news_msg(encode(usdt_news))

    cand = Candidate(
        sig_id="S2-SOL-USDT",
        ts=1_763_600_000_000,
        venue="binance",
        pair="SOL/USDT:USDT",
        dir="LONG",
        strat="S2-SWEEP",
        ver="1.0",
        entry_lo=150.0,
        entry_hi=150.0,
        sl=145.0,
        tp=[160.0, 170.0, 0.0],
        tp_pct=[0.7, 0.3, 0.0],
        risk_pct=0.005,
        notional_inr=1000.0,
        conf_raw=0.85,
        sub_scores=SubScores(setup=0.85, align=0.85, regime=0.85, rail=0.85, news=0.9),
        ttl_s=600,
        max_hold_h=12,
        reason="test",
        inval=["none"],
        feature_vector=[1.0],
        is_futures=True,
    )
    ctx = veto_svc._build_context(cand, open_position_risks=[], db_risk_metrics=(0, 0, False, 0.0))
    assert ctx.has_structural_adverse_news is True


def test_p0_7_fail_closed_nan_guards_and_s6_zero_taker_vol():
    """Verify NaN/Inf fail-closed guards in indicators, edges, RiskManager, CostModeler, and S6 taker_buy_vol."""
    nan_arr = np.array([1.0, 2.0, float("nan"), 4.0, 5.0, 6.0], dtype=np.float64)
    assert math.isfinite(robust_zscore(float("nan"), nan_arr))
    assert robust_zscore(float("nan"), nan_arr) == 0.0
    assert rvol(np.array([10.0] * 20 + [float("nan")]), period=20) == 1.0
    assert bollinger_bandwidth(np.array([100.0] * 19 + [float("nan")]), period=20) == 0.0
    assert bollinger_bandwidth_percentile(np.array([100.0] * 25 + [float("nan")]), period=20) == 0.5
    assert realized_volatility(nan_arr) == 0.001
    assert vwap(nan_arr, np.ones_like(nan_arr)) == pytest.approx(6.0)

    # Sniper edges NaN guards
    assert evaluate_i1_funding_fade(float("nan"), 0.0, 1.0) == (False, "NEUTRAL", 1.0)
    assert classify_i8_vol_regime(float("nan"), 0.015) == ("CHAOTIC", 0.5)
    assert evaluate_i14_adl_tilt(float("nan"), False, 1000.0) == (0.0, "NEUTRAL")
    assert evaluate_i14_adl_tilt(0.10, True, 1000.0) == (500.0, "SHORT")
    assert evaluate_i14_adl_tilt(-0.10, False, 1000.0) == (1000.0, "LONG")

    # RiskManager.calculate_size rejects NaN win_prob_cal / payoff_b
    cfg = load_config("config/edge.yaml")
    rm = RiskManager(cfg.risk)
    res_nan = rm.calculate_size(
        equity_inr=500000.0,
        entry_px=100.0,
        sl_px=95.0,
        win_prob_cal=float("nan"),
        payoff_b=2.0,
    )
    assert res_nan.approved is False
    assert res_nan.notional_inr == 0.0

    # CostModeler.evaluate_futures_ev rejects NaN win_prob / funding_rate
    cm = CostModeler()
    ev_nan = cm.evaluate_futures_ev(
        side="LONG",
        entry_price=100.0,
        target_price=105.0,
        stop_price=98.0,
        win_prob=float("nan"),
        funding_rate_8h=0.0001,
    )
    assert ev_nan.approved is False

    # S6 ORB: taker_buy_vol == 0.0 produces neutral flow and never triggers bogus SHORT
    scanner = S6ORBScanner()
    london_open = 1763622000000  # 07:00 UTC (v1.1 London session)
    for i in range(2):
        scanner.on_bar_15m(
            pair="DOGEUSDT",
            bar=Bar(
                venue="binance",
                symbol="DOGEUSDT",
                timeframe="15m",
                open_ts=london_open + i * 900_000,
                close_ts=london_open + (i + 1) * 900_000 - 1,
                open=0.20,
                high=0.205,
                low=0.195,
                close=0.200,
                volume=1000.0,
                is_closed=True,
                taker_buy_vol=0.0,
            ),
            atr_15=0.01,
            slope_4h=-0.01,
        )
    st = scanner._get_state("DOGEUSDT", "LONDON", venue="binance")
    assert st.or_bars == 2
    breakout_short = scanner.on_bar_15m(
        pair="DOGEUSDT",
        bar=Bar(
            venue="binance",
            symbol="DOGEUSDT",
            timeframe="15m",
            open_ts=london_open + 2 * 900_000,
            close_ts=london_open + 3 * 900_000 - 1,
            open=0.195,
            high=0.196,
            low=0.180,
            close=0.185,
            volume=1000.0,
            is_closed=True,
            taker_buy_vol=0.0,
        ),
        atr_15=0.01,
        slope_4h=-0.01,
    )
    assert breakout_short is None


@pytest.mark.asyncio
async def test_p0_7_feature_service_ignores_unready_4h_regime():
    """1h/15m feature events do not adopt 4h RegimeState when regime_4h.is_ready is False."""
    bus = SimpleNamespace(publish=AsyncMock())
    fsvc = FeaturesService(bus=bus)

    # Seed unready 4h RegimeState (is_ready=False, trend='CHOP') and valid ready 1h RegimeState ('TREND_UP')
    fsvc._regime_states["binance:btc_usdt:4h"] = RegimeState(
        trend="CHOP",
        vol="VOL_MED",
        ema50=100.0,
        ema200=100.0,
        slope=0.0,
        rvol_percentile=0.5,
        is_ready=False,
    )
    fsvc._regime_states["binance:btc_usdt:1h"] = RegimeState(
        trend="TREND_UP",
        vol="VOL_MED",
        ema50=105.0,
        ema200=100.0,
        slope=0.05,
        rvol_percentile=0.5,
        is_ready=True,
    )

    ring_1h = fsvc._get_ring("binance:btc_usdt:1h")
    base_ms = 1_763_600_000_000
    for i in range(210):
        px = 100.0 + i * 1.0
        ring_1h.push_bar(
            Bar(
                venue="binance",
                symbol="BTCUSDT",
                timeframe="1h",
                open_ts=base_ms + i * 3_600_000,
                close_ts=base_ms + (i + 1) * 3_600_000 - 1,
                open=px,
                high=px + 2.0,
                low=px - 1.0,
                close=px + 1.0,
                volume=50.0,
                is_closed=True,
            )
        )

    feat = await fsvc.process_bar(
        Bar(
            venue="binance",
            symbol="BTCUSDT",
            timeframe="1h",
            open_ts=base_ms + 210 * 3_600_000,
            close_ts=base_ms + 211 * 3_600_000 - 1,
            open=310.0,
            high=312.0,
            low=309.0,
            close=311.0,
            volume=50.0,
            is_closed=True,
        ),
        publish=False,
    )
    assert feat is not None
    assert feat.trend_state == "TREND_UP"
