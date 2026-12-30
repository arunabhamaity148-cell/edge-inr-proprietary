"""PR14: S7 experimental marker and unchanged veto path."""

from __future__ import annotations

import time

from edge.bus.schemas import Candidate, SubScores, TrackerEvent, VetoDecision
from edge.config import EdgeConfig, load_config
from edge.ingest.binance import BinanceFeed
from edge.strategies.candidate_util import build_candidate
from edge.tg.bot import format_tracker_alert
from edge.tg.eval_curator import EvalCurator
from edge.veto.gates import ACTIVE_HARD_GATES, GateContext, VetoEngine


def _s7_candidate() -> Candidate:
    cand = build_candidate(
        strat="S7-CASCADE",
        pair="BTC/USDT",
        direction="LONG",
        entry=100.0,
        sl=98.0,
        tp1_r=1.5,
        tp2_r=2.5,
        ttl_s=1500,
        max_hold_h=4,
        reason="S7 test",
        now_ms=int(time.time() * 1000),
        risk_cfg=None,
        atr_15=1.0,
        feature_vector=[1.0],
    )
    assert cand is not None
    return cand


def test_only_s7_flag_is_on() -> None:
    cfg = load_config("config/edge.yaml")
    assert cfg.edges_2027.s7_cascade_enabled is True
    assert cfg.edges_2027.s8_funding_oi_enabled is False
    assert cfg.edges_2027.s9_inr_flow_enabled is False
    assert cfg.edges_2027.s10_macro_session_enabled is False
    assert cfg.veto.budget_q_min == 62.0
    assert cfg.sniper_v13.max_daily_signals == 3


def test_s7_card_and_alert_carry_unproven_marker() -> None:
    cand = _s7_candidate()
    decision = VetoDecision(
        sig_id=cand.sig_id,
        ts=cand.ts,
        passed=True,
        action="FIRE_T1",
        conf_raw=0.86,
        conf_cal=0.86,
        conf_final=0.86,
        sub_scores=cand.sub_scores,
        candidate=cand,
        size_multiplier=1.0,
        approved_notional=1000.0,
        approved_risk_pct=0.005,
    )
    card = EvalCurator(EdgeConfig()).curate(decision, binance_ref_px=100.0, coindcx_px=100.0).formatted_text
    assert "🧪 UNPROVEN · no backtest" in card
    assert "<script>" not in card

    alert = format_tracker_alert(
        TrackerEvent(
            sig_id=cand.sig_id,
            state="SL_HIT",
            symbol="BTC/USDT",
            dir="LONG",
            current_price=98.0,
            entry_price=100.0,
            current_sl=98.0,
            tp1=103.0,
            tp2=105.0,
            r_multiple=-1.0,
            message="SL",
            ts=1,
        )
    )
    assert "🧪 UNPROVEN · no backtest" in alert


def test_s7_candidate_still_hits_veto_budget_and_b0() -> None:
    cfg = load_config("config/edge.yaml")
    engine = VetoEngine(cfg)
    cand = _s7_candidate()
    assert cand.strat == "S7-CASCADE"
    assert len(ACTIVE_HARD_GATES) == 17

    blocked = engine.evaluate(cand, GateContext.create_valid(funding_rate_ann=0.50))
    assert blocked.passed is False
    assert any("G01" in reason for reason in blocked.veto_reasons)

    tight = build_candidate(
        strat="S7-CASCADE",
        pair="BTC/USDT",
        direction="LONG",
        entry=100.0,
        sl=99.95,
        tp1_r=1.5,
        tp2_r=2.5,
        ttl_s=1500,
        max_hold_h=4,
        reason="tight",
        now_ms=1,
        risk_cfg=cfg.risk,
        atr_15=1.0,
        feature_vector=[],
    )
    assert tight is None

    engine.budget_controller._max_daily_signals = 3
    now_s = time.time()
    for i in range(3):
        engine.budget_controller.record_signal("ETH/USDT", "LONG", "S1-BASIS", now_s - i)
    ok, reasons, q_min = engine.budget_controller.check(
        pair="BTC/USDT",
        direction="LONG",
        strat="S7-CASCADE",
        q_score=90.0,
        now_s=now_s,
        is_ist_dead_zone=False,
    )
    assert q_min >= 62.0
    assert ok is False
    assert any("BUDGET_MAX_DAILY_SIGNALS" in reason for reason in reasons)


def test_force_order_shares_market_socket_and_backoff() -> None:
    feed = BinanceFeed(symbols=["BTCUSDT"], timeframes=["5m"], mock_mode=True)
    url = feed.build_market_stream_url()
    assert "!forceOrder@arr" in url
    assert feed.build_public_stream_url().count("forceOrder") == 0
    from pathlib import Path

    source = Path("edge/ingest/binance.py").read_text(encoding="utf-8")
    assert "backoff_max = 60.0" in source
    assert "current_backoff * backoff_factor" in source
