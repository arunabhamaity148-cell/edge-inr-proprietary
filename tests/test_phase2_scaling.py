"""Phase 2 Verification Suite: Soft-Confluence S1-S4, 15-Pair Expansion, Cluster/Beta Caps, S5/S6 & Audit."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock

import numpy as np
import pytest

from edge.bus.schemas import Bar, Candidate, FeatureEvent, SubScores, VetoDecision
from edge.config import EdgeConfig, RiskLimitsConfig, TelegramConfig, load_config
from edge.features.regime import RegimeState
from edge.ingest.binance import BinanceFeed
from edge.store.db import Database, init_db
from edge.strategies.confluence import CoreAnchoredConfluence, EWMAStandardizer
from edge.strategies.s1_basis import BasisSnapScanner
from edge.strategies.s2_sweep import SweepFailScanner
from edge.strategies.s3_coil import CoilReleaseScanner
from edge.strategies.s4_positioning import PositioningFadeScanner
from edge.strategies.s5_vwap import S5VWAPScanner
from edge.strategies.s6_orb import S6ORBScanner
from edge.strategist.main import StrategistService
from edge.tg.bot import TelegramBridge
from edge.tg.eval_curator import EvalCurator
from edge.veto.gates import GateContext, VetoEngine
from edge.veto.risk_caps import EWMABetaTracker, OpenPositionRisk, evaluate_portfolio_caps, get_cluster_id


def _make_bar(
    *,
    open_ts_ms: int,
    close_ts_ms: int,
    open_px: float,
    high_px: float,
    low_px: float,
    close_px: float,
    volume: float = 100.0,
    taker_buy_vol: float = 50.0,
    sym: str = "BTCUSDT",
    tf: str = "15m",
) -> Bar:
    return Bar(
        venue="binance",
        symbol=sym,
        timeframe=tf,
        open_ts=open_ts_ms,
        close_ts=close_ts_ms,
        open=open_px,
        high=high_px,
        low=low_px,
        close=close_px,
        volume=volume,
        trades=100,
        taker_buy_vol=taker_buy_vol,
    )


# ---------------------------------------------------------------------------
# DELIVERABLE 1: Core-Anchored Soft-Confluence & MTF Alignment
# ---------------------------------------------------------------------------


def test_ewma_standardizer_and_core_anchored_confluence() -> None:
    stdzr = EWMAStandardizer(window=20, sigma_min=1e-4)
    for idx in range(30):
        z = stdzr.update(100.0 + (idx % 3))
        assert -1.0 <= z <= 3.0

    # Extreme outlier clipped strictly to +3.0, non-finite safe
    assert stdzr.zscore(1e6, directional_sign=1.0) == 3.0
    assert stdzr.zscore(1e6, directional_sign=-1.0) == -1.0
    assert stdzr.update(float("nan")) == 0.0

    scorer = CoreAnchoredConfluence(anchor_t1_z=1.2, anchor_t2_z=1.0, logistic_k=1.8, logistic_mid=0.35)
    # Missing Core Anchor -> REJECT regardless of supporting features
    ok_rej, conf_rej, tier_rej = scorer.evaluate(0.95, [(0.6, 3.0), (0.4, 3.0)])
    assert not ok_rej and conf_rej == 0.0 and tier_rej == "REJECT"

    # T2 Core Anchor (>= 1.0, < 1.2)
    ok_t2, conf_t2, tier_t2 = scorer.evaluate(1.05, [(0.5, 1.05), (0.5, 0.8)])
    assert ok_t2 and tier_t2 == "T2" and 0.5 < conf_t2 <= 0.95

    # T1 Core Anchor (>= 1.2)
    ok_t1, conf_t1, tier_t1 = scorer.evaluate(1.8, [(0.5, 1.8), (0.5, 1.5)])
    assert ok_t1 and tier_t1 == "T1" and conf_t1 > conf_t2


def test_s1_to_s4_soft_confluence_and_mtf_15m_triggers() -> None:
    import math

    # S1: Basis Snap (v1.1 1m OU log-basis mean-reversion trigger)
    s1 = BasisSnapScanner()
    b_vals = [12.0 * math.sin(k * 0.35) + 3.0 * math.cos(k * 0.7) for k in range(60)]
    prem_hist = np.array([math.exp(x / 10000.0) - 1.0 for x in b_vals], dtype=np.float64)
    h_1h = np.array([60500.0] * 20, dtype=np.float64)
    l_1h = np.array([59500.0] * 20, dtype=np.float64)
    c_1h = np.array([60000.0] * 20, dtype=np.float64)
    reg_chop = RegimeState("CHOP", "VOL_MED", 60000.0, 60000.0, 0.0, 0.5)
    cand_s1 = s1.evaluate(
        pair="B-BTC_USDT",
        coindcx_mid=59450.0,  # ~ -92 bps discount -> clears |z_b| >= 2.40 and 1.60 * RT_cost_bps
        binance_mid=60000.0,
        usdt_inr_mid=1.0,
        premium_history=prem_hist,
        highs_1h=h_1h,
        lows_1h=l_1h,
        closes_1h=c_1h,
        regime=reg_chop,
    )
    assert cand_s1 is not None
    assert cand_s1.dir == "LONG"
    assert cand_s1.tier in ("T1", "T2")

    # S2: Sweep+Reclaim on bar t (15m trigger + A_t >= 2.0 + ADX_1h < 34)
    s2 = SweepFailScanner()
    base = np.full(32, 100.0, dtype=np.float64)
    opens_15 = base.copy()
    closes_15 = base + 0.1
    highs_15 = base + 0.5
    lows_15 = base - 0.5
    vols_15 = np.full(32, 100.0, dtype=np.float64)
    lows_15[-10] = 98.5  # L20
    # Bar [-1]: Sweep_d(+1) overshoot 98.5 - 97.6 = 0.90 (~0.9*ATR15), close 99.6 (> L20 + 0.05*ATR15), lower wick >= 0.45 range
    opens_15[-1] = 99.4
    closes_15[-1] = 99.6
    highs_15[-1] = 99.9
    lows_15[-1] = 97.6
    vols_15[-1] = 300.0
    reg_up = RegimeState("TREND_UP", "VOL_MED", 100.5, 99.0, 0.002, 0.55)
    cand_s2 = s2.evaluate(
        pair="SOL_USDT",
        highs_15m=highs_15,
        lows_15m=lows_15,
        opens_15m=opens_15,
        closes_15m=closes_15,
        volumes_15m=vols_15,
        regime=reg_up,
        funding_z=-1.0,
        regime_1h=reg_up,
        absorption_ratio=2.30,
        dr=0.35,
        z_cvd_div=-1.80,
        doi_15m=-0.0025,
        oi_valid=True,
        adx_1h=22.0,
    )
    assert cand_s2 is not None
    assert cand_s2.dir == "LONG"

    # S3: Coil Release (BBW/KCW < 1.0 for >= 4 bars + RVOL_tod >= 1.8 + dr >= 0.25)
    s3 = CoilReleaseScanner()
    c_s3 = np.array([100.0 + (0.12 if i % 2 == 0 else -0.12) for i in range(59)] + [102.2], dtype=np.float64)
    o_s3 = np.concatenate([c_s3[:-1] - 0.04, np.array([100.2], dtype=np.float64)])
    h_s3 = c_s3 + 0.50
    l_s3 = c_s3 - 0.50
    h_s3[-1] = 102.3
    l_s3[-1] = 100.1
    v_s3 = np.full(60, 100.0, dtype=np.float64)
    v_s3[-1] = 240.0
    tb_s3 = np.full(60, 50.0, dtype=np.float64)
    tb_s3[-1] = 200.0
    cand_s3 = s3.evaluate(
        pair="ETH_USDT",
        highs_15m=h_s3,
        lows_15m=l_s3,
        opens_15m=o_s3,
        closes_15m=c_s3,
        volumes_15m=v_s3,
        taker_buy_vols_15m=tb_s3,
        regime=RegimeState("TREND_UP", "VOL_LOW", 100.2, 99.5, 0.002, 0.25),
        funding_rate=0.0001,
        regime_1h=reg_up,
    )
    assert cand_s3 is not None
    assert cand_s3.dir == "LONG"
    assert cand_s3.atr_15 > 0.0

    # S4: Positioning Fade (Schmitt ARMED + Sweep_d(-1) + A_t >= 2.20)
    s4 = PositioningFadeScanner()
    h_s4 = np.full(30, 0.504, dtype=np.float64)
    l_s4 = np.full(30, 0.496, dtype=np.float64)
    o_s4 = np.full(30, 0.500, dtype=np.float64)
    c_s4 = np.full(30, 0.501, dtype=np.float64)
    h_s4[12] = 0.506
    h_s4[-1] = 0.511
    l_s4[-1] = 0.500
    o_s4[-1] = 0.502
    c_s4[-1] = 0.501
    cand_s4 = s4.evaluate(
        pair="XRP_USDT",
        current_px=0.501,
        funding_z=2.4,
        delta_oi_4h_pct=-0.02,
        highs_15m=h_s4,
        lows_15m=l_s4,
        opens_15m=o_s4,
        closes_15m=c_s4,
        volumes_15m=np.full(30, 100.0),
        regime=RegimeState("CHOP", "VOL_MED", 0.50, 0.50, 0.0, 0.5),
        absorption_ratio=2.50,
        dr=-0.10,
        z_cvd_div=1.90,
        doi_15m=-0.0030,
        doi_45m=-0.0040,
        oi_valid=True,
        er_16=0.20,
        ts_ms=1_752_552_000_000,
        schmitt_registry={},
    )
    assert cand_s4 is not None
    assert cand_s4.dir == "SHORT"


# ---------------------------------------------------------------------------
# DELIVERABLE 2: 15-Pair Expansion, !markPrice@arr@1s, Cluster & BTC-Beta Caps
# ---------------------------------------------------------------------------


def test_config_15_pairs_and_stream_count() -> None:
    cfg = load_config(Path("config/edge.yaml"))
    syms = {s.split("/")[0].upper() + "USDT" for s in cfg.binance.symbols}
    expected_15 = {
        "BTCUSDT",
        "ETHUSDT",
        "SOLUSDT",
        "XRPUSDT",
        "DOGEUSDT",
        "LINKUSDT",
        "ADAUSDT",
        "XAUUSDT",
        "BNBUSDT",
        "UNIUSDT",
        "AAVEUSDT",
        "LTCUSDT",
        "BCHUSDT",
        "AVAXUSDT",
        "NEARUSDT",
    }
    assert syms == expected_15
    for banned in ("ARBUSDT", "OPUSDT", "SUIUSDT", "TRXUSDT"):
        assert banned not in syms

    feed = BinanceFeed(symbols=cfg.binance.symbols, timeframes=["15m", "1h"])
    pub_url = feed.build_public_stream_url()
    mkt_url = feed.build_market_stream_url()
    assert "depth20@500ms" in pub_url
    assert "@aggTrade" not in pub_url  # v1.1 eliminates @aggTrade
    assert "!markPrice@arr@1s" in mkt_url
    assert "@markPrice@1s" not in mkt_url
    pub_streams = pub_url.split("streams=", 1)[1].split("/")
    mkt_streams = mkt_url.split("streams=", 1)[1].split("/")
    assert len(pub_streams) == len(expected_15)  # 15*depth20@500ms only
    assert len(mkt_streams) == (len(expected_15) * 2 + 2)  # 15*2 klines + !markPrice@arr@1s + !forceOrder@arr
    assert (len(pub_streams) + len(mkt_streams)) < 200


@pytest.mark.asyncio
async def test_mark_price_array_frame_filters_15_symbols_and_xau_safely() -> None:
    cfg = load_config(Path("config/edge.yaml"))
    marks: list[str] = []

    async def _on_mark(evt: object) -> None:
        sym = getattr(evt, "symbol", "")
        if sym:
            marks.append(str(sym).upper())

    feed = BinanceFeed(symbols=cfg.binance.symbols, timeframes=["15m"], on_mark_cb=_on_mark)

    array_frame = (
        '{"stream":"!markPrice@arr@1s","data":['
        '{"e":"markPriceUpdate","E":1730000000000,"s":"XAUUSDT","p":"2750.5","i":"2750.0","r":"0.0001","T":1730003600000},'
        '{"e":"markPriceUpdate","E":1730000000000,"s":"ARBUSDT","p":"1.1","i":"1.1","r":"0.0001","T":1730003600000},'
        '{"e":"markPriceUpdate","E":1730000000000,"s":"BTCUSDT","p":"bad_float","i":"90000.0","r":"0.0001"}'
        "]}"
    )
    await feed.process_message(array_frame)

    assert "XAUUSDT" in marks
    assert "ARBUSDT" not in marks
    assert "BTCUSDT" not in marks


def test_cluster_and_net_btc_beta_risk_caps() -> None:
    assert get_cluster_id("BTC_USDT") == "C1_MAJORS"
    assert get_cluster_id("XAUUSDT") == "C4_GOLD"
    assert get_cluster_id("AAVE_USDT") == "C3_DEFI"
    assert get_cluster_id("SOL_USDT") == "C2_HIGHBETA"

    tracker = EWMABetaTracker()
    btc_p, eth_p, xau_p = 90000.0, 3000.0, 2700.0
    for i in range(1, 30):
        btc_p *= 1.005 if i % 2 == 0 else 0.996
        eth_p *= 1.006 if i % 2 == 0 else 0.995
        tracker.update("BTC", btc_p)
        tracker.update("ETH", eth_p, btc_price=btc_p)
        tracker.update("XAU", xau_p, btc_price=btc_p)
    assert tracker.get_beta("XAU") == pytest.approx(0.0)
    assert 0.5 < tracker.get_beta("ETH") <= 2.20

    base_r = 0.008
    # C2_HIGHBETA net cap = 1.50%: SOL(0.008) + XRP(0.008) LONG = 1.60% > 1.50%
    breaches_c2 = evaluate_portfolio_caps(
        cand_pair="XRP_USDT",
        cand_dir="LONG",
        cand_risk_pct=base_r,
        open_positions=[OpenPositionRisk("SOL_USDT", "LONG", base_r)],
        base_risk_pct=base_r,
    )
    assert any("C2_HIGHBETA_NET" in msg for _, msg in breaches_c2)

    # Opposite direction in C2_HIGHBETA reduces net exposure to 0% (< 1.50%) -> allowed if gross <= 2.00%
    breaches_c2_opp = evaluate_portfolio_caps(
        cand_pair="XRP_USDT",
        cand_dir="SHORT",
        cand_risk_pct=base_r,
        open_positions=[OpenPositionRisk("SOL_USDT", "LONG", base_r)],
        base_risk_pct=base_r,
    )
    assert breaches_c2_opp == []

    # Signed Net BTC-beta cap <= 2.25%
    beta_heavy = [
        OpenPositionRisk("BTC_USDT", "LONG", 0.009),  # 0.009 * 1.0 = 0.009
        OpenPositionRisk("SOL_USDT", "LONG", 0.008),  # 0.008 * 1.35 = 0.0108 -> sum 0.0198
    ]
    cand_avax = Candidate(
        sig_id="CAP-TEST-1",
        ts=1_730_000_000_000,
        venue="coindcx",
        pair="AVAX_USDT",
        dir="LONG",
        strat="S3-COIL",
        ver="3.0",
        entry_lo=30.0,
        entry_hi=30.2,
        sl=29.0,
        tp=[32.0, 34.0, 0.0],
        tp_pct=[0.5, 0.5, 0.0],
        risk_pct=0.005,  # +0.005 * 1.35 = 0.00675 -> total 0.02655 > 0.0225!
        notional_inr=1000.0,
        conf_raw=0.88,
        sub_scores=SubScores(0.85, 0.85, 0.85, 0.85, 0.90),
        ttl_s=600,
        max_hold_h=12,
        reason="cap test",
        is_futures=True,
        ev_net=35.0,
        hurdle=20.0,
        leverage=2.0,
    )
    engine = VetoEngine(EdgeConfig())
    dec = engine.evaluate(cand_avax, GateContext.create_valid(open_position_risks=beta_heavy))
    assert not dec.passed
    assert "G17_NET_BTC_BETA_CAP" in dec.penalties


# ---------------------------------------------------------------------------
# DELIVERABLE 3: O(1) Strategies S5 (VWAP) & S6 (DST-Aware ORB-Retest)
# ---------------------------------------------------------------------------


def test_s5_vwap_exhaustion_regime_and_reset() -> None:
    s5 = S5VWAPScanner()
    cfg = EdgeConfig()

    # Start at 00:00 UTC: bars 1-12 (00:00-03:00 UTC) must be suppressed
    day1_base = int(datetime(2026, 7, 15, 0, 0, tzinfo=UTC).timestamp() * 1000)
    for i in range(12):
        px = 100.0 + (0.15 if i % 2 == 0 else -0.15)
        res = s5.on_bar_15m(
            pair="BTC_USDT",
            bar=_make_bar(
                open_ts_ms=day1_base + i * 900_000,
                close_ts_ms=day1_base + (i + 1) * 900_000,
                open_px=px - 0.1,
                high_px=px + 0.35,
                low_px=px - 0.35,
                close_px=px,
                volume=100.0,
                taker_buy_vol=50.0,
            ),
            adx_1h=18.0,
            atr_15=1.0,
            risk_cfg=cfg.risk,
        )
        assert res is None

    # Bar 13-18 (03:00-04:15 UTC): wide balanced oscillation (sigma_vwap ~ 1.4) so +0.75 sigma TP1 clears 1.5R & B0
    for j in range(12, 18):
        px = 102.5 if j % 2 == 0 else 97.5
        s5.on_bar_15m(
            pair="BTC_USDT",
            bar=_make_bar(
                open_ts_ms=day1_base + j * 900_000,
                close_ts_ms=day1_base + (j + 1) * 900_000,
                open_px=px,
                high_px=px + 0.3,
                low_px=px - 0.3,
                close_px=px,
                volume=100.0,
                taker_buy_vol=50.0,
            ),
            atr_15=1.0,
            risk_cfg=cfg.risk,
            er_16=0.20,
        )

    ext_bar = _make_bar(
        open_ts_ms=day1_base + 18 * 900_000,
        close_ts_ms=day1_base + 19 * 900_000,
        open_px=100.2,
        high_px=104.8,
        low_px=100.2,
        close_px=104.5,
        volume=20.0,
        taker_buy_vol=16.0,
    )
    assert s5.on_bar_15m(pair="BTC_USDT", bar=ext_bar, atr_15=1.0, risk_cfg=cfg.risk, er_16=0.20) is None

    # Bar 20 (reclaim back inside |z_vwap_t| < 2.00) with A_t >= 1.80, d * dr >= 0 (SHORT -> dr <= 0), SL clears B0 (>= 75.3 bps)
    reclaim_bar = _make_bar(
        open_ts_ms=day1_base + 19 * 900_000,
        close_ts_ms=day1_base + 20 * 900_000,
        open_px=102.7,
        high_px=102.95,
        low_px=102.3,
        close_px=102.5,
        volume=80.0,
        taker_buy_vol=20.0,
    )
    cand = s5.on_bar_15m(
        pair="BTC_USDT",
        bar=reclaim_bar,
        atr_15=1.0,
        risk_cfg=cfg.risk,
        absorption_ratio=2.10,
        dr=-0.30,
        er_16=0.20,
    )
    assert cand is not None
    assert cand.strat == "S5-VWAP"
    assert cand.dir == "SHORT"
    assert cand.atr_15 == pytest.approx(1.0)

    # New UTC day reset suppresses early bars again
    day2_base = int(datetime(2026, 7, 16, 0, 0, tzinfo=UTC).timestamp() * 1000)
    res_day2 = s5.on_bar_15m(
        pair="BTC_USDT",
        bar=_make_bar(
            open_ts_ms=day2_base,
            close_ts_ms=day2_base + 900_000,
            open_px=105.0,
            high_px=109.0,
            low_px=105.0,
            close_px=109.0,
            volume=10.0,
            taker_buy_vol=9.9,
        ),
        adx_1h=18.5,
        atr_15=1.0,
        risk_cfg=cfg.risk,
    )
    assert res_day2 is None


def test_s6_orb_dst_london_and_ny_retest() -> None:
    s6 = S6ORBScanner()
    cfg = EdgeConfig()
    lon_open = int(datetime(2026, 7, 15, 7, 0, tzinfo=UTC).timestamp() * 1000)
    assert (
        s6.on_bar_15m(
            pair="ETH_USDT",
            bar=_make_bar(
                open_ts_ms=lon_open,
                close_ts_ms=lon_open + 900_000,
                open_px=100.0,
                high_px=100.6,
                low_px=99.5,
                close_px=100.2,
                volume=100.0,
                taker_buy_vol=65.0,
            ),
            atr_15=1.0,
            slope_4h=0.001,
            risk_cfg=cfg.risk,
        )
        is None
    )
    assert (
        s6.on_bar_15m(
            pair="ETH_USDT",
            bar=_make_bar(
                open_ts_ms=lon_open + 900_000,
                close_ts_ms=lon_open + 1_800_000,
                open_px=100.2,
                high_px=100.8,
                low_px=99.9,
                close_px=100.6,
                volume=100.0,
                taker_buy_vol=65.0,
            ),
            atr_15=1.0,
            slope_4h=0.001,
            risk_cfg=cfg.risk,
        )
        is None
    )

    cand_lon = s6.on_bar_15m(
        pair="ETH_USDT",
        bar=_make_bar(
            open_ts_ms=lon_open + 1_800_000,
            close_ts_ms=lon_open + 2_700_000,
            open_px=100.6,
            high_px=101.4,
            low_px=100.5,
            close_px=101.3,
            volume=220.0,
            taker_buy_vol=170.0,
        ),
        atr_15=1.0,
        slope_4h=0.001,
        risk_cfg=cfg.risk,
        rvol_tod=2.20,
        dr=0.54,
        vwap_px=100.5,
        atr_1h=2.5,
    )
    assert cand_lon is not None
    assert "LONDON-LONG" in cand_lon.sig_id
    # London s_cap=1.35: OR_30m = 1.3 -> min(1.35, 1.3 + 0.2) = 1.35 * ATR15 -> SL = 101.3 - 1.35
    assert cand_lon.sl == pytest.approx(101.3 - 1.35)

    ny_open = int(datetime(2026, 1, 15, 13, 30, tzinfo=UTC).timestamp() * 1000)
    assert (
        s6.on_bar_15m(
            pair="SOL_USDT",
            bar=_make_bar(
                open_ts_ms=ny_open,
                close_ts_ms=ny_open + 900_000,
                open_px=150.0,
                high_px=151.3,
                low_px=149.8,
                close_px=149.9,
                volume=100.0,
                taker_buy_vol=30.0,
            ),
            atr_15=1.0,
            slope_4h=-0.001,
            risk_cfg=cfg.risk,
        )
        is None
    )
    cand_ny = s6.on_bar_15m(
        pair="SOL_USDT",
        bar=_make_bar(
            open_ts_ms=ny_open + 1_800_000,
            close_ts_ms=ny_open + 2_700_000,
            open_px=149.9,
            high_px=150.0,
            low_px=149.0,
            close_px=149.2,
            volume=230.0,
            taker_buy_vol=40.0,
        ),
        atr_15=1.0,
        slope_4h=-0.001,
        risk_cfg=cfg.risk,
        rvol_tod=2.30,
        dr=-0.65,
        vwap_px=150.0,
        atr_1h=2.5,
    )
    assert cand_ny is not None
    assert "NY-SHORT" in cand_ny.sig_id


# ---------------------------------------------------------------------------
# DELIVERABLE 4: Limit-Zone Retest Card, T+15s Delay & Execution Audit
# ---------------------------------------------------------------------------


def test_limit_zone_card_shows_chase_ceiling_and_ttl() -> None:
    cfg = EdgeConfig()
    curator = EvalCurator(cfg)
    cand = Candidate(
        sig_id="S6-TEST-1",
        ts=1_730_000_000_000,
        venue="coindcx",
        pair="XAU_USDT",
        dir="LONG",
        strat="S6-ORB",
        ver="1.0",
        entry_lo=2748.0,
        entry_hi=2752.0,
        sl=2738.0,
        tp=[2770.0, 2785.0, 0.0],
        tp_pct=[0.6, 0.4, 0.0],
        risk_pct=0.005,
        notional_inr=1000.0,
        conf_raw=0.86,
        sub_scores=SubScores(0.85, 0.85, 0.88, 0.86, 0.95),
        ttl_s=600,
        max_hold_h=12,
        reason="NY ORB retest",
        is_futures=True,
        atr_15=8.0,
        max_chase_px=2752.0,
    )
    dec = VetoDecision(
        sig_id=cand.sig_id,
        ts=cand.ts,
        passed=True,
        action="FIRE_T1",
        conf_raw=0.86,
        conf_cal=0.86,
        conf_final=0.86,
        sub_scores=cand.sub_scores,
        candidate=cand,
        size_multiplier=1.0,
        approved_notional=1000.0,
        approved_risk_pct=0.005,
    )
    curated = curator.curate(dec)
    assert curated.is_valid
    assert "Post-Only Limit Zone" in curated.formatted_text
    assert "Max Chase Ceiling" in curated.formatted_text
    assert "Card TTL" in curated.formatted_text
    assert curated.inline_keyboard is not None
    btn_texts = [btn.text for row in curated.inline_keyboard.inline_keyboard for btn in row]
    assert any("ACK / FILL" in t for t in btn_texts)


@pytest.mark.asyncio
async def test_t15s_post_close_delay_and_execution_audit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    db_file = tmp_path / "phase2_audit.db"
    db: Database = await init_db(db_file)
    cfg = EdgeConfig(
        telegram=TelegramConfig(
            enabled=False,
            chat_id="12345",
            post_close_delay_sec=15,
        )
    )

    bridge = TelegramBridge(cfg, db=db)
    bridge.bot = AsyncMock()
    bridge.bot.send_message = AsyncMock()
    bridge._force_delay_in_test = True

    slept: list[float] = []

    async def _fake_sleep(secs: float) -> None:
        slept.append(secs)

    monkeypatch.setattr(asyncio, "sleep", _fake_sleep)

    cand = Candidate(
        sig_id="S5-AUD-1",
        ts=1_730_000_000_000,
        venue="binance",
        pair="BTC_USDT",
        dir="LONG",
        strat="S5-VWAP",
        ver="1.0",
        entry_lo=90000.0,
        entry_hi=90100.0,
        sl=89500.0,
        tp=[91200.0, 91800.0, 0.0],
        tp_pct=[0.7, 0.3, 0.0],
        risk_pct=0.005,
        notional_inr=1000.0,
        conf_raw=0.86,
        sub_scores=SubScores(0.85, 0.85, 0.88, 0.86, 0.95),
        ttl_s=600,
        max_hold_h=12,
        reason="S5 fade",
        is_futures=True,
        atr_15=300.0,
        max_chase_px=90125.0,
    )
    dec = VetoDecision(
        sig_id=cand.sig_id,
        ts=cand.ts,
        passed=True,
        action="FIRE_T1",
        conf_raw=0.86,
        conf_cal=0.86,
        conf_final=0.86,
        sub_scores=cand.sub_scores,
        candidate=cand,
        size_multiplier=1.0,
    )

    # Case 1: Live mid breaches SL during delay -> aborted & logged as INVALIDATED_DELAY
    bridge.record_market_price("BTCUSDT", 89400.0, venue="binance")
    sent_bad = await bridge.broadcast_signal(dec)
    assert not sent_bad
    assert slept == [15]
    audit_bad = await db.get_execution_audit("S5-AUD-1")
    assert audit_bad is not None
    assert audit_bad["status"] == "INVALIDATED_DELAY"

    # Case 2: Valid price -> SENT audit, then record fill computes IS_bps cleanly
    cand_ok = Candidate(
        sig_id="S5-AUD-2",
        ts=cand.ts,
        venue=cand.venue,
        pair=cand.pair,
        dir=cand.dir,
        strat=cand.strat,
        ver=cand.ver,
        entry_lo=cand.entry_lo,
        entry_hi=cand.entry_hi,
        sl=cand.sl,
        tp=cand.tp,
        tp_pct=cand.tp_pct,
        risk_pct=cand.risk_pct,
        notional_inr=cand.notional_inr,
        conf_raw=cand.conf_raw,
        sub_scores=cand.sub_scores,
        ttl_s=cand.ttl_s,
        max_hold_h=cand.max_hold_h,
        reason=cand.reason,
        is_futures=True,
        atr_15=cand.atr_15,
        max_chase_px=cand.max_chase_px,
    )
    dec_ok = VetoDecision(
        sig_id="S5-AUD-2",
        ts=cand_ok.ts,
        passed=True,
        action="FIRE_T1",
        conf_raw=0.86,
        conf_cal=0.86,
        conf_final=0.86,
        sub_scores=cand_ok.sub_scores,
        candidate=cand_ok,
        size_multiplier=1.0,
    )
    bridge.record_market_price("BTCUSDT", 90060.0, venue="binance")
    sent_ok = await bridge.broadcast_signal(dec_ok)
    assert sent_ok
    audit_ok = await db.get_execution_audit("S5-AUD-2")
    assert audit_ok is not None
    assert audit_ok["status"] == "SENT"
    assert audit_ok["p_signal"] == pytest.approx(90050.0)

    # Fill at 90140.05 -> positive slippage = (90140.05 - 90050.0) / 90050.0 * 10000 = +10.0 bps
    is_bps = await db.record_execution_fill_audit(
        signal_id="S5-AUD-2",
        p_fill=90140.05,
        t_ack=1_730_000_020_000,
        t_fill=1_730_000_022_000,
        direction="LONG",
        symbol="BTC_USDT",
        strategy="S5-VWAP",
    )
    assert is_bps == pytest.approx(10.0, abs=0.05)
    audit_filled = await db.get_execution_audit("S5-AUD-2")
    assert audit_filled is not None
    assert audit_filled["status"] == "FILLED"
    assert audit_filled["is_bps"] == pytest.approx(10.0, abs=0.05)


@pytest.mark.asyncio
async def test_forensic_fixes_s6_dst_s5_nan_custom_tps_cohort_and_forceorder() -> None:
    # 1. S6 Asia 00:00 / London 07:00 / NY 13:30 UTC schedule check
    from edge.strategies.s6_orb import _SESSION_SPECS

    assert _SESSION_SPECS["ASIA"][0] == 0
    assert _SESSION_SPECS["LONDON"][0] == 7 * 60
    assert _SESSION_SPECS["NY"][0] == (13 * 60 + 30)

    # 2. S5 rejects NaN high/low cleanly without poisoning internal accumulators
    s5 = S5VWAPScanner()
    bad_bar = _make_bar(
        open_ts_ms=1_730_000_000_000,
        close_ts_ms=1_730_000_900_000,
        open_px=100.0,
        high_px=float("nan"),
        low_px=99.0,
        close_px=100.0,
    )
    assert s5.on_bar_15m(pair="BTC_USDT", bar=bad_bar, adx_1h=15.0) is None
    assert s5._get_state("BTC_USDT").bar_count == 0

    # 3. Strategist preserves S5/S6 custom TP1/TP2 targets + Veto uses default_risk_pct & tags S5/S6 as Cohort B
    cfg = load_config()
    bus = AsyncMock()
    svc = StrategistService(bus, cfg)
    now_ms = int(datetime(2026, 7, 15, 12, 0, tzinfo=UTC).timestamp() * 1000)
    norm = "btc_usdt"
    svc._latest_features[("binance", norm, "15m")] = (
        float(now_ms) / 1000.0,
        FeatureEvent(
            venue="binance",
            symbol="BTCUSDT",
            timeframe="15m",
            ts=now_ms,
            close=50000.0,
            atr_14=150.0,
            rvol_20=1.6,
            rsi_14=55.0,
            ema_50=49800.0,
            ema_200=49200.0,
            trend_state="TREND_UP",
            vol_state="VOL_MED",
        ),
    )
    svc._latest_price[f"coindcx:{norm}"] = 50000.0
    svc._latest_price[f"binance:{norm}"] = 50000.0
    svc._latest_price["usdt_inr"] = 90.0
    svc._latest_funding[norm] = 0.0001

    raw_s6 = Candidate(
        sig_id="S6-TP-CHECK",
        ts=now_ms,
        venue="coindcx",
        pair="BTC/USDT:USDT",
        dir="LONG",
        strat="S6-ORB",
        ver="1.0",
        entry_lo=50000.0,
        entry_hi=50000.0,
        sl=49500.0,
        tp=[50900.0, 51100.0, 0.0],  # 1.8R and 2.2R custom S6 targets
        tp_pct=[0.6, 0.4, 0.0],
        risk_pct=0.005,
        notional_inr=5000.0,
        conf_raw=0.90,
        sub_scores=SubScores(0.9, 0.9, 0.9, 0.9, 0.95),
        ttl_s=3600,
        max_hold_h=12,
        reason="S6 custom TP test",
        is_futures=True,
        atr_15=150.0,
        max_chase_px=50037.5,
    )
    bar = _make_bar(
        open_ts_ms=now_ms - 900_000,
        close_ts_ms=now_ms,
        open_px=49900.0,
        high_px=50100.0,
        low_px=49700.0,
        close_px=50000.0,
    )
    tail_15m = np.full((25, 6), 50000.0, dtype=np.float64)
    tail_15m[:, 0] = now_ms - np.arange(25, 0, -1) * 900_000
    tail_15m[-2, 3] = 49680.0
    tail_1h = np.full((30, 6), 50000.0, dtype=np.float64)
    await svc._process_and_publish_candidate(raw_s6, bar, norm, tail_15m, tail_1h)
    assert bus.publish.called
    emitted_s6 = bus.publish.call_args[0][1]
    assert emitted_s6.tp == [50900.0, 51100.0, 0.0]

    # S5/S6 must always get Cohort B + honor RiskLimitsConfig.default_risk_pct and v1.1 C1_MAJORS cap
    custom_cfg = EdgeConfig(
        risk=RiskLimitsConfig(default_risk_pct=0.010, max_concurrent_positions=5),
    )
    engine = VetoEngine(custom_cfg)
    dec_s6 = engine.evaluate(
        emitted_s6,
        GateContext.create_valid(open_position_risks=[OpenPositionRisk("ETH_USDT", "LONG", 0.007)]),
    )
    assert dec_s6.passed is True
    assert dec_s6.cohort == "B"

    # 4. Malformed forceOrder frame does not raise
    feed = BinanceFeed(symbols=cfg.binance.symbols)
    await feed.process_message('{"e":"forceOrder","o":{"s":"BTCUSDT","S":"BUY","p":"bad","q":"1.0"}}')
