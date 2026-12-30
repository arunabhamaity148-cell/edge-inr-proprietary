"""Targeted Unit Tests for Claude Forensic Audit Remediation (Batch 3).

Verifies:
1. [C4] >= caps for positions and weekly signals in gates.py
2. [C7 & H4] Fail-closed killswitch DB read and no auto-resume on unrecognized Kill actions
3. [C7 & H4] Fail-closed VETO published on unexpected candidate evaluation exception
4. [H5 & TTL] 1-min sampled 4h BTC drawdown deque & seconds-to-ms TTL normalization
5. [H5 & Equity] PnLLedger equity_usd wiring in veto & fallback FX in strategist
6. [C9] Telegram TimeoutError does not suppress retry & clean cmd_vetolog markdown
7. [H8] NewsHarvester stale veto re-emission & NewsLexer altcoin scoping + word boundary regex
8. [H9] Binance ±0.5% depth returns 0.0 without thin-book fallback
9. [H10] MemoryManager conservative RSS fallback & periodic gen2 GC
10. [Math] RSI Wilder loop fix, symmetric I3 lower-wick cascade, sub-$1 indicator precision
"""

from __future__ import annotations

import asyncio
import json
import time
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pytest

from edge.bus.schemas import (
    Candidate,
    Kill,
    NewsEvent,
    SubScores,
    VetoDecision,
    encode,
)
from edge.common.memory import MemoryManager
from edge.config import EdgeConfig, RiskLimitsConfig, TelegramConfig
from edge.features.indicators import rsi
from edge.features.main import _format_indicator_precision
from edge.features.sniper_edges import evaluate_i3_liquidation_cascade
from edge.ingest.binance import BinanceFeed
from edge.news.harvester import NewsHarvester
from edge.news.lexer import NewsLexer
from edge.risk.pnl_ledger import PnLLedger
from edge.strategist.main import StrategistService
from edge.tg.bot import TelegramBridge
from edge.veto.gates import GateContext, VetoEngine
from edge.veto.main import VetoService


def _make_candidate(**kwargs) -> Candidate:
    """Helper to create complete valid Candidate without missing schema fields."""
    defaults = {
        "sig_id": "TEST-CAND-001",
        "ts": int(time.time() * 1000),
        "venue": "coindcx",
        "pair": "BTCUSDT",
        "dir": "LONG",
        "strat": "S1-BASIS",
        "ver": "3.1",
        "entry_lo": 65000.0,
        "entry_hi": 65100.0,
        "sl": 64000.0,
        "tp": [67000.0],
        "tp_pct": [1.0],
        "risk_pct": 0.01,
        "notional_inr": 100000.0,
        "conf_raw": 0.90,
        "sub_scores": SubScores(setup=0.9, align=0.9, regime=0.9, rail=0.9, news=0.9),
        "ttl_s": 300,
        "max_hold_h": 12,
        "reason": "Targeted test candidate",
        "ev_net": 35.0,
        "hurdle": 15.0,
        "is_futures": True,
    }
    defaults.update(kwargs)
    return Candidate(**defaults)


# ==============================================================================
# 1. [C4] Risk Caps: >= Comparison & Config Driven Limits
# ==============================================================================

def test_risk_caps_greater_or_equal_comparison():
    """Verify open_positions >= max_positions and signals_this_week >= max_signals trigger VETO."""
    cfg = EdgeConfig(risk=RiskLimitsConfig(max_concurrent_positions=2, max_signals_per_week=8))
    engine = VetoEngine(cfg)
    cand = _make_candidate(sig_id="TEST-CAPS-1")

    # 1. Open positions == 2 must TRIGGER veto (not wait for 3)
    ctx_pos2 = GateContext.create_valid(open_positions=2)
    dec_pos2 = engine.evaluate(cand, ctx_pos2)
    assert dec_pos2.passed is False
    assert dec_pos2.penalties.get("G08_MAX_POSITIONS_REACHED") == 1.0
    assert "G08_MAX_2_CONCURRENT_POSITIONS_2" in dec_pos2.veto_reasons

    # Open positions == 1 must PASS positions gate
    ctx_pos1 = GateContext.create_valid(open_positions=1)
    dec_pos1 = engine.evaluate(cand, ctx_pos1)
    assert "G08_MAX_POSITIONS_REACHED" not in dec_pos1.penalties

    # 2. Signals this week == 8 must TRIGGER veto (not wait for 9)
    ctx_sig8 = GateContext.create_valid(signals_this_week=8)
    dec_sig8 = engine.evaluate(cand, ctx_sig8)
    assert dec_sig8.passed is False
    assert dec_sig8.penalties.get("G08_WEEKLY_QUOTA_REACHED") == 1.0
    assert "G08_MAX_8_SIGNALS_PER_WEEK_8" in dec_sig8.veto_reasons

    # Signals this week == 7 must PASS quota gate
    ctx_sig7 = GateContext.create_valid(signals_this_week=7)
    dec_sig7 = engine.evaluate(cand, ctx_sig7)
    assert "G08_WEEKLY_QUOTA_REACHED" not in dec_sig7.penalties


