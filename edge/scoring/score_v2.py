"""Score v2 - SHADOW ONLY (audit Phase 2, ideas 2/3).

Computes what the quality score and action *would* be if the hand-typed sub-score constants were
replaced by measured inputs and a trend-opposition gate existed. It never changes a live decision:
the veto service logs the result next to the live action so promotion can be judged on outcomes.

Priors below (0.45 counter-trend base, +0.20 BTC confirmation, +0.15 flow confirmation, spread/15)
are NOT fitted. They exist to be compared against realised R on the shadow ledger.
"""

from __future__ import annotations

import json
import os
from typing import Any

from edge.bus.schemas import SubScores

TREND_GATED_PREFIXES: tuple[str, ...] = ("S2", "S4", "S5")  # mean-reversion families
T1_SCORE = 0.85
T2_SCORE = 0.70
_RANK = {"VETO": 0, "WATCHLIST": 1, "FIRE_T2": 2, "FIRE_T1": 3}


def _clip(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def _action_from_score(score: float) -> str:
    if score >= T1_SCORE:
        return "FIRE_T1"
    if score >= T2_SCORE:
        return "FIRE_T2"
    return "VETO"


def _macro_would_block(cand: Any, ctx: Any) -> bool:
    ph = getattr(ctx, "macro_phase", "NONE")
    if ph == "NONE":
        return False
    strat = str(cand.strat)
    if ph == "BLACKOUT":
        return True
    if strat.startswith(("S3", "S6")) and getattr(ctx, "macro_block_breakout", False):
        return True
    return bool(strat.startswith(("S2", "S4", "S5")) and getattr(ctx, "macro_block_mr", False))


def compute_shadow_v2(cand: Any, ctx: Any, decision: Any, scorer: Any) -> dict[str, Any]:
    """Return a JSON-serialisable shadow record. Pure function; no side effects."""
    subs = decision.sub_scores if decision.sub_scores is not None else cand.sub_scores
    d = 1.0 if str(cand.dir).upper() == "LONG" else -1.0
    counter_trend = bool(getattr(ctx, "is_counter_trend", False))

    ll = getattr(ctx, "btc_lead_lag", None)
    btc_confirm = False
    if ll is not None and getattr(ll, "is_ready", False):
        if d > 0:
            btc_confirm = bool(ll.btc_reclaim_bull_active or ll.z_btc_5m > 0.5)
        else:
            btc_confirm = bool(ll.btc_reclaim_bear_active or ll.z_btc_5m < -0.5)

    dr = getattr(ctx, "directional_delta_ratio", None)
    flow_confirm = dr is not None and float(dr) >= 0.25  # already direction-signed in the veto context

    align2 = float(subs.align)
    if counter_trend:
        align2 = min(0.80, 0.45 + (0.20 if btc_confirm else 0.0) + (0.15 if flow_confirm else 0.0))

    spread = getattr(ctx, "spread_bps", None)
    rail2 = 0.60 if spread is None else _clip(1.0 - float(spread) / 15.0, 0.30, 1.0)
    news_i = getattr(ctx, "news_intensity", None)
    news2 = 1.0 - 0.5 * _clip(float(news_i or 0.0), 0.0, 1.0)

    subs2 = SubScores(setup=subs.setup, align=align2, regime=subs.regime, rail=rail2, news=news2)
    geom1 = scorer.compute_geometric_score(subs) / 100.0
    geom2 = scorer.compute_geometric_score(subs2) / 100.0
    conf_cal = float(decision.conf_cal)
    base1 = min(conf_cal, geom1)
    base2 = min(conf_cal, geom2)
    final2 = _clip(float(decision.conf_final) + (base2 - base1), 0.0, 1.0)

    gated = counter_trend and str(cand.strat).startswith(TREND_GATED_PREFIXES) and not (btc_confirm and flow_confirm)
    action_v2 = "VETO_TREND" if gated else _action_from_score(final2)
    if not decision.passed and decision.action == "VETO" and not (decision.veto_reasons and all("FINAL_SCORE_BELOW_THRESHOLD" in r for r in decision.veto_reasons)):
        action_v2 = "VETO"  # a non-score hard veto stays a veto in v2

    live_rank = _RANK.get(decision.action, 0)
    v2_rank = _RANK.get(action_v2, 0)
    effect = "SAME" if v2_rank == live_rank else ("DEMOTE" if v2_rank < live_rank else "PROMOTE")
    if action_v2 == "VETO_TREND" and decision.passed:
        effect = "VETO_TREND"

    return {
        "sig_id": cand.sig_id,
        "ts": int(decision.ts),
        "strat": cand.strat,
        "dir": cand.dir,
        "pair": cand.pair,
        "action_live": decision.action,
        "action_v2": action_v2,
        "effect": effect,
        "conf_final_live": round(float(decision.conf_final), 4),
        "conf_final_v2": round(final2, 4),
        "geom_live": round(geom1, 4),
        "geom_v2": round(geom2, 4),
        "counter_trend": counter_trend,
        "btc_confirm": btc_confirm,
        "flow_confirm": bool(flow_confirm),
        "align_live": round(float(subs.align), 3),
        "align_v2": round(align2, 3),
        "rail_v2": round(rail2, 3),
        "news_v2": round(news2, 3),
        "spread_bps": None if spread is None else round(float(spread), 2),
        "macro_phase": getattr(ctx, "macro_phase", "NONE"),
        "macro_event": getattr(ctx, "macro_event", ""),
        "macro_size_mult": round(float(getattr(ctx, "macro_size_mult", 1.0)), 3),
        "macro_would_block": _macro_would_block(cand, ctx),
    }


def append_jsonl(path: str, rec: dict[str, Any], max_bytes: int = 5_000_000) -> None:
    """Append one JSON line; rotate to `<path>.1` when the file exceeds max_bytes (bounded disk)."""
    try:
        if os.path.exists(path) and os.path.getsize(path) > max_bytes:
            os.replace(path, path + ".1")
    except OSError as exc:
        import logging
        logging.getLogger("edge.scoring.score_v2").warning("score_v2 rotate failed for %s: %s", path, exc)
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, separators=(",", ":")) + "\n")
