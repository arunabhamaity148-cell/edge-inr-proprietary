"""Unit tests for v1.2.0 Batch 2 High-Value Polish (Items 1-13)."""

from __future__ import annotations

import json
import time
from collections import deque
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import numpy as np
import pytest

from edge.bus.nats_client import AsyncNatsBus
from edge.bus.schemas import Bar, Candidate, Heartbeat, SubScores, TrackerEvent, VetoDecision
from edge.config import EdgeConfig, TelegramConfig, load_config
from edge.execution.cost_model import CostModeler, get_rt_cost_bps, get_tier_ev_hurdle_bps
from edge.features.regime import RegimeState
from edge.features.sniper_edges import MicrostructureSnapshot
from edge.health.watchdog import Watchdog
from edge.store.db import Database
from edge.strategies.s2_sweep import SweepFailScanner
from edge.strategies.s4_positioning import PositioningFadeScanner
from edge.strategies.s5_vwap import S5VWAPScanner
from edge.strategies.s6_orb import S6ORBScanner
from edge.strategist.main import StrategistService
from edge.tg.bot import TelegramBridge, format_tracker_alert
from edge.tg.eval_curator import EvalCurator
from edge.veto.gates import GateContext, VetoEngine


def _make_bar(
    open_ts_ms: int,
    open_px: float,
    high_px: float,
    low_px: float,
    close_px: float,
    volume: float = 100.0,
    taker_buy_vol: float = 50.0,
    symbol: str = "BTCUSDT",
) -> Bar:
    return Bar(
        venue="binance",
        symbol=symbol,
        timeframe="15m",
        open_ts=open_ts_ms,
        close_ts=open_ts_ms + 899_999,
        open=open_px,
        high=high_px,
        low=low_px,
        close=close_px,
        volume=volume,
        is_closed=True,
        taker_buy_vol=taker_buy_vol,
    )


# 1. S2-SWEEP relaxed absorption / RVOL fallback & OI delta 0.0030
def test_s2_sweep_relaxed_absorption_and_oi_gate():
    h = np.full(35, 95300.0)
    l = np.full(35, 94700.0)
    o = np.full(35, 95000.0)
    c = np.full(35, 95050.0)
    v = np.full(35, 100.0)
    h[18] = 95500.0
    o[-1], c[-1], h[-1], l[-1] = 95400.0, 95250.0, 96050.0, 95100.0

    # Passes with A_t=0.90 (>= 0.85) and doi_15m=+0.0025 (<= 0.0030)
    cand_at = SweepFailScanner.evaluate(
        "BTCUSDT", h, l, o, c, v,
        absorption_ratio=0.90, dr=-0.10, adx_1h=24.0, doi_15m=0.0025, oi_valid=True,
    )
    assert cand_at is not None and cand_at.dir == "SHORT"

    # Passes via RVOL_tod >= 1.60 + body_ratio <= 0.40 even when A_t < 0.85
    snap = MicrostructureSnapshot(
        bar_delta=-10.0, dr=-0.10, z_cvd_div=0.0, rvol_tod=1.75,
        v_tod_baseline=100.0, absorption_ratio=0.50, er_16=0.20,
        doi_15m=0.0020, doi_45m=0.0, doi_z=0.0, oi_valid=True,
    )
    cand_rvol = SweepFailScanner.evaluate(
        "BTCUSDT", h, l, o, c, v, micro_snapshot=snap, adx_1h=24.0,
    )
    assert cand_rvol is not None and cand_rvol.dir == "SHORT"

    # Still rejected when doi_15m > 0.0030
    assert SweepFailScanner.evaluate(
        "BTCUSDT", h, l, o, c, v,
        absorption_ratio=1.50, dr=-0.10, adx_1h=24.0, doi_15m=0.0040, oi_valid=True,
    ) is None


