"""EDGE/INR Lead Quant Auditor Math Verification Test Suite.

Verifies:
1. Indicator Lookahead Check (EMA, RSI, ATR strictly causal on closed bars).
2. MAD Robust Z-Score Check (1.4826 * MAD vs Gaussian standard deviation).
3. Kelly Sizing Check (31.2% tax drag & strict 1-2% risk capping).
4. Zero Division Handling (MAD=0, std=0, volume=0 return safe defaults).
"""

import numpy as np
import pytest

from edge.config import RiskLimitsConfig
from edge.features.indicators import (
    atr,
    bollinger_bandwidth,
    ema,
    robust_zscore,
    rsi,
    vwap,
)
from edge.risk.sizing import RiskManager


# =====================================================================
# 1. Indicator Lookahead Checks
# =====================================================================
def test_ema_no_lookahead():
    """Verify modifying future bar does not alter previous EMA values."""
    np.random.seed(42)
    prices = np.random.uniform(50000, 60000, size=50).astype(np.float32)

    ema_orig = ema(prices, period=14)

    # Modify the last price drastically
    prices_mod = prices.copy()
    prices_mod[-1] = prices_mod[-1] * 10.0

    ema_mod = ema(prices_mod, period=14)

    # Every bar prior to the last bar MUST be 100% identical
    np.testing.assert_array_almost_equal(
        ema_orig[:-1],
        ema_mod[:-1],
        err_msg="EMA lookahead leak detected: past values changed when future bar changed!",
    )


def test_rsi_no_lookahead():
    """Verify modifying future bar does not alter previous RSI values."""
    np.random.seed(42)
    prices = np.random.uniform(50000, 60000, size=50).astype(np.float32)

    rsi_orig = rsi(prices, period=14)

    prices_mod = prices.copy()
    prices_mod[-1] = prices[-1] * 2.0

    rsi_mod = rsi(prices_mod, period=14)

    np.testing.assert_array_almost_equal(
        rsi_orig[:-1],
        rsi_mod[:-1],
        err_msg="RSI lookahead leak detected: past values changed when future bar changed!",
    )


def test_atr_no_lookahead():
    """Verify modifying future bar does not alter previous ATR values."""
    np.random.seed(42)
    highs = np.linspace(51000, 55000, 40, dtype=np.float32)
    lows = np.linspace(49000, 53000, 40, dtype=np.float32)
    closes = np.linspace(50000, 54000, 40, dtype=np.float32)

    atr_orig = atr(highs, lows, closes, period=14)

    highs_mod = highs.copy()
    lows_mod = lows.copy()
    closes_mod = closes.copy()

    # Change future bar drastically
    highs_mod[-1] = 90000.0
    lows_mod[-1] = 80000.0
    closes_mod[-1] = 85000.0

    atr_mod = atr(highs_mod, lows_mod, closes_mod, period=14)

    np.testing.assert_array_almost_equal(
        atr_orig[:-1],
        atr_mod[:-1],
        err_msg="ATR lookahead leak detected: past values changed when future bar changed!",
    )


# =====================================================================
# 2. MAD Z-Score Checks
# =====================================================================
def test_mad_zscore_formula():
    """Verify robust_z uses 1.4826 * MAD and not standard deviation."""
    # Data with a single extreme outlier to expose Gaussian fragility
    window = np.array([10.0, 10.2, 9.8, 10.1, 9.9, 10.0, 50.0], dtype=np.float32)
    x = 10.5

    med = float(np.median(window))
    mad = float(np.median(np.abs(window - med)))
    expected_robust_z = (x - med) / (1.4826 * mad)

    # Standard Gaussian formula for comparison
    gaussian_std = float(np.std(window))
    gaussian_z = (x - np.mean(window)) / gaussian_std

    actual_z = robust_zscore(x, window)

    # Assert it strictly matches 1.4826 * MAD
    assert abs(actual_z - expected_robust_z) < 1e-4
    # Assert it does NOT match gaussian standard deviation
    assert abs(actual_z - gaussian_z) > 0.5, "robust_zscore incorrectly matches Gaussian standard deviation!"


def test_mad_zscore_winsorize():
    """Verify robust_z is winsorized at +/- 4.0."""
    window = np.array([10.0, 10.1, 10.0, 10.2, 9.9, 10.0], dtype=np.float32)
    extreme_high_x = 1000.0
    extreme_low_x = -1000.0

    assert robust_zscore(extreme_high_x, window) == 4.0
    assert robust_zscore(extreme_low_x, window) == -4.0


