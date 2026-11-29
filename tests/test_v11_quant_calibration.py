"""Comprehensive unit & edge-case tests for EDGE | INR Quant v1.1 calibration."""

from __future__ import annotations

import math
import subprocess
import sys
import time
from datetime import UTC, datetime

import numpy as np
import pytest

from edge.bus.schemas import Bar, Candidate, SubScores, TrackerEvent
from edge.common.instruments import InstrumentRegistry
from edge.config import load_config
from edge.execution.cost_model import (
    check_tp2_feasibility,
    evaluate_b0_cost_gate,
    get_rt_cost_bps,
    get_tier_sl_floor_bps,
    resolve_symbol_tier,
)
from edge.features.regime import RegimeState
from edge.features.sniper_edges import (
    MicrostructureTracker,
    SymbolMicrostructureState,
    compute_absorption_ratio,
    compute_bar_delta,
    compute_kaufman_er,
)
from edge.ingest.binance import BinanceFeed
from edge.news.harvester import NewsIntensityTracker
from edge.news.lexer import NewsLexer, classify_news_scope
from edge.strategies.confluence import detect_sweep_reclaim
from edge.strategies.s1_basis import BasisSnapScanner
from edge.strategies.s2_sweep import SweepFailScanner
from edge.strategies.s3_coil import CoilReleaseScanner
from edge.strategies.s4_positioning import PositioningFadeScanner
from edge.strategies.s5_vwap import S5VWAPScanner
from edge.strategies.s6_orb import S6ORBScanner
from edge.tg.bot import format_tracker_alert
from edge.tracker.state_machine import TradeState, TradeStateMachine
from edge.veto.gates import BudgetController, GateContext, VetoEngine
from edge.veto.risk_caps import (
    EWMABetaTracker,
    OpenPositionRisk,
    evaluate_signed_g17,
    get_cluster_id,
)


def _bar(
    *,
    open_ts_ms: int,
    open_px: float,
    high_px: float,
    low_px: float,
    close_px: float,
    volume: float,
    taker_buy_vol: float,
    symbol: str = "BTCUSDT",
) -> Bar:
    return Bar(
        venue="binance",
        symbol=symbol,
        timeframe="15m",
        open_ts=open_ts_ms,
        close_ts=open_ts_ms + 900_000 - 1,
        open=open_px,
        high=high_px,
        low=low_px,
        close=close_px,
        volume=volume,
        is_closed=True,
        taker_buy_vol=taker_buy_vol,
    )


def _ou_series(n: int = 60) -> list[float]:
    return [12.0 * math.sin(k * 0.35) + 3.0 * math.cos(k * 0.7) for k in range(n)]


# ---------------------------------------------------------------------------
# 1. O(1) Microstructure Primitives & Zero-@aggTrade
# ---------------------------------------------------------------------------