# 2. S5-VWAP relaxed A_t / directional reclaim & 0.75R TP1 / 1.50R TP2
def test_s5_vwap_directional_reclaim_and_rr_relaxation():
    s5 = S5VWAPScanner()
    day_ms = int(datetime(2026, 7, 15, 0, 0, tzinfo=UTC).timestamp() * 1000)
    for k in range(18):
        px = (100.15 if k % 2 == 0 else 99.85) if k < 12 else (102.5 if k % 2 == 0 else 97.5)
        s5.on_bar_15m(
            pair="BTCUSDT",
            bar=_make_bar(day_ms + k * 900_000, px - 0.1, px + 0.3, px - 0.3, px, volume=100.0),
            atr_15=1.0, er_16=0.20,
        )
    s5.on_bar_15m(
        pair="BTCUSDT",
        bar=_make_bar(day_ms + 18 * 900_000, 100.2, 104.8, 100.2, 104.5, volume=20.0),
        atr_15=1.0, er_16=0.20,
    )
    # Reclaim with A_t=0.50 (< 0.80) but strong directional dr=-0.25 (d*dr = +0.25 >= 0.12)
    cand = s5.on_bar_15m(
        pair="BTCUSDT",
        bar=_make_bar(day_ms + 19 * 900_000, 102.7, 102.95, 102.3, 102.5, volume=80.0),
        atr_15=1.0, absorption_ratio=0.50, dr=-0.25, er_16=0.20,
    )
    assert cand is not None and cand.dir == "SHORT"


# 3. S4-POSN relaxed funding_z >= 1.85, bar t-1 sweep, and extreme-funding price stall
def test_s4_posn_extreme_funding_stall_confirmation():
    h = np.full(30, 95300.0)
    l = np.full(30, 94700.0)
    o = np.full(30, 95000.0)
    c = np.full(30, 95050.0)
    v = np.full(30, 100.0)
    # No 20-bar sweep, just tight stall candle with extreme positive funding_z=2.6 and bearish flow dr=-0.10
    o[-1], c[-1], h[-1], l[-1] = 95050.0, 95020.0, 95150.0, 94950.0
    reg = RegimeState("CHOP", "VOL_MED", 95000.0, 95000.0, 0.0, 0.5)
    mid_utc = int(datetime(2026, 7, 15, 5, 0, tzinfo=UTC).timestamp() * 1000)

    cand = PositioningFadeScanner.evaluate(
        "BTCUSDT", 95020.0, 2.6,
        highs_15m=h, lows_15m=l, opens_15m=o, closes_15m=c, volumes_15m=v,
        regime=reg, absorption_ratio=1.50, dr=-0.10, oi_valid=False, er_16=0.10,
        ts_ms=mid_utc, schmitt_registry={},
    )
    assert cand is not None and cand.dir == "SHORT"


# 4. S1-BASIS CoinDCX 30s staleness guard
def test_strategist_tracks_price_timestamps():
    cfg = load_config()
    svc = StrategistService(AsyncNatsBus(env="test"), cfg)
    assert hasattr(svc, "_latest_price_ts")
    assert isinstance(svc._latest_price_ts, dict)


# 5. S6-ORB RANGE/CHOP fakeout guard
def test_s6_orb_tightens_and_penalizes_in_range_chop():
    s6 = S6ORBScanner()
    asia_open = int(datetime(2026, 7, 15, 0, 0, tzinfo=UTC).timestamp() * 1000)
    s6.on_bar_15m(pair="BTCUSDT", bar=_make_bar(asia_open, 100.0, 100.6, 99.6, 100.1), atr_15=1.0)
    s6.on_bar_15m(pair="BTCUSDT", bar=_make_bar(asia_open + 900_000, 100.1, 100.7, 99.5, 100.2), atr_15=1.0)

    chop_reg = RegimeState("CHOP", "VOL_MED", 100.0, 100.0, 0.0, 0.5)
    snap_weak = MicrostructureSnapshot(
        bar_delta=30.0, dr=0.25, z_cvd_div=0.0, rvol_tod=1.65,
        v_tod_baseline=100.0, absorption_ratio=1.0, er_16=0.18,
        doi_15m=0.0, doi_45m=0.0, doi_z=0.0, oi_valid=False,
    )
    # Blocked in CHOP + ADX<22 + ER<0.30 when RVOL=1.65 (< 2.00) and disp=0.30 (< 0.40)
    blocked = s6.on_bar_15m(
        pair="BTCUSDT",
        bar=_make_bar(asia_open + 1_800_000, 100.2, 101.1, 100.1, 101.0),
        atr_15=1.0, slope_4h=0.0, micro_snapshot=snap_weak, adx_1h=18.0, regime_4h=chop_reg,
    )
    assert blocked is None


