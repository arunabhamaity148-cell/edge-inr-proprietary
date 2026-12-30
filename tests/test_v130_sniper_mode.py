"""Unit tests for EDGE | INR Quant v1.3.0 High-Accuracy Sniper Mode."""

from __future__ import annotations

import asyncio
import math
import time
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import numpy as np
import pytest

from edge.bus.schemas import Bar, Candidate, SubScores, VetoDecision
from edge.config import SniperV13Config, load_config
from edge.features.indicators import compute_ker, compute_wick_and_clv
from edge.features.sniper_edges import (
    BTCLeadLagSnapshot,
    BTCLeadLagState,
    MicrostructureSnapshot,
    compute_sniper_absorption,
    compute_structural_sl_corridor,
    evaluate_btc_lead_lag_veto,
)
from edge.scoring.calibration import CompositeScorer
from edge.strategies.confluence import MultiStrategyConfluenceTracker
from edge.strategies.s2_sweep import SweepFailScanner
from edge.strategies.s3_coil import CoilReleaseScanner
from edge.strategies.s5_vwap import S5VWAPScanner
from edge.strategies.s6_orb import S6ORBScanner
from edge.tg.bot import TelegramBridge, format_tracker_alert
from edge.tg.eval_curator import EvalCurator
from edge.tracker.state_machine import TradeState, TradeStateMachine
from edge.tracker.tracker import TradeTracker
from edge.veto.gates import BudgetController, GateContext, VetoEngine


def _make_cand(
    *,
    pair: str = "SOLUSDT",
    direction: str = "SHORT",
    strat: str = "S5-VWAP",
    entry: float = 100.0,
    sl: float = 101.6,
    tp1: float = 98.08,
    tp2: float = 96.8,
    tp_pct: list[float] | None = None,
    conf_raw: float = 0.90,
    sub_scores: SubScores | None = None,
    atr_15: float = 0.8,
) -> Candidate:
    return Candidate(
        sig_id=f"V13-{strat}-{pair}-{int(time.time() * 1000)}",
        ts=int(time.time() * 1000),
        venue="coindcx",
        pair=pair,
        dir=direction,
        strat=strat,
        ver="3.0",
        entry_lo=entry * 0.9995,
        entry_hi=entry * 1.0005,
        sl=sl,
        tp=[tp1, tp2, 0.0],
        tp_pct=tp_pct if tp_pct is not None else [1.0, 0.0, 0.0],
        risk_pct=0.005,
        notional_inr=5000.0,
        conf_raw=conf_raw,
        sub_scores=sub_scores or SubScores(setup=0.90, align=0.88, regime=0.86, rail=0.88, news=0.95),
        ttl_s=300,
        max_hold_h=12,
        reason="v1.3 sniper test",
        is_futures=True,
        ev_net=25.0,
        hurdle=15.0,
        atr_15=atr_15,
    )


def test_v13_config_sniper_block_and_xau_protection() -> None:
    cfg = load_config("config/edge.yaml")
    # Preserve v1.1.1 / v1.2.0 / T4_GOLD guardrails
    assert cfg.risk.max_cost_ratio == 0.20
    assert cfg.risk.tier_sl_floor_bps["T4_GOLD"] == 25.0
    assert cfg.risk.rt_cost_bps["T4_GOLD"] == 4.9
    assert cfg.risk.tier_ev_hurdle_bps["T4_GOLD"] == 6.5
    # Verify v1.3 Sniper block
    s13 = cfg.sniper_v13
    assert s13.enabled is True
    assert s13.fire_t1_min_score == 85.0
    assert s13.send_t2_to_telegram is False
    assert s13.max_daily_signals == 3
    assert s13.symbol_cooldown_minutes == 90
    assert s13.global_cooldown_minutes == 30
    assert s13.min_liq_buffer_ratio == 2.30
    assert s13.be_offset_r == 0.12
    assert s13.time_stop_hours == 4.0


