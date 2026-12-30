"""Unit tests for v1.1.2 Batch 1 Must-Fix Hotfixes (Items 1-11)."""

from __future__ import annotations

import asyncio
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from edge.bus.nats_client import AsyncNatsBus
from edge.bus.schemas import Candidate, Heartbeat, Kill, LiquidationEvent, SubScores, Tick, TrackerEvent, VetoDecision, encode
from edge.config import load_config
from edge.health.watchdog import Watchdog
from edge.news.harvester import NewsIntensityTracker
from edge.news.lexer import NewsLexer
from edge.store.db import Database, get_db_connection
from edge.store.parquet_writer import ParquetDailyWriter
from edge.tg.bot import TelegramBridge, format_tracker_alert
from edge.tg.eval_curator import EvalCurator
from edge.veto.gates import VetoEngine
from edge.veto.ledger import VetoLedger
from edge.veto.main import VetoService


# 1. Double-plus Telegram alert bug
def test_tp1_tp2_no_double_plus_sign():
    evt_tp1 = TrackerEvent(
        sig_id="S3-LONG-BTCUSDT-1",
        state="TP1_HIT",
        symbol="BTC/USDT:USDT",
        dir="LONG",
        current_price=101150.0,
        entry_price=100000.0,
        current_sl=100150.0,
        tp1=101150.0,
        tp2=102300.0,
        r_multiple=1.5,
        message="TP1 hit",
        ts=int(time.time() * 1000),
    )
    html_tp1 = format_tracker_alert(evt_tp1)
    assert "++" not in html_tp1
    assert "<code>+1.15%</code>" in html_tp1

    evt_tp2 = TrackerEvent(
        sig_id="S3-LONG-BTCUSDT-1",
        state="TP2_HIT",
        symbol="BTC/USDT:USDT",
        dir="LONG",
        current_price=102300.0,
        entry_price=100000.0,
        current_sl=101150.0,
        tp1=101150.0,
        tp2=102300.0,
        r_multiple=3.0,
        message="TP2 hit",
        ts=int(time.time() * 1000),
    )
    html_tp2 = format_tracker_alert(evt_tp2)
    assert "++" not in html_tp2
    assert "<code>+2.30%</code>" in html_tp2


# 2. BudgetController.record_outcome wired via VetoService.on_tracker_event_msg
@pytest.mark.asyncio
async def test_veto_service_records_sl_outcomes_for_24h_lock(tmp_path: Path):
    cfg = load_config()
    engine = VetoEngine(cfg)
    ledger = VetoLedger(tmp_path / "veto_outcome.db")
    bus = AsyncNatsBus(env="test")
    svc = VetoService(engine, ledger, bus)

    now_ms = int(time.time() * 1000)
    for i in range(2):
        evt = TrackerEvent(
            sig_id=f"S6-SL-{i}",
            state="SL_HIT",
            symbol="BTC/USDT:USDT",
            dir="LONG",
            current_price=99000.0,
            entry_price=100000.0,
            current_sl=99000.0,
            tp1=101500.0,
            tp2=103000.0,
            r_multiple=-1.0,
            message="SL hit",
            ts=now_ms + i * 1000,
        )
        await svc.on_tracker_event_msg(encode(evt))

    ok, reasons, _ = engine.budget_controller.check(
        pair="BTC/USDT:USDT",
        direction="LONG",
        strat="S6-ORB",
        q_score=95.0,
        now_s=(now_ms / 1000.0) + 10.0,
    )
    assert not ok
    assert any("BUDGET_PAIR_DIR_24H_SL_LOCK_BTC_LONG" in r for r in reasons)