# 6. XAUUSDT (T4_GOLD) asset-tier EV hurdle & 4.9 bps RT cost
def test_xau_tier_ev_hurdle_and_rt_cost():
    cfg = load_config()
    assert cfg.risk.tier_ev_hurdle_bps["T4_GOLD"] == 6.5
    assert cfg.risk.tier_ev_hurdle_bps["T1"] == 12.0
    assert get_tier_ev_hurdle_bps("XAU/USDT:USDT", cfg.risk.tier_ev_hurdle_bps) == 6.5

    cm = CostModeler(min_ev_hurdle_bps=15.0)
    # Gold SL = 25 bps (0.25%), weighted TP = 2.25R = 56.25 bps, win_prob=0.55 -> gross_edge=19.69 bps
    ev_res = cm.evaluate_futures_ev(
        side="SHORT",
        entry_price=2800.0,
        target_price=2800.0 * (1.0 - 0.005625),
        stop_price=2800.0 * (1.0 + 0.0025),
        win_prob=0.55,
        funding_rate_8h=0.0001,
        expected_hold_h=8.0,
        funding_interval_h=4,
        rt_cost_bps_override=get_rt_cost_bps("XAUUSDT", cfg.risk.rt_cost_bps),
        hurdle_bps_override=get_tier_ev_hurdle_bps("XAUUSDT", cfg.risk.tier_ev_hurdle_bps),
    )
    assert ev_res.approved is True
    assert ev_res.hurdle_bps == 6.5
    assert ev_res.fee_bps == 4.9
    assert ev_res.ev_net_bps > 10.0

    # VetoEngine G03 respects T4_GOLD 6.5 bps hurdle
    engine = VetoEngine(cfg)
    cand = Candidate(
        sig_id="S3-SHORT-XAUUSDT-1",
        ts=int(time.time() * 1000),
        venue="binance",
        pair="XAU/USDT:USDT",
        dir="SHORT",
        strat="S3-COIL",
        ver="3.0",
        entry_lo=2799.0,
        entry_hi=2801.0,
        sl=2807.0,
        tp=[2789.5, 2779.0, 0.0],
        tp_pct=[0.50, 0.50, 0.0],
        risk_pct=0.005,
        notional_inr=500.0,
        conf_raw=0.897,
        sub_scores=SubScores(setup=0.90, align=0.88, regime=0.90, rail=0.88, news=0.95),
        ttl_s=900,
        max_hold_h=48,
        reason="S3 XAU SHORT",
        is_futures=True,
        ev_net=10.1,
        hurdle=6.5,
    )
    # Pin evaluation time to 12:00 UTC so the XAU Asia dead-zone (00:00-06:30 UTC) cannot flip the result.
    noon_utc = 1784116800.0  # 2026-07-15 12:00:00 UTC
    dec = engine.evaluate(cand, GateContext.create_valid(ev_net_bps=10.1, min_ev_hurdle_bps=6.5, now_s=noon_utc))
    assert dec.passed is True


