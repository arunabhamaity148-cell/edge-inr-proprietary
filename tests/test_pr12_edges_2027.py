"""S7-S10 rules, fail-closed skips, and flags-off no-change."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import numpy as np

from edge.config import load_config
from edge.news.macro_calendar import MacroCalendar
from edge.strategies.s7_cascade import CascadeScanner
from edge.strategies.s8_funding_oi import FundingOiScanner
from edge.strategies.s9_inr_flow import InrFlowSnapshot, compute_metrics, long_hurdle_multiplier
from edge.strategies.s10_macro_session import MacroSessionScanner, session_blocks_breakout

IST = timezone(timedelta(hours=5, minutes=30))


def test_edges_2027_flags_default_false() -> None:
    cfg = load_config("config/edge.yaml")
    assert cfg.edges_2027.s7_cascade_enabled is False
    assert cfg.edges_2027.s8_funding_oi_enabled is False
    assert cfg.edges_2027.s9_inr_flow_enabled is False
    assert cfg.edges_2027.s10_macro_session_enabled is False


def test_flags_off_do_not_change_existing_strategy_ids() -> None:
    from edge.strategies import __all__ as exported

    assert "BasisSnapScanner" in exported
    cfg = load_config("config/edge.yaml")
    assert cfg.sniper_v13.send_t2_to_telegram is False
    assert cfg.edges_2027.s7_cascade_enabled is False


def _flat_bars(n: int, px: float = 100.0) -> tuple[np.ndarray, ...]:
    opens = np.full(n, px)
    highs = np.full(n, px + 0.2)
    lows = np.full(n, px - 0.2)
    closes = np.full(n, px)
    vols = np.full(n, 10.0)
    taker = np.full(n, 5.0)
    return opens, highs, lows, closes, vols, taker


def test_s7_fail_closed_without_liquidation_history() -> None:
    scanner = CascadeScanner()
    skips: list[str] = []
    bars = _flat_bars(40)
    out = scanner.on_bar_5m(
        pair="BTCUSDT",
        opens=bars[0],
        highs=bars[1],
        lows=bars[2],
        closes=bars[3],
        volumes=bars[4],
        taker_buy=bars[5],
        oi_hist=[],
        atr_15=1.0,
        now_ms=1_700_000_000_000,
        skip_cb=skips.append,
    )
    assert out is None
    assert "S7_SKIP_LIQ_HISTORY" in skips


def test_s7_emits_after_flush_and_exhaustion() -> None:
    scanner = CascadeScanner()
    key = "BTCUSDT"
    scanner._buckets[key] = __import__("collections").deque([1.0] * 120, maxlen=120)
    n = 40
    opens, highs, lows, closes, vols, taker = _flat_bars(n, 100.0)
    # Flush bar: large drop, long liquidation burst.
    opens[-1] = 100.0
    closes[-1] = 96.0
    lows[-1] = 95.5
    highs[-1] = 100.1
    scanner.record_liquidation(key, "sell", 96.0, 10.0)
    now = 1_700_000_000_000
    oi = [(now - 30 * 60 * 1000, 1000.0), (now, 960.0)]
    skips: list[str] = []
    first = scanner.on_bar_5m(
        pair=key,
        opens=opens,
        highs=highs,
        lows=lows,
        closes=closes,
        volumes=vols,
        taker_buy=taker,
        oi_hist=oi,
        atr_15=1.0,
        now_ms=now,
        skip_cb=skips.append,
    )
    assert first is None
    assert "S7_SKIP_WAIT_EXHAUSTION" in skips

    # Confirmation bar: no new low, small liquidation, taker sell ratio 0.50.
    opens2 = np.append(opens, 96.2)
    highs2 = np.append(highs, 96.6)
    lows2 = np.append(lows, 96.0)
    closes2 = np.append(closes, 96.4)
    vols2 = np.append(vols, 10.0)
    taker2 = np.append(taker, 5.0)
    scanner.record_liquidation(key, "sell", 96.4, 0.01)
    cand = scanner.on_bar_5m(
        pair=key,
        opens=opens2,
        highs=highs2,
        lows=lows2,
        closes=closes2,
        volumes=vols2,
        taker_buy=taker2,
        oi_hist=oi,
        atr_15=1.0,
        now_ms=now + 300_000,
        skip_cb=skips.append,
    )
    assert cand is not None
    assert cand.strat == "S7-CASCADE"
    assert cand.dir == "LONG"
    assert cand.sl < cand.entry_lo


def test_s8_fail_closed_without_india_funding() -> None:
    skips: list[str] = []
    now = int(datetime(2026, 12, 30, 13, 0, tzinfo=IST).timestamp() * 1000)
    highs = np.linspace(100, 110, 12)
    out = FundingOiScanner.evaluate(
        pair="BTCUSDT",
        highs_1h=highs,
        lows_1h=highs - 1,
        closes_1h=highs - 0.5,
        binance_funding=0.0006,
        coindcx_funding=None,
        delta_funding=None,
        oi_hist=[],
        atr_1h=1.0,
        atr_15=0.5,
        now_ms=now,
        skip_cb=skips.append,
    )
    assert out is None
    assert "S8_SKIP_MISSING_INDIA_FUNDING" in skips


def test_s8_short_on_crowded_long_stall() -> None:
    now = int(datetime(2026, 12, 30, 13, 0, tzinfo=IST).timestamp() * 1000)
    highs = np.array([100, 101, 102, 103, 104, 105, 106, 107, 108, 108.2, 108.1, 107.5], dtype=float)
    lows = highs - 1.5
    closes = highs - 0.4
    closes[-1] = lows[-4] - 0.2
    oi = [(now - 6 * 3600 * 1000, 1000.0), (now - 1000, 1050.0)]
    cand = FundingOiScanner.evaluate(
        pair="BTCUSDT",
        highs_1h=highs,
        lows_1h=lows,
        closes_1h=closes,
        binance_funding=0.0006,
        coindcx_funding=0.0005,
        delta_funding=0.00045,
        oi_hist=oi,
        atr_1h=1.0,
        atr_15=0.4,
        now_ms=now,
    )
    assert cand is not None
    assert cand.dir == "SHORT"
    assert cand.strat == "S8-FUNDING-OI"


def test_s9_is_filter_only_and_needs_real_inputs() -> None:
    assert compute_metrics(0.0, 93.0, 106.0, None) is None
    metrics = compute_metrics(98.0, 93.58, 106.0, 3.0)
    assert metrics is not None
    prem, roc, gap = metrics
    assert prem > 0.0
    assert gap > 0.0
    snap = InrFlowSnapshot(98.0, 93.58, 106.0, prem, 1.6, gap, 1, False)
    assert long_hurdle_multiplier(snap, 71.0) == 1.20
    assert long_hurdle_multiplier(None, 71.0) == 1.0


def test_s10_fail_closed_outside_reentry_and_session_block() -> None:
    scanner = MacroSessionScanner(MacroCalendar([], "test"))
    skips: list[str] = []
    n = 20
    arr = np.full(n, 100.0)
    out = scanner.evaluate(
        pair="BTCUSDT",
        highs_5m=arr + 1,
        lows_5m=arr - 1,
        closes_5m=arr,
        volumes_5m=np.full(n, 5.0),
        atr_1h=1.0,
        atr_15=0.5,
        now_ms=1_700_000_000_000,
        skip_cb=skips.append,
    )
    assert out is None
    assert "S10_SKIP_OUTSIDE_REENTRY" in skips
    saturday = int(datetime(2026, 12, 26, 12, 0, tzinfo=IST).timestamp() * 1000)
    assert session_blocks_breakout(saturday) is True


def test_s10_reentry_candidate() -> None:
    event = datetime(2027, 1, 13, 8, 30, tzinfo=timezone.utc).timestamp()
    cal = MacroCalendar([(event, "CPI", "A")], "test")
    scanner = MacroSessionScanner(cal)
    now_ms = int((event + 40 * 60) * 1000)
    n = 20
    closes = np.full(n, 100.0)
    highs = closes + 0.2
    lows = closes - 0.2
    # Last six bars form a >1.5 ATR impulse that holds the top and retests near the high.
    highs[-7:] = [100.4, 101.0, 101.6, 102.0, 102.2, 102.1, 101.6]
    lows[-7:] = [100.0, 100.3, 100.8, 101.2, 101.5, 101.6, 101.1]
    closes[-7:] = [100.3, 100.9, 101.5, 101.9, 102.0, 102.05, 101.25]
    cand = scanner.evaluate(
        pair="BTCUSDT",
        highs_5m=highs,
        lows_5m=lows,
        closes_5m=closes,
        volumes_5m=np.full(n, 8.0),
        atr_1h=1.0,
        atr_15=0.4,
        now_ms=now_ms,
    )
    assert cand is not None
    assert cand.strat == "S10-MACRO-SESSION"
    assert cand.dir == "LONG"