def test_v13_btc_lead_lag_veto_altcoins_btc_and_xau_exempt() -> None:
    state = BTCLeadLagState(cooldown_s=900.0, breadth_return_15m_pct=0.0035)
    base_ms = 1_752_552_000_000
    # Feed 30 calm 1m BTC bars around 100,000, then a sharp 5m bull impulse
    px = 100000.0
    for i in range(30):
        px += (15.0 if i % 2 == 0 else -14.0)
        state.on_bar(
            symbol="BTCUSDT",
            timeframe="1m",
            close=px,
            volume=100.0,
            taker_buy_vol=50.0,
            close_ts=base_ms + i * 60_000,
        )
    # 5m bull impulse with strong aggressive buying
    for j in range(1, 6):
        px += 120.0
        state.on_bar(
            symbol="BTCUSDT",
            timeframe="1m",
            close=px,
            volume=200.0,
            taker_buy_vol=150.0,
            close_ts=base_ms + (30 + j) * 60_000,
        )
    snap = state.snapshot(now_s=(base_ms + 35 * 60_000) / 1000.0)
    assert snap.is_ready is True
    assert snap.z_btc_5m >= 1.50
    assert snap.dr_btc_5m >= 0.22

    # Non-BTC altcoin SHORT vetoed; LONG allowed
    v_alt_short, r_short = evaluate_btc_lead_lag_veto("SOLUSDT", "SHORT", snap)
    assert v_alt_short is True and "VETO_BTC_BULL_IMPULSE" in r_short
    v_alt_long, _ = evaluate_btc_lead_lag_veto("SOLUSDT", "LONG", snap)
    assert v_alt_long is False

    # BTCUSDT counter-impulse SHORT vetoed
    v_btc_short, _ = evaluate_btc_lead_lag_veto("BTCUSDT", "SHORT", snap)
    assert v_btc_short is True

    # XAUUSDT (T4_GOLD) is strictly exempt
    v_xau, _ = evaluate_btc_lead_lag_veto("XAUUSDT", "SHORT", snap)
    assert v_xau is False

    # Breadth alone is too noisy on 15m perps (owner decision): it must NOT veto without BTC impulse + flow
    snap_breadth = BTCLeadLagSnapshot(majors_bull_count=4, is_ready=True)
    v_br, _ = evaluate_btc_lead_lag_veto("LINKUSDT", "SHORT", snap_breadth)
    assert v_br is False
    # ...but breadth WITH z_btc_5m > 0.25 and positive dr_btc_5m vetoes altcoin SHORT
    snap_breadth_ok = BTCLeadLagSnapshot(majors_bull_count=4, z_btc_5m=0.30, dr_btc_5m=0.10, is_ready=True)
    v_br2, _ = evaluate_btc_lead_lag_veto("LINKUSDT", "SHORT", snap_breadth_ok)
    assert v_br2 is True

    # Reclaim cooldown vetoes altcoin SHORT
    snap_rec = BTCLeadLagSnapshot(btc_reclaim_bull_active=True, z_btc_5m=0.30, dr_btc_5m=0.10, is_ready=True)
    v_rec, _ = evaluate_btc_lead_lag_veto("ETHUSDT", "SHORT", snap_rec)
    assert v_rec is True
    # reclaim flag alone (no BTC impulse/flow) does not veto (stricter-by-design)
    v_rec0, _ = evaluate_btc_lead_lag_veto("ETHUSDT", "SHORT", BTCLeadLagSnapshot(btc_reclaim_bull_active=True, is_ready=True))
    assert v_rec0 is False

    # Wired inside VetoEngine
    cfg = load_config("config/edge.yaml")
    engine = VetoEngine(cfg)
    dec = engine.evaluate(_make_cand(pair="SOLUSDT", direction="SHORT"), GateContext.create_valid(btc_lead_lag=snap))
    assert dec.passed is False
    assert "G_BTC_LEAD_LAG" in dec.penalties


def test_v13_indicators_ker_wick_clv_and_sniper_absorption() -> None:
    assert compute_ker([100.0 + i for i in range(12)], n=10) == pytest.approx(1.0)
    assert compute_ker([100.0, 101.0] * 6, n=10) < 0.20

    wc_short = compute_wick_and_clv(o=100.4, h=102.0, l=99.8, c=100.0)
    assert wc_short["clv_short"] >= 0.90
    assert wc_short["upper_wick_ratio"] >= 0.70

    wc_long = compute_wick_and_clv(o=100.0, h=100.6, l=98.4, c=100.4)
    assert wc_long["clv_long"] >= 0.90
    assert wc_long["lower_wick_ratio"] >= 0.70

    a_t = compute_sniper_absorption(rvol=1.80, body_eff=0.18, wick_ratio_dir=0.72)
    assert 0.50 <= a_t <= 1.0