def test_v11_zero_aggtrade_and_microstructure_primitives() -> None:
    cfg = load_config("config/edge.yaml")
    feed = BinanceFeed(symbols=cfg.binance.symbols, timeframes=["15m", "1h"])
    pub_url = feed.build_public_stream_url()
    assert "@aggTrade" not in pub_url
    assert "btcusdt@depth20@500ms" in pub_url

    # Bar delta & dr in [-1, +1] + NaN/zero guards
    assert compute_bar_delta(75.0, 100.0) == (50.0, 0.5)
    assert compute_bar_delta(0.0, 100.0) == (-100.0, -1.0)
    assert compute_bar_delta(150.0, 100.0) == (100.0, 1.0)
    assert compute_bar_delta(float("nan"), 100.0) == (0.0, 0.0)
    assert compute_bar_delta(10.0, 0.0) == (0.0, 0.0)

    # Absorption ratio A_t with 0.15 body-to-ATR floor and finite guards
    at_val = compute_absorption_ratio(bar_delta=200.0, v_tod_baseline=100.0, close_px=100.05, open_px=100.0, atr15=1.0)
    assert at_val == pytest.approx(2.0 / 0.15, rel=1e-6)
    assert compute_absorption_ratio(float("inf"), 100.0, 100.0, 100.0, 1.0) == 0.0
    assert compute_absorption_ratio(100.0, 0.0, 100.0, 100.0, 1.0) == 0.0

    # Kaufman ER_16: monotonic trend -> 1.0, alternating chop -> low, < 17 -> 0.0
    assert compute_kaufman_er([100.0 + i for i in range(17)], period=16) == pytest.approx(1.0)
    assert compute_kaufman_er([100.0 + (1.0 if i % 2 == 0 else 0.0) for i in range(17)], period=16) == pytest.approx(0.0)
    assert compute_kaufman_er([100.0] * 10, period=16) == 0.0
    assert compute_kaufman_er([100.0] * 16 + [float("nan")], period=16) == 0.0

    # 96-bucket RVOL_tod cold-start fallback -> bucket active after 3 samples
    st = SymbolMicrostructureState()
    t0_s = 1_752_541_200  # 01:00 UTC exact bucket 4
    # Cold start over different buckets first -> falls back to 48-bar EWMA
    for k in range(10):
        snap = st.on_bar_15m(
            open_ts=(t0_s + k * 900) * 1000,
            open_px=100.0 + k * 0.1,
            close_px=100.1 + k * 0.1,
            volume=100.0,
            taker_buy_vol=60.0,
            atr15=1.0,
        )
        assert snap.rvol_tod == pytest.approx(1.0, rel=1e-4)

    # Same UTC quarter-hour bucket (fresh bucket 20 across 3 days at 50.0 vol, then 4th day spike 150.0 -> RVOL_tod = 3.0)
    t_b20 = t0_s + 16 * 900  # 05:00 UTC (unused bucket)
    for d in range(3):
        ts_day = (t_b20 + d * 86_400) * 1000
        st.on_bar_15m(open_ts=ts_day, open_px=100.0, close_px=100.1, volume=50.0, taker_buy_vol=25.0, atr15=1.0)
    snap_spike = st.on_bar_15m(
        open_ts=(t_b20 + 3 * 86_400) * 1000,
        open_px=100.0,
        close_px=100.1,
        volume=150.0,
        taker_buy_vol=120.0,
        atr15=1.0,
    )
    assert snap_spike.rvol_tod == pytest.approx(3.0, rel=1e-4)

    # Stale OI (> 90s) sets oi_valid=False; fresh OI computes coin-denominated dOI_15m & dOI_45m
    trk = MicrostructureTracker()
    base_s = 1_752_552_000.0
    trk.record_oi("BTCUSDT", base_s - 2700.0, 1000.0)
    trk.record_oi("BTCUSDT", base_s - 900.0, 1010.0)
    trk.record_oi("BTCUSDT", base_s, 1020.0)
    doi15, doi45, _, valid_fresh = trk.get_state("BTCUSDT").compute_oi_metrics(base_s + 60.0)
    assert valid_fresh is True
    assert doi15 == pytest.approx((1020.0 - 1010.0) / 1010.0, rel=1e-5)
    assert doi45 == pytest.approx((1020.0 - 1000.0) / 1000.0, rel=1e-5)
    _, _, _, valid_stale = trk.get_state("BTCUSDT").compute_oi_metrics(base_s + 91.0)
    assert valid_stale is False


def test_v11_ewma_btc_beta_and_xau_4h_funding() -> None:
    assert InstrumentRegistry.get_funding_interval_h("XAUUSDT", venue="binance") == 4
    assert InstrumentRegistry.get_funding_interval_h("B-XAU_USDT", venue="coindcx") == 4
    assert InstrumentRegistry.get_funding_interval_h("BTCUSDT", venue="binance") == 8

    beta_trk = EWMABetaTracker()  # HL=72h, lambda=0.99042
    btc_px, xau_px, sol_px = 100_000.0, 2700.0, 150.0
    for i in range(40):
        r_b = 0.01 if i % 2 == 0 else -0.008
        btc_px *= math.exp(r_b)
        sol_px *= math.exp(2.0 * r_b)
        xau_px *= math.exp(-0.5 * r_b)
        beta_trk.update("BTC", btc_px)
        beta_trk.update("SOL", sol_px, btc_price=btc_px)
        beta_trk.update("XAU", xau_px, btc_price=btc_px)

    sol_b = beta_trk.get_beta("SOL")
    xau_b = beta_trk.get_beta("XAU")
    assert 1.0 < sol_b <= 2.20
    assert -0.50 <= xau_b <= 0.10
    assert beta_trk.update("SOL", float("nan"), btc_px) == sol_b


# ---------------------------------------------------------------------------
# 2. Cost Gate B0, TP2 Feasibility & Strategies S1-S6
# ---------------------------------------------------------------------------


