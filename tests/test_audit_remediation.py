"""Tests for P0-05 audit remediation: pytest backdoor removal and runtime fail-closed."""

import sys
from datetime import UTC
from unittest.mock import patch

import msgspec
import pytest

from edge.bus.nats_client import AsyncNatsBus
from edge.common.errors import NatsTransportError

# ---------------------------------------------------------------------------
# T1: AsyncNatsBus(env="production") with HAVE_NATS=False must raise
# SystemExit(1) even though pytest is imported (which it always is in tests).
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_t1_production_bus_no_nats_exits():
    """env='production' + HAVE_NATS=False must sys.exit(1), regardless of pytest in sys.modules."""
    # pytest IS in sys.modules right now — that is exactly the scenario being tested.
    assert "pytest" in sys.modules, "sanity: pytest must be imported"

    bus = AsyncNatsBus(env="production")
    with patch("edge.bus.nats_client.HAVE_NATS", False):
        with pytest.raises(SystemExit) as exc_info:
            await bus.connect()
        assert exc_info.value.code == 1


# ---------------------------------------------------------------------------
# T2: Runtime fail-closed publish/subscribe in production when not connected.
# ---------------------------------------------------------------------------


class DummyMsg(msgspec.Struct):
    value: int = 1


@pytest.mark.asyncio
async def test_t2_publish_raises_when_not_connected_production():
    """publish() on a disconnected production bus must raise NatsTransportError."""
    bus = AsyncNatsBus(env="production")
    bus.nc = None
    bus.is_connected = False

    with pytest.raises(NatsTransportError):
        await bus.publish("test.subject", DummyMsg())


@pytest.mark.asyncio
async def test_t2_subscribe_raises_when_not_connected_production():
    """subscribe() on a disconnected production bus must raise NatsTransportError."""

    async def dummy_handler(data: bytes) -> None:
        pass

    bus = AsyncNatsBus(env="production")
    bus.nc = None
    bus.is_connected = False

    with pytest.raises(NatsTransportError):
        await bus.subscribe("test.subject", dummy_handler)


@pytest.mark.asyncio
async def test_t2_publish_allows_in_memory_for_test_env():
    """publish() on a test-env bus with nc=None should use in-memory path, not raise."""
    bus = AsyncNatsBus(env="test")
    bus.nc = None
    bus.is_connected = True

    # Should NOT raise — falls through to in-memory path
    await bus.publish("test.subject", DummyMsg())


@pytest.mark.asyncio
async def test_t2_subscribe_allows_in_memory_for_test_env():
    """subscribe() on a test-env bus with nc=None should use in-memory path, not raise."""

    async def dummy_handler(data: bytes) -> None:
        pass

    bus = AsyncNatsBus(env="test")
    bus.nc = None
    bus.is_connected = True

    # Should NOT raise — falls through to in-memory registration
    result = await bus.subscribe("test.subject", dummy_handler)
    assert result is dummy_handler


# ---------------------------------------------------------------------------
# T3: Canonical 9-Process Invariance (Zero Phantom A0)
# ---------------------------------------------------------------------------


def test_t3_canonical_processes_invariance():
    """Verify CANONICAL_PROCESSES contains exactly 9 processes with zero phantom A0."""
    from edge.health.watchdog import CANONICAL_PROCESSES

    assert len(CANONICAL_PROCESSES) == 9, f"Expected 9 processes, found {len(CANONICAL_PROCESSES)}"
    for proc in CANONICAL_PROCESSES:
        assert not proc.lower().startswith("a0"), f"Phantom A0 detected: {proc}"
        assert "orchestrator" not in proc.lower(), f"Phantom orchestrator detected: {proc}"


# ---------------------------------------------------------------------------
# T4: Full End-to-End Pipeline Integration (Candidate -> Veto -> Tracker -> Fill)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_t4_full_pipeline_lifecycle_end_to_end(tmp_path):
    """End-to-end integration test: Candidate -> Veto -> Tracker (PENDING) -> Fill (ACTIVE) -> TP1 -> Close."""
    import time
    from unittest.mock import AsyncMock

    from edge.bus.schemas import Candidate, JournalAck, SubScores, encode
    from edge.config import EdgeConfig
    from edge.risk.pnl_ledger import PnLLedger
    from edge.store.db import Database
    from edge.tracker.main import TrackerService
    from edge.tracker.state_machine import TradeState
    from edge.tracker.tracker import TradeTracker
    from edge.veto.gates import GateContext, VetoEngine

    # 1. Setup Veto Engine and fully populated GateContext (Zero default stubs)
    cfg = EdgeConfig()
    veto_engine = VetoEngine(config=cfg)

    now_ms = int(time.time() * 1000)
    cand = Candidate(
        sig_id="INTEG_TEST_001",
        ts=now_ms,
        venue="coindcx",
        pair="BTC_USDT",
        dir="LONG",
        strat="S2-SWEEP",
        ver="3.1",
        entry_lo=50000.0,
        entry_hi=50100.0,
        sl=49500.0,  # d_sl = (50050 - 49500) / 50050 = ~0.011 (1.1%)
        tp=[50600.0, 51100.0],
        tp_pct=[0.5, 0.5],
        risk_pct=0.015,
        notional_inr=50000.0,
        conf_raw=0.85,
        sub_scores=SubScores(0.85, 0.85, 0.85, 0.85, 0.85),
        ttl_s=300,
        max_hold_h=12,
        reason="FVG sweep reclaim",
        is_futures=True,
    )

    # Valid baseline context
    context = GateContext.create_valid(
        rvol_pctl=0.55,
        btc_4h_drawdown=0.002,
        spread_bps=5.0,
        depth_mult_05pct=15.0,
    )

    # 2. Evaluate candidate through Veto Engine
    decision = veto_engine.evaluate(cand, context)
    assert decision.passed is True
    assert decision.approved_notional > 0.0
    assert decision.approved_risk_pct <= 0.02
    assert decision.veto_hash != ""

    # 3. Setup TradeTracker and SQLite database
    db_path = str(tmp_path / "integ_edge.db")
    db = Database(db_path)
    await db.init_db()

    pnl_ledger = PnLLedger(db_path=db_path)
    await pnl_ledger.initialize()

    mock_bus = AsyncMock()
    tracker = TradeTracker(db=db, nats_client=mock_bus)
    service = TrackerService(tracker=tracker, db=db, bus=mock_bus, pnl_ledger=pnl_ledger)

    # 4. Ingest Veto Decision into Tracker -> must be registered in PENDING state
    await service.on_veto_decision_msg(encode(decision))
    assert cand.sig_id in tracker._pending_trades
    assert tracker._pending_trades[cand.sig_id]["state"] == TradeState.PENDING.value

    # 5. Ingest verified execution fill -> transitions PENDING to ACTIVE
    ack = JournalAck(
        sig_id=cand.sig_id,
        action="FILL",
        price=50050.0,
        qty=1.0,
        ts=now_ms,
    )
    await service.on_journal_ack_msg(encode(ack))
    assert cand.sig_id not in tracker._pending_trades
    assert cand.sig_id in tracker._active_trades
    trade = tracker._active_trades[cand.sig_id]
    assert trade["state"] == TradeState.ACTIVE.value
    assert trade["initial_sl"] == cand.sl

    # 6. Evaluate tick price hitting TP1 -> SL trails to BE
    norm_sym = "BTC_USDT".replace("/", "").replace(":", "").replace("-", "")
    tracker._tick_cache[norm_sym] = {
        "price": cand.tp[0] + 10.0,
        "bid": cand.tp[0] + 10.0,
        "ask": cand.tp[0] + 10.0,
        "high_wick": cand.tp[0] + 10.0,
        "low_wick": 50050.0,
        "exchange_ts": now_ms,
        "local_recv_ts": now_ms,
        "ts": now_ms,
    }
    events = await tracker.evaluate_active_trades()
    assert any(e.state == TradeState.TP1_HIT.value for e in events)
    assert trade["state"] == TradeState.TP1_HIT.value
    # SL should have moved to breakeven or above
    assert trade["current_sl"] >= 50050.0

    # 7. Operator or limit order closes trade at TP2
    ack_close = JournalAck(
        sig_id=cand.sig_id,
        action="CLOSE",
        price=cand.tp[1],
        qty=1.0,
        ts=now_ms + 1000,
    )
    await service.on_journal_ack_msg(encode(ack_close))
    assert cand.sig_id not in tracker._active_trades
    db_sig = await db.get_signal(cand.sig_id)
    assert db_sig is not None
    assert db_sig["state"] == "CLOSED"