def test_risk_caps_custom_config_limits():
    """Verify risk caps read dynamically from config with safe defaults."""
    cfg_custom = EdgeConfig(risk=RiskLimitsConfig(max_concurrent_positions=5, max_signals_per_week=15))
    engine = VetoEngine(cfg_custom)
    cand = _make_candidate(sig_id="TEST-CAPS-2")

    # 4 positions passes under limit 5
    ctx4 = GateContext.create_valid(open_positions=4)
    assert "G08_MAX_POSITIONS_REACHED" not in engine.evaluate(cand, ctx4).penalties

    # 5 positions triggers veto under limit 5
    ctx5 = GateContext.create_valid(open_positions=5)
    dec5 = engine.evaluate(cand, ctx5)
    assert dec5.penalties.get("G08_MAX_POSITIONS_REACHED") == 1.0
    assert "G08_MAX_5_CONCURRENT_POSITIONS_5" in dec5.veto_reasons


# ==============================================================================
# 2. [C7 & H4] Killswitch Fail-Closed Startup & Action Guard
# ==============================================================================

@pytest.mark.asyncio
async def test_killswitch_load_fails_closed_when_db_missing():
    """Verify load_killswitch_state fails closed (paused=True) if DB file does not exist on startup."""
    cfg = EdgeConfig(env="test")
    engine = VetoEngine(cfg)
    mock_ledger = MagicMock()
    mock_ledger.db_path = "/non/existent/edge_db_never_created.db"
    mock_bus = AsyncMock()

    svc = VetoService(engine, mock_ledger, mock_bus)
    assert svc.paused is False
    assert svc._kill_switch_active is False

    await svc.load_killswitch_state()

    assert svc.paused is True
    assert svc._kill_switch_active is True


@pytest.mark.asyncio
async def test_killswitch_unrecognized_action_does_not_resume():
    """Verify unrecognized Kill action with state=False does not auto-resume operations."""
    cfg = EdgeConfig(env="test")
    engine = VetoEngine(cfg)
    mock_ledger = MagicMock()
    mock_ledger.db_path = None
    mock_bus = AsyncMock()

    svc = VetoService(engine, mock_ledger, mock_bus)
    # Put service in paused state
    svc.paused = True
    svc._kill_switch_active = True

    # Send Kill message with state=False but unrecognized action "QUERY_STATUS"
    kill_unknown = Kill(state=False, reason="status_check", actor="bot", ts=1700000000000, action="QUERY_STATUS")
    await svc.on_killswitch_msg(encode(kill_unknown))

    # Must STILL be paused!
    assert svc.paused is True
    assert svc._kill_switch_active is True

    # Valid RESUME resumes
    kill_resume = Kill(state=False, reason="manual_resume", actor="admin", ts=1700000001000, action="RESUME")
    await svc.on_killswitch_msg(encode(kill_resume))
    assert svc.paused is False
    assert svc._kill_switch_active is False


# ==============================================================================
# 3. [C7 & H4] Candidate Evaluation Exception Fails Closed
# ==============================================================================

@pytest.mark.asyncio
async def test_candidate_eval_unexpected_exception_emits_veto():
    """Verify that if an unexpected exception occurs during candidate evaluation, a fail-closed VETO is published."""
    cfg = EdgeConfig(env="test")
    engine = VetoEngine(cfg)
    mock_ledger = MagicMock()
    mock_ledger.db_path = None
    mock_ledger.record = MagicMock()
    mock_bus = AsyncMock()

    svc = VetoService(engine, mock_ledger, mock_bus)
    cand = _make_candidate(sig_id="CRASH-CAND-001")

    # Mock engine.evaluate to raise unexpected exception
    with patch.object(engine, "evaluate", side_effect=RuntimeError("Hardware failure in calculation")):
        await svc.on_candidate_msg(encode(cand))

    # Assert VetoDecision was published with passed=False and action="VETO"
    assert mock_bus.publish.called
    published_decision: VetoDecision = mock_bus.publish.call_args_list[0][0][1]
    assert published_decision.sig_id == "CRASH-CAND-001"
    assert published_decision.passed is False
    assert published_decision.action == "VETO"
    assert any("VETO_UNEXPECTED_EVAL_EXCEPTION_RuntimeError" in r for r in published_decision.veto_reasons)


