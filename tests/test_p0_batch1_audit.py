"""Batch 1 P0 Regression Tests: P0-1 (venue/state isolation), P0-2 (OOM exit), P0-5 (NATS/tunnel load)."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from edge.bus.schemas import Bar, FeatureEvent
from edge.common.logger import MemoryBreaker
from edge.config import load_config
from edge.health.watchdog import Watchdog
from edge.strategies.s5_vwap import S5VWAPScanner
from edge.strategies.s6_orb import S6ORBScanner
from edge.strategist.main import StrategistService


def _make_bar(
    *,
    venue: str,
    symbol: str,
    open_ts: int,
    close_ts: int,
    high: float,
    low: float,
    close: float,
    volume: float = 100.0,
    taker_buy_vol: float = 50.0,
    is_closed: bool = True,
) -> Bar:
    return Bar(
        venue=venue,
        symbol=symbol,
        timeframe="15m",
        open_ts=open_ts,
        close_ts=close_ts,
        open=(high + low) / 2.0,
        high=high,
        low=low,
        close=close,
        volume=volume,
        is_closed=is_closed,
        taker_buy_vol=taker_buy_vol,
    )


def test_p0_1_s5_vwap_venue_isolation_and_duplicate_bar_idempotency():
    """S5VWAPScanner isolates state by (venue, norm_key) and ignores duplicate/older bars."""
    scanner = S5VWAPScanner()
    base_ms = 1763596800000  # 2025-11-20 00:00:00 UTC

    # Feed 9 Binance bars for DOGEUSDT; coinDCX BTC/DOGE must stay completely separate
    for i in range(9):
        b_bin = _make_bar(
            venue="binance",
            symbol="DOGEUSDT",
            open_ts=base_ms + i * 900_000,
            close_ts=base_ms + (i + 1) * 900_000 - 1,
            high=0.205,
            low=0.195,
            close=0.200,
        )
        scanner.on_bar_15m(pair="DOGE/USDT:USDT", bar=b_bin, adx_1h=15.0, atr_15=0.005)

    # Duplicate bar with same close_ts must not advance bar_count
    dup_bin = _make_bar(
        venue="binance",
        symbol="DOGEUSDT",
        open_ts=base_ms + 8 * 900_000,
        close_ts=base_ms + 9 * 900_000 - 1,
        high=0.205,
        low=0.195,
        close=0.200,
    )
    scanner.on_bar_15m(pair="DOGE/USDT:USDT", bar=dup_bin, adx_1h=15.0, atr_15=0.005)

    # CoinDCX bar on same symbol gets its own state bucket
    b_dcx = _make_bar(
        venue="coindcx",
        symbol="DOGEUSDT",
        open_ts=base_ms,
        close_ts=base_ms + 900_000 - 1,
        high=0.30,
        low=0.28,
        close=0.29,
    )
    scanner.on_bar_15m(pair="DOGE/USDT:USDT", bar=b_dcx, adx_1h=15.0, atr_15=0.01)

    st_bin = scanner._get_state("DOGEUSDT_USDT", venue="binance")
    st_dcx = scanner._get_state("DOGEUSDT_USDT", venue="coindcx")
    assert st_bin.bar_count == 9
    assert st_dcx.bar_count == 1
    assert st_bin.prev_close == pytest.approx(0.200)
    assert st_dcx.prev_close == pytest.approx(0.29)


def test_p0_1_s6_orb_venue_isolation_and_duplicate_bar_idempotency():
    """S6ORBScanner isolates (venue, norm_key, session) and ignores duplicate timestamps."""
    scanner = S6ORBScanner()
    london_open = 1763622000000  # 2025-11-20 07:00:00 UTC (v1.1 London open)

    b1 = _make_bar(
        venue="binance",
        symbol="DOGEUSDT",
        open_ts=london_open,
        close_ts=london_open + 900_000 - 1,
        high=0.21,
        low=0.19,
        close=0.20,
        taker_buy_vol=70.0,
    )
    scanner.on_bar_15m(pair="DOGE/USDT:USDT", bar=b1, atr_15=0.02, slope_4h=0.01)
    # Replay same bar -> ignored
    scanner.on_bar_15m(pair="DOGE/USDT:USDT", bar=b1, atr_15=0.02, slope_4h=0.01)

    b_dcx = _make_bar(
        venue="coindcx",
        symbol="DOGEUSDT",
        open_ts=london_open,
        close_ts=london_open + 900_000 - 1,
        high=0.30,
        low=0.25,
        close=0.28,
        taker_buy_vol=70.0,
    )
    scanner.on_bar_15m(pair="DOGE/USDT:USDT", bar=b_dcx, atr_15=0.02, slope_4h=0.01)

    st_bin = scanner._get_state("DOGEUSDT_USDT", "LONDON", venue="binance")
    st_dcx = scanner._get_state("DOGEUSDT_USDT", "LONDON", venue="coindcx")
    assert st_bin.or_bars == 1
    assert st_dcx.or_bars == 1
    assert st_bin.or_high == pytest.approx(0.21)
    assert st_dcx.or_high == pytest.approx(0.30)


@pytest.mark.asyncio
async def test_p0_1_strategist_s2_to_s6_aligned_with_binance_venue(monkeypatch):
    """Strategist evaluates S2-S6 only on Binance 15m bars and propagates venue='binance'."""
    cfg = load_config("config/edge.yaml")
    bus = SimpleNamespace(publish=AsyncMock())
    svc = StrategistService(config=cfg, bus=bus)
    svc.paused = False

    monkeypatch.setattr(svc, "_process_and_publish_candidate", AsyncMock())

    # Seed valid 4H feature & ring for DOGE (not a CoinDCX pair)
    doge_4h = FeatureEvent(
        venue="binance",
        symbol="DOGEUSDT",
        timeframe="4h",
        ts=1_763_625_600_000,
        close=0.20,
        atr_14=0.01,
        rvol_20=1.2,
        rsi_14=55.0,
        ema_50=0.19,
        ema_200=0.18,
        trend_state="TREND_UP",
        vol_state="VOL_MED",
    )
    svc._latest_features[("binance", "doge_usdt", "4h")] = (1e12, doge_4h)

    from edge.bus.schemas import Candidate, SubScores

    fake_cand = Candidate(
        sig_id="S2-DOGE-TEST",
        ts=1_763_625_600_000,
        venue="coindcx",  # Deliberately hardcoded to coindcx as legacy scanner output
        pair="DOGEUSDT",
        dir="LONG",
        strat="S2-SWEEP",
        ver="1.0",
        entry_lo=0.199,
        entry_hi=0.201,
        sl=0.195,
        tp=[0.210, 0.220, 0.0],
        tp_pct=[0.7, 0.3, 0.0],
        risk_pct=0.005,
        notional_inr=5000.0,
        conf_raw=0.80,
        sub_scores=SubScores(setup=0.8, align=0.8, regime=0.8, rail=0.8, news=0.9),
        ttl_s=600,
        max_hold_h=12,
        reason="test",
        inval=["none"],
        feature_vector=[1.0],
        is_futures=True,
    )
    monkeypatch.setattr(
        "edge.strategist.main.SweepFailScanner.evaluate",
        staticmethod(lambda **_kw: fake_cand),
    )
    monkeypatch.setattr(
        "edge.strategist.main.CoilReleaseScanner.evaluate",
        staticmethod(lambda **_kw: None),
    )
    monkeypatch.setattr(
        "edge.strategist.main.PositioningFadeScanner.evaluate",
        staticmethod(lambda **_kw: None),
    )
    monkeypatch.setattr("edge.strategist.main.evaluate_i6_sweep_pattern", lambda **_kw: (False, 0.0))

    base_ms = 1_763_625_600_000
    for i in range(30):
        b = _make_bar(
            venue="binance",
            symbol="DOGEUSDT",
            open_ts=base_ms + i * 900_000,
            close_ts=base_ms + (i + 1) * 900_000 - 1,
            high=0.205,
            low=0.195,
            close=0.200,
        )
        svc._get_bar_ring("binance:doge_usdt:15m").push_bar(b)

    last_bin_bar = _make_bar(
        venue="binance",
        symbol="DOGEUSDT",
        open_ts=base_ms + 29 * 900_000,
        close_ts=base_ms + 30 * 900_000 - 1,
        high=0.205,
        low=0.195,
        close=0.200,
    )
    await svc._evaluate_scanners(last_bin_bar, "doge_usdt")
    assert svc._process_and_publish_candidate.await_count >= 1
    published_cand = svc._process_and_publish_candidate.await_args_list[0].args[0]
    assert published_cand.venue == "binance"

    # CoinDCX 15m bar must not trigger S2-S6 duplicates
    svc._process_and_publish_candidate.reset_mock()
    dcx_bar = _make_bar(
        venue="coindcx",
        symbol="B-BTC_USDT",
        open_ts=base_ms + 29 * 900_000,
        close_ts=base_ms + 30 * 900_000 - 1,
        high=50100.0,
        low=49900.0,
        close=50000.0,
    )
    await svc._evaluate_scanners(dcx_bar, "btc_usdt")
    assert svc._process_and_publish_candidate.await_count == 0


@pytest.mark.asyncio
async def test_p0_2_memory_breaker_hard_exit_in_child_task_and_watchdog_check(monkeypatch):
    """MemoryBreaker(hard_exit=True) calls os._exit(42) inside child tasks and Watchdog polls it."""
    exit_codes: list[int] = []
    monkeypatch.setattr(os, "_exit", lambda code: exit_codes.append(code))
    monkeypatch.setattr("edge.common.logger.get_rss_kb", lambda: 999_999)

    breaker = MemoryBreaker(memory_max_mb=100, kill_ratio=0.85, proc_name="test-oom", hard_exit=True)

    async def _child_task() -> None:
        breaker.check_or_exit(now_ts=100.0)

    await asyncio.create_task(_child_task())
    assert exit_codes == [42]

    # Watchdog._telemetry_loop invokes memory_breaker.check_or_exit()
    calls: list[str] = []

    class _MockBreaker:
        def check_or_exit(self) -> None:
            calls.append("checked")
            wd._running = False

    wd = Watchdog(telemetry_interval_s=0.01, memory_breaker=_MockBreaker())
    wd._running = True
    monkeypatch.setattr(wd, "sample_telemetry", AsyncMock())
    await wd._telemetry_loop()
    assert calls == ["checked"]


def test_p0_5_vps_load_guards_and_ingest_closed_bar_filter():
    """Verify tunnel cap, no watchdog v2.tick subscription, tracker 320MB cap, and ingest closed-bar gate."""
    tunnel_text = Path("deploy/nats-tunnel.service").read_text(encoding="utf-8")
    assert "MemoryMax=32M" in tunnel_text

    health_main_text = Path("edge/health/main.py").read_text(encoding="utf-8")
    assert "v2.tick.>" not in health_main_text

    tracker_main_text = Path("edge/tracker/main.py").read_text(encoding="utf-8")
    assert "default_max_mb=320" in tracker_main_text
    tracker_svc_text = Path("deploy/edge-tracker.service").read_text(encoding="utf-8")
    assert "MemoryMax=320M" in tracker_svc_text

    ingest_main_text = Path("edge/ingest/main.py").read_text(encoding="utf-8")
    assert "if not bar.is_closed:" in ingest_main_text