def test_v13_s5_vwap_closed_bar_wick_clv_htf_shield_and_single_tp() -> None:
    cfg = load_config("config/edge.yaml")
    s5 = S5VWAPScanner()
    day_ms = int(datetime(2026, 7, 15, 0, 0, tzinfo=UTC).timestamp() * 1000)

    def _bar(idx: int, o: float, h: float, l: float, c: float, vol: float = 100.0, is_closed: bool = True) -> Bar:
        return Bar(
            venue="binance",
            symbol="SOLUSDT",
            timeframe="15m",
            open_ts=day_ms + idx * 900_000,
            close_ts=day_ms + (idx + 1) * 900_000,
            open=o,
            high=h,
            low=l,
            close=c,
            volume=vol,
            taker_buy_vol=vol * 0.5,
            is_closed=is_closed,
        )

    for k in range(18):
        px = 100.0 + (0.15 if k % 2 == 0 else -0.15)
        s5.on_bar_15m(
            pair="SOLUSDT",
            bar=_bar(k, px - 0.1, px + 0.3, px - 0.3, px),
            atr_15=0.8,
            er_16=0.20,
            risk_cfg=cfg.risk,
            sniper_cfg=cfg.sniper_v13,
        )
    # Extension bar (>= +2.2 sigma)
    s5.on_bar_15m(
        pair="SOLUSDT",
        bar=_bar(18, 100.2, 104.8, 100.2, 104.5, vol=20.0),
        atr_15=0.8,
        er_16=0.20,
        risk_cfg=cfg.risk,
        sniper_cfg=cfg.sniper_v13,
    )
    # 1) Unclosed bar MUST be rejected
    unclosed = s5.on_bar_15m(
        pair="SOLUSDT",
        bar=_bar(19, 102.4, 103.5, 102.0, 102.1, vol=180.0, is_closed=False),
        atr_15=0.8,
        dr=-0.30,
        er_16=0.20,
        rvol_tod=1.80,
        risk_cfg=cfg.risk,
        sniper_cfg=cfg.sniper_v13,
    )
    assert unclosed is None

    # 2) Strong 1H uptrend expansion (KER_1H >= 0.35) blocks SHORT fade
    closes_1h_up = [90.0 + i * 1.0 for i in range(15)]
    blocked_htf = s5.on_bar_15m(
        pair="SOLUSDT",
        bar=_bar(19, 102.3, 103.4, 102.0, 102.1, vol=180.0, is_closed=True),
        atr_15=0.8,
        adx_1h=28.0,
        adx_1h_prev=26.0,
        dr=-0.30,
        er_16=0.20,
        rvol_tod=1.80,
        closes_1h=closes_1h_up,
        risk_cfg=cfg.risk,
        sniper_cfg=cfg.sniper_v13,
    )
    assert blocked_htf is None

    # 3) Clean closed-bar rejection with flat 1H -> emits 100% @ 1.2R single TP
    s5_ok = S5VWAPScanner()
    for k in range(18):
        px = 100.0 + (0.15 if k % 2 == 0 else -0.15)
        s5_ok.on_bar_15m(pair="SOLUSDT", bar=_bar(k, px - 0.1, px + 0.3, px - 0.3, px), atr_15=0.8, er_16=0.20, risk_cfg=cfg.risk, sniper_cfg=cfg.sniper_v13)
    s5_ok.on_bar_15m(pair="SOLUSDT", bar=_bar(18, 100.2, 104.8, 100.2, 104.5, vol=20.0), atr_15=0.8, er_16=0.20, risk_cfg=cfg.risk, sniper_cfg=cfg.sniper_v13)
    cand = s5_ok.on_bar_15m(
        pair="SOLUSDT",
        # Reclaim requires |z_vwap| < 2.00. Close 102.1 left z at 2.35 and correctly returned None.
        bar=_bar(19, 102.0, 103.4, 100.9, 101.2, vol=180.0, is_closed=True),
        atr_15=0.8,
        adx_1h=18.0,
        dr=-0.30,
        er_16=0.20,
        rvol_tod=1.85,
        closes_1h=[100.0, 100.2, 99.9, 100.1, 100.0] * 3,
        risk_cfg=cfg.risk,
        sniper_cfg=cfg.sniper_v13,
    )
    assert cand is not None and cand.dir == "SHORT"
    assert cand.tp_pct == [1.0, 0.0, 0.0]
    sl_d = abs(cand.sl - 101.2)
    assert (101.2 - cand.tp[0]) == pytest.approx(1.2 * sl_d, rel=1e-4)


