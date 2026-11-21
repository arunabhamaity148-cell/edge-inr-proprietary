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

