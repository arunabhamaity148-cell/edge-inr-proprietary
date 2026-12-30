"""Offline backtest for S7, S8, and S10. Not imported by any live service.

Round-trip cost is 0.22%. Historical Binance liquidations are not on data.binance.vision,
so S7 cannot be scored from free archives and this harness says so instead of inventing fills.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import math
import random
import zipfile
from pathlib import Path
from urllib.request import urlopen

RT_COST = 0.0022
VISION = "https://data.binance.vision/data/futures/um/monthly"


def bootstrap_ci(values: list[float], n: int = 1000, seed: int = 7) -> tuple[float, float]:
    if not values:
        return (float("nan"), float("nan"))
    rng = random.Random(seed)
    means = []
    for _ in range(n):
        sample = [values[rng.randrange(len(values))] for _ in values]
        means.append(sum(sample) / len(sample))
    means.sort()
    lo = means[int(0.025 * (n - 1))]
    hi = means[int(0.975 * (n - 1))]
    return lo, hi


def summarize(name: str, net_r: list[float]) -> dict[str, float | int | str]:
    if not net_r:
        return {"strategy": name, "trades": 0, "win_rate": 0.0, "avg_net_r": 0.0, "ci_lo": float("nan"), "ci_hi": float("nan")}
    wins = sum(1 for r in net_r if r > 0.0)
    lo, hi = bootstrap_ci(net_r)
    return {
        "strategy": name,
        "trades": len(net_r),
        "win_rate": wins / len(net_r),
        "avg_net_r": sum(net_r) / len(net_r),
        "ci_lo": lo,
        "ci_hi": hi,
    }


def _download_zip_csv(url: str) -> list[list[str]]:
    with urlopen(url, timeout=30) as resp:
        raw = resp.read()
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        name = zf.namelist()[0]
        text = zf.read(name).decode("utf-8")
    return list(csv.reader(io.StringIO(text)))


def load_klines(symbol: str, interval: str, month: str, cache: Path) -> list[dict[str, float]]:
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / f"{symbol}-{interval}-{month}.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    url = f"{VISION}/klines/{symbol}/{interval}/{symbol}-{interval}-{month}.zip"
    rows = _download_zip_csv(url)
    out = []
    for row in rows:
        if not row or not row[0].isdigit():
            continue
        out.append(
            {
                "ts": float(row[0]),
                "open": float(row[1]),
                "high": float(row[2]),
                "low": float(row[3]),
                "close": float(row[4]),
                "volume": float(row[5]),
            }
        )
    path.write_text(json.dumps(out), encoding="utf-8")
    return out


def load_funding(symbol: str, month: str, cache: Path) -> list[tuple[float, float]]:
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / f"{symbol}-funding-{month}.json"
    if path.exists():
        return [tuple(x) for x in json.loads(path.read_text(encoding="utf-8"))]
    url = f"{VISION}/fundingRate/{symbol}/{symbol}-fundingRate-{month}.zip"
    rows = _download_zip_csv(url)
    out: list[tuple[float, float]] = []
    for row in rows:
        if len(row) < 3 or not row[0].replace(".", "", 1).isdigit():
            # funding files sometimes start with calc_time, funding_interval, last_funding_rate
            try:
                ts = float(row[0])
                rate = float(row[2] if len(row) > 2 else row[1])
            except (TypeError, ValueError, IndexError):
                continue
        else:
            ts = float(row[0])
            rate = float(row[2] if len(row) > 2 else row[1])
        out.append((ts, rate))
    path.write_text(json.dumps(out), encoding="utf-8")
    return out


def _atr(bars: list[dict[str, float]], i: int, n: int = 14) -> float:
    if i < n:
        return 0.0
    trs = []
    for j in range(i - n + 1, i + 1):
        prev = bars[j - 1]["close"]
        trs.append(max(bars[j]["high"] - bars[j]["low"], abs(bars[j]["high"] - prev), abs(bars[j]["low"] - prev)))
    return sum(trs) / len(trs)


def backtest_s8(bars_1h: list[dict[str, float]], funding: list[tuple[float, float]]) -> list[float]:
    """Approximate S8 on Binance funding only. India venue funding is unavailable historically."""
    net: list[float] = []
    fund_i = 0
    for i in range(20, len(bars_1h) - 16):
        ts = bars_1h[i]["ts"]
        while fund_i + 1 < len(funding) and funding[fund_i + 1][0] <= ts:
            fund_i += 1
        if not funding:
            break
        rate = funding[fund_i][1]
        window = bars_1h[i - 5 : i + 1]
        atr = _atr(bars_1h, i)
        if atr <= 0.0:
            continue
        if rate >= 0.0005:
            stalled = window[-1]["high"] <= max(b["high"] for b in window[:-1])
            broke = window[-1]["close"] < min(b["low"] for b in window[-4:-1])
            if not (stalled and broke):
                continue
            entry = window[-1]["close"]
            sl = max(b["high"] for b in window) + 0.8 * atr
            direction = -1.0
        elif rate <= -0.0005:
            stalled = window[-1]["low"] >= min(b["low"] for b in window[:-1])
            broke = window[-1]["close"] > max(b["high"] for b in window[-4:-1])
            if not (stalled and broke):
                continue
            entry = window[-1]["close"]
            sl = min(b["low"] for b in window) - 0.8 * atr
            direction = 1.0
        else:
            continue
        risk = abs(entry - sl)
        if risk <= 0.0:
            continue
        exit_px = bars_1h[min(i + 16, len(bars_1h) - 1)]["close"]
        # Conservative path: stop if any later bar in the hold touches SL, else time exit.
        hit_sl = False
        for b in bars_1h[i + 1 : i + 17]:
            if direction < 0 and b["high"] >= sl:
                hit_sl = True
                break
            if direction > 0 and b["low"] <= sl:
                hit_sl = True
                break
        raw_r = -1.0 if hit_sl else direction * (exit_px - entry) / risk
        cost_r = (RT_COST * entry) / risk
        net.append(raw_r - cost_r)
    return net


def backtest_s10(bars_5m: list[dict[str, float]], event_ts_ms: list[float]) -> list[float]:
    net: list[float] = []
    for event_ts in event_ts_ms:
        # Find first bar at or after T+30m, evaluate through T+90m.
        start = None
        for i, bar in enumerate(bars_5m):
            if bar["ts"] >= event_ts + 30 * 60 * 1000:
                start = i
                break
        if start is None or start < 14 or start + 8 >= len(bars_5m):
            continue
        impulse = bars_5m[start : start + 6]
        atr = _atr(bars_5m, start)
        if atr <= 0.0:
            continue
        hi = max(b["high"] for b in impulse)
        lo = min(b["low"] for b in impulse)
        span = hi - lo
        if span < 1.5 * atr:
            continue
        close = impulse[-1]["close"]
        if close >= lo + 0.65 * span:
            direction = 1.0
            entry = close
            sl = min(lo, close - atr)
        elif close <= lo + 0.35 * span:
            direction = -1.0
            entry = close
            sl = max(hi, close + atr)
        else:
            continue
        risk = abs(entry - sl)
        if risk <= 0.0:
            continue
        exit_i = min(start + 6 + 72, len(bars_5m) - 1)  # about 6h of 5m bars
        hit_sl = False
        for b in bars_5m[start + 6 : exit_i + 1]:
            if direction > 0 and b["low"] <= sl:
                hit_sl = True
                break
            if direction < 0 and b["high"] >= sl:
                hit_sl = True
                break
        exit_px = bars_5m[exit_i]["close"]
        raw_r = -1.0 if hit_sl else direction * (exit_px - entry) / risk
        net.append(raw_r - (RT_COST * entry) / risk)
    return net


def main() -> None:
    parser = argparse.ArgumentParser(description="Offline S7/S8/S10 sample backtest")
    parser.add_argument("--symbol", default="BTCUSDT")
    parser.add_argument("--month", default="2024-01")
    parser.add_argument("--cache", default="/tmp/edge-backtest")
    args = parser.parse_args()
    cache = Path(args.cache)

    print("S7-CASCADE: historical forceOrder archives are not published on data.binance.vision.")
    print("S7 result: NOT BACKTESTED. Price-only flush is not a substitute for liquidation notional.")

    try:
        bars_1h = load_klines(args.symbol, "1h", args.month, cache)
        funding = load_funding(args.symbol, args.month, cache)
        s8 = summarize("S8-FUNDING-OI", backtest_s8(bars_1h, funding))
        print("S8 note: India CoinDCX/Delta funding and the settlement-window filter are not in this free sample.")
        print(json.dumps(s8))
    except Exception as exc:
        print(f"S8 sample failed: {type(exc).__name__}: {exc}")

    try:
        bars_5m = load_klines(args.symbol, "5m", args.month, cache)
        # January 2024 sample events are not assumed. Use no invented calendar rows.
        print("S10 note: pass real CPI/FOMC/NFP timestamps from config/macro_calendar.yaml for a scored run.")
        s10 = summarize("S10-MACRO-SESSION", backtest_s10(bars_5m, []))
        print(json.dumps(s10))
    except Exception as exc:
        print(f"S10 sample failed: {type(exc).__name__}: {exc}")


if __name__ == "__main__":
    main()