def test_v11_b0_cost_gate_and_tp2_feasibility() -> None:
    assert resolve_symbol_tier("BTCUSDT") == "T1"
    assert resolve_symbol_tier("SOLUSDT") == "T2"
    assert resolve_symbol_tier("LINKUSDT") == "T3"
    assert resolve_symbol_tier("XAUUSDT") == "T4_GOLD"

    assert get_tier_sl_floor_bps("BTCUSDT") == 60.0
    assert get_tier_sl_floor_bps("SOLUSDT") == 75.0
    assert get_tier_sl_floor_bps("LINKUSDT") == 85.0
    assert get_tier_sl_floor_bps("XAUUSDT") == 25.0

    assert get_rt_cost_bps("BTCUSDT") == pytest.approx(11.3)
    assert get_rt_cost_bps("XAUUSDT") == pytest.approx(4.9)

    # T1 SL 50 bps -> c_R = 11.3 / 50 = 0.2260 > 0.20 -> REJECT
    bad_b0 = evaluate_b0_cost_gate("BTCUSDT", 100.0, 99.50)
    assert bad_b0.passed is False and bad_b0.c_r > 0.20

    # T1 SL 60 bps -> c_R = 11.3 / 60 = 0.1883 <= 0.20 -> PASS
    floor_b0 = evaluate_b0_cost_gate("BTCUSDT", 100.0, 99.40)
    assert floor_b0.passed is True and floor_b0.c_r <= 0.20

    # T1 SL 80 bps -> c_R = 11.3 / 80 = 0.1412 <= 0.20 -> PASS
    good_b0 = evaluate_b0_cost_gate("BTCUSDT", 100.0, 99.20)
    assert good_b0.passed is True and good_b0.c_r <= 0.20

    # T4_GOLD SL 35 bps -> c_R = 4.9 / 35 = 0.14 <= 0.20 -> PASS
    gold_b0 = evaluate_b0_cost_gate("XAUUSDT", 2700.0, 2700.0 * (1.0 - 0.0035))
    assert gold_b0.passed is True

    # Non-finite / zero SL -> fail closed
    assert evaluate_b0_cost_gate("BTCUSDT", 100.0, 100.0).passed is False
    assert evaluate_b0_cost_gate("BTCUSDT", 100.0, float("nan")).passed is False

    # TP2 feasibility: 3.0 * SL_dist <= 3.5 * ATR_1h
    assert check_tp2_feasibility(1.0, 1.40) is True   # 3.0 <= 4.90
    assert check_tp2_feasibility(1.0, 1.30) is True   # 3.0 <= 4.55
    assert check_tp2_feasibility(1.0, 0.80) is False  # 3.0 > 2.80
    assert check_tp2_feasibility(1.0, float("nan")) is False


def test_v11_s2_sweep_s3_coil_and_shared_sweep_reclaim() -> None:
    # Shared Sweep_d(t) Short & Long boundaries
    opens = [100.0] * 21
    highs = [100.2] * 21
    lows = [99.8] * 21
    closes = [100.0] * 21
    highs[5] = 101.0  # H20
    # Short sweep: H_t - H20 = 0.50 ATR (atr15=1.0), C_t = 100.90 < H20 - 0.05*ATR15, upper_wick >= 0.45 range
    opens[-1] = 101.00
    closes[-1] = 100.90
    highs[-1] = 101.50
    lows[-1] = 100.50
    swept, extreme = detect_sweep_reclaim(-1, opens, highs, lows, closes, atr15=1.0)
    assert swept is True and extreme == 101.50

    # S2-SWEEP respects ADX_1h < 34 and stale OI neutral
    h_15 = np.full(35, 95300.0)
    l_15 = np.full(35, 94700.0)
    o_15 = np.full(35, 95000.0)
    c_15 = np.full(35, 95050.0)
    v_15 = np.full(35, 100.0)
    h_15[18] = 95500.0
    o_15[-1], c_15[-1], h_15[-1], l_15[-1] = 95400.0, 95250.0, 96050.0, 95100.0
    assert (
        SweepFailScanner.evaluate(
            "BTCUSDT", h_15, l_15, o_15, c_15, v_15,
            absorption_ratio=2.3, dr=-0.20, adx_1h=34.0, oi_valid=False,
        )
        is None
    )
    cand_s2 = SweepFailScanner.evaluate(
        "BTCUSDT", h_15, l_15, o_15, c_15, v_15,
        absorption_ratio=2.3, dr=-0.20, adx_1h=25.0, doi_15m=+0.005, oi_valid=False,
    )
    assert cand_s2 is not None and cand_s2.dir == "SHORT"

    # S3-COIL checks RVOL_tod threshold (1.50) and TP2 feasibility (3.5 * ATR_1h)
    h_c = np.array([100.5 + np.sin(i) * 0.15 for i in range(55)], dtype=np.float64)
    l_c = np.array([99.5 + np.sin(i) * 0.15 for i in range(55)], dtype=np.float64)
    o_c = np.array([100.0 + np.sin(i) * 0.15 for i in range(55)], dtype=np.float64)
    c_c = np.array([100.0 + np.sin(i) * 0.15 for i in range(55)], dtype=np.float64)
    v_c = np.full(55, 100.0)
    o_c[-1], c_c[-1], h_c[-1], l_c[-1] = 100.8, 102.6, 102.7, 100.7
    v_c[-1] = 185.0
    assert CoilReleaseScanner.evaluate(
        "SOLUSDT", highs_15m=h_c, lows_15m=l_c, opens_15m=o_c, closes_15m=c_c, volumes_15m=v_c,
        rvol_tod=1.45, dr=0.40, oi_valid=False, atr_1h=3.0,
    ) is None  # Requires RVOL_tod >= 1.50
    cand_sol_s3 = CoilReleaseScanner.evaluate(
        "SOLUSDT", highs_15m=h_c, lows_15m=l_c, opens_15m=o_c, closes_15m=c_c, volumes_15m=v_c,
        rvol_tod=1.85, dr=0.40, oi_valid=False, atr_1h=3.0,
    )
    assert cand_sol_s3 is not None and cand_sol_s3.dir == "LONG"
    assert CoilReleaseScanner.evaluate(
        "BTCUSDT", highs_15m=h_c, lows_15m=l_c, opens_15m=o_c, closes_15m=c_c, volumes_15m=v_c,
        rvol_tod=1.85, dr=0.40, oi_valid=False, atr_1h=1.5,
    ) is None  # TP2 infeasible: 3 * 1.65*atr15 > 3.5 * 1.5
    cand_s3 = CoilReleaseScanner.evaluate(
        "BTCUSDT", highs_15m=h_c, lows_15m=l_c, opens_15m=o_c, closes_15m=c_c, volumes_15m=v_c,
        rvol_tod=1.85, dr=0.40, oi_valid=False, atr_1h=3.0,
    )
    assert cand_s3 is not None and cand_s3.dir == "LONG"


