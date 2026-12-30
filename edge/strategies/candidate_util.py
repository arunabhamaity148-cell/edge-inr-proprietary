"""Shared candidate builder for optional S7/S8/S10 scanners. Thresholds are UNCALIBRATED."""

from __future__ import annotations

import time
from typing import Any

from edge.bus.schemas import Candidate, SubScores
from edge.execution.cost_model import evaluate_b0_cost_gate


def build_candidate(
    *,
    strat: str,
    pair: str,
    direction: str,
    entry: float,
    sl: float,
    tp1_r: float,
    tp2_r: float,
    ttl_s: int,
    max_hold_h: int,
    reason: str,
    now_ms: int | None,
    risk_cfg: Any,
    atr_15: float,
    feature_vector: list[float],
) -> Candidate | None:
    """Return a candidate only when geometry and the existing B0 cost gate pass."""
    if entry <= 0.0 or sl <= 0.0 or entry == sl:
        return None
    d = 1.0 if direction == "LONG" else -1.0
    if direction == "LONG" and not (sl < entry):
        return None
    if direction == "SHORT" and not (sl > entry):
        return None
    sl_dist = abs(entry - sl)
    b0 = evaluate_b0_cost_gate(
        pair,
        entry,
        sl,
        max_cost_ratio=float(getattr(risk_cfg, "max_cost_ratio", 0.20) or 0.20),
        rt_cost_bps_map=getattr(risk_cfg, "rt_cost_bps", None),
    )
    if not b0.passed:
        return None
    ts_now = now_ms if now_ms is not None else int(time.time() * 1000)
    norm = pair.replace("/", "").replace(":", "_").replace("-", "_")
    tp1 = entry + d * tp1_r * sl_dist
    tp2 = entry + d * tp2_r * sl_dist
    return Candidate(
        sig_id=f"{strat}-{direction}-{norm}-{ts_now}",
        ts=ts_now,
        venue="binance",
        pair=pair,
        dir=direction,
        strat=strat,
        ver="2027.0",
        entry_lo=entry * 0.999,
        entry_hi=entry * 1.001,
        sl=float(sl),
        tp=[float(tp1), float(tp2), 0.0],
        tp_pct=[0.50, 0.50, 0.0],
        risk_pct=float(getattr(risk_cfg, "default_risk_pct", 0.005) or 0.005),
        notional_inr=5000.0,
        conf_raw=0.80,
        sub_scores=SubScores(setup=0.84, align=0.82, regime=0.80, rail=0.82, news=0.90),
        ttl_s=ttl_s,
        max_hold_h=max_hold_h,
        reason=reason,
        is_futures=True,
        feature_vector=feature_vector,
        atr_15=float(atr_15),
        tier="T2",
    )
