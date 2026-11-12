"""EDGE/INR Technical Indicators and Robust Statistics.

Blueprint §1.4, §2:
- Pure NumPy algorithms (zero pandas).
- Strictly closed-bar logic (no future lookahead).
- Robust median/MAD z-scores: z = (x - median) / (1.4826 * MAD), winsorized at +/-4.
- EMA, ATR, RVOL, RSI, MACD, BB Bandwidth, VWAP.
"""

from typing import Tuple
import numpy as np


def robust_zscore(x: float, window: np.ndarray, winsorize: float = 4.0) -> float:
    """Calculate robust z-score using median and MAD (Blueprint §2).

    z = (x - median) / (1.4826 * MAD), winsorized at +/- winsorize.
    Gaussian standard deviations are strictly prohibited.
    """
    if len(window) < 5:
        return 0.0
    med = float(np.median(window))
    mad = float(np.median(np.abs(window - med)))
    if mad < 1e-8:
        return 0.0
    z = (x - med) / (1.4826 * mad)
    return float(np.clip(z, -winsorize, winsorize))


def ema(prices: np.ndarray, period: int) -> np.ndarray:
    """Calculate Exponential Moving Average using closed bars."""
    n = len(prices)
    if n == 0:
        return np.empty(0, dtype=np.float32)
    alpha = 2.0 / (period + 1.0)
    out = np.empty(n, dtype=np.float32)
    out[0] = prices[0]
    for i in range(1, n):
        out[i] = alpha * prices[i] + (1.0 - alpha) * out[i - 1]
    return out


def atr(highs: np.ndarray, lows: np.ndarray, closes: np.ndarray, period: int = 14) -> np.ndarray:
    """Calculate Average True Range (Wilder's ATR)."""
    n = len(closes)
    if n < 2:
        return np.zeros(n, dtype=np.float32)

    tr = np.empty(n, dtype=np.float32)
    tr[0] = highs[0] - lows[0]
    for i in range(1, n):
        hl = highs[i] - lows[i]
        hpc = abs(highs[i] - closes[i - 1])
        lpc = abs(lows[i] - closes[i - 1])
        tr[i] = max(hl, hpc, lpc)

    out = np.empty(n, dtype=np.float32)
    out[0] = tr[0]
    alpha = 1.0 / period
    for i in range(1, n):
        out[i] = alpha * tr[i] + (1.0 - alpha) * out[i - 1]
    return out


def rvol(volumes: np.ndarray, period: int = 20) -> float:
    """Relative Volume (RVOL) = current volume / 20-bar rolling median volume."""
    if len(volumes) < period + 1:
        return 1.0
    history = volumes[-period - 1 : -1]  # Exclude current bar from denominator
    med_vol = float(np.median(history))
    if med_vol < 1e-6:
        return 1.0
    return float(volumes[-1] / med_vol)


def rsi(prices: np.ndarray, period: int = 14) -> np.ndarray:
    """Calculate Relative Strength Index (Wilder's smoothing)."""
    n = len(prices)
    if n <= period:
        return np.full(n, 50.0, dtype=np.float32)

    deltas = np.diff(prices)
    gains = np.where(deltas > 0, deltas, 0.0)
    losses = np.where(deltas < 0, -deltas, 0.0)

    out = np.empty(n, dtype=np.float32)
    out[:period] = 50.0

    avg_gain = float(np.mean(gains[:period]))
    avg_loss = float(np.mean(losses[:period]))

    for i in range(period, n):
        gain = gains[i - 1]
        loss = losses[i - 1]
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period

        if avg_loss == 0.0:
            out[i] = 100.0
        else:
            rs = avg_gain / avg_loss
            out[i] = 100.0 - (100.0 / (1.0 + rs))
    return out


def macd(
    prices: np.ndarray,
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Calculate MACD Line, Signal Line, and Histogram."""
    ema_fast = ema(prices, fast)
    ema_slow = ema(prices, slow)
    macd_line = ema_fast - ema_slow
    signal_line = ema(macd_line, signal)
    hist = macd_line - signal_line
    return macd_line, signal_line, hist


def bollinger_bandwidth(prices: np.ndarray, period: int = 20, num_std: float = 2.0) -> float:
    """Calculate Bollinger Bandwidth percentile = (Upper - Lower) / Middle."""
    if len(prices) < period:
        return 0.0
    window = prices[-period:]
    mean = float(np.mean(window))
    std = float(np.std(window))
    if mean < 1e-8:
        return 0.0
    bandwidth = (2.0 * num_std * std) / mean
    return bandwidth


def vwap(prices: np.ndarray, volumes: np.ndarray) -> float:
    """Calculate Volume-Weighted Average Price."""
    total_vol = float(np.sum(volumes))
    if total_vol < 1e-8:
        return float(prices[-1]) if len(prices) > 0 else 0.0
    return float(np.sum(prices * volumes) / total_vol)