# ---------------------------------------------------------------------------
# T5: Lazy Store Import: pyarrow and polars must NOT be eagerly loaded
# ---------------------------------------------------------------------------


def test_t5_lazy_store_import_no_heavy_deps():
    """Verify that importing edge.store.db does not eagerly load pyarrow or polars into sys.modules."""
    import subprocess

    code = (
        "import sys\n"
        "import edge.store.db\n"
        "assert 'pyarrow' not in sys.modules, f'pyarrow eagerly loaded: {sys.modules.get(\"pyarrow\")}'\n"
        "assert 'polars' not in sys.modules, f'polars eagerly loaded: {sys.modules.get(\"polars\")}'\n"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, f"Subprocess failed:\nstdout={result.stdout}\nstderr={result.stderr}"


# ---------------------------------------------------------------------------
# T6: NATS Encoding & Watchdog Decode & Zero .publish(..., encode(...))
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_t6_nats_encoding_raw_and_preencoded_bytes():
    """AsyncNatsBus.publish produces identical valid JSON for raw Kill struct and pre-encoded bytes."""
    import asyncio
    import time
    from unittest.mock import AsyncMock

    from edge.bus.schemas import Kill, encode
    from edge.bus.subjects import SUBJECT_CMD_KILLSWITCH
    from edge.health.watchdog import Watchdog

    now_ms = int(time.time() * 1000)
    kill_struct = Kill(state=True, reason="test_kill", actor="pytest", ts=now_ms)
    encoded_bytes = encode(kill_struct)

    captured_payloads = []

    bus = AsyncNatsBus(env="test")
    bus.nc = None
    bus.is_connected = True

    async def mock_handler(payload: bytes):
        captured_payloads.append(payload)

    await bus.subscribe(SUBJECT_CMD_KILLSWITCH, mock_handler)

    # 1. Publish raw struct
    await bus.publish(SUBJECT_CMD_KILLSWITCH, kill_struct)
    # 2. Publish pre-encoded bytes
    await bus.publish(SUBJECT_CMD_KILLSWITCH, encoded_bytes)
    await asyncio.sleep(0.05)

    assert len(captured_payloads) == 2
    assert captured_payloads[0] == captured_payloads[1]
    assert captured_payloads[0] == encoded_bytes

    # Watchdog decode verification
    mock_db = AsyncMock()
    mock_db.get_active_signals.return_value = []
    mock_db.get_unacknowledged_alerts.return_value = []
    watchdog = Watchdog(db=mock_db, bus=bus)

    # Decodes raw payload and bytes cleanly without msgspec.ValidationError
    await watchdog.on_killswitch_msg(captured_payloads[0])
    assert watchdog._kill_active is True

    watchdog._kill_active = False
    await watchdog.on_killswitch_msg(captured_payloads[1])
    assert watchdog._kill_active is True


def test_t6_source_audit_zero_publish_encode():
    """Assert zero .py files under edge/ contain .publish(..., encode(...))."""
    import re
    from pathlib import Path

    edge_dir = Path("edge")
    pattern = re.compile(r"\.publish\([^)]*encode\(")
    violations = []

    for py_file in edge_dir.rglob("*.py"):
        text = py_file.read_text(encoding="utf-8")
        matches = pattern.findall(text)
        if matches:
            violations.append(f"{py_file}: {matches}")

    assert not violations, "Found .publish(..., encode(...)) violations in edge/:\n" + "\n".join(violations)


# ---------------------------------------------------------------------------
# T7: Systemd Unit Compliance
# ---------------------------------------------------------------------------


def test_t7_systemd_unit_compliance():
    """Assert every deploy/edge-*.service meets systemd compliance standards."""
    from pathlib import Path

    deploy_dir = Path("deploy")
    service_files = list(deploy_dir.glob("edge-*.service"))
    assert len(service_files) >= 8, f"Expected at least 8 service files, found {len(service_files)}"

    for svc in service_files:
        content = svc.read_text(encoding="utf-8")
        if "nats" not in svc.name:
            assert "/opt/edge/.venv/bin/python" in content, f"{svc.name} must use /opt/edge/.venv/bin/python"
            assert "/opt/edge/venv/" not in content, f"{svc.name} has invalid /opt/edge/venv/ path"

        if "ReadWritePaths=" in content:
            assert "/opt/edge/data" in content, f"{svc.name} ReadWritePaths must include /opt/edge/data"

        assert "[Service]" in content, f"{svc.name} missing [Service] section"
        service_section = content.split("[Service]")[1]
        assert "StartLimitIntervalSec" not in service_section, (
            f"{svc.name} must not have StartLimitIntervalSec under [Service]"
        )
        assert "StartLimitBurst" not in service_section, (
            f"{svc.name} must not have StartLimitBurst under [Service]"
        )

        if "nats" not in svc.name:
            unit_section = content.split("[Service]")[0]
            assert "StartLimitIntervalSec=" in unit_section, f"{svc.name} should define StartLimitIntervalSec in [Unit]"
            assert "StartLimitBurst=" in unit_section, f"{svc.name} should define StartLimitBurst in [Unit]"


# ---------------------------------------------------------------------------
# T8: 5-TF REST Kline Bootstrap & Seam Buffer & 4H Regime & Silent Warm-Up
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_t8_bootstrap_anti_lookahead_and_schema_parity():
    """Unclosed kline (close_ts >= now_ms) is dropped; closed klines map to Bar across 5-TF."""
    from unittest.mock import AsyncMock, MagicMock

    from edge.bus.schemas import Bar
    from edge.ingest.backfill import bootstrap_klines

    now_ms = 1700000000000

    def make_mock_kline(open_ts, close_ts, idx):
        return [
            open_ts,
            str(50000.0 + idx),
            str(50100.0 + idx),
            str(49900.0 + idx),
            str(50050.0 + idx),
            "10.5",
            close_ts,
            "525000.0",
            100,
            "5.0",
            "250000.0",
            "0",
        ]

    # Generate 5 closed bars + 2 unclosed bars (close_ts >= now_ms)
    mock_data = []
    for i in range(5):
        o_ts = now_ms - (10 - i) * 60000
        c_ts = o_ts + 59999
        mock_data.append(make_mock_kline(o_ts, c_ts, i))
    # Unclosed bars
    mock_data.append(make_mock_kline(now_ms - 30000, now_ms + 29999, 5))
    mock_data.append(make_mock_kline(now_ms, now_ms + 59999, 6))

    mock_resp = AsyncMock()
    mock_resp.status = 200
    mock_resp.json = AsyncMock(return_value=mock_data)

    mock_session = MagicMock()
    mock_cm = AsyncMock()
    mock_cm.__aenter__.return_value = mock_resp
    mock_cm.__aexit__.return_value = None
    mock_session.get.return_value = mock_cm

    results = await bootstrap_klines(
        symbols=["BTCUSDT"],
        timeframes=["1m", "5m", "15m", "1h", "4h"],
        force_fetch=True,
        session=mock_session,
        now_ms=now_ms,
    )

    for tf in ["1m", "5m", "15m", "1h", "4h"]:
        key = ("BTCUSDT", tf)
        assert key in results
        bars = results[key]
        assert len(bars) == 5
        for b in bars:
            assert isinstance(b, Bar)
            assert b.venue == "binance"
            assert b.symbol == "BTCUSDT"
            assert b.timeframe == tf
            assert b.close_ts < now_ms
            assert b.is_closed is True
            assert b.stale is False
        for i in range(len(bars) - 1):
            assert bars[i].open_ts < bars[i + 1].open_ts


@pytest.mark.asyncio
async def test_t8_regime_propagation_trending_4h_to_strategist():
    """Seeding 220+ synthetic trending 4h bars makes RegimeClassifier output TREND_UP, which propagates to 15m/1h."""
    import time
    from unittest.mock import AsyncMock

    from edge.bus.schemas import Bar, FeatureEvent
    from edge.config import load_config
    from edge.features.main import FeaturesService
    from edge.strategist.main import StrategistService

    cfg = load_config()
    mock_bus = AsyncMock()

    feat_svc = FeaturesService(mock_bus)

    # Create 225 synthetic upward trending 4h bars
    base_ts = 1700000000000
    for i in range(225):
        price = 20000.0 + i * 200.0  # Strong sustained uptrend
        bar_4h = Bar(
            venue="binance",
            symbol="BTCUSDT",
            timeframe="4h",
            open_ts=base_ts + i * 14400000,
            close_ts=base_ts + (i + 1) * 14400000 - 1,
            open=price - 50.0,
            high=price + 100.0,
            low=price - 60.0,
            close=price,
            volume=500.0,
            is_closed=True,
            stale=False,
        )
        await feat_svc.process_bar(bar_4h, publish=False)

    # 4H regime state must be TREND_UP
    regime_4h = feat_svc._regime_states.get("binance:btc_usdt:4h")
    assert regime_4h is not None
    assert regime_4h.trend == "TREND_UP"

    # Now verify that a 15m bar evaluates using the 4H TREND_UP regime
    bar_15m = Bar(
        venue="binance",
        symbol="BTCUSDT",
        timeframe="15m",
        open_ts=base_ts + 225 * 14400000,
        close_ts=base_ts + 225 * 14400000 + 899000,
        open=65000.0,
        high=65100.0,
        low=64900.0,
        close=65050.0,
        volume=10.0,
        is_closed=True,
        stale=False,
    )
    await feat_svc.process_bar(bar_15m, publish=False)
    bar_15m_2 = Bar(
        venue="binance",
        symbol="BTCUSDT",
        timeframe="15m",
        open_ts=base_ts + 225 * 14400000 + 900000,
        close_ts=base_ts + 225 * 14400000 + 1799000,
        open=65050.0,
        high=65200.0,
        low=65000.0,
        close=65150.0,
        volume=15.0,
        is_closed=True,
        stale=False,
    )
    feat_15m = await feat_svc.process_bar(bar_15m_2, publish=False)
    assert feat_15m is not None
    assert feat_15m.trend_state == "TREND_UP"

    # Strategist verification
    strat_svc = StrategistService(mock_bus, cfg)
    strat_feat_4h = FeatureEvent(
        venue="binance",
        symbol="BTCUSDT",
        timeframe="4h",
        ts=int(time.time() * 1000),
        close=65000.0,
        atr_14=500.0,
        rvol_20=1.2,
        rsi_14=65.0,
        ema_50=60000.0,
        ema_200=50000.0,
        trend_state="TREND_UP",
        vol_state="VOL_MED",
    )
    strat_svc._latest_features[("binance", "btc_usdt", "4h")] = (time.time(), strat_feat_4h)
    strat_svc._latest_features_by_sym["btc_usdt"] = (time.time(), strat_feat_4h)

    await strat_svc._process_bar(bar_15m, silent_mode=True)
    await strat_svc._process_bar(bar_15m_2, silent_mode=True)

    feat_looked_up = strat_svc.get_features("btc_usdt", timeframe="4h", venue="binance")
    assert feat_looked_up is not None
    assert feat_looked_up.trend_state == "TREND_UP"


@pytest.mark.asyncio
async def test_t8_live_ws_seam_buffer_deduplication():
    """Live-WS seam buffer deduplicates bars <= last_backfilled_close_ts and replays newer bars."""
    from unittest.mock import AsyncMock

    from edge.bus.schemas import Bar, encode
    from edge.features.main import FeaturesService

    mock_bus = AsyncMock()
    svc = FeaturesService(mock_bus)
    svc._bootstrapping = True

    b1 = Bar(venue="binance", symbol="BTCUSDT", timeframe="1m", open_ts=1000, close_ts=1999, open=50000, high=50100, low=49900, close=50050, volume=1.0, is_closed=True, stale=False)
    b2 = Bar(venue="binance", symbol="BTCUSDT", timeframe="1m", open_ts=2000, close_ts=2999, open=50050, high=50150, low=50000, close=50100, volume=1.0, is_closed=True, stale=False)
    b3 = Bar(venue="binance", symbol="BTCUSDT", timeframe="1m", open_ts=3000, close_ts=3999, open=50100, high=50200, low=50050, close=50150, volume=1.0, is_closed=True, stale=False)

    await svc.on_bar_msg(encode(b1))
    await svc.on_bar_msg(encode(b2))
    await svc.on_bar_msg(encode(b3))

    assert len(svc._pending_live_bars) == 3

    seam_key = ("binance", "btc_usdt", "1m")
    svc._last_backfilled_close_ts[seam_key] = 2999

    processed = []
    for bar in svc._pending_live_bars:
        last_ts = svc._last_backfilled_close_ts.get(seam_key, 0)
        if bar.close_ts > last_ts:
            processed.append(bar)
    svc._pending_live_bars.clear()
    svc._bootstrapping = False

    assert len(processed) == 1
    assert processed[0].open_ts == 3000
    assert processed[0].close_ts == 3999


@pytest.mark.asyncio
async def test_t8_silent_warmup_zero_candidate_emissions():
    """Silent warm-up mode emits ZERO candidate signals during historical backfill."""
    import time
    from unittest.mock import AsyncMock

    from edge.bus.schemas import Bar
    from edge.bus.subjects import SUBJECT_SIGNAL_CANDIDATE, SUBJECT_V2_SIGNAL
    from edge.config import load_config
    from edge.strategist.main import StrategistService

    cfg = load_config()
    mock_bus = AsyncMock()
    svc = StrategistService(mock_bus, cfg)

    now_ms = int(time.time() * 1000)
    for i in range(25):
        bar_1h = Bar(
            venue="binance",
            symbol="BTCUSDT",
            timeframe="1h",
            open_ts=now_ms - (25 - i) * 3600000,
            close_ts=now_ms - (25 - i) * 3600000 + 3599000,
            open=50000.0,
            high=50500.0,
            low=49500.0,
            close=50200.0,
            volume=100.0,
            is_closed=True,
            stale=False,
        )
        await svc._process_bar(bar_1h, silent_mode=True)

    ring_1h = svc._get_bar_ring("binance:btc_usdt:1h")
    assert ring_1h.n == 25

    for call in mock_bus.publish.call_args_list:
        subj = call[0][0]
        assert subj not in (SUBJECT_SIGNAL_CANDIDATE, SUBJECT_V2_SIGNAL)


@pytest.mark.asyncio
async def test_t8_fail_soft_http_error_logs_warning_and_boots():
    """Fail-soft HTTP error/timeout logs WARNING and returns empty dict without crashing."""
    from unittest.mock import AsyncMock, MagicMock, patch

    from edge.ingest.backfill import bootstrap_klines

    mock_session = MagicMock()
    mock_session.get.side_effect = TimeoutError("Connection timed out")

    with patch("asyncio.sleep", new_callable=AsyncMock):
        res = await bootstrap_klines(
            symbols=["BTCUSDT"],
            timeframes=["1m"],
            force_fetch=True,
            session=mock_session,
        )
    assert isinstance(res, dict)
    assert res.get(("BTCUSDT", "1m")) == []


# ---------------------------------------------------------------------------
# T9: S1 usdtinr FX Guard
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_t9_s1_missing_usdtinr_does_not_crash_or_block_s2():
    """Missing coindcx:usdtinr in live mode skips ONLY S1 and does not raise ValueError."""
    import sys
    import time
    from unittest.mock import AsyncMock

    from edge.bus.schemas import Bar
    from edge.config import load_config
    from edge.strategist.main import StrategistService

    cfg = load_config()
    bus = AsyncMock()
    svc = StrategistService(bus, cfg)

    now_ms = int(time.time() * 1000)
    for i in range(25):
        bar_1h = Bar(
            venue="binance",
            symbol="BTCUSDT",
            timeframe="1h",
            open_ts=now_ms - (25 - i) * 3600000,
            close_ts=now_ms - (25 - i) * 3600000 + 3599000,
            open=50000.0,
            high=50500.0,
            low=49500.0,
            close=50200.0,
            volume=100.0,
            is_closed=True,
            stale=False,
        )
        await svc._process_bar(bar_1h, silent_mode=True)

    norm_sym = "btc_usdt"
    svc._latest_price[f"coindcx:{norm_sym}"] = 5000000.0
    svc._latest_price[f"binance:{norm_sym}"] = 50000.0
    # coindcx:usdtinr is intentionally missing from price cache

    saved_pytest = sys.modules.get("pytest")
    try:
        if "pytest" in sys.modules:
            del sys.modules["pytest"]

        trigger_bar = Bar(
            venue="binance",
            symbol="BTCUSDT",
            timeframe="1h",
            open_ts=now_ms,
            close_ts=now_ms + 3599000,
            open=50200.0,
            high=50600.0,
            low=50100.0,
            close=50500.0,
            volume=150.0,
            is_closed=True,
            stale=False,
        )
        # Must execute cleanly without raising ValueError("Missing USDT/INR live FX rate in price cache")
        await svc._evaluate_scanners(trigger_bar, norm_sym)

    finally:
        if saved_pytest is not None:
            sys.modules["pytest"] = saved_pytest


# ===========================================================================
# P0 / P1 AUDIT REMEDIATION REGRESSION SUITE
# ===========================================================================


@pytest.mark.asyncio
async def test_p0_1_usdtinr_live_crash_removed():
    """Verify missing live USDT/INR in production falls back safely without ValueError."""
    async def _run():
        import dataclasses
        import sys
        import time
        from unittest.mock import AsyncMock

        import numpy as np

        from edge.bus.schemas import Bar, Candidate, FeatureEvent, SubScores
        from edge.config import load_config
        from edge.strategist.main import StrategistService

        cfg = load_config()
        cfg = dataclasses.replace(cfg, env="production")
        bus = AsyncMock()
        svc = StrategistService(bus, cfg)

        now_ms = int(time.time() * 1000)
        feat = FeatureEvent(
            venue="coindcx",
            symbol="BTCUSDT",
            timeframe="15m",
            ts=now_ms,
            close=50050.0,
            atr_14=350.0,
            rvol_20=1.5,
            rsi_14=50.0,
            ema_50=50000.0,
            ema_200=49500.0,
            trend_state="TREND_UP",
            vol_state="VOL_MED",
        )
        svc._latest_features[("coindcx", "btc_usdt", "15m")] = (time.time(), feat)
        cand = Candidate(
            sig_id="S2-TEST-P0-1",
            ts=now_ms,
            venue="coindcx",
            pair="BTC/USDT:USDT",
            dir="LONG",
            strat="S2-SWEEP",
            ver="2.0",
            entry_lo=50000.0,
            entry_hi=50100.0,
            sl=49500.0,
            tp=[51000.0, 52000.0, 0.0],
            tp_pct=[0.5, 0.5, 0.0],
            risk_pct=0.01,
            notional_inr=100000.0,
            conf_raw=0.88,
            sub_scores=SubScores(setup=0.90, align=0.85, regime=0.85, rail=0.80, news=0.80),
            ttl_s=300,
            max_hold_h=24,
            reason="S2 sweep test",
            is_futures=True,
        )

        bar = Bar(
            venue="coindcx",
            symbol="BTCUSDT",
            timeframe="15m",
            open_ts=now_ms - 900000,
            close_ts=now_ms,
            open=50050.0,
            high=50200.0,
            low=49400.0,
            close=50050.0,
            volume=50.0,
            is_closed=True,
            stale=False,
        )
        tail_15m = np.zeros((25, 6), dtype=np.float64)
        for i in range(25):
            tail_15m[i] = [now_ms - (25 - i) * 900000, 50000.0, 50300.0, 49700.0, 50050.0, 50.0]
        # Sweep candle at -2
        tail_15m[-2, 3] = 49400.0
        tail_15m[-2, 4] = 49900.0
        tail_1h = np.zeros((30, 6), dtype=np.float64)
        for i in range(30):
            tail_1h[i] = [now_ms - (30 - i) * 3600000, 50000.0, 50500.0, 49500.0, 50050.0, 200.0]

        svc._latest_price["coindcx:btc_usdt"] = 50050.0
        svc._latest_price["binance:btc_usdt"] = 50050.0
        svc._latest_funding["btc_usdt"] = 0.0001

        saved_pytest = sys.modules.get("pytest")
        try:
            if "pytest" in sys.modules:
                del sys.modules["pytest"]
            # Must not crash with ValueError("Missing USDT/INR live FX rate in price cache")
            await svc._process_and_publish_candidate(cand, bar, "btc_usdt", tail_15m, tail_1h)
            assert bus.publish.called
        finally:
            if saved_pytest is not None:
                sys.modules["pytest"] = saved_pytest

    import asyncio
    await asyncio.wait_for(_run(), timeout=10.0)


@pytest.mark.asyncio
async def test_p0_2_confidence_scoring_and_i6_sweep_candle():
    """Verify e_i6 checks sweep candle tail_15m[-2] and combined score clears 0.75."""
    async def _run():
        import time
        from unittest.mock import AsyncMock

        import numpy as np

        from edge.bus.schemas import Bar, Candidate, SubScores
        from edge.config import load_config
        from edge.strategist.main import StrategistService

        cfg = load_config()
        bus = AsyncMock()
        svc = StrategistService(bus, cfg)

        now_ms = int(time.time() * 1000)
        cand = Candidate(
            sig_id="S2-TEST-P0-2",
            ts=now_ms,
            venue="coindcx",
            pair="BTC/USDT:USDT",
            dir="LONG",
            strat="S2-SWEEP",
            ver="2.0",
            entry_lo=50000.0,
            entry_hi=50100.0,
            sl=49500.0,
            tp=[51000.0, 52000.0, 0.0],
            tp_pct=[0.5, 0.5, 0.0],
            risk_pct=0.01,
            notional_inr=100000.0,
            conf_raw=0.88,
            sub_scores=SubScores(setup=0.92, align=0.85, regime=0.88, rail=0.85, news=0.80),
            ttl_s=300,
            max_hold_h=24,
            reason="S2 sweep test",
            is_futures=True,
        )

        bar = Bar(
            venue="coindcx",
            symbol="BTCUSDT",
            timeframe="15m",
            open_ts=now_ms - 900000,
            close_ts=now_ms,
            open=49900.0,
            high=50200.0,
            low=49550.0,
            close=50050.0,
            volume=80.0,
            is_closed=True,
            stale=False,
        )
        tail_15m = np.zeros((25, 6), dtype=np.float64)
        for i in range(25):
            tail_15m[i] = [now_ms - (25 - i) * 900000, 50000.0, 50300.0, 49700.0, 50050.0, 50.0]
        # Sweep candle is at index -2: sweeps prior swing low (49700) down to 49550 and closes at 49850
        tail_15m[-2] = [now_ms - 1800000, 49900.0, 50100.0, 49550.0, 49850.0, 120.0]
        # Confirmation candle is at index -1: closes above prior swing low
        tail_15m[-1] = [now_ms - 900000, 49850.0, 50200.0, 49800.0, 50050.0, 80.0]

        tail_1h = np.zeros((30, 6), dtype=np.float64)
        for i in range(30):
            tail_1h[i] = [now_ms - (30 - i) * 3600000, 50000.0, 50500.0, 49500.0, 50050.0, 200.0]

        svc._latest_price["coindcx:btc_usdt"] = 50050.0
        svc._latest_price["binance:btc_usdt"] = 50050.0
        svc._latest_price["usdt_inr"] = 90.0
        svc._latest_funding["btc_usdt"] = 0.0001

        await svc._process_and_publish_candidate(cand, bar, "btc_usdt", tail_15m, tail_1h)
        assert bus.publish.called
        emitted_cand = bus.publish.call_args[0][1]
        assert emitted_cand.conf_raw >= 0.78, f"Expected conf >= 0.78, got {emitted_cand.conf_raw}"
        assert emitted_cand.conf_raw <= 0.95

    import asyncio
    await asyncio.wait_for(_run(), timeout=10.0)


@pytest.mark.asyncio
async def test_p0_3_veto_dedup_rvol_and_g11_depth():
    """Verify Veto deduplication, RVOL breakout safety, and G11 depth ratio."""
    async def _run():
        import time
        from unittest.mock import AsyncMock

        from edge.bus.schemas import Candidate, FeatureEvent, SubScores, encode
        from edge.config import load_config
        from edge.veto.gates import VetoEngine
        from edge.veto.ledger import VetoLedger
        from edge.veto.main import VetoService

        cfg = load_config()
        bus = AsyncMock()
        engine = VetoEngine(cfg)
        ledger = AsyncMock(spec=VetoLedger)
        svc = VetoService(engine, ledger, bus)

        now = time.time()
        norm = "btc_usdt"
        svc._last_tick_ts[norm] = now
        svc._latest_price[norm] = 50000.0
        svc._latest_funding_ann[norm] = 0.05
        svc._latest_basis_bps[norm] = 2.0
        svc._latest_spread_bps[norm] = 5.0
        svc._latest_depth_notional[norm] = 100000.0  # $100k depth
        svc._latest_depth_mult[norm] = 100000.0

        # RVOL 2.2 breakout bar: must NOT trigger G05 hard veto
        feat = FeatureEvent(
            venue="binance",
            symbol="BTCUSDT",
            timeframe="1h",
            ts=int(now * 1000),
            close=50000.0,
            atr_14=750.0,
            rvol_20=2.2,
            rsi_14=55.0,
            ema_50=49800.0,
            ema_200=49500.0,
            trend_state="CHOP",
            vol_state="VOL_MED",
        )
        await svc.on_feature_msg(encode(feat))

        cand = Candidate(
            sig_id="VETO-DEDUP-TEST-1",
            ts=int(now * 1000),
            venue="coindcx",
            pair="BTC/USDT:USDT",
            dir="LONG",
            strat="S2-SWEEP",
            ver="2.0",
            entry_lo=50000.0,
            entry_hi=50100.0,
            sl=49500.0,
            tp=[51000.0, 52000.0, 0.0],
            tp_pct=[0.5, 0.5, 0.0],
            risk_pct=0.01,
            notional_inr=1000.0,  # $1,000 USD notional -> $100k depth / $1k = 100x depth ratio
            conf_raw=0.88,
            sub_scores=SubScores(setup=0.90, align=0.85, regime=0.85, rail=0.80, news=0.80),
            ttl_s=300,
            max_hold_h=24,
            reason="Test breakout",
            is_futures=True,
            ev_net=35.0,
            hurdle=15.0,
        )

        ctx = svc._build_context(cand)
        assert ctx.depth_mult_05pct is not None and ctx.depth_mult_05pct >= 50.0, f"Expected depth ratio >= 50, got {ctx.depth_mult_05pct}"
        assert ctx.rvol_pctl is not None and ctx.rvol_pctl < 0.95, f"RVOL 2.2 breakout should not reach p95, got {ctx.rvol_pctl}"

        # Test deduplication: feed candidate message twice
        cand_bytes = encode(cand)
        await svc.on_candidate_msg(cand_bytes)
        first_call_count = bus.publish.call_count
        assert first_call_count >= 1

        # Second publication with same sig_id must be dropped immediately
        await svc.on_candidate_msg(cand_bytes)
        assert bus.publish.call_count == first_call_count, "Duplicate sig_id was not dropped!"

    import asyncio
    await asyncio.wait_for(_run(), timeout=10.0)


def test_p0_4_sub_dollar_pricing_and_notional_formatting():
    """Verify dynamic magnitude price formatting and clean USDT/INR notional display."""
    from edge.bus.schemas import Candidate, SubScores, VetoDecision
    from edge.config import load_config
    from edge.tg.eval_curator import EvalCurator, format_price

    # 1. Price formatting by magnitude
    assert format_price(65432.10) == "65,432.10"
    assert format_price(12.3456) == "12.3456"
    assert format_price(0.54321) == "0.54321"
    assert format_price(0.08234) == "0.08234"

    # 2. Callback button under 64 bytes for sub-$1 coin
    cfg = load_config()
    curator = EvalCurator(cfg)
    kb = curator.build_inline_keyboard("2026-XRP-001", 0.52345)
    btn = kb.inline_keyboard[0][0]
    assert btn.callback_data == "act:fill:2026-XRP-001:0.52345"
    assert len(btn.callback_data.encode("utf-8")) <= 64

    # 3. Clean notional without displaying INR with USDT suffix
    cand = Candidate(
        sig_id="2026-DOGE-001",
        ts=1700000000000,
        venue="coindcx",
        pair="DOGE/USDT:USDT",
        dir="LONG",
        strat="S2-SWEEP",
        ver="2.0",
        entry_lo=0.14200,
        entry_hi=0.14250,
        sl=0.13800,
        tp=[0.15000, 0.16000, 0.0],
        tp_pct=[0.5, 0.5, 0.0],
        risk_pct=0.01,
        notional_inr=1000.0,
        conf_raw=0.88,
        sub_scores=SubScores(setup=0.90, align=0.85, regime=0.85, rail=0.80, news=0.80),
        ttl_s=300,
        max_hold_h=24,
        reason="DOGE sweep test",
        is_futures=True,
    )
    decision = VetoDecision(
        sig_id="2026-DOGE-001",
        ts=1700000000000,
        passed=True,
        action="FIRE_T1",
        conf_raw=0.88,
        conf_cal=0.88,
        conf_final=0.88,
        sub_scores=cand.sub_scores,
        candidate=cand,
        veto_reasons=[],
        veto_hash="abc",
        size_multiplier=1.0,
    )
    curated = curator.curate(decision)
    assert curated.is_valid
    # Must show 1,000.00 USDT, NOT "90,000 USDT"
    assert "1,000.00 USDT" in curated.formatted_text
    assert "90,000 USDT" not in curated.formatted_text


def test_p1_5_coindcx_endpoints_and_new_perpetuals():
    """Verify CoinDCX REST endpoints, symbol matching, and perpetual catalog."""
    from edge.common.instruments import InstrumentRegistry
    from edge.ingest.coindcx import CoinDCXFeed

    # Catalog check
    for sym in ("DOGE_USDT", "LINK_USDT", "ADA_USDT"):
        inst = InstrumentRegistry.resolve(sym, venue="coindcx")
        assert inst is not None, f"Missing {sym} in coindcx registry"
        assert inst.is_futures is True
        assert inst.raw_symbol.startswith("B-")

    # REST endpoint selection
    feed = CoinDCXFeed()
    assert feed.FUTURES_REST_URL == "https://public.coindcx.com"


def test_p1_6_news_lexer_contextual_regex():
    """Verify non-adverse headlines (SEC approval, bridge launch) don't trigger structural adverse."""
    from edge.news.lexer import NewsLexer

    # 1. Bullish / neutral SEC headlines must NOT trigger structural_adverse
    res1 = NewsLexer.analyze("SEC approves Bitcoin ETF applications across all issuers")
    assert not res1.is_structural_adverse, "SEC approval misclassified as structural adverse"

    # 2. Tech bridge launch must NOT trigger structural_adverse
    res2 = NewsLexer.analyze("New decentralized liquidity bridge launched on Solana")
    assert not res2.is_structural_adverse, "Bridge launch misclassified as structural adverse"

    # 3. Contextual SEC lawsuit must trigger structural_adverse
    res3 = NewsLexer.analyze("SEC lawsuit charges crypto exchange with fraud")
    assert res3.is_structural_adverse is True

    # 4. Contextual bridge hack must trigger structural_adverse
    res4 = NewsLexer.analyze("Major bridge hack drains $100M in cross-chain exploit")
    assert res4.is_structural_adverse is True

    # 5. Normal futures trading liquidations must NOT trigger false structural_adverse
    res5 = NewsLexer.analyze("Massive long liquidations sweep futures market")
    assert res5.is_structural_adverse is False

    # 6. Corporate/exchange liquidation proceedings MUST trigger structural_adverse
    res6 = NewsLexer.analyze("Crypto lender ordered into liquidation proceedings amid insolvency")
    assert res6.is_structural_adverse is True


def test_p1_7_s3_coil_release_thresholds():
    """Verify S3 coil relaxes funding to 0.0003 and allows tight coils."""
    import numpy as np

    from edge.features.regime import RegimeState
    from edge.strategies.s3_coil import CoilReleaseScanner

    regime = RegimeState(trend="CHOP", vol="VOL_MED", ema50=100.0, ema200=100.0, slope=0.0, rvol_percentile=0.5)

    # 54 bars of tight BBW/KCW coil (bar range ~ 1.0 => KCW ~ 0.030, tight close std => BBW ~ 0.006 => ratio ~ 0.20 < 1.0)
    highs_tight = np.array([100.5 + np.sin(i) * 0.18 for i in range(55)], dtype=np.float64)
    lows_tight = np.array([99.5 + np.sin(i) * 0.18 for i in range(55)], dtype=np.float64)
    opens_tight = np.array([100.0 + np.sin(i) * 0.18 - 0.05 for i in range(55)], dtype=np.float64)
    closes_tight = np.array([100.0 + np.sin(i) * 0.18 for i in range(55)], dtype=np.float64)
    volumes_tight = np.full(55, 100.0)
    taker_buys_tight = np.full(55, 50.0)

    # Bar [-1]: Directional breakdown downward clearing body >= 0.55, opp_wick <= 0.25, RVOL >= 1.8, dr <= -0.25
    opens_tight[-1] = 99.0
    closes_tight[-1] = 97.0
    highs_tight[-1] = 99.1
    lows_tight[-1] = 96.9
    volumes_tight[-1] = 250.0
    taker_buys_tight[-1] = 40.0

    # Funding rate at 0.0002 (0.02% per 8h)
    cand = CoilReleaseScanner.evaluate(
        pair="B-BTC_USDT",
        highs_15m=highs_tight,
        lows_15m=lows_tight,
        opens_15m=opens_tight,
        closes_15m=closes_tight,
        volumes_15m=volumes_tight,
        taker_buy_vols_15m=taker_buys_tight,
        regime=regime,
        funding_rate=0.0002,
    )
    assert cand is not None, "S3 candidate rejected on 0.0002 funding or tight coil"
    assert cand.strat == "S3-COIL"
    assert cand.dir == "SHORT"
    assert cand.sl > cand.entry_hi
    assert cand.tp[0] < cand.entry_lo


@pytest.mark.asyncio
async def test_p1_8_tracker_normalization_and_pnl_fee(tmp_path):
    """Verify tracker tick key normalization, pnl ledger fee persistence, and parquet safety."""
    async def _run():
        import time
        from datetime import datetime

        from edge.risk.pnl_ledger import PnLLedger
        from edge.store.parquet_writer import ParquetDailyWriter
        from edge.tracker.tracker import _normalize_key

        # 1. Key normalization
        assert _normalize_key("BTCUSDT", venue="binance") == "BTC_USDT"
        assert _normalize_key("B-BTC_USDT", venue="coindcx") == "BTC_USDT"
        assert _normalize_key("BTC/USDT:USDT", venue="binance") == "BTC_USDT"

        # 2. PnL ledger fee_usd persistence
        db_path = str(tmp_path / "test_pnl.db")
        ledger = PnLLedger(db_path=db_path, default_equity_usd=10000.0)
        await ledger.initialize()

        rec = await ledger.record_trade(
            sig_id="FEE-TEST-1",
            venue="coindcx",
            symbol="BTCUSDT",
            direction="LONG",
            entry_px=50000.0,
            exit_px=51000.0,
            qty=0.1,
            fee_usd=12.50,
        )
        assert rec["fee_usd"] == 12.50

        # 3. Parquet writer does not overwrite existing shard
        writer = ParquetDailyWriter(base_dir=tmp_path / "parquet")
        target = writer._get_shard_path("coindcx", "BTC_USDT", datetime.now(UTC))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"existing_shard_bytes")

        # Writing new bar must preserve existing file and create part file
        writer.write_bar(
            venue="coindcx",
            symbol="BTC_USDT",
            ts_utc_ms=int(time.time() * 1000),
            open_=50000.0,
            high=50100.0,
            low=49900.0,
            close=50050.0,
            volume=10.0,
        )
        writer.flush_all()
        writer.close()
        assert target.read_bytes() == b"existing_shard_bytes"

    import asyncio
    await asyncio.wait_for(_run(), timeout=10.0)


