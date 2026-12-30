"""Tests for News Guard A/B Test Toggle and /why Signal Diagnosis Telegram Command."""

import logging
import time
from unittest.mock import AsyncMock, MagicMock

import pytest

from edge.bus.schemas import Candidate, SubScores
from edge.config import (
    ConfigValidationError,
    DatabaseConfig,
    EdgeConfig,
    TelegramConfig,
    VetoConfig,
    load_config,
    validate_config,
)
from edge.tg.bot import TelegramBridge
from edge.veto.gates import GateContext, VetoEngine
from edge.veto.ledger import VetoLedger


def test_config_news_guard_toggle():
    """Verify config/edge.yaml sets news_guard_enabled: true and parses into VetoConfig."""
    cfg = load_config()
    assert cfg.veto.news_guard_enabled is True

    # Default without explicit yaml is True
    default_veto = VetoConfig()
    assert default_veto.news_guard_enabled is True

    # P0-14: Disabling outside backtest/test must fail validation
    with pytest.raises(ConfigValidationError):
        validate_config(EdgeConfig(env="paper", veto=VetoConfig(news_guard_enabled=False)))


def test_news_guard_disabled_bypasses_macro_blackout_and_structural_news(caplog):
    """When news_guard_enabled is False:

    - Macro blackout is bypassed.
    - Structural adverse news is bypassed.
    - News penalty is 0.0.
    - news_clearance_id is PASS.
    """
    cfg_disabled = EdgeConfig(veto=VetoConfig(news_guard_enabled=False))
    with caplog.at_level(logging.WARNING):
        engine = VetoEngine(cfg_disabled)
    assert "[VETO] News Guard is DISABLED (A/B Test)." in caplog.text

    cand = Candidate(
        sig_id="CAND-TEST-001",
        ts=int(time.time() * 1000),
        venue="coindcx",
        pair="BTCINR",
        dir="LONG",
        strat="S1-BASIS",
        ver="2.0",
        entry_lo=5000000.0,
        entry_hi=5010000.0,
        sl=4900000.0,
        tp=[5200000.0, 5300000.0],
        tp_pct=[0.5, 0.5],
        risk_pct=0.01,
        notional_inr=100000.0,
        conf_raw=0.88,
        sub_scores=SubScores(0.88, 0.88, 0.88, 0.88, 0.88),
        ttl_s=300,
        max_hold_h=12,
        reason="Test high confidence setup",
        ev_net=25.0,
        hurdle=15.0,
        is_futures=True,
    )

    # Context with active macro blackout and structural adverse news
    ctx = GateContext.create_valid(
        is_macro_blackout=True,
        has_structural_adverse_news=True,
        spread_bps=10.0,
        depth_mult_05pct=10.0,
    )

    dec = engine.evaluate(cand, ctx)
    assert dec.passed is True
    assert dec.action.startswith("FIRE")
    assert dec.news_clearance_id == "PASS"
    assert dec.penalties.get("G15_MACRO_BLACKOUT", 0.0) == 0.0
    assert dec.penalties.get("G15_ADVERSE_NEWS", 0.0) == 0.0
    assert not any("G15_MACRO_EVENT_BLACKOUT" in r for r in dec.veto_reasons)


def test_news_guard_enabled_enforces_macro_blackout():
    """When news_guard_enabled is True, normal blackout behavior is enforced."""
    cfg_enabled = EdgeConfig(veto=VetoConfig(news_guard_enabled=True))
    engine = VetoEngine(cfg_enabled)

    cand = Candidate(
        sig_id="CAND-TEST-002",
        ts=int(time.time() * 1000),
        venue="coindcx",
        pair="BTCINR",
        dir="LONG",
        strat="S1-BASIS",
        ver="2.0",
        entry_lo=5000000.0,
        entry_hi=5010000.0,
        sl=4900000.0,
        tp=[5200000.0, 5300000.0],
        tp_pct=[0.5, 0.5],
        risk_pct=0.01,
        notional_inr=100000.0,
        conf_raw=0.88,
        sub_scores=SubScores(0.88, 0.88, 0.88, 0.88, 0.88),
        ttl_s=300,
        max_hold_h=12,
        reason="Test high confidence setup",
        ev_net=25.0,
        hurdle=15.0,
        is_futures=True,
    )

    # Both blackout (0.35) and adverse news (0.80) -> total penalty = 1.15 -> VETO
    ctx = GateContext.create_valid(
        is_macro_blackout=True,
        has_structural_adverse_news=True,
        spread_bps=10.0,
        depth_mult_05pct=10.0,
    )

    dec = engine.evaluate(cand, ctx)
    assert dec.passed is False
    assert dec.action == "VETO"
    assert dec.penalties.get("G15_MACRO_BLACKOUT") == 0.35
    assert dec.penalties.get("G15_ADVERSE_NEWS") == 0.80
    assert "G15_MACRO_EVENT_BLACKOUT" in dec.veto_reasons