def test_v13_s2_sweep_closed_bar_absorption_penetration_and_single_tp() -> None:
    cfg = load_config("config/edge.yaml")
    n = 25
    opens = np.full(n, 100.0)
    highs = np.full(n, 100.5)
    lows = np.full(n, 99.5)
    closes = np.full(n, 100.0)
    vols = np.full(n, 100.0)
    # Last bar: sweeps above H20=100.5 by 0.55*ATR (~0.55), upper wick >= 65%, closes back inside at 100.1
    opens[-1] = 100.30
    highs[-1] = 101.05
    lows[-1] = 100.00
    closes[-1] = 100.10
    vols[-1] = 220.0

    # Unclosed bar blocked
    assert (
        SweepFailScanner.evaluate(
            pair="SOLUSDT",
            highs_15m=highs,
            lows_15m=lows,
            opens_15m=opens,
            closes_15m=closes,
            volumes_15m=vols,
            adx_1h=20.0,
            absorption_ratio=1.5,
            dr=-0.25,
            rvol_tod=2.0,
            is_closed=False,
            risk_cfg=cfg.risk,
            sniper_cfg=cfg.sniper_v13,
        )
        is None
    )

    cand = SweepFailScanner.evaluate(
        pair="SOLUSDT",
        highs_15m=highs,
        lows_15m=lows,
        opens_15m=opens,
        closes_15m=closes,
        volumes_15m=vols,
        adx_1h=20.0,
        absorption_ratio=1.5,
        dr=-0.25,
        rvol_tod=2.0,
        is_closed=True,
        risk_cfg=cfg.risk,
        sniper_cfg=cfg.sniper_v13,
    )
    assert cand is not None and cand.dir == "SHORT"
    assert cand.tp_pct == [1.0, 0.0, 0.0]
    sl_d = abs(cand.sl - closes[-1])
    assert (closes[-1] - cand.tp[0]) == pytest.approx(1.2 * sl_d, rel=1e-4)


def test_v13_s3_coil_and_s6_orb_ker_chop_and_body_outside_orb() -> None:
    cfg = load_config("config/edge.yaml")
    # S6-ORB: body < 65% outside ORB range MUST be rejected; >= 65% outside with KER >= 0.38 passes with 1.5R/2.5R
    asia_open = int(datetime(2026, 7, 15, 0, 0, tzinfo=UTC).timestamp() * 1000)
    trending_closes = [95.0 + i * 0.5 for i in range(12)]
    s6_bad_body = S6ORBScanner()
    for k, (o, h, l, c) in enumerate([(100.0, 100.6, 99.6, 100.1), (100.1, 100.6, 99.7, 100.4)]):
        s6_bad_body.on_bar_15m(
            pair="SOLUSDT",
            bar=Bar("binance", "SOLUSDT", "15m", asia_open + k * 900_000, asia_open + (k + 1) * 900_000, o, h, l, c, 100.0, taker_buy_vol=65.0),
            atr_15=0.8,
            risk_cfg=cfg.risk,
            closes_15m=trending_closes,
            sniper_cfg=cfg.sniper_v13,
        )
    # Breakout bar opens deep inside OR (99.8) and closes at 100.9 -> only 0.3/1.1 = 27% body outside OR high (100.6)
    res_bad = s6_bad_body.on_bar_15m(
        pair="SOLUSDT",
        bar=Bar("binance", "SOLUSDT", "15m", asia_open + 2 * 900_000, asia_open + 3 * 900_000, 99.8, 101.0, 99.7, 100.9, 250.0, taker_buy_vol=200.0),
        atr_15=0.8,
        rvol_tod=2.2,
        dr=0.40,
        vwap_px=100.0,
        risk_cfg=cfg.risk,
        closes_15m=trending_closes,
        sniper_cfg=cfg.sniper_v13,
    )
    assert res_bad is None

    # Clean breakout bar opens at 100.55 and closes at 101.10 -> (101.10 - 100.60) / 0.55 = 90.9% >= 65%
    s6_good = S6ORBScanner()
    for k, (o, h, l, c) in enumerate([(100.0, 100.6, 99.6, 100.1), (100.1, 100.6, 99.7, 100.4)]):
        s6_good.on_bar_15m(
            pair="SOLUSDT",
            bar=Bar("binance", "SOLUSDT", "15m", asia_open + k * 900_000, asia_open + (k + 1) * 900_000, o, h, l, c, 100.0, taker_buy_vol=65.0),
            atr_15=0.8,
            risk_cfg=cfg.risk,
            closes_15m=trending_closes,
            sniper_cfg=cfg.sniper_v13,
        )
    cand_s6 = s6_good.on_bar_15m(
        pair="SOLUSDT",
        bar=Bar("binance", "SOLUSDT", "15m", asia_open + 2 * 900_000, asia_open + 3 * 900_000, 100.55, 101.15, 100.50, 101.10, 250.0, taker_buy_vol=200.0),
        atr_15=0.8,
        rvol_tod=2.2,
        dr=0.40,
        vwap_px=100.4,  # close 101.10 vs VWAP 100.0 is a chase veto under current anti-chase z limit
        risk_cfg=cfg.risk,
        closes_15m=trending_closes,
        sniper_cfg=cfg.sniper_v13,
    )
    assert cand_s6 is not None and cand_s6.dir == "LONG"
    entry_ref = (cand_s6.entry_lo + cand_s6.entry_hi) / 2.0
    sl_d = abs(entry_ref - cand_s6.sl)
    assert (cand_s6.tp[0] - entry_ref) == pytest.approx(1.5 * sl_d, rel=1e-3)
    assert (cand_s6.tp[1] - entry_ref) == pytest.approx(2.5 * sl_d, rel=1e-3)