# ==============================================================================
# 4. [H5 & TTL] 1-Min Sampled 4h BTC Drawdown & Seconds Timestamp Normalization
# ==============================================================================

def test_btc_price_one_minute_sampling_4h_deque():
    """Verify BTC price is sampled at most once per minute in 240-entry deque."""
    cfg = EdgeConfig(env="test")
    engine = VetoEngine(cfg)
    mock_ledger = MagicMock()
    mock_ledger.db_path = None
    mock_bus = AsyncMock()

    svc = VetoService(engine, mock_ledger, mock_bus)
    assert svc._btc_prices.maxlen == 240

    # Rapid ticks within same minute: should NOT grow deque
    t0 = 10000.0
    svc._record_btc_price(t0, 60000.0)
    assert len(svc._btc_prices) == 1
    assert svc._btc_prices[-1] == (t0, 60000.0)

    svc._record_btc_price(t0 + 10.0, 60050.0)
    assert len(svc._btc_prices) == 1
    assert svc._btc_prices[-1] == (t0, 60050.0)

    svc._record_btc_price(t0 + 59.0, 60100.0)
    assert len(svc._btc_prices) == 1
    assert svc._btc_prices[-1] == (t0, 60100.0)

    # Next minute (>= 60s): should append new sample
    t1 = t0 + 60.0
    svc._record_btc_price(t1, 60200.0)
    assert len(svc._btc_prices) == 2
    assert svc._btc_prices[-1] == (t1, 60200.0)

    # Fill 300 minutes: deque maxlen=240 caps entries to exactly 4h (240 minutes)
    for m in range(2, 300):
        svc._record_btc_price(t0 + m * 60.0, 60000.0 + m)
    assert len(svc._btc_prices) == 240


def test_ttl_guard_seconds_timestamp_normalization():
    """Verify seconds-based timestamp (<= 1e12) is normalized to ms and checked against TTL."""
    cfg = EdgeConfig(env="test")
    engine = VetoEngine(cfg)

    now_s = time.time()
    # Expired signal: generated 100s ago with 30s TTL, using SECONDS timestamp
    cand_expired_sec = _make_candidate(
        sig_id="EXPIRED-SEC",
        ts=int(now_s - 100),  # e.g. 1774390000 (seconds)
        ttl_s=30,  # 30 second TTL
    )

    ctx = GateContext.create_valid()
    dec = engine.evaluate(cand_expired_sec, ctx)
    assert dec.passed is False
    assert dec.penalties.get("VETO_SIGNAL_EXPIRED") == 1.0
    assert any("VETO_SIGNAL_EXPIRED" in r for r in dec.veto_reasons)


# ==============================================================================
# 5. [H5 & Wiring] Live Equity Lookup & Strategist Fallback FX
# ==============================================================================

def test_veto_live_equity_usd_lookup():
    """Verify VetoService reads pnl_ledger.equity_usd (not non-existent equity)."""
    cfg = EdgeConfig(env="test")
    engine = VetoEngine(cfg)
    mock_ledger = MagicMock()
    mock_ledger.db_path = None
    mock_bus = AsyncMock()

    # Mock PnLLedger with equity_usd = 25000.0
    mock_pnl = MagicMock(spec=PnLLedger)
    mock_pnl.equity_usd = 25000.0
    mock_pnl.is_halted = False
    mock_pnl.consecutive_losses = 0

    svc = VetoService(engine, mock_ledger, mock_bus, pnl_ledger=mock_pnl)
    # Set price cache for USDT/INR = 90.0
    svc._latest_price[("coindcx", "usdt_inr")] = 90.0

    cand = _make_candidate(
        sig_id="EQ-TEST",
        venue="coindcx",
        pair="BTC/USDT",
        notional_inr=5000.0,  # $5,000 USD notional
        is_futures=True,
    )
    # Prime tick data so context initializes
    now_ts = time.time()
    svc._last_tick_ts[("coindcx", "btc_usdt")] = now_ts
    svc._last_tick_ts["btc_usdt"] = now_ts
    svc._latest_spread_bps[("coindcx", "btc_usdt")] = 5.0
    svc._latest_spread_bps["btc_usdt"] = 5.0
    svc._latest_depth_notional[("coindcx", "btc_usdt")] = 100000.0
    svc._latest_depth_notional["btc_usdt"] = 100000.0
    svc._latest_funding_ann[("coindcx", "btc_usdt")] = 0.05
    svc._latest_funding_ann["btc_usdt"] = 0.05
    svc._latest_basis_bps[("coindcx", "btc_usdt")] = 2.0
    svc._latest_basis_bps["btc_usdt"] = 2.0

    ctx = svc._build_context(cand)
    # equity_inr = 25000.0 * 90.0 = 2,250,000 INR
    # cand_notional_inr = 5000.0 * 90.0 = 450,000 INR
    # effective_leverage = 450,000 / 2,250,000 = 0.20
    assert ctx.effective_leverage == 0.20