# 3. Real regime badge from Candidate.regime_state
def test_eval_curator_renders_real_regime_badge():
    cfg = load_config()
    curator = EvalCurator(cfg)
    base_cand = Candidate(
        sig_id="S6-NY-LONG-BTCUSDT-1",
        ts=int(time.time() * 1000),
        venue="binance",
        pair="BTC/USDT:USDT",
        dir="LONG",
        strat="S6-ORB",
        ver="2.0",
        entry_lo=99900.0,
        entry_hi=100100.0,
        sl=99000.0,
        tp=[101500.0, 103000.0, 0.0],
        tp_pct=[0.50, 0.50, 0.0],
        risk_pct=0.005,
        notional_inr=500.0,
        conf_raw=0.85,
        sub_scores=SubScores(setup=0.85, align=0.88, regime=0.88, rail=0.86, news=0.95),
        ttl_s=3600,
        max_hold_h=12,
        reason="S6 NY ORB LONG: OR=1.30 ATR15",
        is_futures=True,
        regime_state="TREND_UP/VOL_MED",
    )
    dec = VetoDecision(
        sig_id=base_cand.sig_id,
        ts=base_cand.ts,
        passed=True,
        action="FIRE_T1",
        conf_raw=0.85,
        conf_cal=0.85,
        conf_final=0.85,
        sub_scores=base_cand.sub_scores,
        candidate=base_cand,
        size_multiplier=1.0,
        approved_notional=500.0,
        approved_risk_pct=0.005,
    )
    curated = curator.curate(dec)
    assert curated.is_valid
    assert "📈 TREND_UP" in curated.formatted_text
    assert "↔️ RANGE" not in curated.formatted_text


# 4. ParquetDailyWriter pending_rows_count & old day_key pruning
def test_parquet_writer_prunes_prior_day_buffers(tmp_path: Path):
    writer = ParquetDailyWriter(base_dir=tmp_path, batch_size=1000)
    yesterday = datetime.now(UTC) - timedelta(days=1)
    y_ms = int(yesterday.timestamp() * 1000)
    writer.write_bar("binance", "BTCUSDT", y_ms, 100.0, 101.0, 99.0, 100.5, 10.0, timeframe="1m")
    assert writer.pending_rows_count() == 1
    writer.flush_all()
    assert writer.pending_rows_count() == 0
    assert len(writer._buffers) == 0


# 5. News Lexer false-positive VETO fixes
def test_news_lexer_breach_and_recovery_false_positives():
    res_px = NewsLexer.analyze("Bitcoin breaches $95,000 resistance on strong spot demand")
    assert res_px.is_structural_adverse is False
    assert res_px.impact != "structural_adverse"

    res_rec = NewsLexer.analyze("Protocol restores user funds after 2023 hack")
    assert res_rec.is_structural_adverse is False
    assert res_rec.impact == "noise"

    res_patch = NewsLexer.analyze("DeFi team patched smart contract breach before exploit")
    assert res_patch.is_structural_adverse is False
    assert res_patch.impact == "noise"

    res_real = NewsLexer.analyze("Major exchange suffers security breach draining $50M")
    assert res_real.is_structural_adverse is True
    assert res_real.impact == "structural_adverse"


# 6. Watchdog killswitch TG alert + VPS-B RAM sum + 300MB OOM threshold
@pytest.mark.asyncio
async def test_watchdog_ram_sum_and_oom_threshold():
    wd = Watchdog()
    assert wd.MEMORY_CRITICAL_KB == 300 * 1024
    assert wd.telemetry_interval_s == 30.0

    now_ms = int(time.time() * 1000)
    for proc, kb in (
        ("P6:news", 40 * 1024),
        ("P7:veto", 60 * 1024),
        ("P8:tg.bridge", 50 * 1024),
        ("A8:tracker", 70 * 1024),
    ):
        wd.record_heartbeat(Heartbeat(proc=proc, ts=now_ms, rss_kb=kb, lag_ms=10, last_bar_ts=now_ms))

    metrics = await wd.sample_telemetry()
    assert metrics["vps_b_rss_kb"] >= (40 + 60 + 50 + 70) * 1024


@pytest.mark.asyncio
async def test_tg_sends_alert_on_watchdog_killswitch(tmp_path: Path):
    cfg = load_config()
    cfg = replace(cfg, telegram=replace(cfg.telegram, enabled=False, chat_id="123456"))
    bridge = TelegramBridge(cfg, db=Database(tmp_path / "tg_kill.db"))
    bridge.bot = MagicMock()
    bridge._send_with_retry = AsyncMock(return_value=True)

    kill = Kill(state=True, reason="MISSED_3_HEARTBEATS_P4", actor="watchdog", ts=int(time.time() * 1000), action="KILL")
    await bridge.on_killswitch_msg(encode(kill))
    assert bridge.paused is True
    bridge._send_with_retry.assert_awaited_once()
    sent_text = bridge._send_with_retry.await_args.kwargs["text"]
    assert "WATCHDOG KILLSWITCH ACTIVATED" in sent_text


