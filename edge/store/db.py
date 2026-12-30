"""EDGE/INR Async SQLite Storage Engine.

Blueprint §1.7:
- aiosqlite asynchronous database access.
- WAL mode, NORMAL synchronous, 128 MB mmap, 8 MB cache.
- Centralized async connection factory applying busy_timeout=5000 and synchronous=NORMAL on every connection.
- Complete schema migration for signals, fills, veto_log, news_events, metrics, calib, config, pnl_ledger, risk_state.
- Tracker is sole writer on signals (INSERT ... ON CONFLICT DO NOTHING + explicit updates).
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

import aiosqlite

from edge.store.sqlite_util import sqlite_cache_size

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

logger = logging.getLogger("edge.store.db")

SCHEMA_SQL = """
PRAGMA busy_timeout=10000;
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA cache_size=-8000;
PRAGMA journal_size_limit=33554432;
PRAGMA mmap_size=0;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS signals (
    sig_id TEXT PRIMARY KEY,
    ts_utc INTEGER NOT NULL,
    venue TEXT NOT NULL,
    pair TEXT NOT NULL,
    dir TEXT NOT NULL,
    strat_id TEXT NOT NULL,
    entry_lo REAL NOT NULL,
    entry_hi REAL NOT NULL,
    sl REAL NOT NULL,
    initial_sl REAL,
    entry_price REAL,
    tp1 REAL,
    tp2 REAL,
    tp3 REAL,
    tp_pct TEXT DEFAULT '',
    r_multiple REAL DEFAULT 0.0,
    size_pct REAL,
    approved_notional REAL,
    approved_risk_pct REAL,
    conf_raw REAL,
    conf_cal REAL,
    conf_final REAL,
    sub_scores TEXT,
    veto_hash TEXT,
    news_clearance_id TEXT,
    ttl_s INTEGER,
    state TEXT DEFAULT 'PENDING',
    cohort TEXT DEFAULT '',
    created_at INTEGER
);

