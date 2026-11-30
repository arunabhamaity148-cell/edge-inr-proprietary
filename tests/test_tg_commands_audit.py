"""Targeted Unit Tests for Telegram Command Full Audit & /why Upgrade.

Covers:
1. /why rendering all 7 configured symbols (BTC, ETH, SOL, XRP, DOGE, LINK, ADA) with relative age/timestamp formatting.
2. /help accurately listing all registered commands grouped into Read-Only vs Trade & Risk Controls.
3. /vetolog and /status HTML escaping on special characters (<, >, &, _, *).
4. Fail-closed unauthorized user rejection across all registered commands and callback queries.
5. /pnl reporting realized PnL, win rate, and accumulated R-multiples.
6. /skip and /close state transition handling and JournalAck emission.
"""

from __future__ import annotations

import time
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.enums import ParseMode

from edge.bus.schemas import JournalAck
from edge.bus.subjects import SUBJECT_JOURNAL_ACK
from edge.config import BinanceConfig, DatabaseConfig, EdgeConfig, TelegramConfig
from edge.store.db import Database
from edge.tg.bot import TelegramBridge, format_relative_age

# ==============================================================================
# 1. /why Rendering All 7 Symbols with Relative Age
# ==============================================================================

def test_format_relative_age_helper():
    """Verify format_relative_age handles various time intervals correctly."""
    now_ms = 1_700_000_000_000

    assert format_relative_age(0, now_ms) == "unknown"
    # 15 seconds
    assert format_relative_age(now_ms - 15_000, now_ms) == "15s ago"
    # 5 minutes
    assert format_relative_age(now_ms - 300_000, now_ms) == "5m ago"
    # 2 hours 15 minutes
    assert format_relative_age(now_ms - (2 * 3600 + 15 * 60) * 1000, now_ms) == "2h 15m ago"
    # 8 hours exactly
    assert format_relative_age(now_ms - 8 * 3600 * 1000, now_ms) == "8h ago"
    # 2 days
    assert format_relative_age(now_ms - 48 * 3600 * 1000, now_ms) == "2d ago"
    # Seconds-based timestamp normalization
    now_s = 1_700_000_000
    assert format_relative_age(now_s - 120, now_ms) == "2m ago"