# =====================================================================
# 3. Kelly Sizing & Tax Drag Checks
# =====================================================================
def test_kelly_sizing_tax_drag_and_caps():
    """Verify 31.2% tax drag and strict 1% default and 2% hard caps."""
    config = RiskLimitsConfig(
        default_risk_pct=0.01,  # 1%
        max_risk_pct=0.02,  # 2%
        tax_drag_rate=0.312,  # 30% tax + 4% cess
    )
    rm = RiskManager(config)

    equity = 1_000_000.0
    entry = 5_000_000.0
    sl = 4_900_000.0  # 2% stop distance
    win_prob = 0.65
    b = 1.6

    # b_net = 1.6 * (1 - 0.312) = 1.1008
    # f* = (0.65 * 1.1008 - 0.35) / 1.1008 = 0.3320
    # 0.25 * f* = 0.0830 (8.3%)
    # Clamped to max_risk_pct (2%), default risk is capped at 1%
    res = rm.calculate_size(
        equity_inr=equity,
        entry_px=entry,
        sl_px=sl,
        win_prob_cal=win_prob,
        payoff_b=b,
    )

    assert res.approved is True
    # Risk percentage must be capped at 1% default
    assert abs(res.risk_pct - 0.01) < 1e-4
    assert abs(res.risk_inr - 10_000.0) < 1.0  # 1% of 1,000,000


def test_negative_kelly_rejection():
    """Verify trades with non-positive Kelly expected value are rejected."""
    config = RiskLimitsConfig(default_risk_pct=0.01, max_risk_pct=0.02)
    rm = RiskManager(config)

    # Low win rate 35% with 1.6 payoff -> negative expected value after 31.2% tax
    res = rm.calculate_size(
        equity_inr=500_000.0,
        entry_px=50_000.0,
        sl_px=48_000.0,
        win_prob_cal=0.35,
        payoff_b=1.6,
    )

    assert res.approved is False
    assert "NEGATIVE_KELLY" in res.rejection_reason


# =====================================================================
# 4. Zero Division & Edge Case Handling
# =====================================================================
def test_zero_mad_handling():
    """Verify flat prices where MAD = 0 return 0.0 and do not crash."""
    flat_window = np.array([50000.0, 50000.0, 50000.0, 50000.0, 50000.0, 50000.0], dtype=np.float32)
    z = robust_zscore(50000.0, flat_window)
    assert z == 0.0


def test_zero_bollinger_bandwidth_handling():
    """Verify flat prices where std = 0 return 0.0."""
    flat_prices = np.full(30, 100.0, dtype=np.float32)
    bw = bollinger_bandwidth(flat_prices, period=20)
    assert bw == 0.0


def test_zero_vwap_volume_handling():
    """Verify zero volume does not raise ZeroDivisionError."""
    prices = np.linspace(100, 110, 20, dtype=np.float32)
    zero_volumes = np.zeros(20, dtype=np.float32)
    v = vwap(prices, zero_volumes)
    assert v == float(prices[-1])


def test_zero_loss_rsi_handling():
    """Verify monotonically increasing prices (zero losses) yield 100.0 without ZeroDivisionError."""
    rising_prices = np.linspace(100, 200, 30, dtype=np.float32)
    rsi_vals = rsi(rising_prices, period=14)
    assert not np.isnan(rsi_vals).any()
    assert rsi_vals[-1] == 100.0


def test_tcr_calculation_and_zero_division():
    """Verify Theta Coverage Ratio (TCR) handles zero drag and calculates correctly."""
    # 3% expected gain, 0.01% funding per 8h, 24h hold (3 periods = 0.03% drag)
    # TCR = 0.03 / 0.0003 = 100.0
    tcr = RiskManager.calculate_tcr(expected_gain_pct=0.03, funding_rate_8h_pct=0.0001, max_hold_h=24)
    assert tcr == 100.0

    # Zero carry drag should return 999.0 safe default, no crash
    zero_tcr = RiskManager.calculate_tcr(expected_gain_pct=0.03, funding_rate_8h_pct=0.0, max_hold_h=24)
    assert zero_tcr == 999.0


def test_invalid_payoff_ratio_kelly():
    """Verify non-positive payoff ratio is safely rejected without ZeroDivisionError."""
    config = RiskLimitsConfig(
        default_risk_pct=0.01,
        max_risk_pct=0.02,
        tax_drag_rate=0.312,
    )
    rm = RiskManager(config)
    res = rm.calculate_size(
        equity_inr=500_000.0,
        entry_px=50_000.0,
        sl_px=48_000.0,
        win_prob_cal=0.55,
        payoff_b=0.0,  # Zero payoff
    )
    assert res.approved is False
    assert res.rejection_reason == "INVALID_PAYOFF_RATIO"
