"""Gate D Verification Suite — Quantitative Honesty, Strategies, Backtester & Calibration.

R33–R45, P0-12, P0-16, P0-17, P1-18…P1-22, P1-25, P2-05…P2-17, P2-26, P2-29, P2-33:
- R33: Rolling robust z-score for funding & basis (zero linear rescalings, zero synthetic arrays).
- R34: Return-based realized volatility using log returns & BB bandwidth percentile.
- R35: Dimensionless Cascade Intensity with real ΔOI notional and ADV.
- R36-R38: Quantitative honesty (zero fabricated constants in I7, I9, I11; fail-closed edge scoring).
- R39: Liquidation distance with 0.5% maintenance margin.
- R41: S1 warm-up guard, S2/S3 symmetric SHORT branches, S3 BB compression, S4 low-sweep reclaim.
- R43: Pure NumPy PAVA isotonic regression calibration, ECE, Brier score, log-loss.
- R42/R44/P2-33: Event-driven bar-replay backtester (conservative SL-before-TP, risk-fraction sizing,
  partial exits, funding accrual, Indian VDA tax & TDS receivable, Deflated Sharpe Ratio).
"""

import math
import time

import numpy as np

from edge.bus.schemas import Candidate, SubScores
from edge.config import EdgeConfig
from edge.features.indicators import (
    bollinger_bandwidth,
    bollinger_bandwidth_percentile,
    realized_volatility,
    robust_zscore,
)
from edge.features.regime import RegimeState
from edge.features.sniper_edges import (
    evaluate_i3_liquidation_cascade,
)
from edge.research.backtester import BacktestEngine, calculate_dsr
from edge.scoring.calibration import (
    CompositeScorer,
    brier_score,
    fit_isotonic,
    isotonic_regression_pava,
)
from edge.strategies.s1_basis import BasisSnapScanner
from edge.strategies.s2_sweep import SweepFailScanner
from edge.strategies.s3_coil import CoilReleaseScanner
from edge.strategies.s4_positioning import PositioningFadeScanner
from edge.veto.gates import GateContext, VetoEngine

# =====================================================================
# 1. R33 / P1-25: Rolling Robust Z-Scores & S1 Warm-up Guard
# =====================================================================

def test_robust_zscore_properties():
    """Verify robust z-score uses median/MAD with Winsorization and requires >= 5 points."""
    # < 5 points returns 0.0
    short_window = np.array([0.001, 0.002, -0.001], dtype=np.float64)
    assert robust_zscore(0.005, short_window) == 0.0

    # >= 5 points computes true median/MAD z-score
    window = np.array([0.0001, 0.0002, 0.0001, 0.00015, 0.00012, 0.00018], dtype=np.float64)
    z = robust_zscore(0.0010, window)
    assert z > 2.0  # Significant dislocation
    # Winsorized at +/- 4.0
    extreme_z = robust_zscore(1.0, window)
    assert extreme_z == 4.0


def test_s1_warmup_guard_and_no_synthetic_history():
    """Verify S1 Basis-Snap rejects candidates when history < 5 bars (zero synthetic array)."""
    regime = RegimeState("TREND_UP", "VOL_LOW", 95000.0, 94000.0, 0.001, 0.4)

    # 1. Insufficient history (< 5) returns None (P1-20 warm-up guard)
    cand_short = BasisSnapScanner.evaluate(
        pair="B-BTC_USDT",
        coindcx_mid=93000.0,
        binance_mid=96000.0,
        premium_history=np.array([-0.005, 0.0, 0.005], dtype=np.float32),  # len 3
        regime=regime,
    )
    assert cand_short is None

    # 2. None history returns None
    cand_none = BasisSnapScanner.evaluate(
        pair="B-BTC_USDT",
        coindcx_mid=93000.0,
        binance_mid=96000.0,
        premium_history=None,
        regime=regime,
    )
    assert cand_none is None

    # 3. Valid OU mean-reverting 1m log-basis history (>= 12 bars, beta < 0, 120s <= t_half <= 1800s)
    b_vals = [12.0 * math.sin(k * 0.35) + 3.0 * math.cos(k * 0.7) for k in range(60)]
    valid_history = np.array([math.exp(x / 10000.0) - 1.0 for x in b_vals], dtype=np.float64)
    cand_valid = BasisSnapScanner.evaluate(
        pair="B-BTC_USDT",
        coindcx_mid=95200.0,
        binance_mid=96000.0,
        premium_history=valid_history,
        regime=regime,
    )
    assert cand_valid is not None
    assert cand_valid.dir == "LONG"