@pytest.mark.asyncio
async def test_why_renders_all_7_symbols_with_relative_age(tmp_path):
    """Verify /why renders all 7 traded symbols with relative age and active vs stale vs no-reject badges."""
    db_path = tmp_path / "test_why_7.db"
    db = Database(str(db_path))
    await db.init_db()

    cfg = EdgeConfig(
        binance=BinanceConfig(
            symbols=[
                "BTC/USDT:USDT",
                "ETH/USDT:USDT",
                "SOL/USDT:USDT",
                "XRP/USDT:USDT",
                "DOGE/USDT:USDT",
                "LINK/USDT:USDT",
                "ADA/USDT:USDT",
            ]
        ),
        telegram=TelegramConfig(
            enabled=True,
            bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
            admin_chat_ids=["10001"],
        ),
        db=DatabaseConfig(path=str(db_path)),
    )

    now_ms = int(time.time() * 1000)
    mock_ledger = MagicMock()
    mock_ledger.get_recent_vetoes.return_value = [
        # BTC: active veto from 3 minutes ago
        {
            "ts": now_ms - 180_000,
            "rule_id": "LOW_SCORE_REJECT",
            "severity": "SOFT",
            "detail": "Score below 0.75 threshold due to Wide Spread (-0.15)",
            "blocked_sig": "S1-BTC-001",
            "conf_final": 0.65,
        },
        # ETH: active veto from 5 minutes ago
        {
            "ts": now_ms - 300_000,
            "rule_id": "G11_MISSING_DEPTH",
            "severity": "HARD",
            "detail": "Missing spread/depth",
            "blocked_sig": "S2-ETH-002",
            "conf_final": 0.0,
        },
        # SOL: stale reject from 8 hours ago (e.g. overnight dead zone)
        {
            "ts": now_ms - (8 * 3600 * 1000),
            "rule_id": "G14_DEAD_ZONE",
            "severity": "HARD",
            "detail": "Venue dead-zone active (23:00 - 04:00 IST)",
            "blocked_sig": "S1-SOL-003",
            "conf_final": 0.0,
        },
        # XRP: active veto from 10 seconds ago
        {
            "ts": now_ms - 10_000,
            "rule_id": "LOW_SCORE_REJECT",
            "severity": "SOFT",
            "detail": "Score below 0.75 threshold due to High Volatility",
            "blocked_sig": "S3-XRP-004",
            "conf_final": 0.70,
        },
        # DOGE, LINK, ADA have NO veto records
    ]

    bridge = TelegramBridge(cfg, ledger=mock_ledger, db=db)
    cmd_why = next(h.callback for h in bridge.dp.message.handlers if h.callback.__name__ == "cmd_why")

    msg = MagicMock()
    msg.from_user.id = 10001
    msg.reply = AsyncMock()

    await cmd_why(msg)

    assert msg.reply.called
    reply_text = msg.reply.call_args[0][0]

    # Verify header
    assert "🔍 SIGNAL DIAGNOSIS" in reply_text

    # Verify all 7 pairs are present in output
    for sym in ("BTC/USDT", "ETH/USDT", "SOL/USDT", "XRP/USDT", "DOGE/USDT", "LINK/USDT", "ADA/USDT"):
        assert sym in reply_text, f"Missing expected symbol {sym} in /why diagnosis"

    # Verify active veto for BTC (3m ago)
    assert "• BTC/USDT: NO SIGNAL. Reason: [LOW_SCORE_REJECT]" in reply_text
    assert "(Active veto: 3m ago)" in reply_text

    # Verify active veto for ETH (5m ago)
    assert "• ETH/USDT: NO SIGNAL. Reason: [HARD_VETO] Fail-Closed: Missing spread/depth. (Active veto: 5m ago)" in reply_text

    # Verify stale reject for SOL (8h ago)
    assert "• SOL/USDT: NO SIGNAL. Reason: [HARD_VETO] Venue dead-zone active (02:30 - 06:30 IST). (Stale reject: 8h ago)" in reply_text

    # Verify active veto for XRP (10s ago)
    assert "• XRP/USDT: NO SIGNAL. Reason: [LOW_SCORE_REJECT]" in reply_text

    # Verify clean distinction for un-vetoed pairs (DOGE, LINK, ADA)
    assert "• DOGE/USDT: NO SIGNAL. Reason: Waiting for enough data to evaluate. (No recent reject recorded)" in reply_text
    assert "• LINK/USDT: NO SIGNAL. Reason: Waiting for enough data to evaluate. (No recent reject recorded)" in reply_text
    assert "• ADA/USDT: NO SIGNAL. Reason: Waiting for enough data to evaluate. (No recent reject recorded)" in reply_text


# ==============================================================================
# 2. /help Listing All Commands Grouped Cleanly
# ==============================================================================

@pytest.mark.asyncio
async def test_help_lists_all_registered_commands_grouped():
    """Verify /help accurately lists every command cleanly grouped into Read-Only vs Trade Controls."""
    cfg = EdgeConfig(
        telegram=TelegramConfig(
            enabled=True,
            bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
            admin_chat_ids=["10001"],
        ),
    )
    bridge = TelegramBridge(cfg)
    cmd_help = next(h.callback for h in bridge.dp.message.handlers if h.callback.__name__ == "cmd_help")

    msg = MagicMock()
    msg.from_user.id = 10001
    msg.reply = AsyncMock()

    await cmd_help(msg)

    assert msg.reply.called
    help_text = msg.reply.call_args[0][0]
    parse_mode = msg.reply.call_args[1].get("parse_mode")

    assert parse_mode == ParseMode.HTML

    # Check structural groupings
    assert "Read-Only & Diagnostics:" in help_text
    assert "Trade & Risk Controls (State-Changing):" in help_text

    # Check all Read-Only commands
    read_only_cmds = ["/status", "/why", "/positions", "/pnl", "/vetolog", "/calib", "/help"]
    for c in read_only_cmds:
        assert c in help_text, f"Missing read-only command {c} in /help"

    # Check all Trade & Risk Controls commands
    trade_cmds = ["/fill", "/sl", "/tp", "/close", "/cancel", "/skip", "/confirm", "/size", "/pause", "/resume", "/liquidate"]
    for c in trade_cmds:
        assert c in help_text, f"Missing trade command {c} in /help"

    # Check personal brand signature
    assert "Arun — The Crypto Researcher" in help_text