CREATE TABLE IF NOT EXISTS fills (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sig_id TEXT NOT NULL,
    side TEXT NOT NULL,
    px REAL NOT NULL,
    qty REAL NOT NULL,
    fee REAL DEFAULT 0.0,
    slip_bps REAL DEFAULT 0.0,
    ts INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS veto_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER NOT NULL,
    rule_id TEXT NOT NULL,
    severity TEXT NOT NULL,
    detail TEXT NOT NULL,
    blocked_sig TEXT NOT NULL,
    conf_final REAL,
    veto_hash TEXT,
    cohort TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS news_events (
    id TEXT PRIMARY KEY,
    ts INTEGER NOT NULL,
    src TEXT,
    domain TEXT,
    tier TEXT,
    impact TEXT,
    action TEXT,
    pol REAL,
    vel_10m INTEGER,
    asset TEXT,
    ttl_min INTEGER,
    ttl_s INTEGER,
    summary TEXT,
    raw TEXT
);

CREATE TABLE IF NOT EXISTS metrics (
    ts INTEGER PRIMARY KEY,
    rss_kb INTEGER,
    lag_ms INTEGER,
    feed_state TEXT,
    n_cand INTEGER,
    n_fired INTEGER,
    conf_hist TEXT,
    tick_rate REAL DEFAULT 0.0
);

CREATE TABLE IF NOT EXISTS calib (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    score_bucket TEXT NOT NULL,
    total_trades INTEGER NOT NULL DEFAULT 0,
    wins INTEGER NOT NULL DEFAULT 0,
    losses INTEGER NOT NULL DEFAULT 0,
    calibrated_probability REAL NOT NULL DEFAULT 0.0,
    updated_at INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS config (
    k TEXT PRIMARY KEY,
    v TEXT NOT NULL,
    updated_at INTEGER
);

CREATE TABLE IF NOT EXISTS trade_transitions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sig_id TEXT NOT NULL,
    prev_state TEXT NOT NULL,
    new_state TEXT NOT NULL,
    price REAL NOT NULL,
    sl REAL NOT NULL,
    r_multiple REAL NOT NULL,
    message TEXT,
    ts INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS pnl_ledger (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts INTEGER NOT NULL,
    sig_id TEXT NOT NULL,
    venue TEXT NOT NULL,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    entry_px REAL NOT NULL,
    exit_px REAL NOT NULL,
    qty REAL NOT NULL,
    gross_pnl_usd REAL NOT NULL,
    fee_usd REAL DEFAULT 0.0,
    funding_usd REAL DEFAULT 0.0,
    net_pnl_usd REAL NOT NULL,
    net_pnl_pct REAL NOT NULL,
    r_multiple REAL NOT NULL,
    date_utc TEXT NOT NULL,
    week_utc TEXT NOT NULL,
    month_utc TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS risk_state (
    k TEXT PRIMARY KEY,
    v TEXT NOT NULL,
    updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS tg_broadcasts (
    sig_id TEXT PRIMARY KEY,
    ts INTEGER NOT NULL,
    chat_id TEXT NOT NULL,
    status TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tracker_alerts (
    alert_key TEXT PRIMARY KEY,
    sig_id TEXT NOT NULL,
    state TEXT NOT NULL,
    ts INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS kill_funnel (
    date_utc TEXT NOT NULL,
    strategy TEXT NOT NULL,
    gate_or_stage TEXT NOT NULL,
    count INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL,
    PRIMARY KEY (date_utc, strategy, gate_or_stage)
);

CREATE TABLE IF NOT EXISTS signal_execution_audit (
    signal_id TEXT PRIMARY KEY,
    symbol TEXT NOT NULL,
    strategy TEXT NOT NULL,
    t_close INTEGER NOT NULL DEFAULT 0,
    t_tg INTEGER NOT NULL DEFAULT 0,
    t_ack INTEGER NOT NULL DEFAULT 0,
    t_fill INTEGER NOT NULL DEFAULT 0,
    p_signal REAL NOT NULL DEFAULT 0.0,
    p_fill REAL NOT NULL DEFAULT 0.0,
    is_bps REAL NOT NULL DEFAULT 0.0,
    status TEXT NOT NULL DEFAULT 'PENDING'
);
"""


_KILLSWITCH_OFF = {"0", "false", "False", "OFF", "off", "normal", "NORMAL"}

# Columns the current writers expect. Legacy DBs created with CREATE TABLE IF NOT EXISTS
# never gained later columns, so startup must ADD COLUMN when PRAGMA table_info lacks them.
# Every ADD COLUMN uses a DEFAULT or is nullable so existing rows stay valid.
TABLE_COLUMN_MIGRATIONS: dict[str, tuple[tuple[str, str], ...]] = {
    "signals": (
        ("ts_utc", "INTEGER DEFAULT 0"),
        ("venue", "TEXT DEFAULT ''"),
        ("pair", "TEXT DEFAULT ''"),
        ("dir", "TEXT DEFAULT ''"),
        ("strat_id", "TEXT DEFAULT ''"),
        ("entry_lo", "REAL DEFAULT 0.0"),
        ("entry_hi", "REAL DEFAULT 0.0"),
        ("sl", "REAL DEFAULT 0.0"),
        ("initial_sl", "REAL"),
        ("entry_price", "REAL"),
        ("tp1", "REAL"),
        ("tp2", "REAL"),
        ("tp3", "REAL"),
        ("tp_pct", "TEXT DEFAULT ''"),
        ("r_multiple", "REAL DEFAULT 0.0"),
        ("size_pct", "REAL"),
        ("approved_notional", "REAL"),
        ("approved_risk_pct", "REAL"),
        ("conf_raw", "REAL"),
        ("conf_cal", "REAL"),
        ("conf_final", "REAL"),
        ("sub_scores", "TEXT"),
        ("veto_hash", "TEXT"),
        ("news_clearance_id", "TEXT"),
        ("ttl_s", "INTEGER"),
        ("state", "TEXT DEFAULT 'PENDING'"),
        ("cohort", "TEXT DEFAULT ''"),
        ("created_at", "INTEGER"),
    ),
    "fills": (
        ("sig_id", "TEXT DEFAULT ''"),
        ("side", "TEXT DEFAULT ''"),
        ("px", "REAL DEFAULT 0.0"),
        ("qty", "REAL DEFAULT 0.0"),
        ("fee", "REAL DEFAULT 0.0"),
        ("slip_bps", "REAL DEFAULT 0.0"),
        ("ts", "INTEGER DEFAULT 0"),
    ),
    "veto_log": (
        ("ts", "INTEGER DEFAULT 0"),
        ("rule_id", "TEXT DEFAULT ''"),
        ("severity", "TEXT DEFAULT ''"),
        ("detail", "TEXT DEFAULT ''"),
        ("blocked_sig", "TEXT DEFAULT ''"),
        ("conf_final", "REAL"),
        ("veto_hash", "TEXT"),
        ("cohort", "TEXT DEFAULT ''"),
    ),
    "news_events": (
        ("ts", "INTEGER DEFAULT 0"),
        ("src", "TEXT DEFAULT ''"),
        ("domain", "TEXT DEFAULT ''"),
        ("tier", "TEXT DEFAULT ''"),
        ("impact", "TEXT DEFAULT ''"),
        ("action", "TEXT DEFAULT 'HOLD'"),
        ("pol", "REAL DEFAULT 0.0"),
        ("vel_10m", "INTEGER DEFAULT 0"),
        ("asset", "TEXT DEFAULT 'GLOBAL'"),
        ("ttl_min", "INTEGER DEFAULT 15"),
        ("ttl_s", "INTEGER DEFAULT 900"),
        ("summary", "TEXT DEFAULT ''"),
        ("raw", "TEXT DEFAULT ''"),
    ),
    "metrics": (
        ("rss_kb", "INTEGER"),
        ("lag_ms", "INTEGER"),
        ("feed_state", "TEXT"),
        ("n_cand", "INTEGER"),
        ("n_fired", "INTEGER"),
        ("conf_hist", "TEXT"),
        ("tick_rate", "REAL DEFAULT 0.0"),
    ),
    "kill_funnel": (
        ("date_utc", "TEXT DEFAULT ''"),
        ("strategy", "TEXT DEFAULT ''"),
        ("gate_or_stage", "TEXT DEFAULT ''"),
        ("count", "INTEGER DEFAULT 0"),
        ("updated_at", "INTEGER DEFAULT 0"),
    ),
    "signal_execution_audit": (
        ("symbol", "TEXT DEFAULT ''"),
        ("strategy", "TEXT DEFAULT ''"),
        ("t_close", "INTEGER DEFAULT 0"),
        ("t_tg", "INTEGER DEFAULT 0"),
        ("t_ack", "INTEGER DEFAULT 0"),
        ("t_fill", "INTEGER DEFAULT 0"),
        ("p_signal", "REAL DEFAULT 0.0"),
        ("p_fill", "REAL DEFAULT 0.0"),
        ("is_bps", "REAL DEFAULT 0.0"),
        ("status", "TEXT DEFAULT 'PENDING'"),
    ),
    "budget_signals": (
        ("ts", "REAL DEFAULT 0.0"),
        ("base", "TEXT DEFAULT ''"),
        ("strat", "TEXT DEFAULT ''"),
        ("dir", "TEXT DEFAULT ''"),
    ),
    "budget_sl": (
        ("consec", "INTEGER DEFAULT 0"),
        ("lock_until", "REAL DEFAULT 0.0"),
        ("last_sl_ts", "REAL DEFAULT 0.0"),
    ),
    "tracker_alerts": (
        ("sig_id", "TEXT DEFAULT ''"),
        ("state", "TEXT DEFAULT ''"),
        ("ts", "INTEGER DEFAULT 0"),
    ),
}


def _is_duplicate_column_error(exc: BaseException) -> bool:
    return "duplicate column name" in str(exc).lower()


def migrate_missing_columns_sync(
    conn: sqlite3.Connection,
    tables: tuple[str, ...] | None = None,
) -> list[str]:
    """Add missing writer columns using PRAGMA table_info. Safe to call repeatedly."""
    added: list[str] = []
    wanted = tables if tables is not None else tuple(TABLE_COLUMN_MIGRATIONS)
    for table in wanted:
        columns = TABLE_COLUMN_MIGRATIONS.get(table)
        if not columns:
            continue
        rows = conn.execute(f"PRAGMA table_info({table});").fetchall()
        if not rows:
            continue
        existing = {str(row[1]) for row in rows}
        for name, decl in columns:
            if name in existing:
                continue
            try:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl};")
                added.append(f"{table}.{name}")
                existing.add(name)
            except sqlite3.OperationalError as exc:
                if _is_duplicate_column_error(exc):
                    existing.add(name)
                    continue
                raise
    return added


async def migrate_missing_columns(
    db: aiosqlite.Connection,
    tables: tuple[str, ...] | None = None,
) -> list[str]:
    """Async counterpart of migrate_missing_columns_sync. WAL-safe and idempotent."""
    added: list[str] = []
    wanted = tables if tables is not None else tuple(TABLE_COLUMN_MIGRATIONS)
    for table in wanted:
        columns = TABLE_COLUMN_MIGRATIONS.get(table)
        if not columns:
            continue
        async with db.execute(f"PRAGMA table_info({table});") as cur:
            rows = await cur.fetchall()
        if not rows:
            continue
        existing = {str(row[1]) for row in rows}
        for name, decl in columns:
            if name in existing:
                continue
            try:
                await db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl};")
                added.append(f"{table}.{name}")
                existing.add(name)
            except Exception as exc:
                if _is_duplicate_column_error(exc):
                    existing.add(name)
                    continue
                raise
    return added


async def stale_halt_superseded(db_path: str | Path, kill_ts_ms: int) -> bool:
    """True when SQLite already cleared killswitch at or after this halt timestamp.

    Fail closed: unreadable DB, missing row, or a newer halt returns False so the halt still applies.
    """
    if kill_ts_ms <= 0:
        return False
    path = Path(db_path)
    if not path.exists():
        return False
    try:
        async with get_db_connection(path) as conn:
            async with conn.execute("SELECT v, updated_at FROM config WHERE k = 'killswitch';") as cur:
                row = await cur.fetchone()
    except Exception:
        return False
    if row is None:
        return False
    value = str(row[0]).strip()
    updated_at = int(row[1] or 0)
    return value in _KILLSWITCH_OFF and updated_at >= int(kill_ts_ms)


@asynccontextmanager
async def get_db_connection(db_path: str | Path) -> AsyncIterator[aiosqlite.Connection]:
    """Centralized async SQLite connection factory (R20, P1-40).

    Applies WAL mode, busy_timeout=5000ms, synchronous=NORMAL, foreign_keys=ON,
    configured cache_size, 32MB journal cap, and mmap_size=0 on EVERY connection.
    """
    path = Path(db_path)
    async with aiosqlite.connect(path) as conn:
        await conn.execute("PRAGMA busy_timeout=10000;")
        await conn.execute("PRAGMA synchronous=NORMAL;")
        await conn.execute("PRAGMA foreign_keys=ON;")
        await conn.execute(f"PRAGMA cache_size={sqlite_cache_size()};")
        await conn.execute("PRAGMA journal_size_limit=33554432;")
        await conn.execute("PRAGMA mmap_size=0;")
        yield conn


class Database:
    """Asynchronous SQLite manager for VPS-B state and telemetry persistence."""

    def __init__(self, db_path: str | Path = "/var/lib/edge/edge.db"):
        self.db_path = Path(db_path)
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            logger.warning(f"[DB] Cannot create parent directory for {self.db_path}: {e}. Falling back to data/edge.db")
            self.db_path = Path("data/edge.db")
            self.db_path.parent.mkdir(parents=True, exist_ok=True)

    @asynccontextmanager
    async def connect(self) -> AsyncIterator[aiosqlite.Connection]:
        """Provide a connection from the centralized factory."""
        async with get_db_connection(self.db_path) as conn:
            yield conn

    async def init_schema(self) -> None:
        """Initialize SQLite tables and performance PRAGMAs with safe column migrations."""
        async with self.connect() as db:
            await db.executescript(SCHEMA_SQL)
            await db.execute(f"PRAGMA cache_size={sqlite_cache_size()};")
            added = await migrate_missing_columns(db)
            await db.commit()
            if added:
                logger.info("[DB] Schema migration added columns: %s", ", ".join(added))
            logger.info(f"[DB] Initialized schema at {self.db_path}")

    async def init_db(self) -> None:
        """Alias for init_schema to ensure all tables exist."""
        await self.init_schema()

    async def insert_signal(self, sig: dict[str, Any]) -> None:
        """Insert candidate signal on conflict do nothing (Tracker is sole writer on signals)."""
        sql = """
        INSERT INTO signals (
            sig_id, ts_utc, venue, pair, dir, strat_id, entry_lo, entry_hi, sl,
            initial_sl, entry_price, tp1, tp2, tp3, tp_pct, r_multiple, size_pct,
            approved_notional, approved_risk_pct, conf_raw, conf_cal, conf_final,
            sub_scores, veto_hash, news_clearance_id, ttl_s, state, cohort, created_at
        ) VALUES (
            :sig_id, :ts_utc, :venue, :pair, :dir, :strat_id, :entry_lo, :entry_hi, :sl,
            :initial_sl, :entry_price, :tp1, :tp2, :tp3, :tp_pct, :r_multiple, :size_pct,
            :approved_notional, :approved_risk_pct, :conf_raw, :conf_cal, :conf_final,
            :sub_scores, :veto_hash, :news_clearance_id, :ttl_s, :state, :cohort, :created_at
        )
        ON CONFLICT(sig_id) DO NOTHING;
        """
        params = dict(sig)
        params.setdefault("initial_sl", params.get("sl", 0.0))
        entry_mid = (params.get("entry_lo", 0.0) + params.get("entry_hi", 0.0)) / 2.0
        params.setdefault("entry_price", entry_mid)
        params.setdefault("tp1", 0.0)
        params.setdefault("tp2", 0.0)
        params.setdefault("tp3", 0.0)
        raw_tp_pct = params.get("tp_pct")
        if isinstance(raw_tp_pct, (list, tuple)):
            params["tp_pct"] = json.dumps([float(x) for x in raw_tp_pct])
        elif raw_tp_pct is None:
            params["tp_pct"] = ""
        else:
            params["tp_pct"] = str(raw_tp_pct)
        params.setdefault("size_pct", 1.0)
        params.setdefault("approved_notional", params.get("notional_inr", 0.0))
        params.setdefault("approved_risk_pct", params.get("size_pct", 0.0))
        params.setdefault("r_multiple", 0.0)
        params.setdefault("conf_raw", 0.0)
        params.setdefault("conf_cal", 0.0)
        params.setdefault("conf_final", 0.0)
        params.setdefault("sub_scores", "")
        params.setdefault("veto_hash", "")
        params.setdefault("news_clearance_id", "")
        params.setdefault("ttl_s", 180)
        params.setdefault("state", "PENDING")
        params.setdefault("cohort", "")
        params.setdefault("created_at", int(time.time() * 1000))

        async with self.connect() as db:
            await db.execute(sql, params)
            await db.commit()

    async def insert_fill(
        self,
        sig_id: str,
        side: str,
        px: float,
        qty: float,
        fee: float = 0.0,
        slip_bps: float = 0.0,
        ts: int = 0,
    ) -> None:
        """Insert execution fill record."""
        sql = "INSERT INTO fills (sig_id, side, px, qty, fee, slip_bps, ts) VALUES (?, ?, ?, ?, ?, ?, ?);"
        async with self.connect() as db:
            await db.execute(sql, (sig_id, side, px, qty, fee, slip_bps, ts))
            await db.commit()

    async def insert_metric(
        self,
        ts: int,
        rss_kb: int,
        lag_ms: int,
        feed_state: str,
        n_cand: int = 0,
        n_fired: int = 0,
        conf_hist: list[float] | None = None,
        tick_rate: float = 0.0,
    ) -> None:
        """Insert system health metric snapshot."""
        sql = """
        INSERT OR REPLACE INTO metrics (ts, rss_kb, lag_ms, feed_state, n_cand, n_fired, conf_hist, tick_rate)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?);
        """
        async with self.connect() as db:
            try:
                await db.execute(
                    sql,
                    (ts, rss_kb, lag_ms, feed_state, n_cand, n_fired, json.dumps(conf_hist or []), tick_rate),
                )
            except Exception as exc:
                err_msg = str(exc).lower()
                if "no column named tick_rate" in err_msg or "has no column named tick_rate" in err_msg:
                    fallback_sql = "INSERT OR REPLACE INTO metrics (ts, rss_kb, lag_ms, feed_state, n_cand, n_fired, conf_hist) VALUES (?, ?, ?, ?, ?, ?, ?);"
                    await db.execute(
                        fallback_sql,
                        (ts, rss_kb, lag_ms, feed_state, n_cand, n_fired, json.dumps(conf_hist or [])),
                    )
                else:
                    logger.error(f"[DB] insert_metric failed: {exc}")
                    raise
            await db.commit()

    record_metrics = insert_metric

    async def update_signal_state(
        self,
        sig_id: str,
        state: str,
        sl: float | None = None,
    ) -> None:
        """Update trade state and optional revised stop loss."""
        if sl is not None:
            sql = "UPDATE signals SET state = ?, sl = ? WHERE sig_id = ?;"
            params = (state, sl, sig_id)
        else:
            sql = "UPDATE signals SET state = ? WHERE sig_id = ?;"
            params = (state, sig_id)

        async with self.connect() as db:
            await db.execute(sql, params)
            await db.commit()

    async def update_signal_fill(
        self,
        sig_id: str,
        entry_price: float,
        state: str = "ACTIVE",
    ) -> None:
        """Record fill price and transition signal from PENDING to ACTIVE state."""
        sql = "UPDATE signals SET state = ?, entry_price = ? WHERE sig_id = ?;"
        async with self.connect() as db:
            await db.execute(sql, (state, entry_price, sig_id))
            await db.commit()

    async def get_active_signals(self) -> list[dict[str, Any]]:
        """Fetch all signals currently in non-terminal tracked states."""
        sql = """
        SELECT sig_id, ts_utc, venue, pair, dir, strat_id, entry_lo, entry_hi,
               sl, initial_sl, entry_price, tp1, tp2, tp3, tp_pct, r_multiple, size_pct,
               approved_notional, approved_risk_pct, ttl_s, state, created_at
        FROM signals
        WHERE state IN ('PENDING', 'ACTIVE', 'TP1_HIT', 'TP2_HIT')
        ORDER BY created_at ASC;
        """
        async with self.connect() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(sql) as cursor:
                rows = await cursor.fetchall()
                return [dict(row) for row in rows]

    async def get_signal(self, sig_id: str) -> dict[str, Any] | None:
        """Fetch a specific signal by ID."""
        sql = "SELECT * FROM signals WHERE sig_id = ?;"
        async with self.connect() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(sql, (sig_id,)) as cursor:
                row = await cursor.fetchone()
                return dict(row) if row else None

    async def get_config(self, key: str, default: str | None = None) -> str | None:
        """Fetch key from config table."""
        sql = "SELECT v FROM config WHERE k = ?;"
        async with self.connect() as db:
            async with db.execute(sql, (key,)) as cursor:
                row = await cursor.fetchone()
                return str(row[0]) if row else default

    async def get_config_row(self, key: str) -> tuple[str, int] | None:
        """Return (value, updated_at) for a config key, or None if absent."""
        sql = "SELECT v, updated_at FROM config WHERE k = ?;"
        async with self.connect() as db:
            async with db.execute(sql, (key,)) as cursor:
                row = await cursor.fetchone()
                if row is None:
                    return None
                return str(row[0]), int(row[1] or 0)

    async def set_config(self, key: str, value: str) -> None:
        """Set key-value in config table."""
        sql = "INSERT OR REPLACE INTO config (k, v, updated_at) VALUES (?, ?, ?);"
        now_ms = int(time.time() * 1000)
        async with self.connect() as db:
            await db.execute(sql, (key, value, now_ms))
            await db.commit()

    async def flush_kill_funnel(self, counts: dict[tuple[str, str, str], int]) -> int:
        """Upsert in-memory kill-funnel counts into SQLite."""
        if not counts:
            return 0
        now_ms = int(time.time() * 1000)
        rows = [(d, s, g, int(c), now_ms) for (d, s, g), c in counts.items() if c > 0]
        if not rows:
            return 0
        sql = """
        INSERT INTO kill_funnel (date_utc, strategy, gate_or_stage, count, updated_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(date_utc, strategy, gate_or_stage) DO UPDATE SET
            count = count + excluded.count,
            updated_at = excluded.updated_at;
        """
        async with self.connect() as db:
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS kill_funnel (
                    date_utc TEXT NOT NULL,
                    strategy TEXT NOT NULL,
                    gate_or_stage TEXT NOT NULL,
                    count INTEGER NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL,
                    PRIMARY KEY (date_utc, strategy, gate_or_stage)
                );
                """
            )
            await db.executemany(sql, rows)
            await db.commit()
        return len(rows)

    async def get_kill_funnel(self, date_utc: str | None = None) -> list[dict[str, Any]]:
        """Query kill-funnel aggregates ordered by count descending."""
        async with self.connect() as db:
            db.row_factory = aiosqlite.Row
            if date_utc:
                sql = """
                SELECT date_utc, strategy, gate_or_stage, count, updated_at
                FROM kill_funnel WHERE date_utc = ?
                ORDER BY count DESC, strategy ASC, gate_or_stage ASC;
                """
                params: tuple[Any, ...] = (date_utc,)
            else:
                sql = """
                SELECT date_utc, strategy, gate_or_stage, count, updated_at
                FROM kill_funnel
                ORDER BY date_utc DESC, count DESC, strategy ASC, gate_or_stage ASC;
                """
                params = ()
            async with db.execute(sql, params) as cur:
                rows = await cur.fetchall()
                return [dict(r) for r in rows]

    async def upsert_execution_audit(
        self,
        *,
        signal_id: str,
        symbol: str,
        strategy: str,
        t_close: int = 0,
        t_tg: int = 0,
        p_signal: float = 0.0,
        status: str = "SENT",
    ) -> None:
        """Create or update signal execution latency & slippage audit record."""
        async with self.connect() as db:
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS signal_execution_audit (
                    signal_id TEXT PRIMARY KEY,
                    symbol TEXT NOT NULL,
                    strategy TEXT NOT NULL,
                    t_close INTEGER NOT NULL DEFAULT 0,
                    t_tg INTEGER NOT NULL DEFAULT 0,
                    t_ack INTEGER NOT NULL DEFAULT 0,
                    t_fill INTEGER NOT NULL DEFAULT 0,
                    p_signal REAL NOT NULL DEFAULT 0.0,
                    p_fill REAL NOT NULL DEFAULT 0.0,
                    is_bps REAL NOT NULL DEFAULT 0.0,
                    status TEXT NOT NULL DEFAULT 'PENDING'
                );
                """
            )
            await db.execute(
                """
                INSERT INTO signal_execution_audit (
                    signal_id, symbol, strategy, t_close, t_tg, p_signal, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(signal_id) DO UPDATE SET
                    t_close = CASE WHEN excluded.t_close > 0 THEN excluded.t_close ELSE signal_execution_audit.t_close END,
                    t_tg = CASE WHEN excluded.t_tg > 0 THEN excluded.t_tg ELSE signal_execution_audit.t_tg END,
                    p_signal = CASE WHEN excluded.p_signal > 0 THEN excluded.p_signal ELSE signal_execution_audit.p_signal END,
                    status = excluded.status;
                """,
                (signal_id, symbol, strategy, int(t_close), int(t_tg), float(p_signal), status),
            )
            await db.commit()

    async def record_execution_fill_audit(
        self,
        *,
        signal_id: str,
        p_fill: float,
        t_ack: int,
        t_fill: int,
        direction: str = "LONG",
        symbol: str = "",
        strategy: str = "",
        p_signal_fallback: float = 0.0,
    ) -> float:
        """Record fill timing and compute signed Implementation Shortfall (IS_bps)."""
        import math

        async with self.connect() as db:
            db.row_factory = aiosqlite.Row
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS signal_execution_audit (
                    signal_id TEXT PRIMARY KEY,
                    symbol TEXT NOT NULL,
                    strategy TEXT NOT NULL,
                    t_close INTEGER NOT NULL DEFAULT 0,
                    t_tg INTEGER NOT NULL DEFAULT 0,
                    t_ack INTEGER NOT NULL DEFAULT 0,
                    t_fill INTEGER NOT NULL DEFAULT 0,
                    p_signal REAL NOT NULL DEFAULT 0.0,
                    p_fill REAL NOT NULL DEFAULT 0.0,
                    is_bps REAL NOT NULL DEFAULT 0.0,
                    status TEXT NOT NULL DEFAULT 'PENDING'
                );
                """
            )
            async with db.execute(
                "SELECT p_signal FROM signal_execution_audit WHERE signal_id = ?;",
                (signal_id,),
            ) as cur:
                row = await cur.fetchone()
            p_signal = float(row["p_signal"]) if (row and row["p_signal"]) else float(p_signal_fallback)
            if p_signal <= 0.0:
                async with db.execute(
                    "SELECT entry_price, entry_lo, entry_hi FROM signals WHERE sig_id = ?;",
                    (signal_id,),
                ) as scur:
                    srow = await scur.fetchone()
                if srow:
                    ep = float(srow["entry_price"] or 0.0)
                    if ep > 0.0:
                        p_signal = ep
                    else:
                        p_signal = (float(srow["entry_lo"] or 0.0) + float(srow["entry_hi"] or 0.0)) / 2.0

            is_bps = 0.0
            if (
                p_signal > 0.0
                and p_fill > 0.0
                and math.isfinite(p_signal)
                and math.isfinite(p_fill)
            ):
                if direction.upper() == "SHORT":
                    is_bps = round(((p_signal - p_fill) / p_signal) * 10000.0, 2)
                else:
                    is_bps = round(((p_fill - p_signal) / p_signal) * 10000.0, 2)

            await db.execute(
                """
                INSERT INTO signal_execution_audit (
                    signal_id, symbol, strategy, t_ack, t_fill, p_signal, p_fill, is_bps, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'FILLED')
                ON CONFLICT(signal_id) DO UPDATE SET
                    t_ack = excluded.t_ack,
                    t_fill = excluded.t_fill,
                    p_signal = CASE WHEN signal_execution_audit.p_signal > 0 THEN signal_execution_audit.p_signal ELSE excluded.p_signal END,
                    p_fill = excluded.p_fill,
                    is_bps = excluded.is_bps,
                    status = 'FILLED';
                """,
                (signal_id, symbol or "UNKNOWN", strategy or "UNKNOWN", int(t_ack), int(t_fill), float(p_signal), float(p_fill), is_bps),
            )
            await db.commit()
            return is_bps

    async def get_execution_audit(self, signal_id: str) -> dict[str, Any] | None:
        """Fetch execution audit row by signal_id."""
        async with self.connect() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT * FROM signal_execution_audit WHERE signal_id = ?;",
                (signal_id,),
            ) as cur:
                row = await cur.fetchone()
                return dict(row) if row else None

    async def insert_transition(
        self,
        sig_id: str,
        prev_state: str,
        new_state: str,
        price: float,
        sl: float,
        r_multiple: float,
        message: str,
        ts: int,
    ) -> None:
        """Record an immutable state transition event."""
        sql = """
        INSERT INTO trade_transitions (sig_id, prev_state, new_state, price, sl, r_multiple, message, ts)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?);
        """
        async with self.connect() as db:
            await db.execute(sql, (sig_id, prev_state, new_state, price, sl, r_multiple, message, ts))
            await db.commit()

    async def insert_calib(
        self,
        score_bucket: str,
        total_trades: int,
        wins: int,
        losses: int,
        calibrated_probability: float,
        updated_at: int | None = None,
    ) -> None:
        """Insert a probability calibration record."""
        ts = updated_at if updated_at is not None else int(time.time() * 1000)
        sql = """
        INSERT INTO calib (score_bucket, total_trades, wins, losses, calibrated_probability, updated_at)
        VALUES (?, ?, ?, ?, ?, ?);
        """
        async with self.connect() as db:
            await db.execute(sql, (score_bucket, total_trades, wins, losses, calibrated_probability, ts))
            await db.commit()

    async def get_calib_data(self) -> list[dict[str, Any]]:
        """Fetch all calibration bucket rows."""
        sql = "SELECT id, score_bucket, total_trades, wins, losses, calibrated_probability, updated_at FROM calib ORDER BY id ASC;"
        async with self.connect() as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(sql) as cursor:
                rows = await cursor.fetchall()
                return [dict(row) for row in rows]

    async def insert_news_event(
        self,
        event_id: str,
        ts: int,
        src: str,
        domain: str,
        tier: str,
        pol: float,
        impact: str,
        action: str,
        ttl_s: int,
        asset: str = "GLOBAL",
        summary: str = "",
        ttl_min: int | None = None,
        vel_10m: int = 0,
        raw: str = "",
    ) -> None:
        """Persist a news headline event for sentiment audit and retrospective calibration."""
        resolved_ttl_min = int(ttl_min) if ttl_min is not None else max(0, int(ttl_s) // 60)
        sql = """
        INSERT OR REPLACE INTO news_events
        (id, ts, src, domain, tier, pol, impact, action, ttl_min, ttl_s, asset, summary, vel_10m, raw)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
        """
        async with self.connect() as db:
            await db.execute(
                sql,
                (
                    event_id,
                    ts,
                    src,
                    domain,
                    tier,
                    pol,
                    impact,
                    action,
                    resolved_ttl_min,
                    ttl_s,
                    asset,
                    summary,
                    int(vel_10m),
                    raw or summary,
                ),
            )
            await db.commit()

    async def is_signal_broadcast_sent(self, sig_id: str) -> bool:
        """Check if signal has already been broadcast to Telegram (P2-8)."""
        sql = "SELECT 1 FROM tg_broadcasts WHERE sig_id = ? AND status = 'SENT';"
        async with self.connect() as db:
            async with db.execute(sql, (sig_id,)) as cursor:
                row = await cursor.fetchone()
                return row is not None

    async def mark_signal_broadcast_sent(
        self, sig_id: str, chat_id: str = "", status: str = "SENT"
    ) -> None:
        """Record signal broadcast sent marker in DB (P2-8)."""
        sql = """
        INSERT INTO tg_broadcasts (sig_id, ts, chat_id, status)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(sig_id) DO UPDATE SET ts = excluded.ts, chat_id = excluded.chat_id, status = excluded.status;
        """
        now = int(time.time() * 1000)
        async with self.connect() as db:
            await db.execute(sql, (sig_id, now, str(chat_id), status))
            await db.commit()

    async def is_tracker_alert_sent(self, sig_id: str, state: str) -> bool:
        """True when this paper-trade alert was already delivered."""
        alert_key = f"{sig_id}:{str(state).upper()}"
        sql = "SELECT 1 FROM tracker_alerts WHERE alert_key = ?;"
        try:
            async with self.connect() as db:
                async with db.execute(sql, (alert_key,)) as cursor:
                    row = await cursor.fetchone()
                    return row is not None
        except Exception:
            return False

    async def mark_tracker_alert_sent(self, sig_id: str, state: str) -> None:
        """Persist tracker alert delivery so restart/replay cannot re-send TP1 etc."""
        alert_key = f"{sig_id}:{str(state).upper()}"
        sql = """
        INSERT INTO tracker_alerts (alert_key, sig_id, state, ts)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(alert_key) DO NOTHING;
        """
        now = int(time.time() * 1000)
        try:
            async with self.connect() as db:
                await db.execute(
                    """
                    CREATE TABLE IF NOT EXISTS tracker_alerts (
                        alert_key TEXT PRIMARY KEY,
                        sig_id TEXT NOT NULL,
                        state TEXT NOT NULL,
                        ts INTEGER NOT NULL
                    );
                    """
                )
                await db.execute(sql, (alert_key, sig_id, str(state).upper(), now))
                await db.commit()
        except Exception as exc:
            logger.warning("[DB] tracker alert persist failed: %s", exc)

    async def run_lightweight_cleanup(self, retention_days: int = 30) -> dict[str, Any]:
        """Prune old metrics rows and run non-blocking PASSIVE WAL checkpoint (no live VACUUM)."""
        cutoff_ms = int((time.time() - retention_days * 86400) * 1000)
        report: dict[str, Any] = {"pruned_metrics": 0, "checkpoint": "PASSIVE"}
        async with self.connect() as db:
            async with db.execute("DELETE FROM metrics WHERE ts < ?;", (cutoff_ms,)) as cur:
                report["pruned_metrics"] = cur.rowcount
            await db.commit()
            await (await db.execute("PRAGMA wal_checkpoint(PASSIVE);")).close()
        return report

    async def run_maintenance(self, retention_days: int = 90) -> dict[str, Any]:
        """Prune old metrics/veto logs, run wal_checkpoint(TRUNCATE), integrity check, and VACUUM (P1-43)."""
        cutoff_ms = int((time.time() - retention_days * 86400) * 1000)
        report: dict[str, Any] = {"pruned_metrics": 0, "pruned_veto": 0, "pruned_broadcasts": 0, "integrity": "OK"}
        async with self.connect() as db:
            # 1. Prune old records
            async with db.execute("DELETE FROM metrics WHERE ts < ?;", (cutoff_ms,)) as cur:
                report["pruned_metrics"] = cur.rowcount
            async with db.execute("DELETE FROM veto_log WHERE ts < ?;", (cutoff_ms,)) as cur:
                report["pruned_veto"] = cur.rowcount
            async with db.execute("DELETE FROM tg_broadcasts WHERE ts < ?;", (cutoff_ms,)) as cur:
                report["pruned_broadcasts"] = cur.rowcount
            await db.commit()

            # 2. Integrity check
            async with db.execute("PRAGMA integrity_check;") as cur:
                rows = list(await cur.fetchall())
                report["integrity"] = rows[0][0] if rows else "UNKNOWN"

            # 3. WAL Checkpoint TRUNCATE
            await (await db.execute("PRAGMA wal_checkpoint(TRUNCATE);")).close()

            # 4. VACUUM
            await (await db.execute("VACUUM;")).close()
        return report

class KillFunnelTracker:
    """Bounded in-memory kill-funnel counter dict flushed periodically to SQLite (Phase 1)."""

    def __init__(self, max_keys: int = 2000) -> None:
        self._counts: dict[tuple[str, str, str], int] = {}
        self._max_keys = max_keys

    def record(self, strategy: str, gate_or_stage: str, date_utc: str | None = None) -> None:
        """Increment in-memory counter for (date_utc, strategy, gate_or_stage)."""
        if date_utc is None:
            date_utc = time.strftime("%Y-%m-%d", time.gmtime())
        strat = (strategy or "UNKNOWN").strip() or "UNKNOWN"
        stage = (gate_or_stage or "UNKNOWN").strip() or "UNKNOWN"
        key = (date_utc, strat, stage)
        if key not in self._counts and len(self._counts) >= self._max_keys:
            # Evict oldest date entries to keep memory strictly bounded
            oldest_date = min(k[0] for k in self._counts)
            self._counts = {k: v for k, v in self._counts.items() if k[0] != oldest_date}
        self._counts[key] = self._counts.get(key, 0) + 1

    def snapshot(self) -> dict[tuple[str, str, str], int]:
        """Return a shallow copy of pending counts without clearing."""
        return dict(self._counts)

    async def flush(self, db_path: str | Path) -> int:
        """Persist accumulated counts to SQLite kill_funnel table and clear buffer."""
        if not self._counts:
            return 0
        pending = self._counts
        self._counts = {}
        try:
            db = Database(db_path)
            return await db.flush_kill_funnel(pending)
        except Exception as exc:
            # Restore counts so no telemetry is silently dropped
            for k, v in pending.items():
                self._counts[k] = self._counts.get(k, 0) + v
            logger.error(f"[DB] Kill-funnel flush failed for {db_path}: {exc}", exc_info=True)
            raise


async def init_db(db_path: str | Path = "/var/lib/edge/edge.db") -> Database:
    """Convenience function to instantiate and initialize the SQLite database with full schema."""
    db = Database(db_path)
    await db.init_db()
    return db