# =====================================================================
# 2. R34 / P2-13: Return-Based Realized Volatility & BB Percentile
# =====================================================================

def test_realized_volatility_log_returns():
    """Verify realized volatility calculates standard deviation of log returns, not price dispersion."""
    # Constant percentage growth: price level increases dramatically, but log return volatility is 0
    steady_prices = np.array([100.0 * (1.01 ** i) for i in range(50)], dtype=np.float64)
    rv_steady = realized_volatility(steady_prices, window=20)
    # Price dispersion (std/mean) would be ~15%, but return volatility is virtually 0
    assert rv_steady < 0.001

    # Volatile prices: prices oscillate wildly
    volatile_prices = np.array([100.0 * (1.05 if i % 2 == 0 else 0.95) for i in range(50)], dtype=np.float64)
    rv_volatile = realized_volatility(volatile_prices, window=20)
    assert rv_volatile > 0.05
    assert rv_volatile > rv_steady * 50.0


def test_bollinger_bandwidth_percentile():
    """Verify BB bandwidth percentile identifies volatility compression coils (P2-05)."""
    # 200 bars of normal volatility followed by 20 bars of tight coil
    np.random.seed(42)
    history = [100.0 + np.sin(i / 5.0) * 5.0 for i in range(180)]
    # Compressed coil at the end
    coil = [100.0 + np.sin(i / 5.0) * 0.2 for i in range(30)]
    prices = np.array(history + coil, dtype=np.float64)

    bw = bollinger_bandwidth(prices, 20)
    pctl = bollinger_bandwidth_percentile(prices, lookback=200, period=20)
    assert bw < 0.02
    assert pctl < 0.15  # In lowest 15th percentile of historical compression


# =====================================================================
# 3. R35 / P2-12: Dimensionless Cascade Intensity (CI)
# =====================================================================

def test_dimensionless_cascade_intensity():
    """Verify CI scales with real notional ΔOI and ADV without underflows or arbitrary constants."""
    # Cascade scenario: 5M USD liquidated on 50M ADV, long lower wick (rejection), high return volatility
    is_casc, refill, ci = evaluate_i3_liquidation_cascade(
        delta_oi_neg=-5_000_000.0,
        adv=50_000_000.0,
        wick_len=1500.0,
        body_len=200.0,
        total_range=1800.0,
        rv_5=0.03,
        rv_50=0.01,
        atr_val=500.0,
        price_reclaimed_vwap=False,
    )
    # oi_ratio = 0.10, wick/body = 7.5, rv_ratio = 3.0 => CI = 0.10 * 7.5 * 3.0 * 10 = 22.5
    assert ci > 3.0
    assert is_casc is True
    assert refill is False

    # Air-pocket refill scenario: price reclaims anchor after cascade subsides
    is_casc2, _refill2, ci2 = evaluate_i3_liquidation_cascade(
        delta_oi_neg=-1_000_000.0,
        adv=50_000_000.0,
        wick_len=600.0,
        body_len=400.0,
        total_range=800.0,
        rv_5=0.02,
        rv_50=0.015,
        atr_val=500.0,
        price_reclaimed_vwap=True,
    )
    assert is_casc2 is False
    assert ci2 > 0.10  # Dimensionless, never 4e-10


# =====================================================================
# 4. R41 / P1-18…P1-22: Strategy Completion & Symmetry
# =====================================================================

