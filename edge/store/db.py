"""EDGE/INR Async SQLite Storage Engine.

Blueprint §1.7:
- aiosqlite asynchronous database access.
- WAL mode, NORMAL synchronous, 128 MB mmap, 8 MB cache.
- Complete schema migration for signals, fills, veto_log, news_events, metrics, calib, and config.
"""

import json
import logging
import time
from pathlib import Path
from typing import Any

import aiosqlite

logger = logging.getLogger("edge.store.db")

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA cache_size=-8000;
PRAGMA mmap_size=134217728;
PRAGMA busy_timeout=5000;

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
    tp1 REAL,
    tp2 REAL,
    tp3 REAL,
    r_multiple REAL,
    size_pct REAL,
    conf_raw REAL,
    conf_cal REAL,
    conf_final REAL,
    sub_scores TEXT,
    veto_hash TEXT,
    news_clearance_id TEXT,
    ttl_s INTEGER,
    state TEXT,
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
    veto_hash TEXT
);

CREATE TABLE IF NOT EXISTS news_events (
    id TEXT PRIMARY KEY,
    ts INTEGER NOT NULL,
    src TEXT,
    domain TEXT,
    tier TEXT,
    impact TEXT,
    pol REAL,
    vel_10m INTEGER,
    asset TEXT,
    ttl_min INTEGER,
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
"""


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

    async def init_schema(self) -> None:
        """Initialize SQLite tables and performance PRAGMAs."""
        async with aiosqlite.connect(self.db_path) as db:
            await db.executescript(SCHEMA_SQL)
            # Automatic schema migration for existing databases
            try:
                await db.execute("ALTER TABLE metrics ADD COLUMN tick_rate REAL DEFAULT 0.0;")
            except Exception as exc:
                logger.debug(f"[DB] Migration notice: {exc}")
            await db.commit()
            logger.info(f"[DB] Initialized schema at {self.db_path}")

    async def init_db(self) -> None:
        """Alias for init_schema to ensure all tables including calib exist."""
        await self.init_schema()

    async def insert_signal(self, sig: dict[str, Any]) -> None:
        """Insert or replace candidate/fired signal."""
        sql = """
        INSERT OR REPLACE INTO signals (
            sig_id, ts_utc, venue, pair, dir, strat_id, entry_lo, entry_hi, sl,
            tp1, tp2, tp3, r_multiple, size_pct, conf_raw, conf_cal, conf_final,
            sub_scores, veto_hash, news_clearance_id, ttl_s, state, created_at
        ) VALUES (
            :sig_id, :ts_utc, :venue, :pair, :dir, :strat_id, :entry_lo, :entry_hi, :sl,
            :tp1, :tp2, :tp3, :r_multiple, :size_pct, :conf_raw, :conf_cal, :conf_final,
            :sub_scores, :veto_hash, :news_clearance_id, :ttl_s, :state, :created_at
        );
        """
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(sql, sig)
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
        async with aiosqlite.connect(self.db_path) as db:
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
        async with aiosqlite.connect(self.db_path) as db:
            try:
                await db.execute(
                    sql,
                    (ts, rss_kb, lag_ms, feed_state, n_cand, n_fired, json.dumps(conf_hist or []), tick_rate),
                )
            except Exception:
                fallback_sql = "INSERT OR REPLACE INTO metrics (ts, rss_kb, lag_ms, feed_state, n_cand, n_fired, conf_hist) VALUES (?, ?, ?, ?, ?, ?, ?);"
                await db.execute(
                    fallback_sql,
                    (ts, rss_kb, lag_ms, feed_state, n_cand, n_fired, json.dumps(conf_hist or [])),
                )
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

        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(sql, params)
            await db.commit()

    async def get_active_signals(self) -> list[dict[str, Any]]:
        """Fetch all signals currently in non-terminal tracked states."""
        sql = """
        SELECT sig_id, ts_utc, venue, pair, dir, strat_id, entry_lo, entry_hi,
               sl, tp1, tp2, tp3, r_multiple, size_pct, ttl_s, state, created_at
        FROM signals
        WHERE state IN ('ACTIVE', 'TP1_HIT', 'TP2_HIT')
        ORDER BY created_at ASC;
        """
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(sql) as cursor:
                rows = await cursor.fetchall()
                return [dict(row) for row in rows]

    async def get_signal(self, sig_id: str) -> dict[str, Any] | None:
        """Fetch a specific signal by ID."""
        sql = "SELECT * FROM signals WHERE sig_id = ?;"
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(sql, (sig_id,)) as cursor:
                row = await cursor.fetchone()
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
        async with aiosqlite.connect(self.db_path) as db:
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
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(sql, (score_bucket, total_trades, wins, losses, calibrated_probability, ts))
            await db.commit()

    async def get_calib_data(self) -> list[dict[str, Any]]:
        """Fetch all calibration bucket rows."""
        sql = "SELECT id, score_bucket, total_trades, wins, losses, calibrated_probability, updated_at FROM calib ORDER BY id ASC;"
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(sql) as cursor:
                rows = await cursor.fetchall()
                return [dict(row) for row in rows]


async def init_db(db_path: str | Path = "/var/lib/edge/edge.db") -> Database:
    """Convenience function to instantiate and initialize the SQLite database with full schema."""
    db = Database(db_path)
    await db.init_db()
    return db