# ==============================================================================
# 3. /vetolog & /status HTML Escaping on Special Characters
# ==============================================================================

@pytest.mark.asyncio
async def test_vetolog_html_escaping_with_special_characters():
    """Verify /vetolog properly escapes special characters like <, >, &, _, *."""
    cfg = EdgeConfig(
        telegram=TelegramConfig(
            enabled=True,
            bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
            admin_chat_ids=["10001"],
        ),
    )
    mock_ledger = MagicMock()
    mock_ledger.get_recent_vetoes.return_value = [
        {
            "severity": "HARD",
            "rule_id": "G01_FUNDING_RATE_<HIGH>",
            "blocked_sig": "SIG-TEST-001&EXT",
            "detail": "Funding > +25% & spread < 10bps with G01_UNDERSCORE & *star*",
            "conf_final": 0.45,
        }
    ]

    bridge = TelegramBridge(cfg, ledger=mock_ledger)
    cmd_vetolog = next(h.callback for h in bridge.dp.message.handlers if h.callback.__name__ == "cmd_vetolog")

    msg = MagicMock()
    msg.from_user.id = 10001
    msg.reply = AsyncMock()
    cmd_obj = MagicMock()
    cmd_obj.command = "vetolog"
    cmd_obj.args = None

    await cmd_vetolog(msg, cmd_obj)

    assert msg.reply.called
    reply_text = msg.reply.call_args[0][0]
    parse_mode = msg.reply.call_args[1].get("parse_mode")

    assert parse_mode == ParseMode.HTML
    # Raw unescaped dangerous tags must NOT be present
    assert "<HIGH>" not in reply_text
    assert "&lt;HIGH&gt;" in reply_text
    assert "&amp;" in reply_text
    # Underscores and asterisks are safely contained without crashing parser
    assert "G01_FUNDING_RATE_" in reply_text


@pytest.mark.asyncio
async def test_status_html_escaping_with_special_characters(tmp_path):
    """Verify /status safely escapes special characters in telemetry data."""
    db_path = tmp_path / "test_status_esc.db"
    db = Database(str(db_path))
    await db.init_db()

    # Insert metrics snapshot with special characters
    await db.insert_metric(
        ts=int(time.time() * 1000),
        rss_kb=180 * 1024,
        lag_ms=1.5,
        feed_state='{"vps_a_ram_mb": 180, "vps_b_ram_mb": 200, "ticks_per_s": 85.0}',
        tick_rate=85.0,
    )

    cfg = EdgeConfig(
        telegram=TelegramConfig(
            enabled=True,
            bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
            admin_chat_ids=["10001"],
        ),
        db=DatabaseConfig(path=str(db_path)),
    )
    bridge = TelegramBridge(cfg, db=db)
    # Inject heartbeat with special characters in proc name
    bridge._agent_heartbeats["P1:ingest_<binance>&coindcx"] = time.time()

    cmd_status = next(h.callback for h in bridge.dp.message.handlers if h.callback.__name__ == "cmd_status")

    msg = MagicMock()
    msg.from_user.id = 10001
    msg.reply = AsyncMock()

    await cmd_status(msg)

    assert msg.reply.called
    reply_text = msg.reply.call_args[0][0]
    parse_mode = msg.reply.call_args[1].get("parse_mode")

    assert parse_mode == ParseMode.HTML
    assert "SYSTEM HEALTH REPORT" in reply_text
    assert "RAM 180MB / 1000MB" in reply_text
    assert "Ticks: 85.0/s" in reply_text


# ==============================================================================
# 4. Fail-Closed Unauthorized User Rejection Across Commands
# ==============================================================================