def test_s2_sweep_bearish_branch():
    """Verify S2 Sweep-Fail generates symmetric SHORT candidate under v1.1 Sweep_d + absorption + ADX < 34."""
    # 35 candles: ATR15 ~ 600
    highs = np.full(35, 95300.0)
    lows = np.full(35, 94700.0)
    opens = np.full(35, 95000.0)
    closes = np.full(35, 95050.0)
    volumes = np.full(35, 100.0)

    # Prior H20 = 95500
    highs[18] = 95500.0

    # Candle [-1]: Sweep_d(-1) on bar t: high 96050 (overshoot +0.92*ATR15), close 95250 (< H20 - 0.05*ATR15),
    # upper_wick / range = 650/950 = 0.68 >= 0.45, body_ratio = 150/950 = 0.16 <= 0.45
    opens[-1] = 95400.0
    closes[-1] = 95250.0
    highs[-1] = 96050.0
    lows[-1] = 95100.0
    volumes[-1] = 300.0

    regime = RegimeState("TREND_DOWN", "VOL_MED", 94500.0, 94500.0, -0.01, 0.5)

    cand = SweepFailScanner.evaluate(
        pair="B-BTC_USDT",
        highs_15m=highs,
        lows_15m=lows,
        opens_15m=opens,
        closes_15m=closes,
        volumes_15m=volumes,
        regime=regime,
        funding_z=0.0,
        absorption_ratio=2.40,
        dr=-0.40,
        z_cvd_div=1.80,
        doi_15m=-0.0030,
        oi_valid=True,
        adx_1h=24.0,
    )

    assert cand is not None
    assert cand.strat == "S2-SWEEP"
    assert cand.dir == "SHORT"
    assert cand.sl > cand.entry_hi
    assert cand.tp[0] < cand.entry_lo


def test_s3_coil_breakdown_and_compression_filter():
    """Verify S3 Coil-Release has symmetric SHORT breakdown and enforces BBW/KCW compression."""
    # 1. Uncompressed market (wide bandwidth) must be rejected
    highs_wide = np.array([100.0 + (i % 2) * 20.0 for i in range(55)], dtype=np.float64)
    lows_wide = highs_wide - 15.0
    opens_wide = lows_wide + 5.0
    closes_wide = opens_wide + 5.0
    volumes = np.full(55, 100.0)
    regime = RegimeState("CHOP", "VOL_LOW", 100.0, 100.0, 0.0, 0.4)

    cand_uncompressed = CoilReleaseScanner.evaluate(
        pair="B-BTC_USDT",
        highs_15m=highs_wide,
        lows_15m=lows_wide,
        opens_15m=opens_wide,
        closes_15m=closes_wide,
        volumes_15m=volumes,
        taker_buy_vols_15m=np.full(55, 10.0),
        regime=regime,
        funding_rate=0.0,
    )
    assert cand_uncompressed is None

    # 2. Tight BBW/KCW compression followed by breakdown below coil low triggers SHORT
    highs_tight = np.array([100.5 + np.sin(i) * 0.18 for i in range(55)], dtype=np.float64)
    lows_tight = np.array([99.5 + np.sin(i) * 0.18 for i in range(55)], dtype=np.float64)
    opens_tight = np.array([100.0 + np.sin(i) * 0.18 - 0.05 for i in range(55)], dtype=np.float64)
    closes_tight = np.array([100.0 + np.sin(i) * 0.18 for i in range(55)], dtype=np.float64)
    volumes_tight = np.full(55, 100.0)
    taker_buys_tight = np.full(55, 50.0)

    opens_tight[-1] = 99.0
    closes_tight[-1] = 97.0
    highs_tight[-1] = 99.1
    lows_tight[-1] = 96.9
    volumes_tight[-1] = 250.0
    taker_buys_tight[-1] = 40.0

    cand_short = CoilReleaseScanner.evaluate(
        pair="B-BTC_USDT",
        highs_15m=highs_tight,
        lows_15m=lows_tight,
        opens_15m=opens_tight,
        closes_15m=closes_tight,
        volumes_15m=volumes_tight,
        taker_buy_vols_15m=taker_buys_tight,
        regime=regime,
        funding_rate=0.0,
    )
    assert cand_short is not None
    assert cand_short.strat == "S3-COIL"
    assert cand_short.dir == "SHORT"
    assert cand_short.sl > cand_short.entry_hi
    assert cand_short.tp[0] < cand_short.entry_lo


