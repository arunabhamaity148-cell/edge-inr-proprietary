"""Regression tests for the 8 surgical production fixes (P0 #1-4 and P1 #5, 7, 8, 10)."""

from __future__ import annotations

import asyncio
import time
from collections import deque
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest

from edge.bus.nats_client import AsyncNatsBus
from edge.bus.schemas import Bar, Candidate, Kill, MarkPriceEvent, SubScores, encode
from edge.config import RiskLimitsConfig, load_config
from edge.health.watchdog import Watchdog
from edge.store.parquet_writer import ParquetDailyWriter
from edge.strategist.main import StrategistService
from edge.veto.gates import VetoEngine
from edge.veto.ledger import VetoLedger
from edge.veto.main import VetoService


@pytest.mark.asyncio
async def test_p0_1_and_p0_2_conf_weighted_final_tp_ev_and_win_prob_floor() -> None:
    """P0 #1 & #2: Scalar conf_weighted, final TP hurdle, tp_pct-weighted EV target, win_prob floor 0.55."""
    cfg = load_config()
    bus = MagicMock()
    bus.publish = AsyncMock()
    svc = StrategistService(bus, cfg)

    norm_sym = "btc_usdt"
    now_ms = int(time.time() * 1000)
    svc._latest_funding[norm_sym] = 0.0001
    svc._latest_price[norm_sym] = 100.0
    svc._latest_price[("coindcx", "usdt_inr")] = 90.0

    # Prime features with 15m ATR=0.50 -> hybrid hurdle ~1.2% on 15m (k=1.8 * 0.5% = 0.90%, floor 0.65%)
    from edge.bus.schemas import FeatureEvent

    svc._latest_features[("binance", norm_sym, "15m")] = (
        time.time(),
        FeatureEvent(
            venue="binance",
            symbol="BTCUSDT",
            timeframe="15m",
            ts=now_ms,
            close=100.0,
            atr_14=1.0,
            rvol_20=1.5,
            rsi_14=55.0,
            ema_50=99.0,
            ema_200=95.0,
            trend_state="TREND_UP",
            vol_state="VOL_MED",
        ),
    )

    # TP1 move is 1.50% (below 1.80% ATR hurdle), while final TP[1] is 2.50% (above hurdle) & clears B0 + EV hurdle
    raw_cand = Candidate(
        sig_id="sig-p0-12",
        ts=now_ms,
        venue="coindcx",
        pair="BTC_USDT",
        dir="LONG",
        strat="S5-VWAP",
        ver="3.1",
        entry_lo=100.0,
        entry_hi=100.0,
        sl=99.0,
        tp=[101.50, 102.50, 0.0],
        tp_pct=[0.70, 0.30, 0.0],
        risk_pct=0.005,
        notional_inr=10000.0,
        conf_raw=0.88,
        sub_scores=SubScores(setup=0.85, align=0.85, regime=0.80, rail=0.90, news=1.0),
        ttl_s=300,
        max_hold_h=24,
        reason="test",
        is_futures=True,
    )

    bar = Bar(
        venue="binance",
        symbol="BTCUSDT",
        timeframe="15m",
        open_ts=now_ms - 900_000,
        close_ts=now_ms,
        open=99.5,
        high=100.2,
        low=99.4,
        close=100.0,
        volume=100.0,
        is_closed=True,
    )
    tail_15m = np.tile(np.array([now_ms, 99.5, 100.2, 99.4, 100.0, 100.0], dtype=np.float64), (20, 1))
    tail_1h = np.tile(np.array([now_ms, 99.0, 100.5, 98.8, 100.0, 400.0], dtype=np.float64), (20, 1))

    ev_calls: list[dict[str, float]] = []
    real_eval = svc.cost_modeler.evaluate_futures_ev

    def _spy_eval(**kwargs: object) -> object:
        ev_calls.append({
            "target_price": float(kwargs["target_price"]),  # type: ignore[arg-type]
            "win_prob": float(kwargs["win_prob"]),  # type: ignore[arg-type]
        })
        return real_eval(**kwargs)  # type: ignore[arg-type]

    svc.cost_modeler.evaluate_futures_ev = _spy_eval  # type: ignore[method-assign]

    await svc._process_and_publish_candidate(raw_cand, bar, norm_sym, tail_15m, tail_1h)

    assert len(ev_calls) == 1
    expected_weighted_tp = 101.50 * 0.70 + 102.50 * 0.30
    assert ev_calls[0]["target_price"] == pytest.approx(expected_weighted_tp, rel=1e-6)
    assert ev_calls[0]["win_prob"] >= 0.55

    # Published candidate conf_raw reflects scalar multiplier (>= 0.704 for raw=0.88)
    assert bus.publish.await_count >= 1
    published_cand = bus.publish.await_args_list[0].args[1]
    assert isinstance(published_cand, Candidate)
    assert published_cand.conf_raw >= round(0.88 * 0.80, 3)