def test_strategist_fallback_fx_reads_risk_config():
    """Verify Strategist reads self.config.risk.default_usdt_inr."""
    cfg = EdgeConfig(risk=RiskLimitsConfig(default_usdt_inr=92.5))
    mock_bus = AsyncMock()
    svc = StrategistService(mock_bus, cfg)

    # Empty price cache, should fall back to 92.5
    assert svc.get_usdt_inr_rate() == 92.5

    # With live price cached, should return live price
    svc._latest_price["coindcx:usdt_inr"] = 91.2
    assert svc.get_usdt_inr_rate() == 91.2


# ==============================================================================
# 6. [C9] Telegram Timeout Retries & Markdown Formatting
# ==============================================================================

@pytest.mark.asyncio
async def test_telegram_timeout_does_not_mark_sent_and_retries():
    """Verify TimeoutError does not mark signal as SENT in DB and allows retry to succeed."""
    cfg = EdgeConfig(env="test")
    mock_db = AsyncMock()
    mock_db.is_signal_broadcast_sent.return_value = False

    bridge = TelegramBridge(cfg, db=mock_db)
    bridge.bot = MagicMock()

    # Attempt 1 raises TimeoutError, Attempt 2 succeeds
    bridge.bot.send_message = AsyncMock(side_effect=[TimeoutError("5s timeout"), True])

    sig_id = "SIG-RETRY-001"
    success = await bridge._send_with_retry(
        chat_id="12345",
        text="Test signal",
        max_retries=2,
        base_backoff_s=0.01,
        sig_id=sig_id,
    )

    assert success is True
    assert bridge.bot.send_message.call_count == 2
    # Mark sent was called exactly ONCE: only after successful send on attempt 2!
    assert mock_db.mark_signal_broadcast_sent.call_count == 1
    mock_db.mark_signal_broadcast_sent.assert_called_with(sig_id, "12345", status="SENT")