def test_v11_s4_schmitt_squeeze_and_settlement_windows() -> None:
    h = np.full(30, 95300.0)
    lows = np.full(30, 94700.0)
    o = np.full(30, 95000.0)
    c = np.full(30, 95050.0)
    v = np.full(30, 100.0)
    h[18] = 95500.0
    o[-1], c[-1], h[-1], lows[-1] = 95400.0, 95250.0, 96050.0, 95100.0
    reg = RegimeState("CHOP", "VOL_MED", 95000.0, 95000.0, 0.0, 0.5)

    # Funding settlement 4h XAUUSDT vs 8h BTCUSDT (03:45 UTC = 15m before 04:00 XAU settlement)
    xau_settle_near = int(datetime(2026, 7, 15, 3, 45, tzinfo=UTC).timestamp() * 1000)
    mid_utc = int(datetime(2026, 7, 15, 5, 0, tzinfo=UTC).timestamp() * 1000)

    h_x, l_x, o_x, c_x = h * 0.03, lows * 0.03, o * 0.03, c * 0.03
    assert PositioningFadeScanner.evaluate(
        "XAUUSDT", float(c_x[-1]), 2.5, highs_15m=h_x, lows_15m=l_x, opens_15m=o_x, closes_15m=c_x,
        volumes_15m=v, regime=reg, absorption_ratio=2.4, dr=-0.1, oi_valid=False, er_16=0.1,
        ts_ms=xau_settle_near, schmitt_registry={},
    ) is None

    # BTCUSDT is NOT suppressed at 03:45 UTC (next settlement is 08:00 UTC)
    schmitt: dict = {}
    cand1 = PositioningFadeScanner.evaluate(
        "BTCUSDT", 95250.0, 2.5, highs_15m=h, lows_15m=lows, opens_15m=o, closes_15m=c,
        volumes_15m=v, regime=reg, absorption_ratio=2.4, dr=-0.1, oi_valid=False, er_16=0.1,
        ts_ms=xau_settle_near, schmitt_registry=schmitt,
    )
    assert cand1 is not None and cand1.dir == "SHORT"

    # Schmitt Trigger Episode Lock: CONSUMED after firing; 1 bar < 1.0 NOT enough; 2 consecutive bars < 1.0 re-arms
    assert PositioningFadeScanner.evaluate(
        "BTCUSDT", 95250.0, 2.5, highs_15m=h, lows_15m=lows, opens_15m=o, closes_15m=c,
        volumes_15m=v, regime=reg, absorption_ratio=2.4, dr=-0.1, oi_valid=False, er_16=0.1,
        ts_ms=xau_settle_near + 900_000, schmitt_registry=schmitt,
    ) is None

    # Bar 1 < 1.0
    PositioningFadeScanner.evaluate(
        "BTCUSDT", 95250.0, 0.8, highs_15m=h, lows_15m=lows, opens_15m=o, closes_15m=c,
        volumes_15m=v, regime=reg, absorption_ratio=2.4, dr=-0.1, oi_valid=False, er_16=0.1,
        ts_ms=mid_utc, schmitt_registry=schmitt,
    )
    # Still locked on bar 1
    assert PositioningFadeScanner.evaluate(
        "BTCUSDT", 95250.0, 2.5, highs_15m=h, lows_15m=lows, opens_15m=o, closes_15m=c,
        volumes_15m=v, regime=reg, absorption_ratio=2.4, dr=-0.1, oi_valid=False, er_16=0.1,
        ts_ms=mid_utc + 900_000, schmitt_registry=schmitt,
    ) is None

    # Two consecutive bars < 1.0 -> re-armed!
    PositioningFadeScanner.evaluate(
        "BTCUSDT", 95250.0, 0.7, highs_15m=h, lows_15m=lows, opens_15m=o, closes_15m=c,
        volumes_15m=v, regime=reg, absorption_ratio=2.4, dr=-0.1, oi_valid=False, er_16=0.1,
        ts_ms=mid_utc + 1_800_000, schmitt_registry=schmitt,
    )
    PositioningFadeScanner.evaluate(
        "BTCUSDT", 95250.0, 0.5, highs_15m=h, lows_15m=lows, opens_15m=o, closes_15m=c,
        volumes_15m=v, regime=reg, absorption_ratio=2.4, dr=-0.1, oi_valid=False, er_16=0.1,
        ts_ms=mid_utc + 2_700_000, schmitt_registry=schmitt,
    )
    cand_rearmed = PositioningFadeScanner.evaluate(
        "BTCUSDT", 95250.0, 2.5, highs_15m=h, lows_15m=lows, opens_15m=o, closes_15m=c,
        volumes_15m=v, regime=reg, absorption_ratio=2.4, dr=-0.1, oi_valid=False, er_16=0.1,
        ts_ms=mid_utc + 3_600_000, schmitt_registry=schmitt,
    )
    assert cand_rearmed is not None

    # Squeeze hard veto: dOI_15m > +0.35% and c*dr > +0.18 -> blocked
    assert PositioningFadeScanner.evaluate(
        "BTCUSDT", 95250.0, 2.5, highs_15m=h, lows_15m=lows, opens_15m=o, closes_15m=c,
        volumes_15m=v, regime=reg, absorption_ratio=2.6, dr=0.25, z_cvd_div=2.0,
        doi_15m=0.0040, oi_valid=True, er_16=0.1, ts_ms=mid_utc + 4_500_000, schmitt_registry={},
    ) is None