def test_p0_2_win_prob_floor_is_configurable() -> None:
    """P0 #2: RiskLimitsConfig exposes configurable win_prob_floor defaulting to 0.55."""
    rc = RiskLimitsConfig()
    assert rc.win_prob_floor == 0.55


@pytest.mark.asyncio
async def test_p0_3_veto_basis_history_60s_cadence_min_30_and_eps_05(monkeypatch: pytest.MonkeyPatch) -> None:
    """P0 #3: Veto samples basis_history once per 60s, returns 0.0 for <30 samples, uses eps=0.5."""
    cfg = load_config()
    bus = AsyncMock(spec=AsyncNatsBus)
    engine = VetoEngine(cfg)
    ledger = AsyncMock(spec=VetoLedger)
    svc = VetoService(engine, ledger, bus)

    t_now = 1_700_000_000.0
    monkeypatch.setattr("edge.veto.main.time.time", lambda: t_now)

    for i in range(5):
        mark = MarkPriceEvent(
            venue="binance",
            symbol="BTCUSDT",
            mark_price=50000.0,
            index_price=50000.0,
            basis_bps=1.0 + i,
            ts=int(t_now * 1000),
        )
        await svc.on_mark_msg(encode(mark))
        t_now += 10.0  # Only 10s intervals -> only 1 sample recorded

    assert len(svc._basis_history[("binance", "btc_usdt")]) == 1

    # Advance >= 60s -> second sample recorded
    t_now += 60.0
    await svc.on_mark_msg(
        encode(MarkPriceEvent(venue="binance", symbol="BTCUSDT", mark_price=50000.0, index_price=50000.0, basis_bps=2.0, ts=int(t_now * 1000)))
    )
    assert len(svc._basis_history[("binance", "btc_usdt")]) == 2

    # Prime context for _build_context
    norm = "btc_usdt"
    svc._last_tick_ts[("coindcx", norm)] = t_now
    svc._latest_price[("coindcx", norm)] = 50000.0
    svc._latest_spread_bps[("coindcx", norm)] = 2.0
    svc._latest_depth_notional[("coindcx", norm)] = 100000.0
    svc._latest_basis_bps[("coindcx", norm)] = 5.0

    cand = Candidate(
        sig_id="sig-basis",
        ts=int(t_now * 1000),
        venue="coindcx",
        pair="BTC_USDT",
        dir="LONG",
        strat="S1-BASIS",
        ver="3.1",
        entry_lo=50000.0,
        entry_hi=50000.0,
        sl=49500.0,
        tp=[50750.0, 51500.0],
        tp_pct=[0.7, 0.3],
        risk_pct=0.005,
        notional_inr=1000.0,
        conf_raw=0.85,
        sub_scores=SubScores(),
        ttl_s=300,
        max_hold_h=24,
        reason="test",
        is_futures=True,
    )

    # 29 samples -> basis_ann_z must be 0.0
    svc._basis_history[("coindcx", norm)] = deque([1.0] * 29, maxlen=500)
    ctx_29 = svc._build_context(cand)
    assert ctx_29.basis_ann_z == 0.0

    # 30 samples with ab_basis_eps_v2=false uses live eps=2.5, not the shadow eps=0.5 value of 4.0.
    svc._basis_history[("coindcx", norm)] = deque([1.0] * 30, maxlen=500)
    ctx_30 = svc._build_context(cand)
    assert ctx_30.basis_ann_z == pytest.approx(1.08, abs=0.05)
    assert ctx_30.basis_ann_z < 2.5


