"""EDGE | INR Quant v1.4.0 — Lightweight SQLite MFE/MAE Tracker (WAL, low-RAM)."""

from __future__ import annotations

import math

def _norm_exc_pair(pair: str) -> str:
    s = (pair or "").upper().strip()
    if s.startswith(("B-", "B_")):
        s = s[2:]
    if ":" in s:
        s = s.split(":", 1)[0]
    return s.replace("/", "").replace("-", "").replace("_", "")


import time
from edge.store.sqlite_util import sqlite_connection
from pathlib import Path
from typing import Any

DEFAULT_DB_PATH = "/var/lib/edge/edge.db"


class MfeMaeTracker:
    """Tracks Max Favorable & Max Adverse Excursion in bps and R-multiples."""

    def __init__(self, db_path: str = DEFAULT_DB_PATH) -> None:
        self.db_path = db_path
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _init_schema(self) -> None:
        with sqlite_connection(self.db_path, timeout=5.0) as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA cache_size=-2000;")
            conn.execute("PRAGMA temp_store=MEMORY;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS signal_excursions (
                    sig_id TEXT PRIMARY KEY,
                    strat TEXT NOT NULL,
                    pair TEXT NOT NULL,
                    dir TEXT NOT NULL,
                    entry_px REAL NOT NULL,
                    sl_px REAL NOT NULL,
                    risk_dist REAL NOT NULL,
                    opened_ts INTEGER NOT NULL,
                    updated_ts INTEGER NOT NULL,
                    high_px REAL NOT NULL,
                    low_px REAL NOT NULL,
                    mfe_bps REAL NOT NULL DEFAULT 0.0,
                    mae_bps REAL NOT NULL DEFAULT 0.0,
                    mfe_r REAL NOT NULL DEFAULT 0.0,
                    mae_r REAL NOT NULL DEFAULT 0.0,
                    status TEXT NOT NULL DEFAULT 'OPEN'
                );
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_exc_open ON signal_excursions(status, pair);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_exc_strat ON signal_excursions(strat, opened_ts);"
            )

    def record_signal(
        self,
        sig_id: str,
        strat: str,
        pair: str,
        direction: str,
        entry_px: float,
        sl_px: float,
        opened_ts: int | None = None,
    ) -> None:
        pair = _norm_exc_pair(pair)
        if entry_px <= 0.0:
            return
        now_ts = int(opened_ts if opened_ts and opened_ts > 0 else time.time())
        risk_dist = max(abs(entry_px - sl_px), entry_px * 1e-4)
        with sqlite_connection(self.db_path, timeout=5.0) as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA cache_size=-2000;")
            conn.execute("PRAGMA temp_store=MEMORY;")
            conn.execute(
                """
                INSERT OR IGNORE INTO signal_excursions (
                    sig_id, strat, pair, dir, entry_px, sl_px, risk_dist,
                    opened_ts, updated_ts, high_px, low_px, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN');
                """,
                (
                    sig_id, strat, pair, direction.upper(),
                    float(entry_px), float(sl_px), float(risk_dist),
                    now_ts, now_ts, float(entry_px), float(entry_px),
                ),
            )

    def update_price(self, pair: str, px: float, ts: int | None = None, max_age_s: int = 14400) -> int:
        if not math.isfinite(px) or px <= 0.0:
            return 0
        norm_pair = _norm_exc_pair(pair)
        now_ts = int(ts if ts and ts > 0 else time.time())
        cutoff_ts = now_ts - max_age_s
        updated = 0
        with sqlite_connection(self.db_path, timeout=5.0) as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA cache_size=-2000;")
            conn.execute("PRAGMA temp_store=MEMORY;")
            conn.execute(
                "UPDATE signal_excursions SET status = 'EXPIRED', updated_ts = ? "
                "WHERE status = 'OPEN' AND opened_ts < ?;",
                (now_ts, cutoff_ts),
            )
            rows = conn.execute(
                """
                SELECT sig_id, dir, entry_px, risk_dist, opened_ts, high_px, low_px, mfe_bps, mae_bps
                FROM signal_excursions
                WHERE replace(replace(replace(upper(pair), '_', ''), '/', ''), '-', '') = ?
                  AND status = 'OPEN';
                """,
                (norm_pair,),
            ).fetchall()
            for sig_id, direction, entry_px, risk_dist, opened_ts, hi_px, lo_px, prev_mfe, prev_mae in rows:
                new_hi = max(float(hi_px), float(px))
                new_lo = min(float(lo_px), float(px))
                if direction == "LONG":
                    fav_px = max(0.0, new_hi - float(entry_px))
                    adv_px = max(0.0, float(entry_px) - new_lo)
                else:
                    fav_px = max(0.0, float(entry_px) - new_lo)
                    adv_px = max(0.0, new_hi - float(entry_px))
                mfe_bps = max(float(prev_mfe), (fav_px / float(entry_px)) * 10000.0)
                mae_bps = max(float(prev_mae), (adv_px / float(entry_px)) * 10000.0)
                mfe_r = (mfe_bps / 10000.0 * float(entry_px)) / max(float(risk_dist), 1e-9)
                mae_r = (mae_bps / 10000.0 * float(entry_px)) / max(float(risk_dist), 1e-9)
                new_status = "EXPIRED" if int(opened_ts) < cutoff_ts else "OPEN"
                conn.execute(
                    """
                    UPDATE signal_excursions
                    SET updated_ts = ?, high_px = ?, low_px = ?,
                        mfe_bps = ?, mae_bps = ?, mfe_r = ?, mae_r = ?, status = ?
                    WHERE sig_id = ?;
                    """,
                    (now_ts, new_hi, new_lo, round(mfe_bps, 2), round(mae_bps, 2),
                     round(mfe_r, 3), round(mae_r, 3), new_status, sig_id),
                )
                updated += 1
        return updated

    def summary_by_strat(self) -> list[dict[str, Any]]:
        with sqlite_connection(self.db_path, timeout=5.0) as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA cache_size=-2000;")
            conn.execute("PRAGMA temp_store=MEMORY;")
            cur = conn.execute(
                """
                SELECT strat, COUNT(*), ROUND(AVG(mfe_r), 2), ROUND(AVG(mae_r), 2),
                       ROUND(AVG(mfe_bps), 1), ROUND(AVG(mae_bps), 1)
                FROM signal_excursions
                GROUP BY strat
                ORDER BY strat;
                """
            )
            cols = ["strat", "count", "avg_mfe_r", "avg_mae_r", "avg_mfe_bps", "avg_mae_bps"]
            return [dict(zip(cols, r)) for r in cur.fetchall()]
