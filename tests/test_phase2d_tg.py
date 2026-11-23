"""Unit tests for Phase 2D: Premium Telegram Signal UX, Personal Branding, Tracker Alerts & Dedupe.

Tests:
1. EvalCurator Signal Card:
   - Brand Header: '💎 <b>EDGE QUANT | Arun — The Crypto Researcher</b>'
   - Brand Footer: '✍️ <i>Arun — The Crypto Researcher</i>'
   - BTC LONG S1-BASIS: 70/30 tranches, TP3 completely omitted.
   - DOGE SHORT: sub-$1 5-decimal precision on entry, SL, TP1, TP2, and callback_data.
   - Inline Keyboard: '✅ Fill @ Mid', '❌ Skip', all callback_data < 64 bytes.
2. Tracker Lifecycle Alerts:
   - TP1_HIT, TP2_HIT, BE_HIT, SL_HIT, EXPIRED formats with realized R-multiple and PnL%.
   - Dynamic sub-$1 price formatting (exact 5 decimals for DOGE).
   - Arun — The Crypto Researcher branding header & footer.
3. DB Deduplication (P2-8):
   - tg_broadcasts table tracking and sent-marker deduplication.
   - 5s send timeout suppression prevents duplicate card emission.
4. Binance Top-20 Depth (P2-7):
   - Cumulative depth within ±0.5% computed correctly.
   - Fallback to top-20 sum on tight books prevents false zero-depth vetoes.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock

import pytest

from edge.bus.schemas import Candidate, SubScores, TrackerEvent, VetoDecision
from edge.config import DatabaseConfig, EdgeConfig, RiskLimitsConfig, TelegramConfig
from edge.ingest.binance import BinanceFeed
from edge.store.db import Database
from edge.tg.bot import TelegramBridge, format_tracker_alert
from edge.tg.eval_curator import EvalCurator, format_price, format_qty
from edge.tracker.state_machine import TradeState, TradeStateMachine


@pytest.fixture
def test_config(tmp_path) -> EdgeConfig:
    return EdgeConfig(
        db=DatabaseConfig(path=str(tmp_path / "test_edge.db")),
        telegram=TelegramConfig(
            enabled=True,
            bot_token="123456:TEST_TOKEN",
            chat_id="-1001234567890",
            admin_chat_ids=["999888777"],
        ),
        risk=RiskLimitsConfig(
            equity_inr=500_000.0,
            default_usdt_inr=90.0,
            max_risk_pct=0.02,
        ),
    )


# -------------------------------------------------------------
# 1. Price and Quantity Formatter Precision Tests
# -------------------------------------------------------------
def test_format_price_precision():
    # >= 100 -> 2 decimals
    assert format_price(65123.5) == "65,123.50"
    assert format_price(65123.5, include_commas=False) == "65123.50"
    assert format_price(3450.256) == "3,450.26"

    # 1 to 100 -> 4 decimals
    assert format_price(12.3456) == "12.3456"
    assert format_price(1.5) == "1.5000"

    # < 1 -> 5 decimals (sub-$1 coins like DOGE, ADA, XRP)
    assert format_price(0.12345) == "0.12345"
    assert format_price(0.0042) == "0.00420"
    assert format_price(0.5, include_commas=False) == "0.50000"


def test_format_qty_precision():
    assert format_qty(15000.5) == "15,000.5"
    assert format_qty(250.75) == "250.75"
    assert format_qty(3.4567) == "3.457"
    assert format_qty(0.0154) == "0.0154"


# -------------------------------------------------------------
# 2. EvalCurator Premium UX & Branding: BTC LONG (S1-BASIS)
# -------------------------------------------------------------
def test_eval_curator_btc_long_s1_card(test_config: EdgeConfig):
    curator = EvalCurator(test_config)

    candidate = Candidate(
        sig_id="2026-0147",
        ts=1700000000000,
        venue="coindcx",
        pair="BTC/USDT",
        dir="LONG",
        strat="S1-BASIS",
        ver="3.1",
        entry_lo=65000.0,
        entry_hi=65100.0,
        sl=64200.0,  # risk dist = 850
        tp=[66375.0, 67650.0],  # TP1 ~ +1.5R, TP2 ~ +3.0R
        tp_pct=[0.70, 0.30],  # 70/30 S1 tranches
        risk_pct=0.01,
        notional_inr=90000.0,  # 1,000 USDT @ 90.0
        conf_raw=0.86,
        sub_scores=SubScores(setup=0.85, align=0.88, regime=0.82, rail=0.90, news=1.0),
        ttl_s=900,
        max_hold_h=4,
        reason="Basis dislocation with HTF 1H trend alignment",
        is_futures=True,
        tier="T1",
    )

    decision = VetoDecision(
        sig_id="2026-0147",
        ts=1700000000100,
        passed=True,
        action="FIRE_FULL",
        conf_raw=0.86,
        conf_cal=0.55,
        conf_final=0.86,
        sub_scores=candidate.sub_scores,
        candidate=candidate,
        size_multiplier=1.0,
        approved_notional=1000.0,
        approved_risk_pct=0.01,
    )

    curated = curator.curate(decision)
    assert curated.is_valid is True
    card = curated.formatted_text

    # 1. Brand Header & Footer Signature
    assert "💎 <b>EDGE QUANT | Arun — The Crypto Researcher</b>" in card
    assert "✍️ <i>Arun — The Crypto Researcher</i>" in card

    # 2. Signal Banner
    assert "🟢 LONG" in card
    assert "🏆 TIER-1" in card
    assert "<b>BTC/USDT</b>" in card
    assert "<code>🎯 S1-BASIS</code>" in card
    assert "CoinDCX perpetual" in card
    assert "<code>#2026-0147</code>" in card

    # 3. Execution Levels & 70/30 Tranches (TP3 must be OMITTED)
    assert "Entry:" in card and "65,000.00" in card and "65,100.00" in card
    assert "🛑 <b>SL:</b> <code>$64,200.00</code>" in card
    assert "🎯 <b>TP1 (70%):</b> <code>$66,375.00</code>" in card
    assert "🚀 <b>TP2 (30%):</b> <code>$67,650.00</code>" in card
    assert "TP3" not in card  # Must omit TP3 completely!

    # 4. Risk & Sizing with Live FX
    assert "Position Size:</b> $1,000.00 USDT notional (approx. ₹90,000)" in card
    assert "Risk:</b> <code>1.00%</code> equity" in card
    assert "📐 <b>Qty:</b>" in card
    assert "⚡ <b>Eff. Lev:</b>" in card

    # 5. Quant Telemetry & TTL
    assert "Quality Score:" in card
    assert "Sub-scores:" in card
    assert "Signal Expiry:</b> <code>15m (Auto-stale)</code>" in card

    # 6. Interactive Keyboard
    kb = curated.inline_keyboard
    assert kb is not None
    assert len(kb.inline_keyboard) == 2
    row0 = kb.inline_keyboard[0]
    assert row0[0].text == "✅ Fill @ Mid"
    assert row0[0].callback_data.startswith("act:fill:2026-0147:65050")
    assert len(row0[0].callback_data.encode("utf-8")) < 64
    assert row0[1].text == "❌ Skip"
    assert row0[1].callback_data == "act:skip:2026-0147"


# -------------------------------------------------------------
# 3. EvalCurator: DOGE SHORT (Sub-$1 5-decimal precision)
# -------------------------------------------------------------
def test_eval_curator_doge_short_sub_dollar_precision(test_config: EdgeConfig):
    curator = EvalCurator(test_config)

    candidate = Candidate(
        sig_id="2026-0148",
        ts=1700000000000,
        venue="coindcx",
        pair="DOGE/USDT",
        dir="SHORT",
        strat="S2-SWEEP",
        ver="3.1",
        entry_lo=0.12500,
        entry_hi=0.12550,
        sl=0.12800,
        tp=[0.12100, 0.11600],
        tp_pct=[0.50, 0.50],
        risk_pct=0.015,
        notional_inr=90000.0,
        conf_raw=0.82,
        sub_scores=SubScores(setup=0.80, align=0.85, regime=0.80, rail=0.85, news=1.0),
        ttl_s=300,
        max_hold_h=2,
        reason="Liquidity sweep rejection at key resistance",
        is_futures=True,
        tier="T2",
    )

    decision = VetoDecision(
        sig_id="2026-0148",
        ts=1700000000100,
        passed=True,
        action="FIRE_T2",
        conf_raw=0.82,
        conf_cal=0.52,
        conf_final=0.82,
        sub_scores=candidate.sub_scores,
        candidate=candidate,
        size_multiplier=0.75,
        approved_notional=750.0,
        approved_risk_pct=0.01125,
    )

    curated = curator.curate(decision)
    assert curated.is_valid is True
    card = curated.formatted_text

    # Direction & Tier
    assert "🔴 SHORT" in card
    assert "⚡ TIER-2" in card
    assert "<b>DOGE/USDT</b>" in card

    # Exact 5-decimal precision (NEVER .2f!)
    assert "Entry:" in card and "0.12500" in card and "0.12550" in card
    assert "🛑 <b>SL:</b> <code>$0.12800</code>" in card
    assert "🎯 <b>TP1 (50%):</b> <code>$0.12100</code>" in card
    assert "🚀 <b>TP2 (50%):</b> <code>$0.11600</code>" in card

    # Verify callback data precision and length cap
    kb = curated.inline_keyboard
    assert kb is not None
    cb_data = kb.inline_keyboard[0][0].callback_data
    assert cb_data == "act:fill:2026-0148:0.12525"
    assert len(cb_data.encode("utf-8")) < 64


# -------------------------------------------------------------
# 4. Premium Tracker Alerts Formatting Tests
# -------------------------------------------------------------
def test_format_tracker_alert_lifecycle():
    # TP1 HIT alert for BTC LONG
    event_tp1 = TrackerEvent(
        sig_id="2026-0147",
        state="TP1_HIT",
        symbol="BTC/USDT",
        dir="LONG",
        current_price=66375.0,
        entry_price=65050.0,
        current_sl=65050.0,
        tp1=66375.0,
        tp2=67650.0,
        r_multiple=1.5,
        message="TP1 reached",
    )
    alert_tp1 = format_tracker_alert(event_tp1)
    assert "💎 <b>TRADE UPDATE | Arun — The Crypto Researcher</b>" in alert_tp1
    assert "🎯 <b>TP1 HIT (+1.5R)!</b>" in alert_tp1
    assert "+2.04%" in alert_tp1
    assert "<code>65,050.00</code>" in alert_tp1
    assert "<code>66,375.00</code>" in alert_tp1
    assert "✍️ <i>Arun — The Crypto Researcher</i>" in alert_tp1

    # TP2 HIT alert for BTC LONG
    event_tp2 = TrackerEvent(
        sig_id="2026-0147",
        state="TP2_HIT",
        symbol="BTC/USDT",
        dir="LONG",
        current_price=67650.0,
        entry_price=65050.0,
        current_sl=66375.0,
        tp1=66375.0,
        tp2=67650.0,
        r_multiple=3.0,
        message="TP2 reached",
    )
    alert_tp2 = format_tracker_alert(event_tp2)
    assert "🚀 <b>TP2 HIT (+3.0R)!</b>" in alert_tp2
    assert "<code>67,650.00</code>" in alert_tp2

    # BE_HIT alert
    event_be = TrackerEvent(
        sig_id="2026-0147",
        state="BE_HIT",
        symbol="BTC/USDT",
        dir="LONG",
        current_price=65050.0,
        entry_price=65050.0,
        current_sl=65050.0,
        tp1=66375.0,
        tp2=67650.0,
        r_multiple=0.0,
        message="Breakeven exit",
    )
    alert_be = format_tracker_alert(event_be)
    assert "🔒 <b>SL MOVED TO BREAKEVEN! (0.0R)</b>" in alert_be

    # SL_HIT alert
    event_sl = TrackerEvent(
        sig_id="2026-0147",
        state="SL_HIT",
        symbol="BTC/USDT",
        dir="LONG",
        current_price=64200.0,
        entry_price=65050.0,
        current_sl=64200.0,
        tp1=66375.0,
        tp2=67650.0,
        r_multiple=-1.0,
        message="Stop loss exit",
    )
    alert_sl = format_tracker_alert(event_sl)
    assert "🛑 <b>STOP LOSS HIT (-1.0R)!</b>" in alert_sl
    assert "-1.31%" in alert_sl

    # EXPIRED alert
    event_exp = TrackerEvent(
        sig_id="2026-0147",
        state="EXPIRED",
        symbol="BTC/USDT",
        dir="LONG",
        current_price=65050.0,
        entry_price=65050.0,
        current_sl=64200.0,
        tp1=66375.0,
        tp2=67650.0,
        r_multiple=0.0,
        message="TTL expired",
    )
    alert_exp = format_tracker_alert(event_exp)
    assert "⏱️ <b>SIGNAL EXPIRED (0.0R)</b>" in alert_exp


def test_format_tracker_alert_doge_sub_dollar():
    event_doge = TrackerEvent(
        sig_id="2026-0148",
        state="TP1_HIT",
        symbol="DOGE/USDT",
        dir="SHORT",
        current_price=0.12100,
        entry_price=0.12525,
        current_sl=0.12525,
        tp1=0.12100,
        tp2=0.11600,
        r_multiple=1.5,
        message="Short TP1 hit",
    )
    alert_doge = format_tracker_alert(event_doge)
    # Check that prices maintain exact 5 decimal places
    assert "<code>0.12100</code>" in alert_doge
    assert "<code>0.12525</code>" in alert_doge
    assert "🔴 SHORT" in alert_doge


# -------------------------------------------------------------
# 5. Database Deduplication & 5s Timeout Protection (P2-8)
# -------------------------------------------------------------
@pytest.mark.asyncio
async def test_db_telegram_broadcast_deduplication(test_config: EdgeConfig, tmp_path):
    db = Database(tmp_path / "dedupe.db")
    await db.init_schema()

    sig_id = "2026-TEST-DEDUPE"
    assert await db.is_signal_broadcast_sent(sig_id) is False

    await db.mark_signal_broadcast_sent(sig_id, chat_id="-100123")
    assert await db.is_signal_broadcast_sent(sig_id) is True

    # Bridge deduplication check
    bridge = TelegramBridge(test_config, db=db)
    bridge.bot = MagicMock()
    bridge.bot.send_message = AsyncMock()

    candidate = Candidate(
        sig_id=sig_id,
        ts=1700000000000,
        venue="coindcx",
        pair="BTC/USDT",
        dir="LONG",
        strat="S1-BASIS",
        ver="3.1",
        entry_lo=65000.0,
        entry_hi=65100.0,
        sl=64000.0,
        tp=[66500.0, 68000.0],
        tp_pct=[0.7, 0.3],
        risk_pct=0.01,
        notional_inr=90000.0,
        conf_raw=0.85,
        sub_scores=SubScores(setup=0.8, align=0.8, regime=0.8, rail=0.8, news=1.0),
        ttl_s=900,
        max_hold_h=4,
        reason="Test",
        is_futures=True,
    )
    decision = VetoDecision(
        sig_id=sig_id,
        ts=1700000000100,
        passed=True,
        action="FIRE_FULL",
        conf_raw=0.85,
        conf_cal=0.55,
        conf_final=0.85,
        sub_scores=candidate.sub_scores,
        candidate=candidate,
        size_multiplier=1.0,
    )

    # Calling broadcast_signal on already marked signal should return True without calling bot.send_message
    res = await bridge.broadcast_signal(decision)
    assert res is True
    bridge.bot.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_send_with_retry_timeout_deduplication(test_config: EdgeConfig, tmp_path):
    db = Database(tmp_path / "timeout_dedupe.db")
    await db.init_schema()

    bridge = TelegramBridge(test_config, db=db)
    bridge.bot = MagicMock()

    # Simulate: attempt 1 raises TimeoutError (5.0s timeout)
    # On attempt 2, the DB marker should suppress duplicate emission
    call_count = 0

    async def mock_send(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise TimeoutError("5s timeout on Telegram send")
        return MagicMock()

    bridge.bot.send_message = AsyncMock(side_effect=mock_send)

    sig_id = "2026-TIMEOUT-001"
    res = await bridge._send_with_retry(
        chat_id="-100123",
        text="Test signal card",
        max_retries=3,
        base_backoff_s=0.01,
        sig_id=sig_id,
    )

    # The function should return True because attempt 1 marked it sent upon timeout,
    # and attempt 2 detected the DB marker and suppressed the duplicate!
    assert res is True
    # send_message should have been called exactly once (not duplicated on attempt 2)
    assert call_count == 1
    assert await db.is_signal_broadcast_sent(sig_id) is True


# -------------------------------------------------------------
# 6. Binance Top-20 Depth Audit & Fallback (P2-7)
# -------------------------------------------------------------
@pytest.mark.asyncio
async def test_binance_top20_depth_calculation():
    captured_events = []

    async def on_depth(evt):
        captured_events.append(evt)

    feed = BinanceFeed(symbols=["BTCUSDT"], on_depth_cb=on_depth)

    # Test case 1: Standard top-20 orderbook within ±0.5%
    mid = 65000.0
    bids = [[str(mid - 1.0 * i), "1.0"] for i in range(1, 21)]
    asks = [[str(mid + 1.0 * i), "1.0"] for i in range(1, 21)]

    msg = {
        "e": "depthUpdate",
        "s": "BTCUSDT",
        "E": 1700000000000,
        "u": 100,
        "pu": 99,
        "b": bids,
        "a": asks,
    }

    # Stream key is depth
    feed._last_u["BTCUSDT_depth"] = 99
    await feed.process_message(json.dumps(msg))

    assert len(captured_events) == 1
    evt = captured_events[0]
    assert evt.sym == "BTCUSDT"
    assert evt.spread_bps > 0
    # 20 bids @ ~65000 + 20 asks @ ~65000 = ~2.6M notional
    assert evt.depth_05pct_notional > 2000000.0


# -------------------------------------------------------------
# 7. State Machine Alerts Match Clean Style
# -------------------------------------------------------------
def test_state_machine_alert_messages():
    entry = 65000.0
    sl = 64000.0
    tp1 = 66500.0
    tp2 = 68000.0

    # TP1 HIT
    res = TradeStateMachine.evaluate_step(
        direction="LONG",
        entry_price=entry,
        initial_sl=sl,
        current_sl=sl,
        tp1=tp1,
        tp2=tp2,
        current_price=66550.0,
        current_state=TradeState.ACTIVE.value,
    )
    assert res.transitioned is True
    assert "🎯 TP1 HIT" in res.alert_message
    assert "Move SL to Breakeven 65,000.00" in res.alert_message

    # TP2 HIT
    res2 = TradeStateMachine.evaluate_step(
        direction="LONG",
        entry_price=entry,
        initial_sl=sl,
        current_sl=res.new_sl,
        tp1=tp1,
        tp2=tp2,
        current_price=68050.0,
        current_state=TradeState.TP1_HIT.value,
    )
    assert res2.transitioned is True
    assert "🚀 TP2 HIT" in res2.alert_message
    assert "Trail SL to TP1 level 66,500.00" in res2.alert_message