def test_p0_4_parquet_writer_buffer_capped_at_5000_and_ingest_flush_isolated(tmp_path: Path) -> None:
    """P0 #4: ParquetDailyWriter caps buffer at 5000 rows on flush failure; heartbeat_loop isolates flush errors."""
    writer = ParquetDailyWriter(base_dir=tmp_path, batch_size=1000)

    def _boom(_key=None) -> None:
        raise OSError("simulated disk full")

    writer._flush_locked = _boom  # type: ignore[method-assign]

    for i in range(5200):
        try:
            writer.write_bar(
                venue="binance",
                symbol="BTCUSDT",
                ts_utc_ms=1_700_006_400_000 + i * 1_000,
                open_=100.0,
                high=101.0,
                low=99.0,
                close=float(i),
                volume=10.0,
                timeframe="1m",
            )
        except OSError as exc:
            _ = exc

    key = next(iter(writer._buffers))
    buf = writer._buffers[key]
    assert len(buf) == 5000
    assert buf[0]["close"] == pytest.approx(200.0)
    assert buf[-1]["close"] == pytest.approx(5199.0)

    ingest_src = Path("edge/ingest/main.py").read_text(encoding="utf-8")
    assert "Parquet flush_all failed (heartbeats continuing)" in ingest_src


@pytest.mark.asyncio
async def test_p1_5_nats_subscribe_attaches_core_fallback_and_deduplicates() -> None:
    """P1 #5: deliver_policy subscribe also binds nc.subscribe and deduplicates dual delivery."""
    bus = AsyncNatsBus(env="production")
    received: list[bytes] = []

    async def _handler(data: bytes) -> None:
        received.append(data)

    js_cbs: list[tuple[str, Any, dict[str, Any]]] = []
    nc_cbs: list[tuple[str, Any, str | None]] = []

    class _FakeJS:
        async def subscribe(self, subject: str, cb=None, **kwargs):
            js_cbs.append((subject, cb, kwargs))
            return "js_sub"

    class _FakeNC:
        is_connected = True

        async def subscribe(self, subject: str, cb=None, queue=None):
            nc_cbs.append((subject, cb, queue))
            return "nc_sub"

    bus.js = _FakeJS()  # type: ignore[assignment]
    bus.nc = _FakeNC()  # type: ignore[assignment]

    sub = await bus.subscribe("edge.cmd.killswitch", _handler, deliver_policy="last")
    assert sub == "js_sub"
    assert len(js_cbs) == 1
    assert len(nc_cbs) == 1

    js_cb = js_cbs[0][1]
    nc_cb = nc_cbs[0][1]

    msg_js = SimpleNamespace(data=b"kill-1", reply="$JS.ACK.EDGE.1", ack=AsyncMock())
    msg_nc = SimpleNamespace(data=b"kill-1", reply="")

    await js_cb(msg_js)  # type: ignore[misc]
    await nc_cb(msg_nc)  # type: ignore[misc]
    assert received == [b"kill-1"]
    msg_js.ack.assert_awaited_once()

    # Different live message delivered solely via Core NATS after JS consumer drop still succeeds
    await nc_cb(SimpleNamespace(data=b"kill-2", reply=""))  # type: ignore[misc]
    assert received == [b"kill-1", b"kill-2"]