def test_v13_geometric_mean_scoring_subscore_floors_and_fire_t1_85() -> None:
    scorer = CompositeScorer()
    subs = SubScores(setup=0.90, align=0.85, regime=0.82, rail=0.88, news=0.95)
    expected = math.exp(0.35 * math.log(90.0) + 0.30 * math.log(85.0) + 0.20 * math.log(82.0) + 0.15 * math.log(88.0))
    assert scorer.compute_geometric_score(subs) == pytest.approx(expected, abs=0.02)

    cfg = load_config("config/edge.yaml")
    engine = VetoEngine(cfg)
    ctx = GateContext.create_valid()

    # Sub-score below floor (setup=0.75 < 0.82) -> hard VETO
    dec_floor = engine.evaluate(
        _make_cand(conf_raw=0.90, sub_scores=SubScores(setup=0.75, align=0.88, regime=0.86, rail=0.88, news=0.95)),
        ctx,
    )
    assert dec_floor.passed is False
    assert "G_SUBSCORE_FLOOR" in dec_floor.penalties

    # Score 83 (< 85) -> FIRE_T2 (not FIRE_T1)
    dec_t2 = engine.evaluate(
        _make_cand(conf_raw=0.83, sub_scores=SubScores(setup=0.83, align=0.83, regime=0.83, rail=0.83, news=0.95)),
        ctx,
    )
    assert dec_t2.passed is True and dec_t2.action == "FIRE_T2"

    # Score >= 85 -> FIRE_T1
    dec_t1 = engine.evaluate(
        _make_cand(conf_raw=0.89, sub_scores=SubScores(setup=0.90, align=0.88, regime=0.86, rail=0.88, news=0.95)),
        ctx,
    )
    assert dec_t1.passed is True and dec_t1.action == "FIRE_T1"


