"""PR17: swing formulas, real 1h entry path, V2 isolation, flags-off."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock

import numpy as np
import pytest

from edge.bus.schemas import Bar, encode
from edge.config import load_config
from edge.strategies.swing_math import (
    compute_atr,
    ctrend_score,
    e1_signal,
    resample_ohlcv,
    sma,
    v2_blocks,
    v4_weekend,
)
from edge.strategist.main import StrategistService, _norm_sym

ROOT = Path(__file__).resolve().parents[1]


def _ref_atr(h, l, c, period=14):
    n = len(c)
    tr = np.empty(n)
    tr[0] = h[0] - l[0]
    for i in range(1, n):
        tr[i] = max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1]))
    atr = np.full(n, np.nan)
    atr[period - 1] = tr[:period].mean()
    for i in range(period, n):
        atr[i] = (atr[i - 1] * (period - 1) + tr[i]) / period
    return atr


def test_formulas_match_backtest_reference() -> None:
    rng = np.random.default_rng(7)
    close = 100 + np.cumsum(rng.normal(0, 0.4, 80))
    high = close + 0.6
    low = close - 0.6
    assert np.allclose(compute_atr(high, low, close, 14), _ref_atr(high, low, close, 14), equal_nan=True)
    assert np.allclose(sma(close, 20)[19:], np.convolve(close, np.ones(20) / 20, mode="valid"))
    score = ctrend_score(close)
    s7, s21, s50 = close[-7:].mean(), close[-21:].mean(), close[-50:].mean()
    rets = np.diff(close[-21:]) / close[-21:-1]
    expect = (((close[-1] / s7) + (close[-1] / s21) + (close[-1] / s50) - 3.0) / 3.0) / np.std(rets[-20:], ddof=1)
    assert score == pytest.approx(float(expect))

    # Complete 6h bucket from six 1h bars.
    open_ts = np.array([i * 3600_000 for i in range(6)], dtype=np.int64)
    frame = resample_ohlcv(open_ts, close[:6], high[:6], low[:6], close[:6], np.ones(6), 6, 0)
    assert len(frame["c"]) == 1
    assert frame["h"][0] == pytest.approx(float(high[:6].max()))
    assert frame["c"][0] == pytest.approx(float(close[5]))


def test_e1_long_and_weekend_and_v2_floor() -> None:
    n = 220
    highs = np.full(n, 101.0)
    lows = np.full(n, 99.0)
    closes = np.full(n, 100.0)
    closes[-1] = 110.0
    highs[-1] = 110.5
    # 06:00 UTC close
    close_ts = int(datetime(2026, 12, 30, 6, 0, tzinfo=timezone.utc).timestamp() * 1000) - 1
    setup = e1_signal(
        highs=highs,
        lows=lows,
        closes=closes,
        atr=2.0,
        sma200=100.0,
        btc_close=110.0,
        btc_sma50=100.0,
        funding=0.0,
        close_ts_ms=close_ts,
    )
    assert setup is not None and setup["dir"] == "LONG"
    assert setup["sl_pct"] == pytest.approx(max(0.03, min(0.08, 2.5 * 2.0 / 110.0)))
    assert v2_blocks(0.02) is True
    assert v2_blocks(0.03) is False
    fri = int(datetime(2026, 12, 25, 21, 0, tzinfo=timezone.utc).timestamp() * 1000)
    assert v4_weekend(fri) is True
    mon = int(datetime(2026, 12, 28, 12, 0, tzinfo=timezone.utc).timestamp() * 1000)
    assert v4_weekend(mon) is False


def test_missing_swing_sections_default_false(tmp_path: Path) -> None:
    text = (ROOT / "config/edge.yaml").read_text(encoding="utf-8")
    cut = text.split("edges_swing_2027:")[0]
    path = tmp_path / "edge.yaml"
    path.write_text(cut, encoding="utf-8")
    cfg = load_config(path)
    assert cfg.edges_swing_2027.e1_donchian_6h_enabled is False
    assert cfg.edges_swing_2027.e2_ctrend_1d_enabled is False
    assert cfg.vetoes_swing_2027.v2_swing_min_sl_floor is False
    assert cfg.execution_card_2027.x4_order_type_hint_enabled is False
    assert cfg.edges_2027.s7_cascade_enabled is True
    assert cfg.sniper_v13.max_daily_signals == 3
    assert cfg.sniper_v13.fire_t1_min_score == 85.0


def _svc(**swing) -> StrategistService:
    cfg = load_config("config/edge.yaml")
    off = {
        "e1_donchian_6h_enabled": False,
        "e2_ctrend_1d_enabled": False,
    }
    off.update(swing)
    cfg = replace(cfg, edges_swing_2027=replace(cfg.edges_swing_2027, **off))
    svc = StrategistService(AsyncMock(), cfg)
    svc.paused = False
    svc._bootstrapping = False
    return svc


def _hour_bar(symbol: str, open_ts: int, close: float = 100.0) -> Bar:
    return Bar(
        venue="binance",
        symbol=symbol,
        timeframe="1h",
        open_ts=open_ts,
        close_ts=open_ts + 3600_000 - 1,
        open=close,
        high=close + 0.4,
        low=close - 0.4,
        close=close,
        volume=10.0,
        is_closed=True,
    )


@pytest.mark.asyncio
async def test_flags_off_1h_bar_records_no_swing() -> None:
    svc = _svc()
    open_ts = int(datetime(2026, 12, 30, 5, 0, tzinfo=timezone.utc).timestamp() * 1000)
    await svc.on_bar_msg(encode(_hour_bar("BTCUSDT", open_ts)))
    stages = [stage for (_d, strat, stage) in svc.kill_funnel.snapshot() if strat.startswith(("E1", "E2"))]
    assert stages == []
    assert svc._swing._rings == {}


@pytest.mark.asyncio
async def test_real_path_e1_and_e2_evaluate_when_flags_on() -> None:
    svc = _svc(e1_donchian_6h_enabled=True, e2_ctrend_1d_enabled=True)
    # 05:00-06:00 bar closes at 06:00 UTC, an E1 evaluation hour.
    e1_open = int(datetime(2026, 12, 30, 5, 0, tzinfo=timezone.utc).timestamp() * 1000)
    await svc.on_bar_msg(encode(_hour_bar("BTCUSDT", e1_open)))
    e1 = [stage for (_d, strat, stage) in svc.kill_funnel.snapshot() if strat == "E1-DONCHIAN"]
    assert e1, "E1 must evaluate from on_bar_msg, not only from a direct scanner call"
    assert _norm_sym("BTCUSDT", venue="binance") in svc._swing._rings

    # 07:00-08:00 bar closes at 08:00 UTC, the E2 daily slot.
    e2_open = int(datetime(2026, 12, 30, 7, 0, tzinfo=timezone.utc).timestamp() * 1000)
    await svc.on_bar_msg(encode(_hour_bar("BTCUSDT", e2_open)))
    e2 = [stage for (_d, strat, stage) in svc.kill_funnel.snapshot() if strat == "E2-CTREND"]
    assert e2, "E2 must evaluate once the BTC 08:00 UTC bar arrives"


@pytest.mark.asyncio
async def test_v2_never_touches_existing_strategies() -> None:
    cfg = load_config("config/edge.yaml")
    cfg = replace(cfg, vetoes_swing_2027=replace(cfg.vetoes_swing_2027, v2_swing_min_sl_floor=True))
    svc = StrategistService(AsyncMock(), cfg)
    svc.paused = False
    svc._bootstrapping = False
    open_ts = int(datetime(2026, 12, 30, 5, 0, tzinfo=timezone.utc).timestamp() * 1000)
    await svc.on_bar_msg(encode(_hour_bar("BTCUSDT", open_ts)))
    v2 = [stage for (_d, _strat, stage) in svc.kill_funnel.snapshot() if stage.startswith("V2_")]
    assert v2 == []
    source = (ROOT / "edge/strategist/swing_runtime.py").read_text(encoding="utf-8")
    assert "V2_SKIP_SL_FLOOR" in source
    main = (ROOT / "edge/strategist/main.py").read_text(encoding="utf-8")
    assert "v2_swing_min_sl_floor" not in main