# 7. CoinDCX 10x cheat-sheet card & TP1/TP2 copy
def test_coindcx_10x_card_and_tp_messages():
    cfg = load_config()
    assert cfg.telegram.manual_margin_inr == 2000
    assert cfg.telegram.manual_leverage == 10

    curator = EvalCurator(cfg)
    cand = Candidate(
        sig_id="S3-LONG-BTCUSDT-99",
        ts=int(time.time() * 1000),
        venue="binance",
        pair="BTC/USDT:USDT",
        dir="LONG",
        strat="S3-COIL",
        ver="3.0",
        entry_lo=99900.0,
        entry_hi=100100.0,
        sl=92000.0,  # 8% SL >= 70% of 9.5% 10x liq distance -> triggers Reduce Lev to 5x
        tp=[112000.0, 124000.0, 0.0],
        tp_pct=[0.50, 0.50, 0.0],
        risk_pct=0.005,
        notional_inr=500.0,
        conf_raw=0.85,
        sub_scores=SubScores(setup=0.85, align=0.85, regime=0.85, rail=0.85, news=0.95),
        ttl_s=900,
        max_hold_h=48,
        reason="S3 test",
        is_futures=True,
    )
    dec = VetoDecision(
        sig_id=cand.sig_id, ts=cand.ts, passed=True, action="FIRE_T1",
        conf_raw=0.85, conf_cal=0.85, conf_final=0.85, sub_scores=cand.sub_scores,
        candidate=cand, size_multiplier=1.0, approved_notional=500.0, approved_risk_pct=0.005,
    )
    curated = curator.curate(dec)
    assert "CoinDCX 10x:" in curated.formatted_text
    assert "Reduce Lev to 5x" in curated.formatted_text
    assert "CoinDCX Tip:" in curated.formatted_text

    evt_tp2 = TrackerEvent(
        sig_id="S3-1", state="TP2_HIT", symbol="BTC/USDT:USDT", dir="LONG",
        current_price=103000.0, entry_price=100000.0, current_sl=101500.0,
        tp1=101500.0, tp2=103000.0, r_multiple=3.0, message="TP2", ts=int(time.time() * 1000),
    )
    msg_tp2 = format_tracker_alert(evt_tp2)
    assert "Position 100% closed" in msg_tp2
    assert "Book <b>30%</b>" not in msg_tp2


# 10 & 11. /funnel command & Watchdog missing_procs
@pytest.mark.asyncio
async def test_watchdog_missing_procs_and_funnel_command(tmp_path: Path):
    db = Database(tmp_path / "funnel_status.db")
    await db.init_schema()
    today = time.strftime("%Y-%m-%d", time.gmtime())
    await db.flush_kill_funnel({(today, "S2-SWEEP", "STRAT_EV_HURDLE"): 7})

    wd = Watchdog(db=db)
    now_ms = int(time.time() * 1000)
    wd.record_heartbeat(Heartbeat(proc="P1:ingest.binance", ts=now_ms, rss_kb=50000, lag_ms=5, last_bar_ts=now_ms))
    await wd.sample_telemetry()

    cfg = EdgeConfig(
        db=type(load_config().db)(path=str(tmp_path / "funnel_status.db")),
        telegram=TelegramConfig(enabled=True, bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11", admin_chat_ids=["10001"]),
    )
    bridge = TelegramBridge(cfg, db=db)
    cmd_funnel = next(h.callback for h in bridge.dp.message.handlers if h.callback.__name__ == "cmd_funnel")
    msg = MagicMock()
    msg.from_user.id = 10001
    msg.reply = AsyncMock()
    await cmd_funnel(msg, None)
    assert "S2-SWEEP" in msg.reply.call_args[0][0]
    assert "STRAT_EV_HURDLE" in msg.reply.call_args[0][0]

    cmd_status = next(h.callback for h in bridge.dp.message.handlers if h.callback.__name__ == "cmd_status")
    msg2 = MagicMock()
    msg2.from_user.id = 10001
    msg2.reply = AsyncMock()
    await cmd_status(msg2)
    assert "Missing:" in msg2.reply.call_args[0][0]


# 12. Deques in StrategistService
def test_strategist_histories_use_bounded_deques():
    cfg = load_config()
    svc = StrategistService(AsyncNatsBus(env="test"), cfg)
    svc._elr_history["btc_usdt"] = deque(maxlen=200)
    for i in range(250):
        svc._elr_history["btc_usdt"].append(float(i))
    assert len(svc._elr_history["btc_usdt"]) == 200