def test_v13_multi_strategy_confluence_bonus_and_conflict_veto() -> None:
    tracker = MultiStrategyConfluenceTracker(window_s=900.0, bonus_2=4.0, bonus_3plus=7.0)
    b1, c1, _ = tracker.evaluate_and_record(pair="BTCUSDT", direction="LONG", strat="S2-SWEEP", ts_s=1000.0)
    assert b1 == 0.0 and c1 is False
    b2, c2, _ = tracker.evaluate_and_record(pair="BTCUSDT", direction="LONG", strat="S5-VWAP", ts_s=1200.0)
    assert b2 == 4.0 and c2 is False
    b3, c3, _ = tracker.evaluate_and_record(pair="BTCUSDT", direction="LONG", strat="S6-ORB", ts_s=1300.0)
    assert b3 == 7.0 and c3 is False
    b4, c4, r4 = tracker.evaluate_and_record(pair="BTCUSDT", direction="SHORT", strat="S3-COIL", ts_s=1400.0)
    assert b4 == 0.0 and c4 is True and "VETO_SIGNAL_CONFLICT" in r4

    cfg = load_config("config/edge.yaml")
    engine = VetoEngine(cfg)
    # Conflict hard-vetoes in VetoEngine
    dec_conf = engine.evaluate(
        _make_cand(pair="BTCUSDT", direction="SHORT", sl=101.4, tp1=98.32, tp2=97.0),
        GateContext.create_valid(signal_conflict=True, signal_conflict_reason="VETO_SIGNAL_CONFLICT"),
    )
    assert dec_conf.passed is False and "G_CONFLUENCE_CONFLICT" in dec_conf.penalties


def test_v13_send_t2_to_telegram_suppression() -> None:
    cfg = load_config("config/edge.yaml")
    db = AsyncMock()
    db.is_signal_broadcast_sent = AsyncMock(return_value=False)
    bridge = TelegramBridge(cfg, db=db)

    cand = _make_cand(conf_raw=0.82)
    dec_t2 = VetoDecision(
        sig_id=cand.sig_id,
        ts=cand.ts,
        passed=True,
        action="FIRE_T2",
        conf_raw=0.82,
        conf_cal=0.82,
        conf_final=0.82,
        sub_scores=cand.sub_scores,
        candidate=cand,
        size_multiplier=0.65,
    )
    sent = asyncio.run(bridge.broadcast_signal(dec_t2))
    assert sent is False
    db.is_signal_broadcast_sent.assert_not_called()


def test_v13_anti_churn_budget_limits() -> None:
    cfg = load_config("config/edge.yaml")
    bc = BudgetController(cfg.veto, sniper_cfg=cfg.sniper_v13)
    t0 = 1_752_552_000.0
    bc.record_signal("BTCUSDT", "LONG", "S2-SWEEP", ts_s=t0 - 1200.0)  # 20m ago < 30m global cooldown
    ok_g, r_g, _ = bc.check(pair="ETHUSDT", direction="LONG", strat="S3-COIL", q_score=92.0, now_s=t0)
    assert ok_g is False and any("GLOBAL_SPACING" in r for r in r_g)

    bc.record_signal("ETHUSDT", "LONG", "S3-COIL", ts_s=t0 - 4000.0)
    bc.record_signal("SOLUSDT", "SHORT", "S5-VWAP", ts_s=t0 - 7200.0)
    # 3 signals in 24h -> 4th blocked by max_daily_signals=3
    ok_day, r_day, _ = bc.check(pair="LINKUSDT", direction="LONG", strat="S6-ORB", q_score=92.0, now_s=t0 + 2500.0)
    assert ok_day is False and any("BUDGET_MAX_DAILY_SIGNALS" in r for r in r_day)

    # Same symbol within 90m -> blocked
    bc2 = BudgetController(cfg.veto, sniper_cfg=cfg.sniper_v13)
    bc2.record_signal("SOLUSDT", "LONG", "S2-SWEEP", ts_s=t0 - 3600.0)  # 60m ago < 90m
    ok_sym, r_sym, _ = bc2.check(pair="SOLUSDT", direction="SHORT", strat="S5-VWAP", q_score=92.0, now_s=t0)
    assert ok_sym is False and any("BUDGET_SYMBOL_COOLDOWN_90M" in r for r in r_sym)


