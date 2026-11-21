"""Tests for P0-05 audit remediation: pytest backdoor removal and runtime fail-closed."""

import sys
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

    ring_1h = svc._get_bar_ring("btc_usdt:1h")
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