@pytest.mark.asyncio
async def test_telegram_why_command_formatting_and_diagnosis(tmp_path):
    """Test /why command:

    - Queries veto_log for the 4 pairs: BTCINR, ETHINR, SOLINR, XRPINR.
    - Displays detailed reasons: LOW_SCORE_REJECT, HARD_VETO, and fallback.
    - If no logs exist for a pair: 'Waiting for enough data to evaluate.'
    """
    db_path = tmp_path / "test_why.db"
    ledger = VetoLedger(str(db_path))

    cfg = EdgeConfig(
        telegram=TelegramConfig(
            enabled=True,
            bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
            admin_chat_ids=[12345],
        ),
        db=DatabaseConfig(path=str(db_path)),
        veto=VetoConfig(news_guard_enabled=False),
    )
    bridge = TelegramBridge(cfg, ledger=ledger)
    engine = VetoEngine(cfg)

    # 1. BTCINR: Soft Reject (Score = 0.62 < 0.75) with Spread and Order Flow penalties
    cand_btc = Candidate(
        sig_id="S1-btcinr-100",
        ts=int(time.time() * 1000),
        venue="coindcx",
        pair="BTCINR",
        dir="LONG",
        strat="S1-BASIS",
        ver="2.0",
        entry_lo=5200000.0,
        entry_hi=5210000.0,
        sl=5050000.0,
        tp=[5350000.0, 5500000.0],
        tp_pct=[0.5, 0.5],
        risk_pct=0.01,
        notional_inr=100000.0,
        conf_raw=0.82,
        sub_scores=SubScores(0.82, 0.82, 0.82, 0.82, 0.82),
        ttl_s=300,
        max_hold_h=12,
        reason="BTC soft reject",
        ev_net=20.0,
        hurdle=15.0,
        is_futures=True,
    )
    ctx_btc = GateContext.create_valid(spread_bps=18.0)  # Spread penalty ~0.20 -> Score = 0.62
    dec_btc = engine.evaluate(cand_btc, ctx_btc)
    ledger.record(dec_btc)

    # 2. ETHINR: Hard Veto (Fail-Closed: Missing spread/depth)
    cand_eth = Candidate(
        sig_id="S2-LONG-ethinr-200",
        ts=int(time.time() * 1000),
        venue="coindcx",
        pair="ETHINR",
        dir="LONG",
        strat="S2-SWEEP",
        ver="2.0",
        entry_lo=250000.0,
        entry_hi=251000.0,
        sl=240000.0,
        tp=[270000.0, 280000.0],
        tp_pct=[0.5, 0.5],
        risk_pct=0.01,
        notional_inr=100000.0,
        conf_raw=0.85,
        sub_scores=SubScores(0.85, 0.85, 0.85, 0.85, 0.85),
        ttl_s=300,
        max_hold_h=12,
        reason="ETH fail closed",
        ev_net=20.0,
        hurdle=15.0,
        is_futures=True,
    )
    ctx_eth = GateContext(spread_bps=None, depth_mult_05pct=None)
    dec_eth = engine.evaluate(cand_eth, ctx_eth)
    ledger.record(dec_eth)

    # 3. SOLINR: No candidates/logs created yet!

    # 4. XRPINR: Soft Reject (Score: 0.68)
    cand_xrp = Candidate(
        sig_id="S3-LONG-xrpinr-400",
        ts=int(time.time() * 1000),
        venue="coindcx",
        pair="XRPINR",
        dir="LONG",
        strat="S3-COIL",
        ver="2.0",
        entry_lo=180.0,
        entry_hi=181.0,
        sl=175.0,
        tp=[190.0, 200.0],
        tp_pct=[0.5, 0.5],
        risk_pct=0.01,
        notional_inr=100000.0,
        conf_raw=0.84,
        sub_scores=SubScores(0.84, 0.84, 0.84, 0.84, 0.84),
        ttl_s=300,
        max_hold_h=12,
        reason="XRP soft reject",
        ev_net=20.0,
        hurdle=15.0,
        is_futures=True,
    )
    ctx_xrp = GateContext.create_valid(spread_bps=16.0)
    dec_xrp = engine.evaluate(cand_xrp, ctx_xrp)
    ledger.record(dec_xrp)

    # Find cmd_why handler in bridge
    cmd_why_handlers = [h.callback for h in bridge.dp.message.handlers if h.callback.__name__ == "cmd_why"]
    assert len(cmd_why_handlers) >= 1
    cmd_why = cmd_why_handlers[0]

    msg = MagicMock()
    msg.from_user.id = 12345
    msg.chat.id = 12345
    msg.reply = AsyncMock()

    await cmd_why(msg)

    assert msg.reply.called
    reply_text = msg.reply.call_args[0][0]

    assert "🔍 SIGNAL DIAGNOSIS" in reply_text
    # BTC/USDT checks
    assert "• BTC/USDT: NO SIGNAL. Reason: [LOW_SCORE_REJECT]" in reply_text
    assert "Missing: G11 Spread" in reply_text
    # ETH/USDT checks
    assert "• ETH/USDT: NO SIGNAL. Reason: [HARD_VETO] Fail-Closed: Missing spread/depth." in reply_text
    # SOL/USDT checks (explicit fallback)
    assert "• SOL/USDT: NO SIGNAL. Reason: Scanning — no qualifying setup triggered recently." in reply_text
    # XRP/USDT checks
    assert "• XRP/USDT: NO SIGNAL. Reason: [LOW_SCORE_REJECT]" in reply_text


@pytest.mark.asyncio
async def test_help_menu_includes_why():
    """Verify /help menu includes /why."""
    cfg = EdgeConfig(
        telegram=TelegramConfig(
            enabled=True,
            bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
            admin_chat_ids=[12345],
        )
    )
    bridge = TelegramBridge(cfg)
    cmd_help = next(h.callback for h in bridge.dp.message.handlers if h.callback.__name__ == "cmd_help")

    msg = MagicMock()
    msg.from_user.id = 12345
    msg.chat.id = 12345
    msg.reply = AsyncMock()

    await cmd_help(msg)
    assert msg.reply.called
    help_text = msg.reply.call_args[0][0]
    assert "/why" in help_text
