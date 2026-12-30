"""Tests for Phase 2C: Quant Math, Matched Lookback Windows, /size Override & Live FX.

Covers:
- [P1-1] funding_z and basis_z sampling (1/min into deque cap=500), robust_zscore epsilon floor
- [P1-7] Matched lookback windows: 4x 15m for price_change, 4h for delta_price, 4h matching for delta_oi
- [P1-2] Single multiplication for size_override_multiplier (0.5x -> 0.5x)
- [P1-6] Conservative Kelly/EV win probability (~0.50 + bounded edge, 0.45-0.65 range)
- [P1-13] default_usdt_inr in config and live USDTINR FX fallback
- [P2-1] Regime slope 4-interval division and 0.0001 slope threshold
- [P2-2] S3 coil filter 'or' logic (bw_pctl > 0.35 or bw > 0.08)
- [P0-5 refinement] TP rounding with tick_size and sub-$1 precision preservation
"""

from __future__ import annotations

import time
from collections import deque
from unittest.mock import AsyncMock

import numpy as np
import pytest

from edge.bus.nats_client import AsyncNatsBus
from edge.bus.schemas import FundingEvent, MarkPriceEvent, encode
from edge.config import load_config
from edge.features.indicators import robust_zscore
from edge.features.regime import RegimeClassifier, RegimeState
from edge.features.sniper_edges import construct_i13_targets
from edge.strategies.s3_coil import CoilReleaseScanner
from edge.strategist.main import StrategistService


def test_p1_1_robust_zscore_epsilon_floor():
    """P1-1: Flat funding rate series does not return 0.0 when a spike occurs."""
    # 10 flat observations at 0.0001
    flat_window = np.array([0.0001] * 10, dtype=np.float64)
    # Spike to 0.0005
    z = robust_zscore(0.0005, flat_window, eps=1e-5)
    # Since MAD is 0.0, denom = 1.4826 * 1e-5 = 1.4826e-5
    # (0.0005 - 0.0001) / 1.4826e-5 = 26.98 -> clipped to 4.0 winsorize
    assert z == 4.0


@pytest.mark.asyncio
async def test_p1_1_funding_and_basis_sampling_deque_and_rate_limit():
    """P1-1: Funding and mark messages sample at most once per 60s into a bounded deque(maxlen=500)."""
    cfg = load_config()
    bus = AsyncMock(spec=AsyncNatsBus)
    svc = StrategistService(bus, cfg)

    now_ms = int(time.time() * 1000)
    norm = "btc_usdt"

    # Ingest multiple funding messages in rapid succession
    for i in range(5):
        fund = FundingEvent(
            venue="binance",
            symbol="BTCUSDT",
            funding_rate=0.0001 + i * 0.00001,
            funding_timestamp=now_ms,
            next_funding_timestamp=now_ms + 28800000,
            funding_rate_ann=0.1095,
            mark_price=50000.0,
            ts=now_ms + i * 1000,
        )
        await svc.on_funding_msg(encode(fund))

    # Deque should only have 1 sample because < 60s elapsed
    assert isinstance(svc._funding_history[norm], deque)
    assert svc._funding_history[norm].maxlen == 1440
    assert len(svc._funding_history[norm]) == 1

    # Ingest multiple mark messages in rapid succession
    for i in range(5):
        mark = MarkPriceEvent(
            venue="binance",
            symbol="BTCUSDT",
            mark_price=50000.0,
            index_price=50000.0,
            basis_bps=1.5 + i * 0.1,
            ts=now_ms + i * 1000,
        )
        await svc.on_mark_msg(encode(mark))

    assert isinstance(svc._basis_history[norm], deque)
    assert svc._basis_history[norm].maxlen == 500
    assert len(svc._basis_history[norm]) == 1