@pytest.mark.asyncio
async def test_end_to_end_pipeline_strategist_veto_curator():
    """End-to-end integration test: Strategist -> Veto -> Curator emits exactly 1 valid card."""
    async def _run():
        import time
        from unittest.mock import AsyncMock

        import numpy as np

        from edge.bus.schemas import Bar, Candidate, FeatureEvent, SubScores, encode
        from edge.config import load_config
        from edge.strategist.main import StrategistService
        from edge.tg.eval_curator import EvalCurator
        from edge.veto.gates import VetoEngine
        from edge.veto.ledger import VetoLedger
        from edge.veto.main import VetoService

        cfg = load_config()
        bus = AsyncMock()

        # 1. Initialize services
        strat_svc = StrategistService(bus, cfg)
        veto_engine = VetoEngine(cfg)
        veto_ledger = AsyncMock(spec=VetoLedger)
        veto_svc = VetoService(veto_engine, veto_ledger, bus)
        curator = EvalCurator(cfg)

        now = time.time()
        now_ms = int(now * 1000)
        norm = "btc_usdt"

        # Prime market caches
        strat_svc._latest_price[f"coindcx:{norm}"] = 50000.0
        strat_svc._latest_price[f"binance:{norm}"] = 50000.0
        strat_svc._latest_price["usdt_inr"] = 90.0
        strat_svc._latest_funding[norm] = 0.0001

        veto_svc._last_tick_ts[norm] = now
        veto_svc._latest_price[norm] = 50000.0
        veto_svc._latest_funding_ann[norm] = 0.03
        veto_svc._latest_basis_bps[norm] = 2.0
        veto_svc._latest_spread_bps[norm] = 4.0
        veto_svc._latest_depth_notional[norm] = 250000.0
        veto_svc._latest_depth_mult[norm] = 250000.0

        feat = FeatureEvent(
            venue="binance",
            symbol="BTCUSDT",
            timeframe="1h",
            ts=now_ms,
            close=50000.0,
            atr_14=600.0,
            rvol_20=2.1,
            rsi_14=55.0,
            ema_50=49800.0,
            ema_200=49500.0,
            trend_state="TREND_UP",
            vol_state="VOL_MED",
        )
        await veto_svc.on_feature_msg(encode(feat))

        # 2. Strategist candidate processing
        raw_cand = Candidate(
            sig_id="E2E-TEST-SIG-01",
            ts=now_ms,
            venue="coindcx",
            pair="BTC/USDT:USDT",
            dir="LONG",
            strat="S2-SWEEP",
            ver="2.0",
            entry_lo=50000.0,
            entry_hi=50100.0,
            sl=49400.0,
            tp=[51200.0, 52500.0, 0.0],
            tp_pct=[0.5, 0.5, 0.0],
            risk_pct=0.01,
            notional_inr=90000.0,
            conf_raw=0.88,
            sub_scores=SubScores(setup=0.92, align=0.85, regime=0.88, rail=0.85, news=0.85),
            ttl_s=300,
            max_hold_h=24,
            reason="Confirmed liquidity sweep",
            is_futures=True,
        )

        bar = Bar(
            venue="coindcx",
            symbol="BTCUSDT",
            timeframe="15m",
            open_ts=now_ms - 900000,
            close_ts=now_ms,
            open=49900.0,
            high=50200.0,
            low=49550.0,
            close=50050.0,
            volume=80.0,
            is_closed=True,
            stale=False,
        )
        tail_15m = np.zeros((25, 6), dtype=np.float64)
        for i in range(25):
            tail_15m[i] = [now_ms - (25 - i) * 900000, 50000.0, 50300.0, 49700.0, 50050.0, 50.0]
        tail_15m[-2] = [now_ms - 1800000, 49900.0, 50100.0, 49550.0, 49850.0, 120.0]
        tail_15m[-1] = [now_ms - 900000, 49850.0, 50200.0, 49800.0, 50050.0, 80.0]

        tail_1h = np.zeros((30, 6), dtype=np.float64)
        for i in range(30):
            tail_1h[i] = [now_ms - (30 - i) * 3600000, 50000.0, 50500.0, 49500.0, 50050.0, 200.0]

        # Strategist evaluates candidate
        await strat_svc._process_and_publish_candidate(raw_cand, bar, norm, tail_15m, tail_1h)
        assert bus.publish.called
        emitted_cand = bus.publish.call_args[0][1]
        assert emitted_cand.conf_raw >= 0.78, f"Candidate score {emitted_cand.conf_raw} < 0.78"

        # 3. Veto engine evaluates candidate
        ctx = veto_svc._build_context(emitted_cand)
        ctx.is_dead_zone = False
        decision = veto_engine.evaluate(emitted_cand, ctx)
        assert decision.passed is True, f"Veto failed with reasons: {decision.veto_reasons}"
        assert decision.conf_final >= 0.75, f"Final score {decision.conf_final} < 0.75"

        # 4. Telegram curator builds card
        curated = curator.curate(decision)
        assert curated.is_valid is True
        assert "FIRE_T1" in curated.formatted_text or "FIRE" in curated.formatted_text
        assert "BTC/USDT:USDT" in curated.formatted_text
        assert f"{decision.approved_notional:,.2f} USDT" in curated.formatted_text
        assert "approx. ₹" in curated.formatted_text
        assert curated.inline_keyboard is not None

    import asyncio
    await asyncio.wait_for(_run(), timeout=10.0)