def test_v11_s1_ou_basis_s5_vwap_and_s6_asia_london_ny() -> None:
    # S1: OU fit rejects random-walk (beta >= 0) and small edge < 1.6 * RT_cost
    rw = [float(k * 2) for k in range(40)]
    assert BasisSnapScanner.evaluate(
        "B-BTC_USDT", coindcx_mid=95000.0, binance_mid=96000.0, basis_bps_history=rw,
    ) is None
    ou = _ou_series(60)
    assert BasisSnapScanner.evaluate(
        "B-BTC_USDT", coindcx_mid=95900.0, binance_mid=96000.0, basis_bps_history=ou,
    ) is None  # |z| / edge too small (~ -10.4 bps < 18.08 bps)
    c1 = BasisSnapScanner.evaluate(
        "B-BTC_USDT", coindcx_mid=95100.0, binance_mid=96000.0, basis_bps_history=ou,
    )
    assert c1 is not None and c1.strat == "S1-BASIS" and c1.dir == "LONG"

    # S5: Bars 1-12 suppressed (00:00-03:00 UTC), rotational ER_16 <= 0.35, reclaim -> TP1 = VWAP, TP2 = -+0.75 sigma
    s5 = S5VWAPScanner()
    day_ms = int(datetime(2026, 7, 15, 0, 0, tzinfo=UTC).timestamp() * 1000)
    for k in range(18):
        px = (100.15 if k % 2 == 0 else 99.85) if k < 12 else (102.5 if k % 2 == 0 else 97.5)
        res = s5.on_bar_15m(
            pair="BTCUSDT",
            bar=_bar(open_ts_ms=day_ms + k * 900_000, open_px=px - 0.1, high_px=px + 0.3, low_px=px - 0.3, close_px=px, volume=100.0, taker_buy_vol=50.0),
            atr_15=1.0, er_16=0.20,
        )
        assert res is None
    # Extension bar (>= +2.20 sigma)
    assert s5.on_bar_15m(
        pair="BTCUSDT",
        bar=_bar(open_ts_ms=day_ms + 18 * 900_000, open_px=100.2, high_px=104.8, low_px=100.2, close_px=104.5, volume=20.0, taker_buy_vol=16.0),
        atr_15=1.0, er_16=0.20,
    ) is None
    # Reclaim blocked if ER_16 > 0.35 or dr opposes fade; valid when ER_16=0.20, A_t=2.1, dr=-0.3
    cand_s5 = s5.on_bar_15m(
        pair="BTCUSDT",
        bar=_bar(open_ts_ms=day_ms + 19 * 900_000, open_px=102.7, high_px=102.95, low_px=102.3, close_px=102.5, volume=80.0, taker_buy_vol=20.0),
        atr_15=1.0, absorption_ratio=2.10, dr=-0.30, er_16=0.20,
    )
    assert cand_s5 is not None and cand_s5.dir == "SHORT"
    st_s5 = s5._get_state("BTCUSDT", venue="binance")
    vwap_val = st_s5.pv_sum / st_s5.v_sum
    assert cand_s5.tp[0] == pytest.approx(vwap_val, rel=1e-6)
    assert cand_s5.tp[1] < vwap_val  # -0.75 sigma below VWAP

    # S6: Asia (00:00 UTC) k_min=0.90, s_cap=1.20
    s6 = S6ORBScanner()
    asia_open = int(datetime(2026, 7, 15, 0, 0, tzinfo=UTC).timestamp() * 1000)
    assert s6.on_bar_15m(
        pair="BTCUSDT",
        bar=_bar(open_ts_ms=asia_open, open_px=100.0, high_px=100.6, low_px=99.6, close_px=100.1, volume=100.0, taker_buy_vol=65.0),
        atr_15=1.0,
    ) is None
    assert s6.on_bar_15m(
        pair="BTCUSDT",
        bar=_bar(open_ts_ms=asia_open + 900_000, open_px=100.1, high_px=100.6, low_px=99.7, close_px=100.4, volume=100.0, taker_buy_vol=65.0),
        atr_15=1.0,
    ) is None
    cand_asia = s6.on_bar_15m(
        pair="BTCUSDT",
        bar=_bar(open_ts_ms=asia_open + 1_800_000, open_px=100.5, high_px=101.2, low_px=100.4, close_px=101.0, volume=220.0, taker_buy_vol=180.0),
        atr_15=1.0, rvol_tod=2.10, dr=0.40, vwap_px=100.2, atr_1h=2.5,
    )
    assert cand_asia is not None and "ASIA-LONG" in cand_asia.sig_id
    # OR_30m = 1.0 (>= 0.90), SL dist = min(1.20, 1.0 + 0.20) = 1.20 -> sl = 101.0 - 1.20 = 99.80
    assert cand_asia.sl == pytest.approx(99.80)


