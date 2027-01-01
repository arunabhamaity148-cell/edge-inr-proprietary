"""PR20: strategist warm-start parsers, taker rebuild, and S7 persistence."""

from __future__ import annotations

import json
from collections import deque
from pathlib import Path

import pytest

from edge.bus.schemas import Bar
from edge.config import load_config
from edge.strategist.warmstart import (
    basis_from_mark_index,
    kline_weight,
    load_s7_state,
    parse_funding_rates,
    parse_oi_hist,
    parse_premium_index,
    rebuild_taker_5m,
    save_s7_state,
    warmstart_request_weight,
)


def _bar(close_ts: int, taker: float, volume: float) -> Bar:
    return Bar(
        venue="binance",
        symbol="BTCUSDT",
        timeframe="5m",
        open_ts=close_ts - 299_999,
        close_ts=close_ts,
        open=100.0,
        high=101.0,
        low=99.0,
        close=100.5,
        volume=volume,
        taker_buy_vol=taker,
        is_closed=True,
    )


def test_warmstart_flag_defaults_on_and_existing_flags_unchanged() -> None:
    cfg = load_config("config/edge.yaml")
    assert cfg.warmstart_enabled is True
    assert cfg.edges_2027.s7_cascade_enabled is True
    assert cfg.vetoes_swing_2027.v7_funding_carry_gate is True
    assert cfg.sniper_v13.max_daily_signals == 3
    assert cfg.veto.budget_q_min == 62.0


def test_taker_rebuild_uses_kline_taker_buy_and_keeps_last_500() -> None:
    bars = [_bar(1_000_000 + i * 300_000, taker=float(i), volume=float(i + 10)) for i in range(520)]
    buf = rebuild_taker_5m(bars)
    assert len(buf) == 500
    assert buf[0] == (20.0, 30.0)
    assert buf[-1] == (519.0, 529.0)


def test_funding_oi_and_premium_parsers() -> None:
    rates = parse_funding_rates(
        [
            {"symbol": "BTCUSDT", "fundingRate": "0.0001", "fundingTime": 20},
            {"symbol": "BTCUSDT", "fundingRate": "-0.0002", "fundingTime": 10},
            {"symbol": "BTCUSDT", "fundingRate": "bad", "fundingTime": 30},
        ]
    )
    assert rates == [-0.0002, 0.0001]

    premium = parse_premium_index(
        [
            {
                "symbol": "BTCUSDT",
                "lastFundingRate": "0.00010000",
                "nextFundingTime": 1_700_000_000_000,
                "markPrice": "100.10",
                "indexPrice": "100.00",
            }
        ]
    )
    assert premium["BTCUSDT"]["funding_rate"] == 0.0001
    assert premium["BTCUSDT"]["next_funding_ts"] == 1_700_000_000_000
    assert premium["BTCUSDT"]["basis_bps"] == pytest.approx(10.0)

    oi = parse_oi_hist(
        [
            {"timestamp": 2000, "sumOpenInterest": "11.5"},
            {"timestamp": 1000, "sumOpenInterest": "10.0"},
            {"timestamp": 3000, "sumOpenInterest": "nope"},
        ]
    )
    assert oi == [(1000.0, 10.0), (2000.0, 11.5)]


def test_basis_aligns_mark_and_index_closes() -> None:
    mark = [[1000, "0", "0", "0", "101.0"], [2000, "0", "0", "0", "102.0"]]
    index = [[1000, "0", "0", "0", "100.0"], [3000, "0", "0", "0", "100.0"]]
    basis = basis_from_mark_index(mark, index)
    assert basis == [100.0]


def test_s7_persistence_roundtrip_and_gap_fill(tmp_path: Path) -> None:
    path = tmp_path / "state" / "s7_cascade.json"
    buckets = {"BTCUSDT": deque([1.0, 2.0, 3.0], maxlen=120)}
    save_s7_state(path, buckets, last_liq_ts=1_700_000_000.0, now_ms=1_700_000_000_000)
    loaded, last_liq, gap_s, status = load_s7_state(path, now_ms=1_700_000_000_000 + 12 * 60 * 1000)
    assert status == "restored"
    assert last_liq == 1_700_000_000.0
    assert gap_s == 12 * 60
    assert loaded["BTCUSDT"] == [1.0, 2.0, 3.0, 0.0, 0.0]


def test_s7_stale_and_corrupt_files_start_cold(tmp_path: Path) -> None:
    stale = tmp_path / "stale.json"
    save_s7_state(stale, {"BTCUSDT": deque([4.0], maxlen=120)}, last_liq_ts=10.0, now_ms=1_000_000)
    _buckets, _liq, gap_s, status = load_s7_state(stale, now_ms=1_000_000 + 31 * 60 * 1000)
    assert status == "stale"
    assert gap_s == 31 * 60

    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not-json", encoding="utf-8")
    buckets, last_liq, _gap, status = load_s7_state(corrupt, now_ms=2_000_000)
    assert status == "corrupt"
    assert buckets == {}
    assert last_liq == 0.0

    bad_shape = tmp_path / "shape.json"
    bad_shape.write_text(json.dumps({"saved_at_ms": 2_000_000, "buckets": ["nope"]}), encoding="utf-8")
    _b, _l, _g, status = load_s7_state(bad_shape, now_ms=2_000_000)
    assert status == "corrupt"


def test_warmstart_weight_stays_under_binance_budget() -> None:
    assert kline_weight(501) == 5
    weight = warmstart_request_weight(15, swing_1h=True)
    assert weight == 475
    assert weight < 2400
