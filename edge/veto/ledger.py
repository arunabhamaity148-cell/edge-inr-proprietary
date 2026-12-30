"""EDGE/INR Veto Audit Ledger.

Blueprint §1.7, §3.7:
- Records every gate veto and evaluation outcome to SQLite table 'veto_log'.
- Uses centralized async SQLite connection factory (R20, P2-19: no blocking sync sqlite3 inside async loops).
- Enables monthly anti-overfit audit on blocked signals (evaluating hypothetical PnL).
"""

from __future__ import annotations

import logging
import sqlite3
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from edge.bus.schemas import VetoDecision
from edge.store.db import get_db_connection

if TYPE_CHECKING:
    pass

logger = logging.getLogger("edge.veto.ledger")


class VetoLedger:
    """Asynchronous & synchronous audit writer for veto gate rejections."""

    def __init__(self, db_path: str | Path = "/var/lib/edge/edge.db"):
        self.db_path = Path(db_path)
        try:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        except Exception as e:
            logger.warning(f"[VETO_LEDGER] Cannot create parent directory for {self.db_path}: {e}. Falling back to data/edge.db")
            self.db_path = Path("data/edge.db")
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db_sync()

    @staticmethod
    def _apply_sync_pragmas(conn: sqlite3.Connection) -> None:
        """Apply WAL + 1GB VPS memory-cap PRAGMAs on synchronous SQLite connections."""
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        from edge.store.sqlite_util import sqlite_cache_size

        conn.execute(f"PRAGMA cache_size = {sqlite_cache_size()};")
        conn.execute("PRAGMA journal_size_limit=33554432;")
        conn.execute("PRAGMA mmap_size=0;")

    def _init_db_sync(self) -> None:
        """Ensure veto_log table exists with Blueprint §1.7 schema and cohort column."""
        conn = None
        try:
            conn = sqlite3.connect(self.db_path, timeout=5.0)
            self._apply_sync_pragmas(conn)
            conn.execute(
                """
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
                """
            )
            try:
                conn.execute("ALTER TABLE veto_log ADD COLUMN cohort TEXT DEFAULT '';")
            except sqlite3.OperationalError as exc:
                if "duplicate column name" not in str(exc).lower():
                    logger.error(f"[VETO_LEDGER] Migration failed: {exc}")
                    raise
            conn.commit()
        finally:
            if conn:
                conn.close()

    async def init_db(self) -> None:
        """Async schema initialization ensuring WAL mode, memory caps, and cohort column."""
        async with get_db_connection(self.db_path) as conn:
            await conn.execute(
                """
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
                """
            )
            try:
                await conn.execute("ALTER TABLE veto_log ADD COLUMN cohort TEXT DEFAULT '';")
            except Exception as exc:
                if "duplicate column name" not in str(exc).lower():
                    logger.error(f"[VETO_LEDGER] Async migration failed: {exc}")
                    raise
            await conn.commit()

    def log_veto(self, decision: Any, *args: Any, **kwargs: Any) -> Any:
        """Alias for record() ensuring compatibility with ledger.log_veto() calls."""
        return self.record(decision)

    @staticmethod
    def _build_veto_rows(decision: VetoDecision, now_ts: int) -> list[tuple[Any, ...]]:
        """Build veto_log rows consistently for async and sync writers."""
        cohort = getattr(decision, "cohort", "") or ""
        cand_pair = decision.candidate.pair if (decision.candidate and getattr(decision.candidate, "pair", None)) else ""
        pair_prefix = f"[{cand_pair}] " if cand_pair else ""
        rows: list[tuple[Any, ...]] = []

        if not decision.passed:
            if decision.action == "WATCHLIST" or decision.conf_final < 0.70:
                penalty_reasons = []
                if decision.penalties:
                    sorted_penalties = sorted(
                        [(k, v) for k, v in decision.penalties.items() if v > 0],
                        key=lambda item: item[1],
                        reverse=True,
                    )
                    for k, v in sorted_penalties:
                        clean_k = k.replace("_", " ").title()
                        penalty_reasons.append(f"{clean_k} (-{v:.2f})")

                why_str = ", ".join(penalty_reasons[:2]) if penalty_reasons else "Score below threshold"
                soft_detail = f"{pair_prefix}Score {decision.conf_final:.2f} due to {why_str}"
                rule_label = (
                    f"WATCHLIST (Score: {decision.conf_final:.2f})"
                    if decision.action == "WATCHLIST"
                    else f"LOW_SCORE_REJECT (Score: {decision.conf_final:.2f})"
                )
                rows.append((
                    now_ts,
                    rule_label,
                    "SOFT",
                    soft_detail,
                    decision.sig_id,
                    decision.conf_final,
                    decision.veto_hash,
                    cohort,
                ))

            for rule in decision.veto_reasons:
                if "FINAL_SCORE_BELOW_THRESHOLD" in rule:
                    continue
                _pen = decision.penalties or {}
                _direct = [v for k, v in _pen.items() if rule == k or rule.startswith(k)]
                _gp = rule.split("_", 1)[0] + "_" if "_" in rule else rule
                _hard = rule.startswith(("VETO_", "SANITY_")) or (
                    any(v >= 1.0 for v in _direct)
                    if _direct
                    else any(v >= 1.0 for k, v in _pen.items() if k.startswith(_gp))
                )
                severity = "HARD" if _hard else "PENALTY"
                rows.append((
                    now_ts,
                    rule,
                    severity,
                    f"{pair_prefix}Action: {decision.action}",
                    decision.sig_id,
                    decision.conf_final,
                    decision.veto_hash,
                    cohort,
                ))
        else:
            rows.append((
                now_ts,
                "CLEARED",
                "INFO",
                f"Action: {decision.action}, Multiplier: {decision.size_multiplier}",
                decision.sig_id,
                decision.conf_final,
                decision.veto_hash,
                cohort,
            ))
        return rows

    async def arecord(self, decision: VetoDecision) -> None:
        """Async implementation of record writing VetoDecision into veto_log."""
        try:
            async with get_db_connection(self.db_path) as conn:
                now_ts = int(time.time() * 1000)
                rows = self._build_veto_rows(decision, now_ts)
                await conn.executemany(
                    """
                    INSERT INTO veto_log (ts, rule_id, severity, detail, blocked_sig, conf_final, veto_hash, cohort)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                    """,
                    rows,
                )
                await conn.commit()
                logger.info(
                    f"[DEBUG] Veto decision recorded in {self.db_path}: "
                    f"sig={decision.sig_id}, action={decision.action}, passed={decision.passed}, "
                    f"conf_final={decision.conf_final:.2f}, cohort={getattr(decision, 'cohort', '')}"
                )
        except Exception as e:
            logger.error(f"[VETO_LEDGER] Error writing veto log to {self.db_path}: {e}", exc_info=True)

    def record(self, decision: VetoDecision) -> None:
        """Synchronous record: persists decision to SQLite immediately."""
        self.record_sync(decision)

    def record_sync(self, decision: VetoDecision) -> None:
        """Synchronous record fallback applying WAL, memory caps, and busy_timeout=5000."""
        conn = None
        try:
            conn = sqlite3.connect(self.db_path, timeout=5.0)
            self._apply_sync_pragmas(conn)
            now_ts = int(time.time() * 1000)
            rows = self._build_veto_rows(decision, now_ts)
            conn.executemany(
                """
                INSERT INTO veto_log (ts, rule_id, severity, detail, blocked_sig, conf_final, veto_hash, cohort)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?);
                """,
                rows,
            )
            conn.commit()
        except Exception as e:
            logger.error(f"[VETO_LEDGER] Error writing veto log sync: {e}", exc_info=True)
        finally:
            if conn:
                conn.close()

    async def aget_recent_vetoes(self, limit: int = 20) -> list[dict[str, Any]]:
        """Retrieve latest N veto events asynchronously."""
        import aiosqlite
        async with get_db_connection(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute(
                """
                SELECT ts, rule_id, severity, detail, blocked_sig, conf_final, veto_hash, cohort
                FROM veto_log
                ORDER BY id DESC
                LIMIT ?;
                """,
                (limit,),
            ) as cursor:
                rows = await cursor.fetchall()
                return [dict(r) for r in rows]

    def get_recent_vetoes(self, limit: int = 20) -> list[dict[str, Any]]:
        """Retrieve latest N veto events for /veto log Telegram command (Blueprint §4.2)."""
        conn = None
        try:
            conn = sqlite3.connect(self.db_path, timeout=5.0)
            self._apply_sync_pragmas(conn)
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT ts, rule_id, severity, detail, blocked_sig, conf_final, veto_hash, cohort
                FROM veto_log
                ORDER BY id DESC
                LIMIT ?;
                """,
                (limit,),
            )
            rows = cursor.fetchall()
            return [dict(r) for r in rows]
        finally:
            if conn:
                conn.close()