# ---------------------------------------------------------------------------
# 3. Signed G17, Multiplicative Gates, Budget Controller & G15 Decay
# ---------------------------------------------------------------------------


def test_v11_signed_g17_multiplicative_and_budget() -> None:
    assert get_cluster_id("BTCUSDT") == "C1_MAJORS"
    assert get_cluster_id("DOGEUSDT") == "C2_HIGHBETA"
    assert get_cluster_id("UNIUSDT") == "C3_DEFI"
    assert get_cluster_id("XAUUSDT") == "C4_GOLD"

    # Linear taper between 1.60% and 2.25% net BTC-beta + max 1/sym
    pos = [
        OpenPositionRisk("BTCUSDT", "LONG", 0.010),  # +0.010
        OpenPositionRisk("ETHUSDT", "LONG", 0.005),  # +0.0055 -> sum 0.0155
    ]
    # Adding XRP LONG 0.003 * 1.15 = +0.00345 -> total 0.01895 inside [0.0160, 0.0225]
    res_taper = evaluate_signed_g17(cand_pair="XRPUSDT", cand_dir="LONG", cand_risk_pct=0.003, open_positions=pos)
    assert res_taper.violations == []
    assert 0.35 <= res_taper.m_g17 < 1.0

    # Adding same symbol (BTCUSDT) rejected
    res_dup = evaluate_signed_g17(cand_pair="BTCUSDT", cand_dir="SHORT", cand_risk_pct=0.003, open_positions=pos)
    assert any(code == "G17_MAX_1_PER_SYMBOL" for code, _ in res_dup.violations)

    # Opposite direction hedge reduces net beta -> NO taper penalty
    res_hedge = evaluate_signed_g17(cand_pair="SOLUSDT", cand_dir="SHORT", cand_risk_pct=0.004, open_positions=pos)
    assert res_hedge.m_g17 == 1.0

    # Multiplicative M_total < 0.35 hard veto in VetoEngine (e.g. G01 0.60 * G14 0.65 * G15 0.70 = 0.273 < 0.35)
    cfg = load_config("config/edge.yaml")
    engine = VetoEngine(cfg)
    cand = Candidate(
        sig_id="MULT-VETO-1",
        ts=int(time.time() * 1000),
        venue="coindcx",
        pair="SOL_USDT",
        dir="LONG",
        strat="S2-SWEEP",
        ver="4.0",
        entry_lo=100.0,
        entry_hi=100.1,
        sl=98.5,
        tp=[102.3, 104.5, 0.0],
        tp_pct=[0.5, 0.5, 0.0],
        risk_pct=0.005,
        notional_inr=5000.0,
        conf_raw=0.92,
        sub_scores=SubScores(0.9, 0.9, 0.9, 0.9, 0.9),
        ttl_s=300,
        max_hold_h=24,
        reason="mult test",
        is_futures=True,
        ev_net=30.0,
        hurdle=15.0,
    )
    dec_veto = engine.evaluate(
        cand,
        GateContext.create_valid(funding_z=2.5, is_dead_zone=True, news_intensity=0.50),  # 0.60 * 0.65 * 0.70 = 0.273 < 0.35
    )
    assert dec_veto.passed is False
    assert "M_TOTAL_BELOW_FLOOR" in dec_veto.penalties

    # BudgetController: Q_min formula + 45m global + 2/24h strat + 1/4h sym + 2x SL cooldown + 24h lock after 2 consec SLs
    bc = BudgetController(cfg.veto)
    t_now = 1_752_552_000.0
    assert bc.compute_q_min(t_now, is_ist_dead_zone=False) == 62.0  # clip(72 - 30, 62, 88)
    assert bc.compute_q_min(t_now, is_ist_dead_zone=True) == 72.0
    for k in range(7):
        bc.record_signal(f"SYM{k}USDT", "LONG", f"S{k}", ts_s=t_now - (7 - k) * 3000.0)
    # n24 = 7, h_idle = 0.83h -> Q_min = 72 + 6*(7-5) = 84
    assert bc.compute_q_min(t_now, is_ist_dead_zone=False) == 84.0

    # Two consecutive SLs -> 24h directional lock
    bc2 = BudgetController(cfg.veto)
    bc2.record_outcome("ETHUSDT", "LONG", "SL_HIT", ts_s=t_now - 3600.0)
    bc2.record_outcome("ETHUSDT", "LONG", "SL_HIT", ts_s=t_now - 1800.0)
    ok_lock, r_lock, _ = bc2.check(pair="ETHUSDT", direction="LONG", strat="S2-SWEEP", q_score=95.0, now_s=t_now)
    assert ok_lock is False
    assert any("24H_SL_LOCK" in r for r in r_lock)

    # Anti-spam: 45m global spacing, 2/24h strategy cap, 1/4h & 2/24h symbol cap, 2x cooldown after SL
    bc3 = BudgetController(cfg.veto)
    bc3.record_signal("SOLUSDT", "LONG", "S2-SWEEP", ts_s=t_now - 1800.0)  # 30m ago < 45m
    ok_gap, r_gap, _ = bc3.check(pair="BTCUSDT", direction="LONG", strat="S3-COIL", q_score=95.0, now_s=t_now)
    assert ok_gap is False and any("GLOBAL_SPACING" in r for r in r_gap)
    # 5h ago (clears 4h) -> passes on symbol after normal win; fails 8h window after SL
    bc4 = BudgetController(cfg.veto)
    bc4.record_signal("ADAUSDT", "LONG", "S2-SWEEP", ts_s=t_now - 5 * 3600.0)
    bc4.record_outcome("ADAUSDT", "LONG", "SL_HIT", ts_s=t_now - 4.5 * 3600.0)
    ok_sl_cd, r_sl_cd, _ = bc4.check(pair="ADAUSDT", direction="SHORT", strat="S3-COIL", q_score=95.0, now_s=t_now)
    assert ok_sl_cd is False and any("SYMBOL_COOLDOWN" in r for r in r_sl_cd)


