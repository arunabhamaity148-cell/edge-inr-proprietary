"""PR18: paper swing flags on, real bar path, X4 card, V1 shadow."""

from __future__ import annotations

import time
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import pytest

from edge.bus.schemas import Bar, Candidate, SubScores, VetoDecision, encode
from edge.config import EdgeConfig, load_config
from edge.strategies.candidate_util import build_candidate
from edge.strategist.main import StrategistService
from edge.strategist.swing_runtime import apply_v1_venue_gate
from edge.tg.eval_curator import EvalCurator


def test_approved_paper_flags_and_held_back_flags() -> None:
    cfg = load_config("config/edge.yaml")
    assert cfg.edges_swing_2027.e1_donchian_6h_enabled is True
    assert cfg.edges_swing_2027.e2_ctrend_1d_enabled is True
    assert cfg.edges_swing_2027.e1_use_x2_partial_be is False
    assert cfg.vetoes_swing_2027.v1_venue_basis_shadow is True
    assert cfg.vetoes_swing_2027.v1_venue_basis_enforce is False
    assert cfg.vetoes_swing_2027.v2_swing_min_sl_floor is True
    assert cfg.vetoes_swing_2027.v4_weekend_gate_enabled is True
    assert cfg.vetoes_swing_2027.v5_swing_max_open_enabled is False
    assert cfg.vetoes_swing_2027.v7_funding_carry_gate is True
    assert cfg.execution_card_2027.x4_order_type_hint_enabled is True
    assert cfg.edges_2027.s7_cascade_enabled is True
    assert cfg.sniper_v13.max_daily_signals == 3
    assert cfg.sniper_v13.fire_t1_min_score == 85.0
    assert cfg.veto.budget_q_min == 62.0


def _bar(symbol: str, open_ts: int, close: float) -> Bar:
    return Bar(
        venue="binance",
        symbol=symbol,
        timeframe="1h",
        open_ts=open_ts,
        close_ts=open_ts + 3_600_000 - 1,
        open=close,
        high=close + 0.8,
        low=close - 0.8,
        close=close,
        volume=20.0,
        is_closed=True,
    )


@pytest.mark.asyncio
async def test_warmed_real_path_records_e1_and_e2_reasons() -> None:
    cfg = load_config("config/edge.yaml")
    svc = StrategistService(AsyncMock(), cfg)
    svc.paused = False
    svc._bootstrapping = False
    svc._latest_funding["btc_usdt"] = 0.0001
    # End on Wednesday 2026-12-30 08:00 UTC so E1 sees the 06:00 close and E2 sees 08:00.
    e1_open = int(datetime(2026, 12, 30, 5, 0, tzinfo=timezone.utc).timestamp() * 1000)
    start_open = e1_open - 1259 * 3_600_000
    for i in range(1259):
        open_ts = start_open + i * 3_600_000
        close = 100.0 + (i % 17) * 0.05
        await svc._process_bar(_bar("BTCUSDT", open_ts, close), silent_mode=True)
    # Live 06:00 UTC close: the 05:00 bar.
    await svc.on_bar_msg(encode(_bar("BTCUSDT", e1_open, 101.0)))
    e1 = [stage for (_d, strat, stage) in svc.kill_funnel.snapshot() if strat == "E1-DONCHIAN"]
    assert e1
    assert "E1_SKIP_WARMUP" not in e1
    # Live 08:00 UTC close.
    end_open = int(datetime(2026, 12, 30, 7, 0, tzinfo=timezone.utc).timestamp() * 1000)
    await svc.on_bar_msg(encode(_bar("BTCUSDT", e1_open + 3_600_000, 101.1)))
    await svc.on_bar_msg(encode(_bar("BTCUSDT", end_open, 101.2)))
    e2 = [stage for (_d, strat, stage) in svc.kill_funnel.snapshot() if strat == "E2-CTREND"]
    assert e2
    assert "E2_SKIP_WARMUP" not in e2
    assert "CANDIDATE_RAW" in e2 or any(stage.startswith("E2_") or stage.startswith("V") for stage in e2)


def test_x4_card_is_escaped_and_within_telegram_limit() -> None:
    cfg = load_config("config/edge.yaml")
    cand = build_candidate(
        strat="E1-DONCHIAN",
        pair="BTC/<USDT>",
        direction="LONG",
        entry=100.0,
        sl=96.0,
        tp1_r=2.0,
        tp2_r=3.0,
        ttl_s=21600,
        max_hold_h=336,
        reason="x4",
        now_ms=1,
        risk_cfg=cfg.risk,
        atr_15=2.0,
        feature_vector=[0.04],
    )
    assert cand is not None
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
    card = EvalCurator(cfg).curate(decision, binance_ref_px=100.0, coindcx_px=100.0).formatted_text
    assert "X4 hint:" in card
    assert "post-only maker" in card
    assert "🧪 PAPER · swing" in card
    assert "<USDT>" not in card
    assert "&lt;USDT&gt;" in card
    assert len(card) < 4096


@pytest.mark.asyncio
async def test_v1_shadow_does_not_block_missing_or_stale_quotes() -> None:
    cfg = load_config("config/edge.yaml")
    svc = StrategistService(AsyncMock(), cfg)
    cand = Candidate(
        sig_id="E1-LONG-BTC",
        ts=1,
        venue="binance",
        pair="BTCUSDT",
        dir="LONG",
        strat="E1-DONCHIAN",
        ver="2027.0",
        entry_lo=99.0,
        entry_hi=101.0,
        sl=96.0,
        tp=[108.0, 0.0, 0.0],
        tp_pct=[0.4, 0.6, 0.0],
        risk_pct=0.005,
        notional_inr=5000.0,
        conf_raw=0.8,
        sub_scores=SubScores(0.8, 0.8, 0.8, 0.8, 0.9),
        ttl_s=3600,
        max_hold_h=336,
        reason="shadow",
        is_futures=True,
    )
    assert await apply_v1_venue_gate(svc, cand, "btc_usdt") is True
    svc._latest_price["coindcx:btc_usdt"] = 100.0
    svc._latest_price["binance:btc_usdt"] = 100.0
    svc._latest_price_ts["coindcx:btc_usdt"] = time.time() - 120.0
    svc._latest_price_ts["binance:btc_usdt"] = time.time() - 120.0
    assert await apply_v1_venue_gate(svc, cand, "btc_usdt") is True
    stages = [stage for (_d, _s, stage) in svc.kill_funnel.snapshot() if stage.startswith("V1_")]
    assert stages == []
