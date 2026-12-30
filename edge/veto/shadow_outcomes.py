"""Hypothetical outcome tracker for EVERY evaluated candidate (delivered, suppressed T2, watchlist, vetoed).

Answers 'which gate costs money?': each candidate is simulated from entry_mid with its own SL / TP1 on the
live mark-price stream the veto service already receives (zero extra network, ~KBs of RAM).
First touch wins; SL wins ties (conservative). Unresolved rows expire at `horizon_s` and are marked to market.
All writes are fail-soft: the tracker can never raise into the live veto path.

Assumptions (state them when reading results): entry fills at entry_mid, exit at the level touched, gross R
excludes costs; `cost_r` = round-trip cost bps / stop distance bps is stored so net R can be derived.
"""

from __future__ import annotations

import logging
import re
from edge.store.sqlite_util import sqlite_connection
import time
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger("edge.veto.shadow")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS shadow_outcomes (
    sig_id TEXT PRIMARY KEY, ts REAL NOT NULL, strat TEXT NOT NULL, dir TEXT NOT NULL, pair TEXT NOT NULL,
    action TEXT NOT NULL, grp TEXT NOT NULL DEFAULT '', reasons TEXT NOT NULL DEFAULT '',
    conf_final REAL, entry REAL NOT NULL, sl REAL NOT NULL, tp1 REAL NOT NULL, risk_dist REAL NOT NULL,
    cost_r REAL NOT NULL DEFAULT 0, status TEXT NOT NULL DEFAULT 'OPEN',
    exit_px REAL, exit_ts REAL, r_gross REAL, mfe_r REAL, mae_r REAL
);
CREATE INDEX IF NOT EXISTS idx_so_ts ON shadow_outcomes(ts);
CREATE INDEX IF NOT EXISTS idx_so_status ON shadow_outcomes(status);
"""
_NUM_TOKEN = re.compile(r"^-?\d+(\.\d+)?")


def reason_group(reasons: list[str] | tuple[str, ...]) -> str:
    """First reason with numeric tokens stripped but gate ids kept: 'G11_WIDE_SPREAD_15.2BPS' -> 'G11_WIDE_SPREAD_BPS'."""
    if not reasons:
        return ""
    out: list[str] = []
    for i, tok in enumerate(str(reasons[0]).split("_")):
        if i > 0 and _NUM_TOKEN.match(tok):
            tok = _NUM_TOKEN.sub("", tok)
        if tok:
            out.append(tok)
    return "_".join(out)[:60]


@dataclass(slots=True)
class _Open:
    sig_id: str
    d: float
    entry: float
    sl: float
    tp1: float
    risk: float
    t0: float
    mfe: float = 0.0
    mae: float = 0.0


class ShadowOutcomeTracker:
    def __init__(self, db_path: str, horizon_s: float = 4 * 3600.0, cost_bps: float = 11.3, max_open: int = 300) -> None:
        self.db_path = db_path
        self.horizon_s = float(horizon_s)
        self.cost_bps = float(cost_bps)
        self.max_open = int(max_open)
        self._open: dict[str, list[_Open]] = {}
        self._n_open = 0
        self._ok = True
        try:
            with sqlite_connection(self.db_path, timeout=3.0) as c:
                c.execute("PRAGMA journal_mode=WAL")
                c.execute("PRAGMA synchronous=NORMAL")
                c.executescript(_SCHEMA)
                rows = c.execute(
                    "SELECT sig_id, pair, dir, entry, sl, tp1, risk_dist, ts FROM shadow_outcomes WHERE status='OPEN'"
                ).fetchall()
            now = time.time()
            for sid, pair, d, e, sl, tp1, risk, ts in rows:
                if now - ts > self.horizon_s:
                    self._write_final(sid, "EXPIRED", None, now, None, 0.0, 0.0)
                else:
                    self._add(pair, _Open(sid, 1.0 if d == "LONG" else -1.0, e, sl, tp1, risk, ts))
        except Exception as exc:
            self._ok = False
            logger.warning("[SHADOW] disabled (%s)", exc)

    def _add(self, key: str, o: _Open) -> None:
        self._open.setdefault(key, []).append(o)
        self._n_open += 1

    def record(self, key: str, cand: Any, decision: Any, ts_s: float | None = None) -> bool:
        """Register one candidate. `key` must be the same normalised symbol used for price updates."""
        if not self._ok or self._n_open >= self.max_open:
            return False
        try:
            entry = 0.5 * (float(cand.entry_lo) + float(cand.entry_hi))
            sl = float(cand.sl)
            tp1 = float(cand.tp[0])
            d = 1.0 if str(cand.dir).upper() == "LONG" else -1.0
            if not (entry > 0 and sl > 0 and tp1 > 0) or d * (entry - sl) <= 0 or d * (tp1 - entry) <= 0:
                return False
            risk = abs(entry - sl)
            cost_r = (self.cost_bps / 1e4) * entry / risk
            t0 = float(ts_s if ts_s else time.time())
            reasons = list(getattr(decision, "veto_reasons", []) or [])
            with sqlite_connection(self.db_path, timeout=3.0) as c:
                cur = c.execute(
                    "INSERT OR IGNORE INTO shadow_outcomes(sig_id,ts,strat,dir,pair,action,grp,reasons,conf_final,"
                    "entry,sl,tp1,risk_dist,cost_r) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (cand.sig_id, t0, cand.strat, str(cand.dir).upper(), key, decision.action, reason_group(reasons),
                     ";".join(reasons[:3])[:200], float(decision.conf_final), entry, sl, tp1, risk, cost_r),
                )
                if cur.rowcount == 0:
                    return False
            self._add(key, _Open(cand.sig_id, d, entry, sl, tp1, risk, t0))
            return True
        except Exception as exc:
            logger.warning("[SHADOW] record failed: %s", exc)
            return False

    def on_price(self, key: str, px: float, ts_s: float | None = None) -> None:
        lst = self._open.get(key)
        if not lst or not (px > 0.0):
            return
        now = float(ts_s if ts_s else time.time())
        keep: list[_Open] = []
        for o in lst:
            fav = o.d * (px - o.entry) / o.risk
            o.mfe = max(o.mfe, fav)
            o.mae = max(o.mae, -fav)
            if o.d * (o.sl - px) >= 0:  # SL first (conservative)
                self._finish(o, "SL", o.sl, now, -1.0)
            elif o.d * (px - o.tp1) >= 0:
                self._finish(o, "TP1", o.tp1, now, abs(o.tp1 - o.entry) / o.risk)
            elif now - o.t0 > self.horizon_s:
                self._finish(o, "EXPIRED", px, now, fav)
            else:
                keep.append(o)
        if keep:
            self._open[key] = keep
        else:
            self._open.pop(key, None)

    def _finish(self, o: _Open, status: str, px: float, ts: float, r: float) -> None:
        self._n_open = max(0, self._n_open - 1)
        self._write_final(o.sig_id, status, px, ts, r, o.mfe, o.mae)

    def _write_final(self, sig_id: str, status: str, px: float | None, ts: float, r: float | None, mfe: float, mae: float) -> None:
        try:
            with sqlite_connection(self.db_path, timeout=3.0) as c:
                c.execute(
                    "UPDATE shadow_outcomes SET status=?, exit_px=?, exit_ts=?, r_gross=?, mfe_r=?, mae_r=? WHERE sig_id=?",
                    (status, px, ts, r, mfe, mae, sig_id),
                )
        except Exception as exc:
            logger.warning("[SHADOW] finalize failed: %s", exc)

    @staticmethod
    def summary(db_path: str, days: float = 7.0) -> list[dict[str, Any]]:
        """Grouped results by (action, reason group, strategy). Read-only; safe from any process."""
        since = time.time() - days * 86400.0
        q = (
            "SELECT action, grp, strat, COUNT(*) n, "
            "SUM(status='TP1') w, SUM(status='SL') l, SUM(status='EXPIRED') x, SUM(status='OPEN') o, "
            "AVG(CASE WHEN status!='OPEN' THEN r_gross END) avg_r, "
            "AVG(CASE WHEN status!='OPEN' THEN r_gross - cost_r END) avg_net_r "
            "FROM shadow_outcomes WHERE ts>=? GROUP BY action, grp, strat ORDER BY n DESC LIMIT 40"
        )
        try:
            with sqlite_connection(f"file:{db_path}?mode=ro", uri=True, timeout=3.0) as c:
                rows = c.execute(q, (since,)).fetchall()
        except Exception as exc:
            logger.warning("[SHADOW] summary query failed: %s", exc)
            return []
        keys = ("action", "grp", "strat", "n", "wins", "losses", "expired", "open", "avg_r", "avg_net_r")
        return [dict(zip(keys, r, strict=False)) for r in rows]


def format_summary(rows: list[dict[str, Any]], days: float) -> str:
    if not rows:
        return f"SHADOW OUTCOMES ({days:g}d): no data yet."
    out = [f"SHADOW OUTCOMES last {days:g}d (gross R, entry=mid, first-touch TP1/SL, 4h expiry)"]
    for r in rows:
        done = (r["wins"] or 0) + (r["losses"] or 0)
        hit = f"{100.0 * (r['wins'] or 0) / done:.0f}%" if done else "-"
        net = "-" if r["avg_net_r"] is None else f"{r['avg_net_r']:+.2f}"
        gross = "-" if r["avg_r"] is None else f"{r['avg_r']:+.2f}"
        out.append(
            f"{r['action']} {r['strat']} {r['grp'] or '-'}: n={r['n']} W/L/X={r['wins'] or 0}/{r['losses'] or 0}/{r['expired'] or 0}"
            f" hit={hit} avgR={gross} net={net}"
        )
    return "\n".join(out)


if __name__ == "__main__":  # python -m edge.veto.shadow_outcomes [db_path] [days]
    import sys

    path = sys.argv[1] if len(sys.argv) > 1 else "/var/lib/edge/shadow_outcomes.db"
    nd = float(sys.argv[2]) if len(sys.argv) > 2 else 7.0
    print(format_summary(ShadowOutcomeTracker.summary(path, nd), nd))