def test_v11_news_scope_decay_and_expansion_override() -> None:
    # Scope classification
    assert classify_news_scope("FOMC rate decision ahead of CPI print", "GLOBAL", "macro_blackout") == "GLOBAL_MACRO"
    assert classify_news_scope("Major crypto exchange hack stalls USDT transfers", "USDT", "structural_adverse") == "CRYPTO_SYSTEMIC"
    assert classify_news_scope("COMEX gold margin hike hits XAU futures", "XAU", "macro_impact") == "GOLD_MACRO"
    assert NewsLexer.analyze("Solana network exploit drains bridge").asset == "SOL"

    trk = NewsIntensityTracker()
    t0 = 1_752_552_000.0
    trk.record_scoped(scope="CRYPTO_SYSTEMIC", asset="GLOBAL", ts_s=t0)
    # CRYPTO_SYSTEMIC excludes XAUUSDT
    assert trk.intensity("XAUUSDT", now_s=t0) == 0.0
    assert trk.intensity("BTCUSDT", now_s=t0) == pytest.approx(0.95)
    # After 1 half-life (22m), intensity decays to 0.475 (Phase 2: 0.20..0.70)
    t_mid = t0 + 22.0 * 60.0
    i_mid = trk.intensity("BTCUSDT", now_s=t_mid)
    assert i_mid == pytest.approx(0.475, rel=1e-4)

    now_ms = int(time.time() * 1000)
    engine = VetoEngine(load_config("config/edge.yaml"))
    cand_mr = Candidate(
        sig_id="NEWS-MR", ts=now_ms, venue="coindcx", pair="BTC_USDT", dir="LONG", strat="S2-SWEEP",
        ver="4.0", entry_lo=100.0, entry_hi=100.0, sl=99.0, tp=[101.5, 103.0, 0.0], tp_pct=[0.5, 0.5, 0.0],
        risk_pct=0.005, notional_inr=5000.0, conf_raw=0.90, sub_scores=SubScores(0.9, 0.9, 0.9, 0.9, 0.9),
        ttl_s=300, max_hold_h=24, reason="mr", is_futures=True, ev_net=30.0, hurdle=15.0,
    )
    dec_mr = engine.evaluate(cand_mr, GateContext.create_valid(news_intensity=i_mid))
    assert dec_mr.passed is True
    assert dec_mr.size_multiplier == pytest.approx(1.0 - 0.60 * i_mid, abs=0.01)

    # Phase 2 Post-News Expansion Override grants M_G15 = 1.0 and +8 Q to S3/S6 when RVOL_tod >= 2.50 & d*dr >= 0.30
    cand_brk = Candidate(
        sig_id="NEWS-BRK", ts=now_ms, venue="coindcx", pair="BTC_USDT", dir="LONG", strat="S3-COIL",
        ver="3.0", entry_lo=100.0, entry_hi=100.0, sl=99.0, tp=[101.5, 103.0, 0.0], tp_pct=[0.5, 0.5, 0.0],
        risk_pct=0.005, notional_inr=5000.0, conf_raw=0.90, sub_scores=SubScores(0.9, 0.9, 0.9, 0.9, 0.9),
        ttl_s=300, max_hold_h=24, reason="brk", is_futures=True, ev_net=30.0, hurdle=15.0, rvol_tod=2.60, bar_dr=0.35,
    )
    dec_brk = engine.evaluate(cand_brk, GateContext.create_valid(news_intensity=i_mid, rvol_tod=2.60, directional_delta_ratio=0.35))
    assert dec_brk.passed is True
    assert dec_brk.size_multiplier == pytest.approx(1.0)
    assert "G15_NEWS_PHASE2_EXPANSION_OVERRIDE" in dec_brk.veto_reasons