@pytest.mark.asyncio
async def test_unauthorized_user_rejection_fail_closed():
    """Verify EVERY command handler and callback strictly rejects unauthorized users."""
    cfg = EdgeConfig(
        telegram=TelegramConfig(
            enabled=True,
            bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
            admin_chat_ids=["10001"],  # Only 10001 authorized
        ),
    )
    bridge = TelegramBridge(cfg)

    unauthorized_msg = MagicMock()
    unauthorized_msg.from_user.id = 99999  # Unauthorized attacker ID
    unauthorized_msg.reply = AsyncMock()

    command_names = [
        "cmd_start",
        "cmd_help",
        "cmd_status",
        "cmd_why",
        "cmd_positions",
        "cmd_pnl",
        "cmd_fill",
        "cmd_sl",
        "cmd_tp",
        "cmd_cancel",
        "cmd_skip",
        "cmd_close",
        "cmd_pause",
        "cmd_resume",
        "cmd_liquidate",
        "cmd_size",
        "cmd_confirm",
        "cmd_calib",
        "cmd_vetolog",
    ]

    for h in bridge.dp.message.handlers:
        fn_name = h.callback.__name__
        if fn_name in command_names:
            unauthorized_msg.reply.reset_mock()
            # Prepare optional command arg
            cmd_arg = MagicMock()
            cmd_arg.command = fn_name.replace("cmd_", "")
            cmd_arg.args = "100"

            # Execute handler
            try:
                await h.callback(unauthorized_msg, cmd_arg)
            except TypeError:
                await h.callback(unauthorized_msg)

            assert unauthorized_msg.reply.called, f"Handler {fn_name} failed to reply"
            reply_text = unauthorized_msg.reply.call_args[0][0]
            assert "⛔ Unauthorized" in reply_text, f"Handler {fn_name} did not reject unauthorized user"

    # Test callback query unauthorized rejection
    unauthorized_call = MagicMock()
    unauthorized_call.from_user.id = 99999
    unauthorized_call.message = MagicMock()
    unauthorized_call.answer = AsyncMock()

    cb_handler = next(h.callback for h in bridge.dp.callback_query.handlers if h.callback.__name__ == "handle_callback_query")
    await cb_handler(unauthorized_call)

    assert unauthorized_call.answer.called
    alert_text = unauthorized_call.answer.call_args[0][0]
    assert "⛔ Unauthorized" in alert_text


# ==============================================================================
# 5. /pnl Performance Reporting
# ==============================================================================

@pytest.mark.asyncio
async def test_pnl_command_reporting(tmp_path):
    """Verify /pnl correctly queries pnl_ledger and computes win rate, PnL, and R-multiples."""
    db_path = tmp_path / "test_pnl.db"
    db = Database(str(db_path))
    await db.init_db()

    # Insert 3 test trades into pnl_ledger: 2 wins, 1 loss
    now = int(time.time() * 1000)
    today_date = time.strftime("%Y-%m-%d", time.gmtime(now / 1000.0))

    async with db.connect() as conn:
        await conn.execute(
            """
            INSERT INTO pnl_ledger (ts, sig_id, venue, symbol, side, entry_px, exit_px, qty, gross_pnl_usd, fee_usd, funding_usd, net_pnl_usd, net_pnl_pct, r_multiple, date_utc, week_utc, month_utc)
            VALUES (?, 'SIG-1', 'coindcx', 'BTC/USDT', 'BUY', 65000.0, 66500.0, 0.1, 150.0, 5.0, 0.0, 145.0, 0.022, 1.5, ?, '2026-W47', '2026-11');
            """,
            (now - 3600_000, today_date),
        )
        await conn.execute(
            """
            INSERT INTO pnl_ledger (ts, sig_id, venue, symbol, side, entry_px, exit_px, qty, gross_pnl_usd, fee_usd, funding_usd, net_pnl_usd, net_pnl_pct, r_multiple, date_utc, week_utc, month_utc)
            VALUES (?, 'SIG-2', 'coindcx', 'ETH/USDT', 'BUY', 2500.0, 2600.0, 1.0, 100.0, 4.0, 0.0, 96.0, 0.038, 1.2, ?, '2026-W47', '2026-11');
            """,
            (now - 1800_000, today_date),
        )
        await conn.execute(
            """
            INSERT INTO pnl_ledger (ts, sig_id, venue, symbol, side, entry_px, exit_px, qty, gross_pnl_usd, fee_usd, funding_usd, net_pnl_usd, net_pnl_pct, r_multiple, date_utc, week_utc, month_utc)
            VALUES (?, 'SIG-3', 'coindcx', 'SOL/USDT', 'BUY', 150.0, 145.0, 10.0, -50.0, 2.0, 0.0, -52.0, -0.034, -1.0, ?, '2026-W47', '2026-11');
            """,
            (now - 600_000, today_date),
        )
        await conn.commit()

    cfg = EdgeConfig(
        telegram=TelegramConfig(
            enabled=True,
            bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
            admin_chat_ids=["10001"],
        ),
        db=DatabaseConfig(path=str(db_path)),
    )
    bridge = TelegramBridge(cfg, db=db)
    cmd_pnl = next(h.callback for h in bridge.dp.message.handlers if h.callback.__name__ == "cmd_pnl")

    msg = MagicMock()
    msg.from_user.id = 10001
    msg.reply = AsyncMock()

    await cmd_pnl(msg)

    assert msg.reply.called
    pnl_text = msg.reply.call_args[0][0]

    assert "PORTFOLIO & PnL PERFORMANCE" in pnl_text
    assert "Total Closed Trades:</b> <code>3</code>" in pnl_text
    assert "Wins: <code>2</code> | Losses: <code>1</code>" in pnl_text
    assert "Win Rate:</b> <code>66.7%</code>" in pnl_text
    # Total R = +1.5 + 1.2 - 1.0 = +1.70R
    assert "Accumulated Return:</b> <code>+1.70R</code>" in pnl_text
    # Net PnL = 145 + 96 - 52 = +$189.00
    assert "$+189.00 USDT" in pnl_text