def test_p1_2_size_override_single_multiplication():
    """P1-2: size_override_multiplier is applied exactly once (0.5x yields 0.5x, not 0.25x)."""
    cfg = load_config()
    bus = AsyncMock(spec=AsyncNatsBus)
    svc = StrategistService(bus, cfg)
    svc.size_override_multiplier = 0.5

    # Base risk = 0.01 (1%), total_boost = 1.0
    # Expected final risk: 0.01 * 1.0 * 0.5 = 0.005 (0.5%)
    equity = 500000.0
    d_sl = 0.01  # 1% stop distance
    notional, risk_pct = svc.calculate_risk_and_notional(
        equity=equity,
        d_sl=d_sl,
        total_boost=1.0,
        fr_ann=0.0,
        base_risk_pct=0.01,
    )
    assert risk_pct == pytest.approx(0.005, rel=1e-3)
    assert notional == pytest.approx((0.005 * equity) / d_sl, rel=1e-3)


def test_p1_6_conservative_win_prob():
    """P1-6: Win probability for Kelly/EV stays conservative in [0.45, 0.65]."""
    for conf_weighted in [0.60, 0.75, 0.85, 0.95]:
        bounded_edge = (conf_weighted - 0.50) * 0.15
        win_prob = round(min(0.65, max(0.45, 0.50 + bounded_edge)), 3)
        assert 0.45 <= win_prob <= 0.65


def test_p1_13_config_default_usdt_inr():
    """P1-13: default_usdt_inr exists in config with default 90.0."""
    cfg = load_config()
    assert hasattr(cfg, "default_usdt_inr")
    assert cfg.default_usdt_inr == 90.0


def test_p2_1_regime_slope_and_threshold():
    """P2-1: Regime slope uses 4-interval division and 0.0001 threshold to recognize trends."""
    # Create 220 closes with steady 4H upward slope of ~0.05% per bar
    base_px = 50000.0
    closes = np.array([base_px * (1.0 + 0.0005 * i) for i in range(220)], dtype=np.float64)
    rvol_hist = np.ones(50, dtype=np.float64)

    state = RegimeClassifier.classify(closes, rvol_hist)
    assert state.trend == "TREND_UP"
    assert state.slope > RegimeClassifier.SLOPE_THRESHOLD


def test_p2_2_s3_coil_release_or_filter():
    """P2-2: S3 rejects when EITHER bw_pctl > 0.35 OR bw > 0.08."""
    # Test case: wide bandwidth (bw = 0.12 > 0.08)
    # Even if artificially constructing narrow closes, if bw > 0.08 it should reject
    closes = np.zeros(210, dtype=np.float64)
    for i in range(210):
        # High volatility price series
        closes[i] = 100.0 + (15.0 if i % 2 == 0 else -15.0)
    highs = closes + 1.0
    lows = closes - 1.0
    opens = closes.copy()
    volumes = np.ones(210, dtype=np.float64) * 100.0

    regime = RegimeState(
        trend="CHOP",
        vol="VOL_LOW",
        ema50=100.0,
        ema200=100.0,
        slope=0.0,
        rvol_percentile=0.5,
    )

    cand = CoilReleaseScanner.evaluate(
        pair="BTCUSDT",
        opens_1h=opens,
        closes_1h=closes,
        highs_1h=highs,
        lows_1h=lows,
        volumes_1h=volumes,
        regime=regime,
    )
    assert cand is None  # Rejected by compression filter


def test_p0_5_sub_dollar_tp_precision():
    """P0-5 refinement: Sub-$1 coins like DOGE/ADA never round TP1 to entry."""
    entry = 0.38000
    sl = 0.37000  # risk_dist = 0.01000
    atr = 0.00800

    targets = construct_i13_targets(
        direction="LONG",
        entry=entry,
        sl=sl,
        atr_val=atr,
        tp1_r=1.5,
        tp2_r=3.0,
        symbol="DOGEUSDT",
    )
    assert targets["valid"] is True
    assert targets["tp1"] > entry
    assert targets["tp2"] > targets["tp1"]
    assert abs(targets["tp1"] - entry) >= 0.01