# ---------------------------------------------------------------------------
# 4. Trailing SL Label & Circular Import Check
# ---------------------------------------------------------------------------


def test_v11_trailing_sl_profit_locked_label_and_clean_imports() -> None:
    res_tp2_sl = TradeStateMachine.evaluate_step(
        direction="LONG",
        entry_price=100.0,
        initial_sl=98.0,
        current_sl=103.0,
        tp1=103.0,
        tp2=106.0,
        current_price=103.0,
        current_state=TradeState.TP2_HIT.value,
    )
    assert res_tp2_sl.new_state == TradeState.BE_HIT.value
    assert "TRAILING SL HIT (Profit Locked" in res_tp2_sl.alert_message

    evt = TrackerEvent(
        sig_id="TRK-1",
        state="BE_HIT",
        symbol="BTC/USDT",
        dir="LONG",
        current_price=103.0,
        entry_price=100.0,
        current_sl=103.0,
        tp1=103.0,
        tp2=106.0,
        r_multiple=1.5,
        message=res_tp2_sl.alert_message,
    )
    html_msg = format_tracker_alert(evt)
    assert "🔒 <b>TRAILING SL HIT (Profit Locked)</b>" in html_msg
    assert "SL MOVED TO BREAKEVEN" not in html_msg

    # Verify fresh subprocess import succeeds with zero circular imports
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            "import edge.strategist.main, edge.veto.main, edge.features.sniper_edges, edge.news.harvester, edge.tg.bot",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Circular/import error: {proc.stderr}"
