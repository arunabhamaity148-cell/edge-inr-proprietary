"""E1/E2 swing formulas. Match run_gemini_backtests.py. Thresholds are UNCALIBRATED."""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

import numpy as np

# UNCALIBRATED
E1_DONCHIAN_LONG = 80
E1_DONCHIAN_SHORT = 120
E1_SMA_6H = 200
E1_ATR_SL_MULT = 2.5
E1_SL_FLOOR = 0.030
E1_SL_CAP = 0.080
E1_ATR_PCT_MIN = 0.015
E1_TRAIL_ATR_MULT = 3.0
E1_TRAIL_MIN_R = 0.25
E1_SHORT_FUNDING_MIN = -0.0001
E1_MAX_HOLD_LONG_H = 336
E1_MAX_HOLD_SHORT_H = 240
E2_CTREND_MIN = 0.50
E2_ATR_SL_MULT = 2.2
E2_SL_FLOOR = 0.040
E2_SL_CAP = 0.090
E2_TRAIL_ATR_MULT = 2.5
E2_MAX_HOLD_H = 336
V2_MIN_SL_PCT = 0.0275
V7_FUNDING_ABS = 0.0002
V7_CARRY_ANN = 0.30


def bar_close_boundary_ms(close_ts: int) -> int:
    """Binance close_ts is the last millisecond of the bar. Round up to the boundary."""
    ts = int(close_ts)
    if ts % 1000 == 999:
        return ts + 1
    return ts