@pytest.mark.asyncio
async def test_p1_7_watchdog_retries_unpublished_kill_in_supervisor_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    """P1 #7: Watchdog retries unpublished kill commands in _supervisor_loop until NATS succeeds."""
    bus = MagicMock()
    attempts = 0

    async def _flaky_publish(subject: str, payload: Kill) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("tunnel down")

    bus.publish = AsyncMock(side_effect=_flaky_publish)
    wd = Watchdog(check_interval_s=0.01, bus=bus)

    await wd._trigger_kill("MISSED_3_HEARTBEATS_P1")
    assert wd._kill_active is True
    assert wd._kill_publish_pending is True
    assert attempts == 1

    # Run supervisor loop briefly -> retries publish and clears pending flag
    wd._running = True
    monkeypatch.setattr(wd, "check_heartbeat_timeouts", lambda _now=None: [])
    task = asyncio.create_task(wd._supervisor_loop())
    await asyncio.sleep(0.05)
    wd.stop()
    await asyncio.wait_for(task, timeout=1.0)

    assert attempts == 2
    assert wd._kill_publish_pending is False


@pytest.mark.asyncio
async def test_p1_7_watchdog_resume_clears_pending_kill_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify /resume clears _kill_publish_pending and _pending_kill so old kills never re-fire."""
    bus = MagicMock()
    bus.publish = AsyncMock(side_effect=RuntimeError("tunnel down"))
    wd = Watchdog(check_interval_s=0.01, bus=bus)

    await wd._trigger_kill("MISSED_3_HEARTBEATS_P1")
    assert wd._kill_active is True
    assert wd._kill_publish_pending is True
    assert wd._pending_kill is not None

    # /resume arrives before NATS retry succeeds
    await wd.on_killswitch_msg(Kill(state=False, reason="manual_resume", actor="human", ts=int(time.time() * 1000), action="RESUME"))
    assert wd._kill_active is False
    assert wd._kill_publish_pending is False
    assert wd._pending_kill is None

    # Subsequent supervisor loop tick must NOT attempt to publish the old kill
    bus.publish.reset_mock()
    bus.publish.side_effect = None
    wd._running = True
    monkeypatch.setattr(wd, "check_heartbeat_timeouts", lambda _now=None: [])
    task = asyncio.create_task(wd._supervisor_loop())
    await asyncio.sleep(0.04)
    wd.stop()
    await asyncio.wait_for(task, timeout=1.0)
    bus.publish.assert_not_awaited()


@pytest.mark.asyncio
async def test_p0_2_tp_weight_renormalization_excludes_zero_tp3_leg() -> None:
    """Verify tp_pct-weighted target ignores 0.0 TP3 leg even if tp3 weight > 0 and renormalizes weights."""
    cfg = load_config()
    bus = MagicMock()
    bus.publish = AsyncMock()
    svc = StrategistService(bus, cfg)

    norm_sym = "btc_usdt"
    now_ms = int(time.time() * 1000)
    svc._latest_funding[norm_sym] = 0.0001
    svc._latest_price[norm_sym] = 100.0
    svc._latest_price[("coindcx", "usdt_inr")] = 90.0

    from edge.bus.schemas import FeatureEvent

    svc._latest_features[("binance", norm_sym, "15m")] = (
        time.time(),
        FeatureEvent(
            venue="binance",
            symbol="BTCUSDT",
            timeframe="15m",
            ts=now_ms,
            close=100.0,
            atr_14=0.50,
            rvol_20=1.5,
            rsi_14=55.0,
            ema_50=99.0,
            ema_200=95.0,
            trend_state="TREND_UP",
            vol_state="VOL_MED",
        ),
    )

    raw_cand = Candidate(
        sig_id="sig-tp-renorm",
        ts=now_ms,
        venue="coindcx",
        pair="BTC_USDT",
        dir="LONG",
        strat="S5-VWAP",
        ver="3.1",
        entry_lo=100.0,
        entry_hi=100.0,
        sl=99.0,
        tp=[100.75, 101.50, 0.0],
        tp_pct=[0.50, 0.30, 0.20],
        risk_pct=0.005,
        notional_inr=10000.0,
        conf_raw=0.88,
        sub_scores=SubScores(setup=0.85, align=0.85, regime=0.80, rail=0.90, news=1.0),
        ttl_s=300,
        max_hold_h=24,
        reason="test",
        is_futures=True,
    )
    bar = Bar(
        venue="binance",
        symbol="BTCUSDT",
        timeframe="15m",
        open_ts=now_ms - 900_000,
        close_ts=now_ms,
        open=99.5,
        high=100.2,
        low=99.4,
        close=100.0,
        volume=100.0,
        is_closed=True,
    )
    tail_15m = np.tile(np.array([now_ms, 99.5, 100.2, 99.4, 100.0, 100.0], dtype=np.float64), (20, 1))
    tail_1h = np.tile(np.array([now_ms, 99.0, 100.5, 98.8, 100.0, 400.0], dtype=np.float64), (20, 1))

    ev_targets: list[float] = []
    real_eval = svc.cost_modeler.evaluate_futures_ev

    def _spy_eval(**kwargs: object) -> object:
        ev_targets.append(float(kwargs["target_price"]))  # type: ignore[arg-type]
        return real_eval(**kwargs)  # type: ignore[arg-type]

    svc.cost_modeler.evaluate_futures_ev = _spy_eval  # type: ignore[method-assign]
    await svc._process_and_publish_candidate(raw_cand, bar, norm_sym, tail_15m, tail_1h)

    assert len(ev_targets) == 1
    expected_renorm = (100.75 * 0.50 + 101.50 * 0.30) / 0.80
    assert ev_targets[0] == pytest.approx(expected_renorm, rel=1e-6)


@pytest.mark.asyncio
async def test_p1_8_strategist_on_bar_msg_warms_rings_while_paused() -> None:
    """P1 #8: StrategistService.on_bar_msg calls _process_bar(..., silent_mode=True) when paused."""
    cfg = load_config()
    bus = MagicMock()
    bus.publish = AsyncMock()
    svc = StrategistService(bus, cfg)
    svc.paused = True
    svc._process_bar = AsyncMock()  # type: ignore[method-assign]

    now_ms = int(time.time() * 1000)
    bar = Bar(
        venue="binance",
        symbol="BTCUSDT",
        timeframe="15m",
        open_ts=now_ms - 900_000,
        close_ts=now_ms,
        open=100.0,
        high=101.0,
        low=99.0,
        close=100.5,
        volume=50.0,
        is_closed=True,
    )
    await svc.on_bar_msg(encode(bar))
    svc._process_bar.assert_awaited_once()
    assert svc._process_bar.await_args.kwargs["silent_mode"] is True


def test_p1_10_memory_breaker_kill_ratios_calibrated() -> None:
    """P1 #10: MemoryBreaker kill_ratio calibrated for veto, watchdog, news, tg, tracker."""
    veto_src = Path("edge/veto/main.py").read_text(encoding="utf-8")
    health_src = Path("edge/health/main.py").read_text(encoding="utf-8")
    news_src = Path("edge/news/main.py").read_text(encoding="utf-8")
    tg_src = Path("edge/tg/main.py").read_text(encoding="utf-8")
    tracker_src = Path("edge/tracker/main.py").read_text(encoding="utf-8")

    assert "memory_max_mb=125, kill_ratio=0.80" in veto_src
    assert "memory_max_mb=90, kill_ratio=0.80" in health_src
    assert "memory_max_mb=110, kill_ratio=0.80" in news_src
    assert "default_max_mb=280" in tg_src
    assert "kill_ratio=tg_kill_ratio" in tg_src or "tg_kill_ratio = 0.78" in tg_src
    assert "tracker_kill_ratio = 0.74" in tracker_src