@pytest.mark.asyncio
async def test_cmd_vetolog_markdown_formatting_clean():
    """Verify cmd_vetolog renders [PASSED] cleanly without stray asterisks."""
    cfg = EdgeConfig(
        env="test",
        telegram=TelegramConfig(enabled=True, bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11", admin_chat_ids=["99999"]),
    )
    mock_ledger = MagicMock()
    mock_ledger.get_recent_vetoes.return_value = [
        {"severity": "INFO", "rule_id": "CLEARED", "blocked_sig": "SIG-CLEARED-1", "detail": "All gates passed", "conf_final": 0.88}
    ]

    bridge = TelegramBridge(cfg, ledger=mock_ledger)
    bridge.bot = MagicMock()

    msg = MagicMock()
    msg.from_user.id = 99999
    msg.chat.id = 99999
    msg.reply = AsyncMock()
    cmd = MagicMock()
    cmd.command = "vetolog"
    cmd.args = None

    # Find handler
    cmd_vetolog = next(h.callback for h in bridge.dp.message.handlers if h.callback.__name__ == "cmd_vetolog")
    await cmd_vetolog(msg, cmd)

    assert msg.reply.called
    reply_text = msg.reply.call_args[0][0]
    # Check that [PASSED] is present and does not have stray markdown asterisk *[PASSED]*
    assert "• ✅ [PASSED] #SIG-CLEARED-1 (Score: 0.88)" in reply_text
    assert "*[PASSED]*" not in reply_text


# ==============================================================================
# 7. [H8] NewsHarvester Re-Emission & Lexer Altcoin Scoping + Regex Boundaries
# ==============================================================================

@pytest.mark.asyncio
async def test_news_harvester_re_emits_stale_veto_periodically():
    """Verify NewsHarvester keeps refreshing/re-emitting stale-feed veto while feed remains stale."""
    published_events: list[NewsEvent] = []

    async def cb(evt: NewsEvent) -> None:
        published_events.append(evt)

    harvester = NewsHarvester(on_event_cb=cb, poll_interval_s=0.01, mock_mode=False)
    harvester._last_successful_poll_ts = time.time() - 350.0  # Stale > 300s
    harvester._poll_feeds = AsyncMock()

    harvester._running = True
    task = asyncio.create_task(harvester.run())
    # Allow a few quick poll cycles
    await asyncio.sleep(0.06)
    harvester._running = False
    await task

    # Assert multiple stale events were emitted to keep refreshing the veto
    stale_evts = [e for e in published_events if e.impact == "structural_adverse" and "STALE" in e.id]
    assert len(stale_evts) >= 2


def test_news_lexer_altcoin_asset_tagging():
    """Verify SOL, XRP, DOGE, LINK, ADA are properly tagged instead of GLOBAL."""
    res_sol = NewsLexer.analyze("Solana breaks past key technical resistance")
    assert res_sol.asset == "SOL"

    res_xrp = NewsLexer.analyze("Ripple Labs announces major expansion in cross-border settlements")
    assert res_xrp.asset == "XRP"

    res_doge = NewsLexer.analyze("Dogecoin foundation releases updated development roadmap")
    assert res_doge.asset == "DOGE"

    res_link = NewsLexer.analyze("Chainlink expands decentralized oracle coverage to new networks")
    assert res_link.asset == "LINK"

    res_ada = NewsLexer.analyze("Cardano achieves network scaling milestone with Hydra update")
    assert res_ada.asset == "ADA"


def test_news_lexer_word_boundary_directional_keywords():
    """Verify word-boundary regex prevents false positives like 'against' -> 'gain' or 'fallout' -> 'fall'."""
    # "against" contains substring "gain", but must NOT match directional bullish!
    res_against = NewsLexer.analyze("Regulator files legal action against regional crypto exchange")
    assert res_against.impact != "directional"
    assert res_against.polarity <= 0.0

    # "fallout" contains substring "fall", but must NOT match directional bearish!
    res_fallout = NewsLexer.analyze("Market assesses political fallout following international summit")
    assert res_fallout.impact != "directional"

    # Exact word "gain" must match directional bullish
    res_gain = NewsLexer.analyze("Bitcoin books solid 4% gain in robust Asian trading session")
    assert res_gain.impact == "directional"
    assert res_gain.polarity == 0.40

    # Exact word "fall" must match directional bearish
    res_fall = NewsLexer.analyze("Ethereum prices fall 3% following rejection at trend resistance")
    assert res_fall.impact == "directional"
    assert res_fall.polarity == -0.40


# ==============================================================================
# 8. [H9] Binance ±0.5% Depth Returns 0.0 Without Thin-Book Fallback
# ==============================================================================

@pytest.mark.asyncio
async def test_binance_thin_book_returns_zero_depth():
    """Verify Binance depth stream returns 0.0 when no orders fall within ±0.5% (prevents G11 fail-open)."""
    feed = BinanceFeed(symbols=["BTCUSDT"])

    depth_events = []

    async def on_depth(evt):
        depth_events.append(evt)

    feed.on_depth_cb = on_depth

    # Feed order book where bids/asks are at ±5% from mid (far outside ±0.5%)
    # mid = 100.0, bid_boundary = 99.5, ask_boundary = 100.5
    # bids at 90.0 (< 99.5), asks at 110.0 (> 100.5)
    data = {
        "e": "depthUpdate",
        "s": "BTCUSDT",
        "E": 1700000000000,
        "u": 12345,
        "pu": 12344,
        "b": [["90.0", "1.0"], ["89.0", "2.0"]],
        "a": [["110.0", "1.0"], ["111.0", "2.0"]],
    }

    await feed.process_message(json.dumps(data))

    assert len(depth_events) == 1
    # Depth must be 0.0, NOT 492.0 from top-20 fallback
    assert depth_events[0].depth_05pct_notional == 0.0


# ==============================================================================
# 9. [H10] MemoryManager Conservative RSS & Periodic Gen2 Sweep
# ==============================================================================

def test_memory_manager_conservative_rss_fallback():
    """Verify MemoryManager returns conservative fail-closed estimate when RSS reading fails."""
    mgr = MemoryManager()
    real_open = open

    def _no_proc(path, *args, **kwargs):
        if str(path) == "/proc/self/status":
            raise OSError("no proc")
        return real_open(path, *args, **kwargs)

    with patch("edge.common.logger.get_rss_kb", side_effect=OSError("Access denied")), \
         patch("builtins.open", side_effect=_no_proc), \
         patch("sys.platform", "unknown_os"), \
         patch.dict("sys.modules", {"psutil": None}):
        rss = mgr.get_rss_mb()
        # Must be conservative fail-closed estimate (>= 300MB), not silent 0.0 or 50.0
        assert rss >= 300.0


def test_memory_manager_periodic_gen2_sweep():
    """Verify schedule_periodic_gc runs full collection after interval elapsed."""
    mgr = MemoryManager()
    # Initial run
    assert mgr.schedule_periodic_gc(interval_s=10.0) is False

    # Simulate 15s elapsed
    mgr._last_gen2_ts = time.time() - 15.0
    with patch("gc.collect") as mock_gc:
        assert mgr.schedule_periodic_gc(interval_s=10.0) is True
        assert mock_gc.called


# ==============================================================================
# 10. [Math Fixes] RSI Loop, Symmetric I3 Lower-Wick, Sub-$1 Indicator Precision
# ==============================================================================

def test_rsi_wilder_loop_does_not_double_count():
    """Verify RSI Wilder smoothing loop starts at period + 1 without double-counting period-1 delta."""
    prices = np.array([
        100.0, 102.0, 101.0, 103.0, 102.5, 104.0, 103.5, 105.0,
        104.5, 106.0, 105.5, 107.0, 106.5, 108.0, 107.5, 109.0,
        108.5, 110.0, 109.5, 111.0
    ], dtype=np.float32)

    res = rsi(prices, period=14)
    assert len(res) == len(prices)
    # First 14 entries are baseline 50.0
    assert (res[:14] == 50.0).all()
    # Index 14 (15th price, 14 deltas) has real RSI
    assert res[14] > 50.0
    # RSI must be strictly bounded in [0, 100]
    assert (res >= 0.0).all() and (res <= 100.0).all()


def test_i3_cascade_symmetric_lower_wick_detection():
    """Verify long liquidations (lower wicks) are detected symmetrically with short liquidations (upper wicks)."""
    # 1. Short liquidation: huge upper wick (upper_wick=50.0, lower_wick=1.0)
    is_casc_upper, _, ci_upper = evaluate_i3_liquidation_cascade(
        delta_oi_neg=-500000.0,
        adv=100000.0,
        wick_len=0.0,
        body_len=2.0,
        total_range=60.0,
        rv_5=0.05,
        rv_50=0.01,
        atr_val=10.0,
        price_reclaimed_vwap=False,
        upper_wick=50.0,
        lower_wick=1.0,
    )
    assert is_casc_upper is True
    assert ci_upper > 3.0

    # 2. Long liquidation: huge lower wick (upper_wick=1.0, lower_wick=50.0)
    is_casc_lower, _, ci_lower = evaluate_i3_liquidation_cascade(
        delta_oi_neg=-500000.0,
        adv=100000.0,
        wick_len=0.0,
        body_len=2.0,
        total_range=60.0,
        rv_5=0.05,
        rv_50=0.01,
        atr_val=10.0,
        price_reclaimed_vwap=False,
        upper_wick=1.0,
        lower_wick=50.0,
    )
    assert is_casc_lower is True
    assert ci_lower > 3.0
    # Both upper and lower wick yield identical CI
    assert ci_upper == ci_lower


def test_sub_dollar_precision_preservation():
    """Verify _format_indicator_precision preserves 8 decimals for sub-$1 coins (DOGE/ADA/XRP)."""
    # DOGE @ $0.1425: atr_14 = 0.00015678 must NOT truncate to 0.0002
    atr_doge = _format_indicator_precision(0.00015678, ref_price=0.1425)
    assert atr_doge == 0.00015678

    # XRP @ $0.6543: ema_50 = 0.65123456 must NOT truncate to 0.6512
    ema_xrp = _format_indicator_precision(0.65123456, ref_price=0.6543)
    assert ema_xrp == 0.65123456

    # BTC @ $65,000: atr_14 uses standard 4 decimals
    atr_btc = _format_indicator_precision(142.123456, ref_price=65000.0)
    assert atr_btc == 142.1235
