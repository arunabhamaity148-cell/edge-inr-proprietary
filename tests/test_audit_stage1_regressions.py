"""Regression tests for confirmed Stage-1 audit defects."""

from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path

import pytest

from edge.bus.schemas import Candidate, SubScores
from edge.common.loop import setup_event_loop
from edge.config import EdgeConfig, RiskLimitsConfig
from edge.execution.coindcx_feasibility import evaluate_coindcx_feasibility
from edge.store.mfe_mae import MfeMaeTracker
from edge.store.sqlite_util import sqlite_connection
from edge.tracker.tracker import TradeTracker
from edge.veto.gates import GateContext, VetoEngine
from edge.veto.shadow_outcomes import ShadowOutcomeTracker


def _cand(**kwargs) -> Candidate:
    base = dict(
        sig_id="AUD-1",
        ts=int(time.time() * 1000),
        venue="binance",
        pair="BTC_USDT",
        dir="LONG",
        strat="S1-BASIS",
        ver="2.0",
        entry_lo=100.0,
        entry_hi=100.0,
        sl=99.9,
        tp=[101.0, 102.0],
        tp_pct=[0.5, 0.5],
        risk_pct=0.005,
        notional_inr=1000.0,
        conf_raw=0.90,
        sub_scores=SubScores(0.9, 0.9, 0.9, 0.9, 0.9),
        ttl_s=300,
        max_hold_h=12,
        reason="audit",
        ev_net=30.0,
        hurdle=15.0,
        is_futures=True,
    )
    base.update(kwargs)
    return Candidate(**base)


def test_min_sl_gate_uses_candidate_entry_zone() -> None:
    engine = VetoEngine(EdgeConfig(risk=RiskLimitsConfig(max_risk_pct=0.02)))
    decision = engine.evaluate(_cand(), GateContext.create_valid())
    assert decision.passed is False
    assert any("VETO_SL_TOO_TIGHT" in r for r in decision.veto_reasons)


def test_sqlite_connection_closes_file_descriptor(tmp_path: Path) -> None:
    db_path = tmp_path / "close.db"
    before = len(os.listdir("/proc/self/fd"))
    held: list[sqlite3.Connection] = []
    for _ in range(15):
        with sqlite_connection(db_path) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS t(x INTEGER)")
            held.append(conn)
    for conn in held:
        with pytest.raises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")
    after = len(os.listdir("/proc/self/fd"))
    assert after <= before + 2


def test_mfe_and_shadow_connections_close(tmp_path: Path) -> None:
    mfe = MfeMaeTracker(str(tmp_path / "mfe.db"))
    mfe.record_signal("S1", "S1-BASIS", "BTC_USDT", "LONG", 100.0, 99.0)
    assert mfe.update_price("BTC_USDT", 101.0) == 1
    shadow = ShadowOutcomeTracker(str(tmp_path / "shadow.db"))
    assert shadow._ok is True
    before = len(os.listdir("/proc/self/fd"))
    for i in range(20):
        mfe.update_price("BTC_USDT", 100.0 + i * 0.01)
    after = len(os.listdir("/proc/self/fd"))
    assert after <= before + 2


def test_setup_event_loop_does_not_emit_uvloop_deprecation(recwarn: pytest.WarningsRecorder) -> None:
    setup_event_loop()
    assert not any("uvloop.install()" in str(w.message) for w in recwarn.list)


def test_coindcx_feasibility_marks_missing_price_unverified() -> None:
    feas = evaluate_coindcx_feasibility(
        pair="BTC_USDT",
        direction="LONG",
        entry_lo=100.0,
        entry_hi=101.0,
        sl=98.0,
        tp1=104.0,
        tp2=106.0,
        max_chase_px=101.5,
        binance_ref_px=100.5,
        coindcx_px=None,
        ttl_s=300,
    )
    assert feas.instrument == "B-BTC_USDT"
    assert feas.coindcx_price_status == "UNVERIFIED"
    assert "COINDCX_PRICE_UNVERIFIED" in feas.skip_reasons
    assert feas.qty_step == 0.001
    assert feas.taker_fee_bps == pytest.approx(5.9)


def test_coindcx_ada_quantity_step_matches_live_spec() -> None:
    from edge.common.instruments import InstrumentRegistry

    inst = InstrumentRegistry.resolve("B-ADA_USDT", venue="coindcx")
    assert inst is not None
    assert inst.step_size == 1.0


@pytest.mark.asyncio
async def test_duplicate_fill_does_not_overwrite_active_entry(tmp_path: Path) -> None:
    from edge.store.db import Database

    db = Database(tmp_path / "dup.db")
    await db.init_db()
    tracker = TradeTracker(db=db)
    await tracker.register_signal(
        {
            "sig_id": "DUP-1",
            "pair": "BTC_USDT",
            "venue": "coindcx",
            "dir": "LONG",
            "entry_lo": 100.0,
            "entry_hi": 100.0,
            "sl": 95.0,
            "tp1": 110.0,
            "tp2": 120.0,
            "ttl_s": 300,
            "ts_utc": int(time.time() * 1000),
            "approved_notional": 1000.0,
        }
    )
    assert await tracker.confirm_fill("DUP-1", fill_price=100.0, fill_qty=10.0) is True
    assert await tracker.confirm_fill("DUP-1", fill_price=80.0, fill_qty=10.0) is False
    assert tracker._active_trades["DUP-1"]["entry_price"] == 100.0
