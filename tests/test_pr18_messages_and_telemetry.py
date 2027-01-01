"""PR18: desk-style Telegram cards, paper wording, and skip telemetry."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from edge.bus.schemas import Candidate, SubScores, TrackerEvent, VetoDecision
from edge.config import load_config
from edge.store.db import Database
from edge.strategist.main import StrategistService
from edge.tg.bot import format_tracker_alert
from edge.tg.eval_curator import EvalCurator, format_r_multiple, tp_r_from_entry_mid
from edge.tracker.tracker import TradeTracker

FOOTER = "Arun — Crypto Researcher"
BANNED = ("Executed", "Account protected", "Position closed")


def _candidate(**overrides: object) -> Candidate:
    base = dict(
        sig_id="EX-BTC-001",
        ts=1_767_000_000_000,
        venue="coindcx",
        pair="BTC/USDT",
        dir="LONG",
        strat="S1-BASIS",
        ver="3.1",
        entry_lo=65000.0,
        entry_hi=65100.0,
        sl=64200.0,
        tp=[66375.0, 67650.0, 0.0],
        tp_pct=[0.70, 0.30, 0.0],
        risk_pct=0.005,
        notional_inr=1000.0,
        conf_raw=0.86,
        sub_scores=SubScores(setup=0.85, align=0.88, regime=0.82, rail=0.90, news=1.0),
        ttl_s=900,
        max_hold_h=4,
        reason="S1 OU log-basis long: z_b=-2.55, t_half=480s",
        is_futures=True,
        regime_state="TREND_UP/VOL_MED",
    )
    base.update(overrides)
    return Candidate(**base)  # type: ignore[arg-type]


def _decision(cand: Candidate) -> VetoDecision:
    return VetoDecision(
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


def _event(state: str, **overrides: object) -> TrackerEvent:
    base = dict(
        sig_id="EX-BTC-001",
        state=state,
        symbol="BTC/USDT",
        dir="LONG",
        current_price=66375.0,
        entry_price=65050.0,
        current_sl=65050.0,
        tp1=66375.0,
        tp2=67650.0,
        r_multiple=1.5588235294,
        message="paper mark",
        ts=1_767_003_600_000,
        filled_ts=1_767_000_000_000,
    )
    base.update(overrides)
    return TrackerEvent(**base)  # type: ignore[arg-type]


def test_tp_r_is_exact_from_entry_mid_not_rounded_half() -> None:
    entry_mid = (65000.0 + 65100.0) / 2.0
    r_tp1 = tp_r_from_entry_mid("LONG", entry_mid, 64200.0, 66375.0)
    assert r_tp1 == pytest.approx((66375.0 - 65050.0) / 850.0)
    assert format_r_multiple(r_tp1) == "+1.56R"
    assert format_r_multiple(r_tp1) != "+1.50R"

    card = EvalCurator(load_config("config/edge.yaml")).curate(
        _decision(_candidate()),
        binance_ref_px=65050.0,
        coindcx_px=65050.0,
    ).formatted_text
    assert "+1.56R" in card
    assert "+1.5R" not in card
    assert "TP3" not in card


def test_card_escapes_html_and_omits_unset_tp3() -> None:
    cand = _candidate(
        sig_id="SIG<1>&x",
        pair="BTC/<USDT>&X",
        reason="escape <me> & you",
        tp=[66375.0, 67650.0, 0.0],
    )
    card = EvalCurator(load_config("config/edge.yaml")).curate(
        _decision(cand),
        binance_ref_px=65050.0,
        coindcx_px=65050.0,
    ).formatted_text
    assert "BTC/&lt;USDT&gt;&amp;X" in card
    assert "SIG&lt;1&gt;&amp;x" in card
    assert "escape &lt;me&gt; &amp; you" in card
    assert "<USDT>" not in card
    assert "<me>" not in card
    assert "TP3" not in card
    assert FOOTER in card
    assert len(card) < 4096


def test_legacy_s2_card_still_renders() -> None:
    cand = _candidate(sig_id="S2-SHORT-BCHUSDT-legacy", strat="S2-SWEEP", dir="SHORT", sl=66000.0, tp=[64000.0, 63000.0])
    card = EvalCurator(load_config("config/edge.yaml")).curate(
        _decision(cand),
        binance_ref_px=65050.0,
        coindcx_px=65050.0,
    ).formatted_text
    assert "S2-SWEEP" in card
    assert FOOTER in card


@pytest.mark.parametrize(
    "state",
    [
        "ENTRY_TRIGGERED",
        "TP1_HIT",
        "TP2_HIT",
        "CLOSED",
        "SL_HIT",
        "BE_HIT",
        "TIME_STOP_ADVISORY",
        "STALE",
        "TRAIL_SL",
    ],
)
def test_every_tracker_message_has_footer_and_honest_paper_wording(state: str) -> None:
    text = format_tracker_alert(_event(state, sig_id="E1-LONG-BTC" if state == "TRAIL_SL" else "EX-BTC-001"))
    assert FOOTER in text
    assert "Signal only · Not financial advice" in text
    assert "───────────────" in text
    assert len(text) < 4096
    for banned in BANNED:
        assert banned not in text
    if state == "ENTRY_TRIGGERED":
        assert "ENTRY TRIGGERED" in text
    if state == "TRAIL_SL":
        assert "TRAILING SL UPDATED" in text
        assert "🧪 PAPER · swing" in text


def test_tracker_alert_escapes_special_characters() -> None:
    text = format_tracker_alert(
        _event("SL_HIT", sig_id="SIG<1>", symbol="BTC/<USDT>", message="sl <hit> & done", r_multiple=-1.0, current_price=64200.0)
    )
    assert "SIG&lt;1&gt;" in text
    assert "BTC/&lt;USDT&gt;" in text
    assert "<USDT>" not in text
    assert FOOTER in text


def test_skip_telemetry_includes_s1_s7_and_swing_stages(caplog: pytest.LogCaptureFixture) -> None:
    svc = StrategistService(AsyncMock(), load_config("config/edge.yaml"))
    svc.kill_funnel.record("S1-BASIS", "S1_SKIP_COOLDOWN_5400S")
    svc.kill_funnel.record("S3-COIL", "S3_SKIP_NO_COIL")
    svc.kill_funnel.record("S7-CASCADE", "S7_SKIP_LIQ_HISTORY")
    svc.kill_funnel.record("E1-DONCHIAN", "E1_SKIP_WARMUP")
    svc.kill_funnel.record("E2-CTREND", "E2_SKIP_BTC_REGIME")
    svc.kill_funnel.record("E1-DONCHIAN", "V4_SKIP_WEEKEND")
    svc.kill_funnel.record("E2-CTREND", "V7_SKIP_FUNDING")
    svc.kill_funnel.record("E1-DONCHIAN", "V2_SKIP_SL_FLOOR")
    with caplog.at_level(logging.INFO, logger="edge.strategist"):
        svc.log_skip_telemetry()
    text = "\n".join(caplog.messages)
    assert "skip telemetry" in text
    assert "S1_SKIP_COOLDOWN_5400S=1" in text
    assert "S3_SKIP_NO_COIL=1" in text
    assert "S7_SKIP_LIQ_HISTORY=1" in text
    assert "swing/edges telemetry" in text
    assert "E1_SKIP_WARMUP=1" in text
    assert "E2_SKIP_BTC_REGIME=1" in text
    assert "V4_SKIP_WEEKEND=1" in text
    assert "V7_SKIP_FUNDING=1" in text
    assert "V2_SKIP_SL_FLOOR=1" in text


@pytest.mark.asyncio
async def test_zone_touch_emits_entry_triggered(tmp_path: Path) -> None:
    db = Database(tmp_path / "entry.db")
    await db.init_db()
    tracker = TradeTracker(db=db, nats_client=AsyncMock())
    now_ms = int(time.time() * 1000)
    sig = {
        "sig_id": "ENTRY-1",
        "pair": "BTC_USDT",
        "venue": "coindcx",
        "dir": "LONG",
        "strat_id": "S1-BASIS",
        "entry_lo": 100.0,
        "entry_hi": 102.0,
        "sl": 95.0,
        "tp1": 110.0,
        "tp2": 120.0,
        "tp3": 0.0,
        "ttl_s": 300,
        "ts_utc": now_ms,
        "approved_notional": 1000.0,
    }
    await db.insert_signal({**sig, "entry_price": 101.0, "state": "PENDING", "created_at": now_ms})
    await tracker.register_signal(sig)
    tracker._tick_cache["BTCUSDT"] = {
        "price": 101.0,
        "bid": 101.0,
        "ask": 101.0,
        "high_wick": 101.4,
        "low_wick": 100.5,
        "local_recv_ts": now_ms,
        "ts": now_ms,
    }
    tracker._tick_cache["BTC_USDT"] = tracker._tick_cache["BTCUSDT"]
    events = await tracker.evaluate_active_trades()
    assert any(evt.state == "ENTRY_TRIGGERED" for evt in events)
    entry = next(evt for evt in events if evt.state == "ENTRY_TRIGGERED")
    rendered = format_tracker_alert(entry)
    assert "ENTRY TRIGGERED" in rendered
    assert FOOTER in rendered
    assert "Executed" not in rendered


def test_readme_demo_blocks_match_live_formatters() -> None:
    readme = Path(__file__).resolve().parents[1].joinpath("README.md").read_text(encoding="utf-8")
    cfg = load_config("config/edge.yaml")
    cand = _candidate(reason="EXAMPLE S1 OU log-basis long: z_b=-2.55, t_half=480s")
    card = EvalCurator(cfg).curate(_decision(cand), binance_ref_px=65050.0, coindcx_px=65050.0).formatted_text
    assert card in readme
    filled = 1_767_000_000_000
    tp1 = format_tracker_alert(
        _event(
            "TP1_HIT",
            current_price=66375.0,
            current_sl=65050.0,
            r_multiple=1.5588235294117647,
            filled_ts=filled,
            ts=filled + 3_600_000,
        )
    )
    assert tp1 in readme
    assert "EXAMPLE" in readme
    assert "skip telemetry" in readme
    assert "swing/edges telemetry" in readme