def resample_ohlcv(
    open_ts: np.ndarray,
    opens: np.ndarray,
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    volumes: np.ndarray,
    hours: int,
    offset_h: int = 0,
) -> dict[str, np.ndarray]:
    """Aggregate complete 1h buckets. Incomplete buckets are dropped."""
    step_ms = int(hours) * 3600 * 1000
    off_ms = int(offset_h) * 3600 * 1000
    if len(open_ts) == 0:
        empty = np.array([], dtype=np.float64)
        return {
            "ts": np.array([], dtype=np.int64),
            "close_ts": np.array([], dtype=np.int64),
            "o": empty,
            "h": empty,
            "l": empty,
            "c": empty,
            "v": empty,
        }
    buckets = ((open_ts.astype(np.int64) - off_ms) // step_ms) * step_ms + off_ms
    uniq, idx_start, counts = np.unique(buckets, return_index=True, return_counts=True)
    mask = counts == hours
    uniq = uniq[mask]
    idx_start = idx_start[mask]
    n = len(uniq)
    out_o = np.empty(n, dtype=np.float64)
    out_h = np.empty(n, dtype=np.float64)
    out_l = np.empty(n, dtype=np.float64)
    out_c = np.empty(n, dtype=np.float64)
    out_v = np.empty(n, dtype=np.float64)
    for i in range(n):
        s = int(idx_start[i])
        e = s + hours
        out_o[i] = float(opens[s])
        out_h[i] = float(np.max(highs[s:e]))
        out_l[i] = float(np.min(lows[s:e]))
        out_c[i] = float(closes[e - 1])
        out_v[i] = float(np.sum(volumes[s:e]))
    return {
        "ts": uniq.astype(np.int64),
        "close_ts": uniq.astype(np.int64) + step_ms,
        "o": out_o,
        "h": out_h,
        "l": out_l,
        "c": out_c,
        "v": out_v,
    }


def compute_atr(highs: np.ndarray, lows: np.ndarray, closes: np.ndarray, period: int = 14) -> np.ndarray:
    n = len(closes)
    tr = np.empty(n, dtype=np.float64)
    if n == 0:
        return tr
    tr[0] = float(highs[0] - lows[0])
    for i in range(1, n):
        tr[i] = max(
            float(highs[i] - lows[i]),
            abs(float(highs[i] - closes[i - 1])),
            abs(float(lows[i] - closes[i - 1])),
        )
    atr = np.full(n, np.nan, dtype=np.float64)
    if n >= period:
        atr[period - 1] = float(tr[:period].mean())
        for i in range(period, n):
            atr[i] = (atr[i - 1] * (period - 1) + tr[i]) / period
    return atr


def sma(arr: np.ndarray, window: int) -> np.ndarray:
    out = np.full(len(arr), np.nan, dtype=np.float64)
    if len(arr) >= window:
        cs = np.cumsum(np.insert(arr.astype(np.float64), 0, 0.0))
        out[window - 1 :] = (cs[window:] - cs[:-window]) / window
    return out


def ctrend_score(closes: np.ndarray) -> float:
    """CTREND = ((P/SMA7 + P/SMA21 + P/SMA50 - 3) / 3) / std20d. NaN if not ready."""
    if len(closes) < 51:
        return float("nan")
    px = float(closes[-1])
    s7 = float(np.mean(closes[-7:]))
    s21 = float(np.mean(closes[-21:]))
    s50 = float(np.mean(closes[-50:]))
    if min(s7, s21, s50) <= 0.0:
        return float("nan")
    rets = np.diff(closes[-21:]) / closes[-21:-1]
    if len(rets) < 20:
        return float("nan")
    vol = float(np.std(rets[-20:], ddof=1))
    if not math.isfinite(vol) or vol <= 0.0:
        return float("nan")
    raw = ((px / s7) + (px / s21) + (px / s50) - 3.0) / 3.0
    return raw / vol


def e1_signal(
    *,
    highs: np.ndarray,
    lows: np.ndarray,
    closes: np.ndarray,
    atr: float,
    sma200: float,
    btc_close: float,
    btc_sma50: float,
    funding: float,
    close_ts_ms: int,
) -> dict[str, Any] | None:
    """Return an E1 setup or None. Donchian windows exclude the signal bar."""
    if len(closes) < E1_SMA_6H or len(highs) < E1_DONCHIAN_LONG + 1 or len(lows) < E1_DONCHIAN_SHORT + 1:
        return None
    hour = datetime.fromtimestamp(bar_close_boundary_ms(close_ts_ms) / 1000.0, tz=timezone.utc).hour
    if hour not in (6, 12, 18):
        return None
    close = float(closes[-1])
    if close <= 0.0 or not math.isfinite(atr) or atr <= 0.0 or not math.isfinite(sma200):
        return None
    if (atr / close) < E1_ATR_PCT_MIN:
        return None
    if not math.isfinite(btc_sma50) or btc_sma50 <= 0.0:
        return None
    sl_pct = max(E1_SL_FLOOR, min(E1_SL_CAP, (E1_ATR_SL_MULT * atr) / close))
    btc_bull = btc_close > btc_sma50
    hi20 = float(np.max(highs[-(E1_DONCHIAN_LONG + 1) : -1]))
    lo30 = float(np.min(lows[-(E1_DONCHIAN_SHORT + 1) : -1]))
    side = ""
    if btc_bull and close > hi20 and close > sma200:
        side = "LONG"
    elif (not btc_bull) and close < lo30 and funding >= E1_SHORT_FUNDING_MIN:
        side = "SHORT"
    if not side:
        return None
    risk = close * sl_pct
    sl = close - risk if side == "LONG" else close + risk
    return {
        "dir": side,
        "entry": close,
        "sl": sl,
        "sl_pct": sl_pct,
        "atr": atr,
        "max_hold_h": E1_MAX_HOLD_LONG_H if side == "LONG" else E1_MAX_HOLD_SHORT_H,
    }


def e2_rank(scores: dict[str, float]) -> list[tuple[str, float]]:
    ready = [(sym, sc) for sym, sc in scores.items() if math.isfinite(sc)]
    ready.sort(key=lambda item: item[1], reverse=True)
    return ready


def v2_blocks(sl_pct: float) -> bool:
    return (not math.isfinite(sl_pct)) or sl_pct < V2_MIN_SL_PCT


def v4_weekend(ts_ms: int) -> bool:
    dt = datetime.fromtimestamp(bar_close_boundary_ms(ts_ms) / 1000.0, tz=timezone.utc)
    wd, hr = dt.weekday(), dt.hour
    return bool((wd == 4 and hr >= 21) or wd == 5 or (wd == 6 and hr < 20))


def v7_funding_blocks(side: int, rate: float, interval_h: float, ts_ms: int, max_hold_h: int) -> bool:
    if not math.isfinite(rate) or interval_h <= 0.0:
        return True
    ann = rate * (24.0 / interval_h) * 365.0
    dt = datetime.fromtimestamp(bar_close_boundary_ms(ts_ms) / 1000.0, tz=timezone.utc)
    sec_in_iv = (dt.hour * 3600 + dt.minute * 60 + dt.second) % int(interval_h * 3600)
    mins_since = sec_in_iv / 60.0
    mins_to = (interval_h * 3600 - sec_in_iv) / 60.0
    near_settle = (mins_to <= 15.0 or mins_since <= 10.0) and abs(rate) > V7_FUNDING_ABS
    excessive = max_hold_h >= 48 and (side * ann > V7_CARRY_ANN)
    return bool(near_settle or excessive)


def trail_stop(
    *,
    side: int,
    peak_close: float,
    atr: float,
    mult: float,
    current_sl: float,
    risk_px: float,
) -> float | None:
    """Return a new SL only when it improves by at least 0.25R."""
    if risk_px <= 0.0 or not math.isfinite(atr) or atr <= 0.0:
        return None
    if side == 1:
        cand = peak_close - mult * atr
        if cand - current_sl >= E1_TRAIL_MIN_R * risk_px:
            return cand
    else:
        cand = peak_close + mult * atr
        if current_sl - cand >= E1_TRAIL_MIN_R * risk_px:
            return cand
    return None


def x3_tight_sl(side: int, entry: float, risk_px: float, current_sl: float) -> float | None:
    tight = entry - side * 0.50 * risk_px
    if side == 1 and tight > current_sl:
        return tight
    if side == -1 and tight < current_sl:
        return tight
    return None