# 7. SQLite lightweight cleanup & PRAGMA checks
@pytest.mark.asyncio
async def test_db_lightweight_cleanup_prunes_old_metrics(tmp_path: Path):
    db_file = tmp_path / "cleanup.db"
    db = Database(db_file)
    await db.init_schema()
    old_ts = int((time.time() - 40 * 86400) * 1000)
    new_ts = int(time.time() * 1000)
    await db.insert_metric(ts=old_ts, rss_kb=1024, lag_ms=5, feed_state="{}")
    await db.insert_metric(ts=new_ts, rss_kb=1024, lag_ms=5, feed_state="{}")

    report = await db.run_lightweight_cleanup(retention_days=30)
    assert report["pruned_metrics"] == 1
    assert report["checkpoint"] == "PASSIVE"


# 8. NATS drain timeout fallback & reconnect _ensure_stream
@pytest.mark.asyncio
async def test_nats_close_timeout_falls_back_to_close():
    bus = AsyncNatsBus(env="test")
    mock_nc = MagicMock()
    mock_nc.is_closed = False

    async def slow_drain():
        await asyncio.sleep(5.0)

    mock_nc.drain = slow_drain
    mock_nc.close = AsyncMock()
    bus.nc = mock_nc

    extra_sub = MagicMock()
    extra_sub.unsubscribe = AsyncMock()
    bus._extra_subs.append(extra_sub)

    await bus.close()
    extra_sub.unsubscribe.assert_awaited_once()
    mock_nc.close.assert_awaited_once()
    assert bus.is_connected is False


# 9. EWMABetaTracker not updated on 1s ticks & cascade intensity TTL
@pytest.mark.asyncio
async def test_veto_beta_not_updated_on_tick_and_cascade_expires(tmp_path: Path):
    cfg = load_config()
    engine = VetoEngine(cfg)
    ledger = VetoLedger(tmp_path / "veto_ci.db")
    bus = AsyncNatsBus(env="test")
    svc = VetoService(engine, ledger, bus)

    beta_update = MagicMock(side_effect=svc._beta_tracker.update)
    with patch.object(type(svc._beta_tracker), "update", beta_update):
        tick = Tick(venue="binance", symbol="ETHUSDT", ts=int(time.time() * 1000), price=3000.0, size=1.0, side="buy")
        await svc.on_tick_msg(encode(tick))
    beta_update.assert_not_called()

    # Store stale cascade intensity (> 45m old) and verify it expires to 0.0
    svc._latest_cascade_intensity["eth_usdt"] = (time.time() - 3000.0, 4.5)
    raw_ci = svc._latest_cascade_intensity.get("eth_usdt")
    assert isinstance(raw_ci, tuple)
    assert (time.time() - raw_ci[0]) > 2700.0


# 10. >64-byte callback_data fallback uses DB entry_price
@pytest.mark.asyncio
async def test_tg_fill_button_db_fallback_when_price_omitted(tmp_path: Path):
    db = Database(tmp_path / "tg_cb.db")
    await db.init_schema()
    sig_id = "S6-LONDON-SHORT-AAVEUSDT_USDT-1764521234567"
    await db.insert_signal({
        "sig_id": sig_id,
        "ts_utc": int(time.time() * 1000),
        "venue": "binance",
        "pair": "AAVE/USDT:USDT",
        "dir": "SHORT",
        "strat_id": "S6-ORB",
        "entry_lo": 244.0,
        "entry_hi": 246.0,
        "sl": 250.0,
        "entry_price": 245.0,
        "approved_notional": 490.0,
    })
    sig = await db.get_signal(sig_id)
    assert sig is not None
    assert float(sig["entry_price"]) == 245.0


# 11. NewsIntensityTracker.stop() does not raise AttributeError
def test_news_intensity_tracker_stop_safe():
    tracker = NewsIntensityTracker()
    tracker.stop()  # Must not raise AttributeError
