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

    def _init_db_sync(self) -> None:
        """Ensure veto_log table exists with Blueprint §1.7 schema."""
        with sqlite3.connect(self.db_path, timeout=5.0) as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA busy_timeout=5000;")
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
                    veto_hash TEXT
                );
                """
            )
            conn.commit()

    async def init_db(self) -> None:
        """Async schema initialization ensuring WAL mode and busy_timeout=5000."""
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
                    veto_hash TEXT
                );
                """
            )
            await conn.commit()

    def log_veto(self, decision: Any, *args: Any, **kwargs: Any) -> Any:
        """Alias for record() ensuring compatibility with ledger.log_veto() calls."""
        return self.record(decision)

    async def arecord(self, decision: VetoDecision) -> None:
        """Async implementation of record writing VetoDecision into veto_log."""
        try:
            async with get_db_connection(self.db_path) as conn:
                now_ts = int(time.time() * 1000)
                if not decision.passed:
                    if decision.conf_final < 0.75:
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

                        why_str = ", ".join(penalty_reasons[:2]) if penalty_reasons else "Score below 0.75 threshold"
                        cand_pair = decision.candidate.pair if (decision.candidate and getattr(decision.candidate, "pair", None)) else ""
                        pair_prefix = f"[{cand_pair}] " if cand_pair else ""
                        soft_detail = f"{pair_prefix}Score {decision.conf_final:.2f} due to {why_str}"

                        await conn.execute(
                            """
                            INSERT INTO veto_log (ts, rule_id, severity, detail, blocked_sig, conf_final, veto_hash)
                            VALUES (?, ?, ?, ?, ?, ?, ?);
                            """,
                            (
                                now_ts,
                                f"LOW_SCORE_REJECT (Score: {decision.conf_final:.2f})",
                                "SOFT",
                                soft_detail,
                                decision.sig_id,
                                decision.conf_final,
                                decision.veto_hash,
                            ),
                        )

                    for rule in decision.veto_reasons:
                        if "FINAL_SCORE_BELOW_THRESHOLD" in rule:
                            continue
                        _pen = decision.penalties or {}
                        _direct = [v for k, v in _pen.items() if rule == k or rule.startswith(k)]
                        _gp = rule.split("_", 1)[0] + "_" if "_" in rule else rule
                        _hard = rule.startswith(("VETO_", "SANITY_")) or (any(v >= 1.0 for v in _direct) if _direct else any(v >= 1.0 for k, v in _pen.items() if k.startswith(_gp)))
                        severity = "HARD" if _hard else "PENALTY"
                        cand_pair = decision.candidate.pair if (decision.candidate and getattr(decision.candidate, "pair", None)) else ""
                        pair_prefix = f"[{cand_pair}] " if cand_pair else ""
                        await conn.execute(
                            """
                            INSERT INTO veto_log (ts, rule_id, severity, detail, blocked_sig, conf_final, veto_hash)
                            VALUES (?, ?, ?, ?, ?, ?, ?);
                            """,
                            (
                                now_ts,
                                rule,
                                severity,
                                f"{pair_prefix}Action: {decision.action}",
                                decision.sig_id,
                                decision.conf_final,
                                decision.veto_hash,
                            ),
                        )
                else:
                    await conn.execute(
                        """
                        INSERT INTO veto_log (ts, rule_id, severity, detail, blocked_sig, conf_final, veto_hash)
                        VALUES (?, ?, ?, ?, ?, ?, ?);
                        """,
                        (
                            now_ts,
                            "CLEARED",
                            "INFO",
                            f"Action: {decision.action}, Multiplier: {decision.size_multiplier}",
                            decision.sig_id,
                            decision.conf_final,
                            decision.veto_hash,
                        ),
                    )
                await conn.commit()
                logger.info(
                    f"[DEBUG] Veto decision recorded in {self.db_path}: "
                    f"sig={decision.sig_id}, action={decision.action}, passed={decision.passed}, conf_final={decision.conf_final:.2f}"
                )
        except Exception as e:
            logger.error(f"[VETO_LEDGER] Error writing veto log to {self.db_path}: {e}", exc_info=True)

    def record(self, decision: VetoDecision) -> None:
        """Synchronous record: persists decision to SQLite immediately."""
        self.record_sync(decision)

    def record_sync(self, decision: VetoDecision) -> None:
        """Synchronous record fallback applying WAL and busy_timeout=5000."""
        try:
            with sqlite3.connect(self.db_path, timeout=5.0) as conn:
                conn.execute("PRAGMA journal_mode=WAL;")
                conn.execute("PRAGMA synchronous=NORMAL;")
                conn.execute("PRAGMA busy_timeout=5000;")
                now_ts = int(time.time() * 1000)
                if not decision.passed:
                    if decision.conf_final < 0.75:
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

                        why_str = ", ".join(penalty_reasons[:2]) if penalty_reasons else "Score below 0.75 threshold"
                        cand_pair = decision.candidate.pair if (decision.candidate and getattr(decision.candidate, "pair", None)) else ""
                        pair_prefix = f"[{cand_pair}] " if cand_pair else ""
                        soft_detail = f"{pair_prefix}Score {decision.conf_final:.2f} due to {why_str}"

                        conn.execute(
                            """
                            INSERT INTO veto_log (ts, rule_id, severity, detail, blocked_sig, conf_final, veto_hash)
                            VALUES (?, ?, ?, ?, ?, ?, ?);
                            """,
                            (
                                now_ts,
                                f"LOW_SCORE_REJECT (Score: {decision.conf_final:.2f})",
                                "SOFT",
                                soft_detail,
                                decision.sig_id,
                                decision.conf_final,
                                decision.veto_hash,
                            ),
                        )

                    for rule in decision.veto_reasons:
                        if "FINAL_SCORE_BELOW_THRESHOLD" in rule:
                            continue
                        _pen = decision.penalties or {}
                        _direct = [v for k, v in _pen.items() if rule == k or rule.startswith(k)]
                        _gp = rule.split("_", 1)[0] + "_" if "_" in rule else rule
                        _hard = rule.startswith(("VETO_", "SANITY_")) or (any(v >= 1.0 for v in _direct) if _direct else any(v >= 1.0 for k, v in _pen.items() if k.startswith(_gp)))
                        severity = "HARD" if _hard else "PENALTY"
                        cand_pair = decision.candidate.pair if (decision.candidate and getattr(decision.candidate, "pair", None)) else ""
                        pair_prefix = f"[{cand_pair}] " if cand_pair else ""
                        conn.execute(
                            """
                            INSERT INTO veto_log (ts, rule_id, severity, detail, blocked_sig, conf_final, veto_hash)
                            VALUES (?, ?, ?, ?, ?, ?, ?);
                            """,
                            (
                                now_ts,
                                rule,
                                severity,
                                f"{pair_prefix}Action: {decision.action}",
                                decision.sig_id,
                                decision.conf_final,
                                decision.veto_hash,
                            ),
                        )
                else:
                    conn.execute(
                        """
                        INSERT INTO veto_log (ts, rule_id, severity, detail, blocked_sig, conf_final, veto_hash)
                        VALUES (?, ?, ?, ?, ?, ?, ?);
                        """,
                        (
                            now_ts,
                            "CLEARED",
                            "INFO",
                            f"Action: {decision.action}, Multiplier: {decision.size_multiplier}",
                            decision.sig_id,
                            decision.conf_final,
                            decision.veto_hash,
                        ),
                    )
                conn.commit()
        except Exception as e:
            logger.error(f"[VETO_LEDGER] Error writing veto log sync: {e}", exc_info=True)

    async def aget_recent_vetoes(self, limit: int = 20) -> list[dict[str, Any]]:
        """Retrieve latest N veto events asynchronously."""
        import aiosqlite
        async with get_db_connection(self.db_path) as conn:
            conn.row_factory = aiosqlite.Row
            async with conn.execute(
                """
                SELECT ts, rule_id, severity, detail, blocked_sig, conf_final, veto_hash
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
        with sqlite3.connect(self.db_path, timeout=5.0) as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA busy_timeout=5000;")
            conn.row_factory = sqlite3.Row
            cursor = conn.cursor()
            cursor.execute(
                """
                SELECT ts, rule_id, severity, detail, blocked_sig, conf_final, veto_hash
                FROM veto_log
                ORDER BY id DESC
                LIMIT ?;
                """,
                (limit,),
            )
            rows = cursor.fetchall()
            return [dict(r) for r in rows]
