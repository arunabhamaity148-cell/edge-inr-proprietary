"""EDGE/INR Technical Indicators and Robust Statistics.

Blueprint §1.4, §2:
- Pure NumPy algorithms (zero pandas).
- Strictly closed-bar logic (no future lookahead).
- Robust median/MAD z-scores: z = (x - median) / (1.4826 * MAD), winsorized at +/-4.
- EMA, ATR, RVOL, RSI, MACD, BB Bandwidth, VWAP.
"""


import math

import numpy as np


def robust_zscore(x: float, window: np.ndarray, winsorize: float = 4.0, eps: float = 1e-6) -> float:
    """Calculate robust z-score using median and MAD (Blueprint §2, P1-1).

    z = (x - median) / (1.4826 * max(MAD, eps)), winsorized at +/- winsorize.
    Gaussian standard deviations are strictly prohibited.
    """
    if len(window) < 5 or not math.isfinite(x) or not np.all(np.isfinite(window)):
        return 0.0
    med = float(np.median(window))
    mad = float(np.median(np.abs(window - med)))
    denom = 1.4826 * max(mad, eps)
    z = (x - med) / denom
    if not math.isfinite(z):
        return 0.0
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
    tail = volumes[-period - 1 :]
    if not np.all(np.isfinite(tail)) or float(tail[-1]) < 0.0:
        return 1.0
    history = tail[:-1]  # Exclude current bar from denominator
    med_vol = float(np.median(history))
    if not math.isfinite(med_vol) or med_vol < 1e-6:
        return 1.0
    res = float(tail[-1] / med_vol)
    return res if math.isfinite(res) else 1.0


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

    if avg_loss == 0.0:
        out[period] = 100.0 if avg_gain > 0.0 else 50.0
    else:
        rs = avg_gain / avg_loss
        out[period] = 100.0 - (100.0 / (1.0 + rs))

    for i in range(period + 1, n):
        gain = gains[i - 1]
        loss = losses[i - 1]
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period

        if avg_loss == 0.0:
            out[i] = 100.0 if avg_gain > 0.0 else 50.0
        else:
            rs = avg_gain / avg_loss
            out[i] = 100.0 - (100.0 / (1.0 + rs))
    return out


def macd(
    prices: np.ndarray,
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Calculate MACD Line, Signal Line, and Histogram."""
    ema_fast = ema(prices, fast)
    ema_slow = ema(prices, slow)
    macd_line = ema_fast - ema_slow
    signal_line = ema(macd_line, signal)
    hist = macd_line - signal_line
    return macd_line, signal_line, hist


def bollinger_bandwidth(prices: np.ndarray, period: int = 20, num_std: float = 2.0) -> float:
    """Calculate Bollinger Bandwidth = (Upper - Lower) / Middle."""
    if len(prices) < period:
        return 0.0
    window = prices[-period:]
    if not np.all(np.isfinite(window)):
        return 0.0
    mean = float(np.mean(window))
    std = float(np.std(window))
    if not math.isfinite(mean) or not math.isfinite(std) or mean < 1e-8:
        return 0.0
    bandwidth = (2.0 * num_std * std) / mean
    return bandwidth if math.isfinite(bandwidth) else 0.0


def bollinger_bandwidth_percentile(
    prices: np.ndarray,
    lookback: int = 200,
    period: int = 20,
    num_std: float = 2.0,
) -> float:
    """Calculate percentile rank of current Bollinger Bandwidth over historical lookback (Blueprint §2, P2-05).

    Returns a percentile in [0.0, 1.0]. Low values (<0.25) indicate extreme compression.
    """
    n = len(prices)
    if n < period + 1:
        return 0.5
    start_idx = max(0, n - lookback)
    if not np.all(np.isfinite(prices[start_idx:])):
        return 0.5
    history_bws = []
    for i in range(start_idx + period, n + 1):
        window = prices[i - period : i]
        mean = float(np.mean(window))
        std = float(np.std(window))
        bw = (2.0 * num_std * std) / mean if mean > 1e-8 else 0.0
        history_bws.append(bw)
    if not history_bws:
        return 0.5
    current_bw = history_bws[-1]
    percentile = float(np.mean(np.array(history_bws) <= current_bw))
    if not math.isfinite(percentile):
        return 0.5
    return float(np.clip(percentile, 0.0, 1.0))


def realized_volatility(closes: np.ndarray, window: int = 5) -> float:
    """Calculate return-based realized volatility using standard deviation of log returns.

    Blueprint §2, R34, P2-13:
    Replaces price-level dispersion with true log-return volatility:
    r_t = ln(p_t / p_{t-1}).
    """
    if len(closes) < 2:
        return 0.001
    subset = closes[-window - 1 :] if len(closes) >= window + 1 else closes
    if len(subset) < 2 or not np.all(np.isfinite(subset)):
        return 0.001
    safe_closes = np.maximum(1e-8, subset)
    log_rets = np.diff(np.log(safe_closes))
    vol = float(np.std(log_rets))
    if not math.isfinite(vol):
        return 0.001
    return max(1e-6, vol)


def vwap(prices: np.ndarray, volumes: np.ndarray) -> float:
    """Calculate Volume-Weighted Average Price."""
    if len(prices) == 0 or len(volumes) == 0 or not np.all(np.isfinite(prices)) or not np.all(np.isfinite(volumes)):
        last_px = float(prices[-1]) if len(prices) > 0 else 0.0
        return last_px if math.isfinite(last_px) else 0.0
    total_vol = float(np.sum(volumes))
    if not math.isfinite(total_vol) or total_vol < 1e-8:
        return float(prices[-1]) if len(prices) > 0 else 0.0
    res = float(np.sum(prices * volumes) / total_vol)
    return res if math.isfinite(res) else 0.0