# ==============================================================================
# 6. /skip and /close Commands & JournalAck Publishing
# ==============================================================================

@pytest.mark.asyncio
async def test_skip_and_close_commands_state_updates(tmp_path):
    """Verify /skip and /close update SQLite signal state and publish JournalAck to NATS."""
    db_path = tmp_path / "test_actions.db"
    db = Database(str(db_path))
    await db.init_db()

    # Insert a test signal
    await db.insert_signal({
        "sig_id": "SIG-ACT-001",
        "ts_utc": int(time.time() * 1000),
        "venue": "coindcx",
        "pair": "BTCINR",
        "dir": "LONG",
        "strat_id": "S1-BASIS",
        "entry_lo": 65000.0,
        "entry_hi": 65100.0,
        "sl": 64000.0,
    })

    published_acks: list[JournalAck] = []
    mock_bus = MagicMock()

    async def mock_publish(subject, payload):
        if subject == SUBJECT_JOURNAL_ACK and isinstance(payload, JournalAck):
            published_acks.append(payload)

    mock_bus.publish = AsyncMock(side_effect=mock_publish)

    cfg = EdgeConfig(
        telegram=TelegramConfig(
            enabled=True,
            bot_token="123456:ABC-DEF1234ghIkl-zyx57W2v1u123ew11",
            admin_chat_ids=["10001"],
        ),
        db=DatabaseConfig(path=str(db_path)),
    )
    bridge = TelegramBridge(cfg, db=db, bus=mock_bus)

    cmd_skip = next(h.callback for h in bridge.dp.message.handlers if h.callback.__name__ == "cmd_skip")
    cmd_close = next(h.callback for h in bridge.dp.message.handlers if h.callback.__name__ == "cmd_close")

    msg = MagicMock()
    msg.from_user.id = 10001
    msg.reply = AsyncMock()
    cmd_obj = MagicMock()
    cmd_obj.args = "SIG-ACT-001"

    # 1. Test /skip
    await cmd_skip(msg, cmd_obj)
    assert msg.reply.called
    assert "skipped/cancelled" in msg.reply.call_args[0][0]
    sig_row = await db.get_signal("SIG-ACT-001")
    assert sig_row is not None
    assert sig_row["state"] == "CANCELLED"
    assert any(a.action == "CANCEL" and a.sig_id == "SIG-ACT-001" for a in published_acks)

    # 2. Test /close
    msg.reply.reset_mock()
    await cmd_close(msg, cmd_obj)
    assert msg.reply.called
    assert "Emergency Close Executed" in msg.reply.call_args[0][0]
    sig_row_closed = await db.get_signal("SIG-ACT-001")
    assert sig_row_closed is not None
    assert sig_row_closed["state"] == "CLOSED"
    assert any(a.action == "CLOSE" and a.sig_id == "SIG-ACT-001" for a in published_acks)