def test_v13_structural_sl_corridor_never_blind_clamp_and_liq_buffer() -> None:
    # Floor to SL_min (BTC min 1.00%)
    r_btc = compute_structural_sl_corridor(pair="BTCUSDT", direction="LONG", entry_px=100000.0, atr15=300.0)
    assert r_btc.passed is True and r_btc.sl_pct == pytest.approx(0.0100)

    # Exceeds SL_max (BTC max 2.20%) -> VETO_SL_TOO_WIDE (never blind-clamp)
    r_wide = compute_structural_sl_corridor(pair="BTCUSDT", direction="LONG", entry_px=100000.0, atr15=1800.0)
    assert r_wide.passed is False and "VETO_SL_TOO_WIDE" in r_wide.veto_reason

    # XAUUSDT protected at 0.25% floor (never forced to crypto 1.0%-1.4%)
    r_xau = compute_structural_sl_corridor(pair="XAUUSDT", direction="SHORT", entry_px=2500.0, atr15=4.0)
    assert r_xau.passed is True and r_xau.sl_pct == pytest.approx(0.0025)

    # VetoEngine enforces min_liq_buffer_ratio >= 2.30 at 10x leverage (SL=4.5% -> liq_buf=9.5/4.5=2.11 < 2.30)
    cfg = load_config("config/edge.yaml")
    engine = VetoEngine(cfg)
    dec_liq = engine.evaluate(
        _make_cand(pair="DOGEUSDT", direction="LONG", entry=100.0, sl=95.5, tp1=106.0, tp2=110.0, atr_15=1.0),
        GateContext.create_valid(),
    )
    assert dec_liq.passed is False
    assert "G_LIQ_BUFFER_LOW" in dec_liq.penalties or "G_SL_TOO_WIDE" in dec_liq.penalties


def test_v13_be_offset_r_time_stop_4h_and_single_tp_card() -> None:
    # 1) Fee-adjusted BE offset 0.12R
    res_be = TradeStateMachine.evaluate_step(
        direction="LONG",
        entry_price=100.0,
        initial_sl=98.0,
        current_sl=98.0,
        tp1=103.0,
        tp2=105.0,
        current_price=103.1,
        current_state=TradeState.ACTIVE.value,
        epsilon=0.0015,
        be_offset_r=0.12,
    )
    assert res_be.transitioned is True
    assert res_be.new_state == TradeState.TP1_HIT.value
    # 0.12 * 2.0R = 0.24 > 0.15 (15 bps) -> new_sl = 100.24
    assert res_be.new_sl == pytest.approx(100.24, abs=1e-6)

    # 2) 4-hour dead-trade time-stop advisory in TradeTracker
    db = AsyncMock()
    tracker = TradeTracker(db=db, be_offset_r=0.12, time_stop_hours=4.0, time_stop_max_r=0.50, time_stop_abs_pnl_r=0.25)
    now_ms = int(time.time() * 1000)
    tracker._active_trades["DEAD-1"] = {
        "sig_id": "DEAD-1",
        "pair": "SOLUSDT",
        "venue": "binance",
        "dir": "LONG",
        "entry_price": 100.0,
        "initial_sl": 98.0,
        "current_sl": 98.0,
        "tp1": 102.4,
        "tp2": 104.0,
        "state": TradeState.ACTIVE.value,
        "filled_ts_ms": now_ms - int(4.5 * 3_600_000),
        "max_r_seen": 0.20,
    }
    tracker._tick_cache["SOLUSDT"] = {
        "price": 100.2,
        "bid": 100.2,
        "ask": 100.2,
        "high_wick": 100.2,
        "low_wick": 100.2,
        "local_recv_ts": now_ms,
        "ts": now_ms,
    }
    events = asyncio.run(tracker.evaluate_active_trades())
    assert len(events) == 1
    assert events[0].state == "TIME_STOP_ADVISORY"
    alert_html = format_tracker_alert(events[0])
    assert "4H DEAD-TRADE TIME-STOP" in alert_html

    # 3) EvalCurator reflects 100% @ 1.2R single-TP cleanly
    cfg = load_config("config/edge.yaml")
    curator = EvalCurator(cfg)
    cand_mr = _make_cand(pair="SOLUSDT", direction="SHORT", strat="S5-VWAP", entry=100.0, sl=101.5, tp1=98.2, tp2=97.0, tp_pct=[1.0, 0.0, 0.0])
    dec = VetoDecision(
        sig_id=cand_mr.sig_id,
        ts=cand_mr.ts,
        passed=True,
        action="FIRE_T1",
        conf_raw=0.90,
        conf_cal=0.90,
        conf_final=0.90,
        sub_scores=cand_mr.sub_scores,
        candidate=cand_mr,
        size_multiplier=1.0,
    )
    curated = curator.curate(dec)
    assert curated.is_valid is True
    assert "TP1 (100%)" in curated.formatted_text
    assert "+1.2R" in curated.formatted_text
    assert "TP2 (" not in curated.formatted_text
    assert "Single TP1 100%" in curated.formatted_text