def test_s4_positioning_fade_long_sweep_reclaim():
    """Verify S4 long-fade tests v1.1 Schmitt trigger + Sweep_d(+1) reclaim + squeeze guard."""
    highs = np.full(30, 93800.0)
    lows = np.full(30, 93000.0)
    opens = np.full(30, 93350.0)
    closes = np.full(30, 93400.0)
    vols = np.full(30, 100.0)

    # Prior 20-bar low L20 = 92400
    lows[12] = 92400.0

    # Candle [-1]: Sweep_d(+1) on bar t: low 91700 (undershoot 700 = 0.88*ATR15), close 92600 (> 92400 + 0.05*ATR15),
    # lower_wick / range = (92500 - 91700)/1000 = 0.80 >= 0.45
    opens[-1] = 92500.0
    closes[-1] = 92600.0
    highs[-1] = 92700.0
    lows[-1] = 91700.0

    regime = RegimeState("CHOP", "VOL_LOW", 93000.0, 93000.0, 0.0, 0.4)
    mid_cycle_ms = 1_752_552_000_000  # 2025-07-15 04:00:00 UTC (outside 8h +/-30m settlement)

    cand_long = PositioningFadeScanner.evaluate(
        pair="B-BTC_USDT",
        current_px=92600.0,
        funding_z=-2.5,
        delta_oi_4h_pct=-0.03,
        highs_15m=highs,
        lows_15m=lows,
        opens_15m=opens,
        closes_15m=closes,
        volumes_15m=vols,
        regime=regime,
        absorption_ratio=2.40,
        dr=-0.02,
        z_cvd_div=-1.80,
        doi_15m=-0.0030,
        doi_45m=-0.0040,
        oi_valid=True,
        er_16=0.20,
        ts_ms=mid_cycle_ms,
        schmitt_registry={},
    )

    assert cand_long is not None
    assert cand_long.strat == "S4-POSN"
    assert cand_long.dir == "LONG"
    assert "LONG" in cand_long.reason


# =====================================================================
# 5. R39 / P2-16: Liquidation Distance with Maintenance Margin
# =====================================================================

def test_liquidation_distance_maintenance_margin():
    """Verify futures liquidation distance accounts for 0.5% maintenance margin."""
    entry_mid = 50000.0
    d_sl = 1000.0  # 2% stop distance
    lev = 10.0

    # With mm = 0.005: d_liq_px = entry_mid * ((1/lev) - 0.005) = 50000 * (0.10 - 0.005) = 4750.0
    # liq_distance_sl_mult = 4750.0 / 1000.0 = 4.75
    d_liq_px = entry_mid * max(0.005, (1.0 / lev) - 0.005)
    mult = d_liq_px / d_sl
    assert abs(mult - 4.75) < 1e-4

    # G07 Hard Gate in VetoEngine verifies liquidation geometry
    engine = VetoEngine(EdgeConfig())
    cand = Candidate(
        sig_id="TEST-LIQ-01",
        ts=int(time.time() * 1000),
        venue="coindcx",
        pair="BTC_USDT",
        dir="LONG",
        strat="S1-BASIS",
        ver="2.0",
        entry_lo=50000.0,
        entry_hi=50000.0,
        sl=49000.0,
        tp=[52000.0, 54000.0],
        tp_pct=[0.5, 0.5],
        risk_pct=0.01,
        notional_inr=100000.0,
        conf_raw=0.88,
        sub_scores=SubScores(setup=0.9, align=0.9, regime=0.9, rail=0.9, news=0.9),
        ttl_s=300,
        max_hold_h=12,
        reason="Test",
        is_futures=True,
    )
    # If liq distance < 8.0x d_sl, G07 must reject
    ctx_danger = GateContext.create_valid(liq_distance_sl_mult=4.75)
    decision = engine.evaluate(cand, ctx_danger)
    assert decision.passed is False
    assert any("G07_LIQUIDATION" in r for r in decision.veto_reasons)


# =====================================================================
# 6. R43 / P0-12: PAVA Isotonic Regression Calibration Pipeline
# =====================================================================

def test_pava_isotonic_regression():
    """Verify pure NumPy PAVA isotonic regression produces monotonically non-decreasing output."""
    y = np.array([3.0, 1.0, 4.0, 2.0, 5.0, 3.5], dtype=np.float64)
    y_hat = isotonic_regression_pava(y)

    # Invariant: y_hat is strictly non-decreasing
    assert np.all(np.diff(y_hat) >= -1e-12)
    # Invariant: mean is preserved
    assert abs(np.mean(y) - np.mean(y_hat)) < 1e-10


def test_fit_isotonic_calibration_ece_brier():
    """Verify isotonic calibration fits knots, reduces Brier score, and computes ECE."""
    np.random.seed(42)
    # Uncalibrated overconfident model: raw predictions high, true labels lower
    preds = np.random.uniform(0.60, 0.95, size=200)
    true_probs = 0.5 * preds  # True probability is half of predicted
    labels = np.array([1.0 if np.random.rand() < p else 0.0 for p in true_probs], dtype=np.float64)

    raw_knots, cal_knots = fit_isotonic(preds, labels)
    assert len(raw_knots) == len(cal_knots)
    assert np.all(np.diff(cal_knots) >= -1e-12)

    scorer = CompositeScorer()
    scorer.fit(preds, labels)
    calibrated_preds = np.array([scorer.calibrate(p) for p in preds])

    # Calibrated predictions must have lower Brier score and lower log-loss than raw
    brier_raw = brier_score(preds, labels)
    brier_cal = brier_score(calibrated_preds, labels)
    assert brier_cal < brier_raw

    # ECE must be calculated and finite
    ece = CompositeScorer.calculate_ece(calibrated_preds, labels, n_bins=10)
    assert 0.0 <= ece <= 0.15


# =====================================================================
# 7. R42 / R44 / P0-16 / P2-33: Event-Driven Backtester Engine
# =====================================================================

def test_backtester_risk_fraction_sizing_and_conservative_sl_priority():
    """Verify backtester enforces conservative SL-before-TP and risk-fraction sizing (P0-16)."""
    engine = BacktestEngine(
        base_fee_pct=0.0005,
        cost_multiplier=3.0,
        tax_rate=0.312,
        tds_rate=0.01,
    )

    # 1. Bar Replay with Ambiguous Bar (Both SL and TP touched) -> SL MUST trigger first
    # 5 bars of 1h data: [ts, open, high, low, close, vol]
    bars = np.array([
        [1000, 50000.0, 50200.0, 49800.0, 50100.0, 10.0],
        [2000, 50100.0, 53000.0, 48000.0, 52500.0, 50.0],  # Reaches both SL (49000) and TP1 (51500)!
        [3000, 52500.0, 53500.0, 52000.0, 53000.0, 10.0],
    ], dtype=np.float64)

    outcome = engine.simulate_bar_replay(
        bars=bars,
        direction="LONG",
        entry_target=50000.0,
        sl=49000.0,
        tp1=51500.0,
        tp2=53000.0,
        risk_pct=0.01,
        equity=1_000_000.0,
    )

    # Conservative priority: SL hit must register, NOT TP1!
    assert outcome.reason == "STOP_LOSS"
    assert outcome.r_multiple < 0.0

    # 2. Sequential TP1 hit moves stop to breakeven
    bars_win = np.array([
        [1000, 50000.0, 50200.0, 49800.0, 50100.0, 10.0],
        [2000, 50100.0, 51800.0, 49500.0, 51600.0, 20.0],  # Hits TP1 (51500), Low stays above SL
        [3000, 51600.0, 52000.0, 49900.0, 50500.0, 15.0],  # Hits Breakeven stop!
    ], dtype=np.float64)

    outcome_win = engine.simulate_bar_replay(
        bars=bars_win,
        direction="LONG",
        entry_target=50000.0,
        sl=49000.0,
        tp1=51500.0,
        tp2=53000.0,
        risk_pct=0.01,
        equity=1_000_000.0,
    )
    assert outcome_win.reason == "BE_STOP"
    # Even after BE stop on runner, TP1 50% partial exit locked in gains
    assert outcome_win.pnl_inr > 0.0


def test_deflated_sharpe_ratio_and_tax_math():
    """Verify Deflated Sharpe Ratio (DSR) accounts for multiple trials and Indian VDA tax (R44)."""
    # 1 trial: DSR is high for Sharpe 0.50
    dsr_1 = calculate_dsr(sharpe=0.50, n_trials=1, t_obs=100)
    assert dsr_1 > 0.95

    # 100 trials (data mining): DSR drops significantly
    dsr_100 = calculate_dsr(sharpe=0.50, n_trials=100, t_obs=100)
    assert dsr_100 < dsr_1

    # Evaluate trade series with no-loss-offset tax math
    engine = BacktestEngine(
        base_fee_pct=0.0005,
        cost_multiplier=3.0,
        tax_rate=0.312,
        tds_rate=0.01,
    )

    trades = [
        {"dir": "LONG", "entry": 50000.0, "sl": 49000.0, "exit": 52000.0, "vol": 0.01},  # Win
        {"dir": "LONG", "entry": 50000.0, "sl": 49000.0, "exit": 49000.0, "vol": 0.01},  # Loss
    ]
    summary = engine.evaluate_trades(trades, initial_equity=1_000_000.0, n_trials=10)
    assert summary.total_trades == 2
    assert summary.win_rate == 0.5
    assert summary.tds_receivable_inr > 0.0
