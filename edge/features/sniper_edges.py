"""SNIPER v2 - 14 Institutional-Grade Futures Edges Engine.

Implements all 14 quantitative edges from RESEARCH_AND_OPTIMIZATION_REPORT.md:
  Phase 3 (Core Wave 1):
    I1:  Funding Z-Score Extreme + Price Stall (Carry-weighted fade)
    I2:  OI/Price Quadrant State Machine
    I4:  Basis & Annualized Premium Mean Reversion
    I9:  Estimated Leverage Ratio (ELR) & Fragility Index
    I12: Composite Confidence C-Score & Bayesian Shrinkage
    I13: Asymmetric Target Construction (TP1=1.0R, TP2=2.2R, Chandelier)
  Phase 4 (Microstructure Wave 2):
    I6:  Liquidity Sweep & Absorption
    I7:  Order-Flow Imbalance (CVD, Taker Ratio, Microprice)
    I8:  Volatility Regime Machine (COMPRESSED, TRENDING, CHAOTIC)
  Phase 5 (Advanced Futures Wave 3):
    I3:  Liquidation Cascade Detection & Air-Pocket Refill
    I5:  INR Fiat-Premium / Cross-Venue Dislocation
    I10: Cross-Venue Lead-Lag (Binance leader -> CoinDCX follower)
    I11: Funding Settlement & Session Seasonality
    I14: Carry-Adjusted Directional Tilt & ADL Queue Awareness

Zero pandas. Pure NumPy & float32. Strict zero-division safety.
"""

from __future__ import annotations

import logging
import math
from array import array
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

logger = logging.getLogger("edge.features.sniper_edges")

# =====================================================================
# Phase 3: Alpha Wave 1 (Core Edges)
# =====================================================================

def evaluate_i1_funding_fade(
    funding_z: float,
    price_change_k_bars: float,
    atr_val: float,
) -> tuple[bool, str, float]:
    """I1: Funding Z-Score Extreme + Price Stall (Carry-Weighted Fade).

    When funding is crowded (|z| > 2.5) but price fails to extend (|ΔP| < 0.3*ATR),
    the crowded side pays heavy carry and unwinds.
    Returns (triggered, bias_direction, size_multiplier).
    """
    if not (math.isfinite(funding_z) and math.isfinite(price_change_k_bars) and math.isfinite(atr_val)) or atr_val <= 0:
        return False, "NEUTRAL", 1.0

    if abs(funding_z) > 2.5 and abs(price_change_k_bars) < (0.3 * atr_val):
        # Fade the crowded side: if funding is extreme positive, fade with SHORT
        bias = "SHORT" if funding_z > 0 else "LONG"
        # Carry-weighted size boost up to +50%
        boost = 1.0 + 0.25 * min(abs(funding_z) - 2.5, 2.0)
        return True, bias, round(boost, 3)

    return False, "NEUTRAL", 1.0


def classify_i2_oi_quadrant(
    delta_price: float,
    delta_oi: float,
    persistence_bars: int = 2,
) -> dict[str, Any]:
    """I2: OI/Price Quadrant State Machine.

    Classifies bar into 4 institutional positioning regimes:
      Q1: (ΔP > 0, ΔOI > 0) -> New Longs (Bullish continuation, exhaustion accrual)
      Q2: (ΔP > 0, ΔOI < 0) -> Short Covering (Weak rally, fade candidate)
      Q3: (ΔP < 0, ΔOI > 0) -> Fresh Shorts (Bearish continuation)
      Q4: (ΔP < 0, ΔOI < 0) -> Long Liquidation (Exhaustion cascade, mean-revert long)
    """
    if persistence_bars < 2:
        return {
            "quadrant": "UNKNOWN",
            "action": "WAIT",
            "is_exhaustion": False,
            "is_stable": False,
            "confidence_mult": 0.50,
        }

    if delta_price >= 0 and delta_oi >= 0:
        quadrant = "Q1_NEW_LONGS"
        action = "CONTINUATION_LONG"
        is_exhaustion = False
    elif delta_price >= 0 and delta_oi < 0:
        quadrant = "Q2_SHORT_COVERING"
        action = "FADE_RALLY_SHORT"
        is_exhaustion = True
    elif delta_price < 0 and delta_oi >= 0:
        quadrant = "Q3_FRESH_SHORTS"
        action = "CONTINUATION_SHORT"
        is_exhaustion = False
    else:
        quadrant = "Q4_LONG_LIQUIDATION"
        action = "MEAN_REVERT_LONG"
        is_exhaustion = True

    is_stable = persistence_bars >= 2
    return {
        "quadrant": quadrant,
        "action": action,
        "is_exhaustion": is_exhaustion,
        "is_stable": is_stable,
        "confidence_mult": 1.15 if is_stable else 0.90,
    }


def evaluate_i4_basis_reversion(
    mark_price: float,
    index_price: float,
    basis_z: float,
    holding_days: float = 1.0,
) -> dict[str, Any]:
    """I4: Basis & Annualized Premium Mean Reversion + Regime Tilt.

    basis_bps = (mark - index) / index * 10^4
    Fades basis dislocations when |z| > 2.5.
    """
    if index_price <= 0:
        return {"basis_bps": 0.0, "basis_ann": 0.0, "fade_trigger": False, "tilt": "NEUTRAL"}

    basis_bps = ((mark_price - index_price) / index_price) * 10000.0
    holding = max(0.1, holding_days)
    basis_ann = basis_bps * (365.0 / holding)

    fade_trigger = abs(basis_z) > 2.5
    fade_side = "SHORT" if basis_z > 2.5 else ("LONG" if basis_z < -2.5 else "NEUTRAL")

    tilt = "LONG_BIASED" if basis_bps > 5.0 else ("STRESS_SHORT" if basis_bps < -5.0 else "NEUTRAL")

    return {
        "basis_bps": round(basis_bps, 2),
        "basis_ann": round(basis_ann, 2),
        "fade_trigger": fade_trigger,
        "fade_side": fade_side,
        "tilt": tilt,
    }


def evaluate_crowding_cluster(
    funding_z: float,
    price_change_k_bars: float,
    atr_val: float,
    delta_price: float,
    delta_oi: float,
    mark_price: float,
    index_price: float,
    basis_z: float,
) -> dict[str, Any]:
    """Orthogonalize Crowding Edges (I1, I2, I4) into a single non-stacking cluster.

    Blueprint Forensic Upgrade: Group I1, I2, I4 together.
    Prevents positioning sizing inflation from correlated derivatives crowding metrics.
    """
    i1_trig, _i1_bias, i1_boost = evaluate_i1_funding_fade(funding_z, price_change_k_bars, atr_val)
    i2_data = classify_i2_oi_quadrant(delta_price, delta_oi)
    i4_data = evaluate_i4_basis_reversion(mark_price, index_price, basis_z)

    # Do NOT stack or multiply boosts: use single capped cluster boost
    i2_mult = i2_data.get("confidence_mult", 1.0)
    has_trigger = i1_trig or i2_data.get("is_exhaustion", False) or i4_data.get("fade_trigger", False)
    raw_boost = max(i1_boost, i2_mult, 1.0) if has_trigger else 1.0
    # Hard cap at 1.25 to prevent leverage inflation
    cluster_boost = min(1.25, raw_boost)

    return {
        "cluster_name": "CROWDING_CLUSTER",
        "i1_triggered": i1_trig,
        "i2_quadrant": i2_data.get("quadrant"),
        "i4_fade_trigger": i4_data.get("fade_trigger"),
        "cluster_boost": round(cluster_boost, 3),
        "orthogonalized": True,
    }


def calculate_i9_fragility(
    elr_z: float,
    delta_oi_z: float,
    fr_ann_z: float,
) -> tuple[float, float]:
    """I9: Estimated Leverage Ratio (ELR) & Fragility Index.

    FRAG = z(ELR) * z(ΔOI) * z(FR_ann).
    Fragility accrues only when leverage metrics are concordantly elevated (>0).
    Negative z-scores cannot multiply to create artificial fragility.
    Returns (fragility_index, size_scaler).
    """
    if elr_z <= 0.0 or delta_oi_z <= 0.0 or fr_ann_z <= 0.0:
        return 0.0, 1.0

    frag_index = max(0.0, elr_z * delta_oi_z * fr_ann_z)
    # Continuous position-size governor: size *= 1 / (1 + 0.35 * max(0, FRAG - 1.5))
    excess = max(0.0, frag_index - 1.5)
    scaler = 1.0 / (1.0 + 0.35 * excess)
    return round(frag_index, 3), round(scaler, 3)


def calculate_i12_composite_confidence(
    model_score: float,
    regime_score: float,
    ev_score: float,
    liquidity_score: float,
    veto_margin: float,
    recency_score: float,
    wins: int = 15,
    losses: int = 10,
    k_prior: float = 30.0,
    alpha_prior: float = 2.0,
    beta_prior: float = 2.0,
) -> float:
    """I12: Composite Confidence C-Score & Per-Strategy Bayesian Shrinkage.

    C = sum(w_i * z_norm(component_i)) clipped to [0, 1].
    Components: model (m), regime (g), EV (e), liquidity (l), veto margin (v), recency (t).
    Shrinks strategy empirical win rate via Beta(alpha0+w, beta0+l) posterior.
    """
    # Bayesian shrinkage of win rate
    n = wins + losses
    posterior_win_rate = (alpha_prior + wins) / (alpha_prior + beta_prior + n)
    shrunk_model = (n / (n + k_prior)) * model_score + (k_prior / (n + k_prior)) * posterior_win_rate

    # Component weights sum to 1.0
    w_m, w_g, w_e, w_l, w_v, w_t = 0.30, 0.20, 0.20, 0.10, 0.10, 0.10

    c = (
        w_m * max(0.0, min(1.0, shrunk_model))
        + w_g * max(0.0, min(1.0, regime_score))
        + w_e * max(0.0, min(1.0, ev_score))
        + w_l * max(0.0, min(1.0, liquidity_score))
        + w_v * max(0.0, min(1.0, veto_margin))
        + w_t * max(0.0, min(1.0, recency_score))
    )
    return round(max(0.0, min(1.0, c)), 3)


def construct_i13_targets(
    direction: str,
    entry: float,
    sl: float,
    atr_val: float,
    epsilon: float = 0.0,
    tp1_r: float = 1.0,
    tp2_r: float = 2.2,
    symbol: str = "",
) -> dict[str, Any]:
    """I13: Asymmetric Target Construction (Defaults: TP1 = 1.0R, TP2 = 2.2R, Chandelier Stop).

    Structural invariant: Initial R:R >= 1.8 required pre-trade.
    """
    dir_upper = direction.upper()
    if dir_upper == "LONG":
        risk_dist = entry - sl
        if risk_dist <= 0:
            return {"valid": False, "tp1": 0.0, "tp2": 0.0, "rr": 0.0}
        tp1 = entry + tp1_r * risk_dist
        tp2 = entry + tp2_r * risk_dist
        be_sl = entry + epsilon
    else:
        risk_dist = sl - entry
        if risk_dist <= 0:
            return {"valid": False, "tp1": 0.0, "tp2": 0.0, "rr": 0.0}
        tp1 = entry - tp1_r * risk_dist
        tp2 = entry - tp2_r * risk_dist
        be_sl = entry - epsilon

    rr = tp2_r  # Max target R:R
    _px_prec = 2 if entry >= 100 else (4 if entry >= 1 else 5)
    tick_sz: float | None = None
    if symbol:
        try:
            from edge.common.instruments import InstrumentRegistry

            inst = InstrumentRegistry.resolve(symbol)
            if inst and inst.tick_size > 0:
                tick_sz = inst.tick_size
                tick_str = f"{inst.tick_size:.10f}".rstrip("0")
                if "." in tick_str:
                    _px_prec = max(_px_prec, len(tick_str.split(".", 1)[1]))
        except Exception as exc:
            logger.warning("construct_i13_targets tick_size resolve failed for %s: %s", symbol, exc)

    def _round_px(px: float) -> float:
        if tick_sz is not None and tick_sz > 0:
            steps = round(px / tick_sz)
            px = steps * tick_sz
        return round(px, _px_prec)

    r_tp1 = _round_px(tp1)
    r_tp2 = _round_px(tp2)
    # Guarantee sub-$1 precision never rounds TP1 to entry (P0-5 refinement)
    if dir_upper == "LONG":
        if r_tp1 <= entry:
            r_tp1 = _round_px(entry + (tick_sz or (10 ** -_px_prec)))
        if r_tp2 <= r_tp1:
            r_tp2 = _round_px(r_tp1 + (tick_sz or (10 ** -_px_prec)))
    else:
        if r_tp1 >= entry:
            r_tp1 = _round_px(entry - (tick_sz or (10 ** -_px_prec)))
        if r_tp2 >= r_tp1:
            r_tp2 = _round_px(r_tp1 - (tick_sz or (10 ** -_px_prec)))

    return {
        "valid": rr >= 1.8,
        "entry": entry,
        "sl": sl,
        "tp1": r_tp1,
        "tp2": r_tp2,
        "be_sl": _round_px(be_sl),
        "risk_distance": round(risk_dist, _px_prec),
        "rr": rr,
        "chandelier_distance": round(3.0 * atr_val, _px_prec),
    }


# =====================================================================
# Phase 4: Alpha Wave 2 (Microstructure)
# =====================================================================

def classify_i8_vol_regime(
    rv_5: float,
    rv_50: float,
    target_vol: float = 0.015,
) -> tuple[str, float]:
    """I8: Volatility Regime Machine + Vol-Targeted Sizing.

    Ratio = RV_5 / RV_50.
      COMPRESSED (< 0.5): Coil squeeze -> Breakouts armed, size x1.0
      TRENDING (0.5 - 3.0): Continuation only, size x1.0
      CHAOTIC (> 3.0): Stops too wide -> size x0.5
    Returns (regime, vol_size_scaler).
    """
    if not (math.isfinite(rv_5) and math.isfinite(rv_50) and math.isfinite(target_vol)) or rv_5 < 0.0 or rv_50 <= 0.0 or target_vol <= 0.0:
        return "CHAOTIC", 0.5
    rv50_safe = max(1e-6, rv_50)
    ratio = rv_5 / rv50_safe

    if ratio < 0.5:
        regime = "COMPRESSED"
        scaler = 1.0
    elif ratio > 3.0:
        regime = "CHAOTIC"
        scaler = 0.5
    else:
        regime = "TRENDING"
        # Vol-targeted scalar: notional proportional to target_vol / realized_vol
        scaler = max(0.4, min(1.2, target_vol / max(1e-4, rv_5)))

    return regime, round(scaler, 3)


def evaluate_i6_sweep_pattern(
    prior_swing: float,
    candle_high: float,
    candle_low: float,
    candle_close: float,
    atr_val: float,
    bar_vol: float,
    adv_bar_vol: float,
    is_long_sweep: bool,
) -> tuple[bool, float]:
    """I6: Liquidity Sweep / Absorption Pattern.

    Sweep: Pierces prior swing by <= 0.35*ATR, closes inside range with Volume > 2*ADV_bar.
    Returns (triggered, score).
    """
    if atr_val <= 0 or adv_bar_vol <= 0:
        return False, 0.0

    vol_mult = bar_vol / adv_bar_vol
    if vol_mult < 1.8:
        return False, 0.0

    if is_long_sweep:
        # Swept below prior swing low and closed back above it
        pierce = prior_swing - candle_low
        if 0 < pierce <= (0.35 * atr_val) and candle_close > prior_swing:
            score = 0.4 * (pierce / atr_val) + 0.3 * min(1.0, vol_mult / 3.0) + 0.3
            return True, round(score, 3)
    else:
        # Swept above prior swing high and closed back below it
        pierce = candle_high - prior_swing
        if 0 < pierce <= (0.35 * atr_val) and candle_close < prior_swing:
            score = 0.4 * (pierce / atr_val) + 0.3 * min(1.0, vol_mult / 3.0) + 0.3
            return True, round(score, 3)

    return False, 0.0


def evaluate_i7_order_flow(
    buy_vol: float,
    sell_vol: float,
    best_bid: float,
    best_ask: float,
    bid_qty: float,
    ask_qty: float,
) -> dict[str, Any]:
    """I7: Order-Flow Imbalance: CVD, Taker Ratio, and Microprice.

    Microprice = (bid*ask_qty + ask*bid_qty) / (bid_qty + ask_qty)
    """
    tot_vol = max(1e-6, buy_vol + sell_vol)
    taker_buy_ratio = buy_vol / tot_vol
    cvd = buy_vol - sell_vol

    tot_qty = max(1e-6, bid_qty + ask_qty)
    microprice = (best_bid * ask_qty + best_ask * bid_qty) / tot_qty
    mid = (best_bid + best_ask) / 2.0 if (best_bid and best_ask) else microprice
    max(1e-6, best_ask - best_bid)
    micro_offset_bps = ((microprice - mid) / mid) * 10000.0 if mid > 0 else 0.0

    return {
        "taker_buy_ratio": round(taker_buy_ratio, 3),
        "cvd": round(cvd, 2),
        "microprice": round(microprice, 2),
        "micro_offset_bps": round(micro_offset_bps, 2),
        "imbalance_bullish": taker_buy_ratio > 0.58 and micro_offset_bps > 0.5,
        "imbalance_bearish": taker_buy_ratio < 0.42 and micro_offset_bps < -0.5,
    }


# =====================================================================
# Phase 5: Alpha Wave 3 (Advanced Futures)
# =====================================================================

def evaluate_i3_liquidation_cascade(
    delta_oi_neg: float,
    adv: float,
    wick_len: float = 0.0,
    body_len: float = 1.0,
    total_range: float = 1.0,
    rv_5: float = 0.01,
    rv_50: float = 0.01,
    atr_val: float = 1.0,
    price_reclaimed_vwap: bool = True,
    upper_wick: float | None = None,
    lower_wick: float | None = None,
) -> tuple[bool, bool, float]:
    """I3: Liquidation Cascade Detection -> Air-Pocket Refill.

    Blueprint §2, R35, P2-12:
    Dimensionless Cascade Intensity:
      CI = (|ΔOI_notional| / ADV) * (wick / max(1e-4, body)) * (RV_5 / max(1e-6, RV_50)) * 10.0
    Cascade Active: CI > 3.0 and wick > 2*ATR with body < 0.3*range (Hard VETO).
    Refill Entry: When cascade ends and price reclaims VWAP anchor, fade the overshoot!
    Returns (cascade_active, refill_entry_triggered, ci).
    """
    adv_safe = max(10000.0, adv)
    body_safe = max(1e-4, body_len)
    rv50_safe = max(1e-6, rv_50)

    # Compute symmetric wick: detect long liquidations (lower wick) and short liquidations (upper wick)
    if upper_wick is not None or lower_wick is not None:
        effective_wick = max(upper_wick or 0.0, lower_wick or 0.0, wick_len)
    else:
        effective_wick = wick_len

    # Dimensionless CI with real ΔOI notional (P2-12, R35)
    # If caller passed a fractional ratio (< 1.0), convert to notional using adv_safe
    notional_delta_oi = abs(delta_oi_neg) * adv_safe if abs(delta_oi_neg) < 1.0 else abs(delta_oi_neg)
    oi_ratio = notional_delta_oi / adv_safe
    wick_body_ratio = effective_wick / body_safe
    rv_ratio = rv_5 / rv50_safe

    ci = oi_ratio * wick_body_ratio * rv_ratio * 10.0

    # Check cascade conditions
    is_cascade = (
        ci > 3.0
        and effective_wick > (2.0 * atr_val)
        and total_range > 0
        and (body_len / total_range) < 0.30
    )

    # Refill entry occurs AFTER cascade when price reclaims pre-cascade anchor
    refill_entry = not is_cascade and price_reclaimed_vwap and ci > 1.5

    return is_cascade, refill_entry, round(ci, 2)


def evaluate_i5_fiat_premium(
    coindcx_btc_inr: float,
    binance_btc_usdt: float,
    usdt_inr: float,
    premium_z: float,
) -> dict[str, Any]:
    """I5: INR Fiat-Premium / Cross-Venue Premium Divergence.

    premium_INR = (CoinDCX spot BTC/INR / (Binance BTC/USDT * USDTINR)) - 1
    If z > 2.0 -> Local retail exhaustion (downgrade long, upgrade short fade).
    If |z| > 3.0 -> Hard veto (deposit/payout friction).
    """
    fair_inr = binance_btc_usdt * usdt_inr
    if fair_inr <= 0:
        return {"premium_pct": 0.0, "hard_veto": False, "downgrade_long": False}

    premium_pct = (coindcx_btc_inr / fair_inr) - 1.0

    hard_veto = abs(premium_z) > 3.0
    downgrade_long = premium_z > 2.0
    upgrade_short = premium_z > 2.0

    return {
        "premium_pct": round(premium_pct * 100.0, 2),
        "premium_z": round(premium_z, 2),
        "hard_veto": hard_veto,
        "downgrade_long": downgrade_long,
        "upgrade_short": upgrade_short,
    }


def evaluate_i10_lead_lag(
    binance_return_1s: float,
    coindcx_return_1s: float,
    tolerance: float = 0.0005,
) -> dict[str, Any]:
    """I10: Cross-Venue Lead-Lag (Binance leader, CoinDCX follower).

    CoinDCX takes entries only when the leader agrees.
    """
    leader_dir = "UP" if binance_return_1s > tolerance else ("DOWN" if binance_return_1s < -tolerance else "FLAT")
    follower_dir = "UP" if coindcx_return_1s > tolerance else ("DOWN" if coindcx_return_1s < -tolerance else "FLAT")

    agrees = (leader_dir == follower_dir) and leader_dir != "FLAT"
    divergence = (leader_dir != follower_dir) and leader_dir != "FLAT"

    return {
        "leader_dir": leader_dir,
        "follower_dir": follower_dir,
        "agrees": agrees,
        "divergence": divergence,
        "can_confirm_entry": agrees or leader_dir == "FLAT",
    }


def evaluate_i11_seasonality(
    minutes_to_funding: int,
    hour_utc: int,
) -> float:
    """I11: Funding Settlement & Session Seasonality Multiplier.

    Higher activity in pre-funding window (15-30 min) and EU/US overlap (13:00 - 17:00 UTC).
    """
    mult = 1.0
    # Funding settlement pressure window (last 30m)
    if 0 <= minutes_to_funding <= 30:
        mult *= 1.15
    # London / New York overlap (13-17 UTC)
    if 13 <= hour_utc <= 17:
        mult *= 1.10
    # Asian dead hours (22-02 UTC)
    elif 22 <= hour_utc or hour_utc <= 2:
        mult *= 0.85

    return round(mult, 2)


def evaluate_i14_adl_tilt(
    funding_ann: float,
    adl_top_band: bool,
    current_notional: float,
) -> tuple[float, str]:
    """I14: Carry-Adjusted Directional Tilt + ADL / Queue Awareness.

    Net directional prior = sign(-FR_ann).
    If ADL indicator is in top band, cap notional by 50% and avoid crowded side.
    Returns (capped_notional, preferred_side).
    """
    if not (math.isfinite(funding_ann) and math.isfinite(current_notional)) or current_notional <= 0.0:
        return 0.0, "NEUTRAL"
    preferred_side = "SHORT" if funding_ann > 0.05 else ("LONG" if funding_ann < -0.05 else "NEUTRAL")
    capped_notional = current_notional * 0.50 if adl_top_band else current_notional
    return round(capped_notional, 2), preferred_side


# =====================================================================
# v1.1 Institutional O(1)-Memory Microstructure Primitives
# =====================================================================

_ALPHA_HL48: float = 1.0 - math.exp(-math.log(2.0) / 48.0)
_ALPHA_EWMA48: float = 2.0 / 49.0
_RVOL_TOD_ALPHA: float = 0.08
_TOD_BUCKETS: int = 96
_OI_RING_SIZE: int = 64


def utc_quarter_hour_bucket(ts_val: int | float) -> int:
    """Map epoch timestamp (seconds or ms) into UTC 15m bucket [0, 95]."""
    if not math.isfinite(float(ts_val)) or ts_val <= 0:
        return 0
    ts_s = float(ts_val) / 1000.0 if ts_val > 1e11 else float(ts_val)
    dt = datetime.fromtimestamp(ts_s, tz=UTC)
    return max(0, min(_TOD_BUCKETS - 1, (dt.hour * 60 + dt.minute) // 15))


def compute_bar_delta(taker_buy_vol: float, total_vol: float) -> tuple[float, float]:
    """Compute Zero-CPU kline delta = 2*V - v and normalized ratio dr in [-1, +1]."""
    if not (math.isfinite(taker_buy_vol) and math.isfinite(total_vol)) or total_vol <= 0.0:
        return 0.0, 0.0
    v_buy = min(max(0.0, taker_buy_vol), total_vol)
    bar_delta = 2.0 * v_buy - total_vol
    dr = max(-1.0, min(1.0, bar_delta / max(total_vol, 1e-9)))
    return bar_delta, dr


def compute_absorption_ratio(
    bar_delta: float,
    v_tod_baseline: float,
    close_px: float,
    open_px: float,
    atr15: float,
) -> float:
    """Compute v1.1 Absorption Ratio A_t with finite/zero-division guards."""
    vals = (bar_delta, v_tod_baseline, close_px, open_px, atr15)
    if not all(math.isfinite(x) for x in vals) or v_tod_baseline <= 0.0 or atr15 <= 0.0:
        return 0.0
    num = abs(bar_delta) / max(v_tod_baseline, 1e-9)
    denom = max(abs(close_px - open_px) / max(atr15, 1e-9), 0.15)
    res = num / denom
    return res if math.isfinite(res) else 0.0


def compute_kaufman_er(closes: Sequence[float] | Any, period: int = 16) -> float:
    """Compute Kaufman Efficiency Ratio ER_period in [0.0, 1.0]."""
    n = len(closes)
    if n < period + 1 or period < 1:
        return 0.0
    start_idx = n - period - 1
    c_start = float(closes[start_idx])
    c_end = float(closes[-1])
    if not (math.isfinite(c_start) and math.isfinite(c_end)):
        return 0.0
    path = 0.0
    prev = c_start
    for idx in range(start_idx + 1, n):
        cur = float(closes[idx])
        if not math.isfinite(cur):
            return 0.0
        path += abs(cur - prev)
        prev = cur
    er = abs(c_end - c_start) / max(path, 1e-9)
    return max(0.0, min(1.0, er)) if math.isfinite(er) else 0.0


@dataclass(frozen=True, slots=True)
class MicrostructureSnapshot:
    """O(1)-updated microstructure snapshot per closed 15m bar."""

    bar_delta: float
    dr: float
    z_cvd_div: float
    rvol_tod: float
    v_tod_baseline: float
    absorption_ratio: float
    er_16: float
    doi_15m: float
    doi_45m: float
    doi_z: float
    oi_valid: bool


class SymbolMicrostructureState:
    """Strict O(1) memory per-symbol microstructure state using fixed array('d') buffers."""

    __slots__ = (
        "_bar_count",
        "_close_count",
        "_close_idx",
        "_closes_17",
        "_delta3_init",
        "_delta3_mean",
        "_delta3_var",
        "_delta_idx",
        "_deltas_3",
        "_doi_init",
        "_doi_var",
        "_last_oi_coins",
        "_last_oi_ts_s",
        "_oi_15m_bars",
        "_oi_15m_count",
        "_oi_15m_idx",
        "_oi_15m_ts",
        "_oi_ring_ts",
        "_oi_ring_val",
        "_v_48_ewma",
        "_v_tod",
        "_v_tod_counts",
        "last_snapshot",
    )

    def __init__(self) -> None:
        self._v_tod: array[float] = array("d", [0.0] * _TOD_BUCKETS)
        self._v_tod_counts: array[int] = array("I", [0] * _TOD_BUCKETS)
        self._v_48_ewma: float = 0.0
        self._bar_count: int = 0

        self._closes_17: array[float] = array("d", [0.0] * 17)
        self._close_idx: int = 0
        self._close_count: int = 0

        self._deltas_3: array[float] = array("d", [0.0] * 3)
        self._delta_idx: int = 0
        self._delta3_mean: float = 0.0
        self._delta3_var: float = 0.0
        self._delta3_init: bool = False

        self._oi_ring_ts: array[float] = array("d", [0.0] * _OI_RING_SIZE)
        self._oi_ring_val: array[float] = array("d", [0.0] * _OI_RING_SIZE)
        self._oi_15m_bars: array[float] = array("d", [0.0] * 4)
        self._oi_15m_ts: array[float] = array("d", [0.0] * 4)
        self._oi_15m_idx: int = 0
        self._oi_15m_count: int = 0
        self._last_oi_ts_s: float = 0.0
        self._last_oi_coins: float = 0.0
        self._doi_var: float = 0.0
        self._doi_init: bool = False

        self.last_snapshot: MicrostructureSnapshot = MicrostructureSnapshot(
            bar_delta=0.0,
            dr=0.0,
            z_cvd_div=0.0,
            rvol_tod=1.0,
            v_tod_baseline=0.0,
            absorption_ratio=0.0,
            er_16=0.0,
            doi_15m=0.0,
            doi_45m=0.0,
            doi_z=0.0,
            oi_valid=False,
        )

    @staticmethod
    def _to_seconds(ts_val: int | float) -> float:
        if not math.isfinite(float(ts_val)) or ts_val <= 0:
            return 0.0
        return float(ts_val) / 1000.0 if ts_val > 1e11 else float(ts_val)

    def record_oi(self, ts_val: int | float, oi_coins: float, is_15m_close: bool = False) -> None:
        """Record coin-denominated Open Interest snapshot into O(1) ring."""
        ts_s = self._to_seconds(ts_val)
        if ts_s <= 0.0 or not math.isfinite(oi_coins) or oi_coins <= 0.0:
            return
        slot = int(ts_s // 60.0) % _OI_RING_SIZE
        self._oi_ring_ts[slot] = ts_s
        self._oi_ring_val[slot] = float(oi_coins)
        if ts_s >= self._last_oi_ts_s:
            self._last_oi_ts_s = ts_s
            self._last_oi_coins = float(oi_coins)
        if is_15m_close:
            self._oi_15m_ts[self._oi_15m_idx] = ts_s
            self._oi_15m_bars[self._oi_15m_idx] = float(oi_coins)
            self._oi_15m_idx = (self._oi_15m_idx + 1) % 4
            self._oi_15m_count = min(4, self._oi_15m_count + 1)

    def _lookup_oi_at(self, target_ts_s: float, max_tol_s: float = 240.0) -> float:
        best_val = 0.0
        best_err = max_tol_s + 1.0
        for i in range(_OI_RING_SIZE):
            ts_i = self._oi_ring_ts[i]
            val_i = self._oi_ring_val[i]
            if ts_i <= 0.0 or val_i <= 0.0:
                continue
            err = abs(ts_i - target_ts_s)
            if err <= max_tol_s and err < best_err:
                best_err = err
                best_val = val_i
        if best_val > 0.0:
            return best_val
        for j in range(4):
            ts_j = self._oi_15m_ts[j]
            val_j = self._oi_15m_bars[j]
            if ts_j <= 0.0 or val_j <= 0.0:
                continue
            err = abs(ts_j - target_ts_s)
            if err <= max_tol_s and err < best_err:
                best_err = err
                best_val = val_j
        return best_val

    def compute_oi_metrics(self, now_ts: int | float) -> tuple[float, float, float, bool]:
        """Compute (dOI_15m, dOI_45m, dOI_z, oi_valid) in base coin units."""
        now_s = self._to_seconds(now_ts)
        if now_s <= 0.0 or self._last_oi_coins <= 0.0 or self._last_oi_ts_s <= 0.0:
            return 0.0, 0.0, 0.0, False
        age_s = now_s - self._last_oi_ts_s
        if age_s > 90.0:
            return 0.0, 0.0, 0.0, False

        oi_15 = self._lookup_oi_at(now_s - 900.0)
        oi_45 = self._lookup_oi_at(now_s - 2700.0)
        doi_15m = ((self._last_oi_coins - oi_15) / oi_15) if oi_15 > 0.0 else 0.0
        doi_45m = ((self._last_oi_coins - oi_45) / oi_45) if oi_45 > 0.0 else 0.0
        if not math.isfinite(doi_15m):
            doi_15m = 0.0
        if not math.isfinite(doi_45m):
            doi_45m = 0.0

        sigma_doi = math.sqrt(max(self._doi_var, 1e-8)) if self._doi_init else max(abs(doi_15m), 0.005)
        doi_z = doi_15m / max(sigma_doi, 1e-6) if oi_15 > 0.0 else 0.0
        if oi_15 > 0.0 and doi_15m != 0.0:
            if not self._doi_init:
                self._doi_var = max(doi_15m * doi_15m, 1e-8)
                self._doi_init = True
            else:
                self._doi_var = (1.0 - _ALPHA_HL48) * self._doi_var + _ALPHA_HL48 * (doi_15m * doi_15m)
        return doi_15m, doi_45m, doi_z if math.isfinite(doi_z) else 0.0, True

    def on_bar_15m(
        self,
        *,
        open_ts: int | float,
        open_px: float,
        close_px: float,
        volume: float,
        taker_buy_vol: float,
        atr15: float,
        oi_coins: float | None = None,
        oi_ts: int | float | None = None,
        now_ts: int | float | None = None,
    ) -> MicrostructureSnapshot:
        """Update O(1) state on closed 15m bar and return MicrostructureSnapshot."""
        if not (
            math.isfinite(open_px)
            and math.isfinite(close_px)
            and math.isfinite(volume)
            and math.isfinite(taker_buy_vol)
            and close_px > 0.0
            and open_px > 0.0
            and volume >= 0.0
        ):
            return self.last_snapshot

        atr_safe = atr15 if math.isfinite(atr15) and atr15 > 0.0 else 0.0
        bar_delta, dr = compute_bar_delta(taker_buy_vol, volume)

        # 96-bucket Time-of-Day RVOL with 48-bar EWMA cold-start fallback
        bucket = utc_quarter_hour_bucket(open_ts)
        b_cnt = self._v_tod_counts[bucket]
        if b_cnt >= 3 and self._v_tod[bucket] > 0.0:
            v_baseline = self._v_tod[bucket]
        elif self._bar_count > 0 and self._v_48_ewma > 0.0:
            v_baseline = self._v_48_ewma
        else:
            v_baseline = volume

        rvol_tod = (volume / max(v_baseline, 1e-9)) if v_baseline > 0.0 else 1.0
        if not math.isfinite(rvol_tod):
            rvol_tod = 1.0

        absorption = compute_absorption_ratio(bar_delta, v_baseline, close_px, open_px, atr_safe)

        # Update volume baselines AFTER computing RVOL_tod and A_t to avoid self-dilution
        if b_cnt == 0:
            self._v_tod[bucket] = volume
        else:
            self._v_tod[bucket] = (1.0 - _RVOL_TOD_ALPHA) * self._v_tod[bucket] + _RVOL_TOD_ALPHA * volume
        self._v_tod_counts[bucket] = b_cnt + 1

        if self._bar_count == 0:
            self._v_48_ewma = volume
        else:
            self._v_48_ewma = (1.0 - _ALPHA_EWMA48) * self._v_48_ewma + _ALPHA_EWMA48 * volume
        self._bar_count += 1

        # Circular buffer of 17 closes -> ER_16 and P_t - P_{t-3}
        self._closes_17[self._close_idx] = close_px
        self._close_idx = (self._close_idx + 1) % 17
        self._close_count = min(17, self._close_count + 1)

        er_16 = 0.0
        if self._close_count >= 17:
            oldest_pos = self._close_idx
            c_old = self._closes_17[oldest_pos]
            path = 0.0
            prev = c_old
            for k in range(1, 17):
                cur = self._closes_17[(oldest_pos + k) % 17]
                path += abs(cur - prev)
                prev = cur
            er_16 = max(0.0, min(1.0, abs(close_px - c_old) / max(path, 1e-9)))

        # Circular buffer of 3 bar_deltas -> Z_cvd_div
        self._deltas_3[self._delta_idx] = bar_delta
        self._delta_idx = (self._delta_idx + 1) % 3
        delta_3 = self._deltas_3[0] + self._deltas_3[1] + self._deltas_3[2]

        z_cvd_div = 0.0
        if self._close_count >= 4 and atr_safe > 0.0:
            p_t_minus_3 = self._closes_17[(self._close_idx - 4) % 17]
            if p_t_minus_3 > 0.0:
                sigma_3 = math.sqrt(max(self._delta3_var, 1e-9)) if self._delta3_init else max(abs(delta_3), 1e-9)
                z_cvd_div = ((close_px - p_t_minus_3) / max(atr_safe, 1e-9)) - (delta_3 / max(sigma_3, 1e-9))
                if not math.isfinite(z_cvd_div):
                    z_cvd_div = 0.0
            if not self._delta3_init:
                self._delta3_mean = delta_3
                self._delta3_var = max(delta_3 * delta_3, 1e-9)
                self._delta3_init = True
            else:
                diff = delta_3 - self._delta3_mean
                self._delta3_mean = (1.0 - _ALPHA_HL48) * self._delta3_mean + _ALPHA_HL48 * delta_3
                self._delta3_var = (1.0 - _ALPHA_HL48) * self._delta3_var + _ALPHA_HL48 * (diff * diff)

        # Coin-denominated OI update & staleness check (> 90s stale -> oi_valid = False)
        bar_close_s = self._to_seconds(open_ts) + 900.0
        eval_ts = now_ts if now_ts is not None else bar_close_s
        if oi_coins is not None and oi_coins > 0.0:
            rec_ts = oi_ts if oi_ts is not None else eval_ts
            self.record_oi(rec_ts, oi_coins, is_15m_close=True)
        doi_15m, doi_45m, doi_z, oi_valid = self.compute_oi_metrics(eval_ts)

        snap = MicrostructureSnapshot(
            bar_delta=bar_delta,
            dr=dr,
            z_cvd_div=z_cvd_div,
            rvol_tod=rvol_tod,
            v_tod_baseline=v_baseline,
            absorption_ratio=absorption,
            er_16=er_16,
            doi_15m=doi_15m,
            doi_45m=doi_45m,
            doi_z=doi_z,
            oi_valid=oi_valid,
        )
        self.last_snapshot = snap
        return snap


class MicrostructureTracker:
    """Multi-symbol registry of O(1) SymbolMicrostructureState instances."""

    __slots__ = ("_states",)

    def __init__(self) -> None:
        self._states: dict[str, SymbolMicrostructureState] = {}

    @staticmethod
    def _norm(symbol: str) -> str:
        s = (symbol or "").upper().strip()
        if s.startswith(("B-", "B_")):
            s = s[2:]
        if ":" in s:
            s = s.split(":", 1)[0]
        return s.replace("/", "").replace("-", "").replace("_", "")

    def get_state(self, symbol: str) -> SymbolMicrostructureState:
        key = self._norm(symbol)
        if key not in self._states:
            self._states[key] = SymbolMicrostructureState()
        return self._states[key]

    def record_oi(self, symbol: str, ts_val: int | float, oi_coins: float) -> None:
        self.get_state(symbol).record_oi(ts_val, oi_coins, is_15m_close=False)

    def on_bar_15m(
        self,
        symbol: str,
        *,
        open_ts: int | float,
        open_px: float,
        close_px: float,
        volume: float,
        taker_buy_vol: float,
        atr15: float,
        oi_coins: float | None = None,
        oi_ts: int | float | None = None,
        now_ts: int | float | None = None,
    ) -> MicrostructureSnapshot:
        return self.get_state(symbol).on_bar_15m(
            open_ts=open_ts,
            open_px=open_px,
            close_px=close_px,
            volume=volume,
            taker_buy_vol=taker_buy_vol,
            atr15=atr15,
            oi_coins=oi_coins,
            oi_ts=oi_ts,
            now_ts=now_ts,
        )


# =====================================================================
# v1.3.0 High-Accuracy Sniper Mode Primitives (Zero-Pandas, Bounded O(1))
# =====================================================================

SNIPER_MAJORS_5: tuple[str, ...] = ("BTC", "ETH", "SOL", "BNB", "XRP")
_MEME_COINS: frozenset[str] = frozenset({"DOGE", "SHIB", "PEPE", "WIF", "BONK", "FLOKI", "MEME"})

DEFAULT_SL_BOUNDS_PCT: dict[str, tuple[float, float]] = {
    "BTC": (0.0100, 0.0220),
    "ETH": (0.0115, 0.0250),
    "SOL": (0.0130, 0.0280),
    "DEFAULT": (0.0140, 0.0280),
    "MEME": (0.0140, 0.0300),
}


def _extract_coin_fast(symbol: str) -> str:
    s = (symbol or "").upper().strip()
    if s.startswith("B-"):
        s = s[2:]
    for sep in ("/", ":", "-", "_"):
        if sep in s:
            s = s.split(sep, 1)[0]
    for q in ("USDT", "USDC", "INR", "USD"):
        if s.endswith(q) and len(s) > len(q):
            s = s[: -len(q)]
            break
    return s


def compute_sniper_absorption(
    rvol: float,
    body_eff: float,
    wick_ratio_dir: float,
) -> float:
    """Bounded volume-normalized absorption A_t_sniper in [0.0, 1.0].

    Formula: clip((rvol / 1.50) * (1 - body_eff) * wick_ratio_dir, 0.0, 1.0).
    """
    if not (math.isfinite(rvol) and math.isfinite(body_eff) and math.isfinite(wick_ratio_dir)):
        return 0.0
    if rvol <= 0.0 or wick_ratio_dir <= 0.0:
        return 0.0
    raw = (rvol / 1.50) * max(0.0, 1.0 - max(0.0, min(1.0, body_eff))) * max(0.0, min(1.0, wick_ratio_dir))
    return float(max(0.0, min(1.0, raw)))


@dataclass(frozen=True, slots=True)
class StructuralSLResult:
    passed: bool
    sl_pct: float
    sl_price: float
    sl_raw_pct: float
    sl_min_pct: float
    sl_max_pct: float
    veto_reason: str = ""


def compute_structural_sl_corridor(
    *,
    pair: str,
    direction: str,
    entry_px: float,
    atr15: float,
    highs_5: Sequence[float] | None = None,
    lows_5: Sequence[float] | None = None,
    d_swing_5bar_pct: float | None = None,
    sl_bounds_pct: dict[str, Sequence[float]] | None = None,
) -> StructuralSLResult:
    """v1.3 10x Structural SL Corridor + Never Blind-Clamp (crypto pairs only; excludes XAUUSDT/T4_GOLD).

    Computes SL_raw = max(d_swing_5bar + 0.65 * atr15_pct, 1.60 * atr15_pct).
    - If SL_raw < SL_min -> floor to SL_min.
    - If SL_raw > SL_max -> NEVER clamp inside wick; reject with VETO_SL_TOO_WIDE.
    """
    coin = _extract_coin_fast(pair)
    d_u = (direction or "LONG").upper()
    if not (math.isfinite(entry_px) and entry_px > 0.0 and math.isfinite(atr15) and atr15 > 0.0):
        return StructuralSLResult(False, 0.0, 0.0, 0.0, 0.0, 0.0, "VETO_SL_INVALID_INPUT")

    # PROTECT XAUUSDT (T4_GOLD): never apply crypto 1.0%-1.4% SL floors
    if coin == "XAU":
        atr15_pct = atr15 / entry_px
        sl_pct = max(0.0025, 1.20 * atr15_pct)
        sl_px = entry_px * (1.0 - sl_pct) if d_u == "LONG" else entry_px * (1.0 + sl_pct)
        return StructuralSLResult(True, sl_pct, sl_px, sl_pct, 0.0025, 0.0500, "")

    bounds_map = sl_bounds_pct or DEFAULT_SL_BOUNDS_PCT
    if coin in bounds_map:
        b_lo, b_hi = float(bounds_map[coin][0]), float(bounds_map[coin][1])
    elif coin in _MEME_COINS and "MEME" in bounds_map:
        b_lo, b_hi = float(bounds_map["MEME"][0]), float(bounds_map["MEME"][1])
    elif "DEFAULT" in bounds_map:
        b_lo, b_hi = float(bounds_map["DEFAULT"][0]), float(bounds_map["DEFAULT"][1])
    else:
        b_lo, b_hi = 0.0140, 0.0280

    atr15_pct = atr15 / entry_px
    if d_swing_5bar_pct is not None and math.isfinite(d_swing_5bar_pct):
        swing_pct = max(0.0, float(d_swing_5bar_pct))
    elif d_u == "LONG" and lows_5 is not None and len(lows_5) > 0:
        recent_low = min(float(x) for x in lows_5[-5:] if math.isfinite(float(x)))
        swing_pct = max(0.0, (entry_px - recent_low) / entry_px)
    elif d_u == "SHORT" and highs_5 is not None and len(highs_5) > 0:
        recent_high = max(float(x) for x in highs_5[-5:] if math.isfinite(float(x)))
        swing_pct = max(0.0, (recent_high - entry_px) / entry_px)
    else:
        swing_pct = 0.0

    sl_raw = max(swing_pct + 0.65 * atr15_pct, 1.60 * atr15_pct)
    if sl_raw > b_hi:
        return StructuralSLResult(
            passed=False,
            sl_pct=sl_raw,
            sl_price=entry_px * (1.0 - sl_raw) if d_u == "LONG" else entry_px * (1.0 + sl_raw),
            sl_raw_pct=sl_raw,
            sl_min_pct=b_lo,
            sl_max_pct=b_hi,
            veto_reason=f"VETO_SL_TOO_WIDE_{sl_raw*100:.2f}PCT_GT_{b_hi*100:.2f}PCT",
        )

    sl_eff = max(b_lo, sl_raw)
    sl_px = entry_px * (1.0 - sl_eff) if d_u == "LONG" else entry_px * (1.0 + sl_eff)
    return StructuralSLResult(
        passed=True,
        sl_pct=sl_eff,
        sl_price=sl_px,
        sl_raw_pct=sl_raw,
        sl_min_pct=b_lo,
        sl_max_pct=b_hi,
        veto_reason="",
    )


@dataclass(frozen=True, slots=True)
class BTCLeadLagSnapshot:
    sigma_1m: float = 0.0
    z_btc_5m: float = 0.0
    z_btc_15m: float = 0.0
    dr_btc_5m: float = 0.0
    btc_close: float = 0.0
    btc_vwap: float = 0.0
    btc_ema20_15m: float = 0.0
    btc_reclaim_bull_active: bool = False
    btc_reclaim_bear_active: bool = False
    majors_bull_count: int = 0
    majors_bear_count: int = 0
    is_ready: bool = False


class BTCLeadLagState:
    """O(1)-bounded adaptive BTC Lead-Lag & 5-Majors Breadth state tracker (zero pandas)."""

    __slots__ = (
        "_btc_15m_above_hist",
        "_btc_15m_below_hist",
        "_btc_15m_ema20",
        "_btc_15m_ema_init",
        "_btc_1m_closes",
        "_btc_1m_log_rets",
        "_btc_5m_vol_buy",
        "_btc_last_15m_ts",
        "_btc_last_1m_ts",
        "_btc_reclaim_bear_until",
        "_btc_reclaim_bull_until",
        "_btc_vwap_day",
        "_btc_vwap_pv",
        "_btc_vwap_v",
        "_cooldown_s",
        "_majors_15m_closes",
        "_majors_15m_ret",
        "_majors_1m_closes",
        "_ret_thresh",
    )

    def __init__(self, cooldown_s: float = 900.0, breadth_return_15m_pct: float = 0.0065) -> None:
        self._cooldown_s: float = float(cooldown_s)
        self._ret_thresh: float = float(breadth_return_15m_pct)
        self._btc_1m_closes: deque[float] = deque(maxlen=65)
        self._btc_1m_log_rets: deque[float] = deque(maxlen=60)
        self._btc_5m_vol_buy: deque[tuple[float, float]] = deque(maxlen=5)
        self._btc_last_1m_ts: int = 0
        self._btc_last_15m_ts: int = 0
        self._btc_15m_ema20: float = 0.0
        self._btc_15m_ema_init: bool = False
        self._btc_vwap_day: str = ""
        self._btc_vwap_pv: float = 0.0
        self._btc_vwap_v: float = 0.0
        self._btc_15m_below_hist: deque[bool] = deque(maxlen=3)
        self._btc_15m_above_hist: deque[bool] = deque(maxlen=3)
        self._btc_reclaim_bull_until: float = 0.0
        self._btc_reclaim_bear_until: float = 0.0
        self._majors_15m_closes: dict[str, deque[float]] = {m: deque(maxlen=4) for m in SNIPER_MAJORS_5}
        self._majors_1m_closes: dict[str, deque[float]] = {m: deque(maxlen=20) for m in SNIPER_MAJORS_5}
        self._majors_15m_ret: dict[str, float] = {}

    def on_bar(
        self,
        *,
        symbol: str,
        timeframe: str,
        close: float,
        volume: float = 0.0,
        taker_buy_vol: float = 0.0,
        high: float | None = None,
        low: float | None = None,
        close_ts: int = 0,
        is_closed: bool = True,
    ) -> None:
        """Ingest 1m or 15m bar for BTC or any of the 5 majors."""
        if not is_closed or not math.isfinite(close) or close <= 0.0:
            return
        coin = _extract_coin_fast(symbol)
        if coin not in SNIPER_MAJORS_5:
            return
        tf = (timeframe or "").lower().strip()
        ts_s = (close_ts / 1000.0) if close_ts > 1_000_000_000_000 else float(close_ts or 0.0)

        if tf == "1m":
            m1 = self._majors_1m_closes[coin]
            m1.append(close)
            if len(m1) >= 16 and m1[-16] > 0.0:
                self._majors_15m_ret[coin] = (close - m1[-16]) / m1[-16]

            if coin == "BTC":
                if close_ts > 0 and close_ts <= self._btc_last_1m_ts:
                    return
                if close_ts > 0:
                    self._btc_last_1m_ts = close_ts
                if self._btc_1m_closes:
                    prev_c = self._btc_1m_closes[-1]
                    if prev_c > 0.0:
                        self._btc_1m_log_rets.append(math.log(close / prev_c))
                self._btc_1m_closes.append(close)
                v = max(0.0, float(volume)) if math.isfinite(volume) else 0.0
                tbv = max(0.0, min(v, float(taker_buy_vol))) if math.isfinite(taker_buy_vol) else 0.0
                self._btc_5m_vol_buy.append((v, tbv))
                # Update intraday UTC VWAP on 1m bars as well
                if v > 0.0:
                    day_key = datetime.fromtimestamp(ts_s if ts_s > 0 else 0.0, tz=UTC).strftime("%Y-%m-%d") if ts_s > 0 else self._btc_vwap_day
                    if day_key and self._btc_vwap_day and day_key != self._btc_vwap_day:
                        self._btc_vwap_pv = 0.0
                        self._btc_vwap_v = 0.0
                    if day_key:
                        self._btc_vwap_day = day_key
                    tp = ((high if high is not None else close) + (low if low is not None else close) + close) / 3.0
                    self._btc_vwap_pv += tp * v
                    self._btc_vwap_v += v

        elif tf == "15m":
            m15 = self._majors_15m_closes[coin]
            if m15 and m15[-1] > 0.0:
                self._majors_15m_ret[coin] = (close - m15[-1]) / m15[-1]
            m15.append(close)

            if coin == "BTC":
                if close_ts > 0 and close_ts <= self._btc_last_15m_ts:
                    return
                if close_ts > 0:
                    self._btc_last_15m_ts = close_ts
                alpha = 2.0 / 21.0
                if not self._btc_15m_ema_init:
                    self._btc_15m_ema20 = close
                    self._btc_15m_ema_init = True
                else:
                    self._btc_15m_ema20 = alpha * close + (1.0 - alpha) * self._btc_15m_ema20

                v = max(0.0, float(volume)) if math.isfinite(volume) else 0.0
                if v > 0.0 and self._btc_vwap_v <= 0.0:
                    tp = ((high if high is not None else close) + (low if low is not None else close) + close) / 3.0
                    self._btc_vwap_pv += tp * v
                    self._btc_vwap_v += v

                cur_vwap = (self._btc_vwap_pv / self._btc_vwap_v) if self._btc_vwap_v > 0.0 else close
                was_below = any(self._btc_15m_below_hist)
                was_above = any(self._btc_15m_above_hist)

                now_above_both = close > self._btc_15m_ema20 and close > cur_vwap
                now_below_both = close < self._btc_15m_ema20 and close < cur_vwap

                ref_ts = ts_s if ts_s > 0.0 else float(len(self._btc_1m_closes))
                if now_above_both and was_below:
                    self._btc_reclaim_bull_until = max(self._btc_reclaim_bull_until, ref_ts + self._cooldown_s)
                if now_below_both and was_above:
                    self._btc_reclaim_bear_until = max(self._btc_reclaim_bear_until, ref_ts + self._cooldown_s)

                self._btc_15m_below_hist.append(close < self._btc_15m_ema20 or close < cur_vwap)
                self._btc_15m_above_hist.append(close > self._btc_15m_ema20 or close > cur_vwap)

    def snapshot(self, now_s: float | None = None) -> BTCLeadLagSnapshot:
        """Compute current BTC lead-lag z-scores, 5m delta ratio, reclaim cooldowns, and 5-major breadth."""
        rets = self._btc_1m_log_rets
        closes = self._btc_1m_closes
        n_r = len(rets)
        sigma_1m = 0.0
        if n_r >= 5:
            mean_r = sum(rets) / n_r
            var_r = sum((r - mean_r) ** 2 for r in rets) / max(1, n_r - 1)
            sigma_1m = max(0.00035, math.sqrt(max(0.0, var_r)))

        btc_close = closes[-1] if closes else (self._majors_15m_closes["BTC"][-1] if self._majors_15m_closes["BTC"] else 0.0)
        btc_vwap = (self._btc_vwap_pv / self._btc_vwap_v) if self._btc_vwap_v > 0.0 else btc_close

        z_5m = 0.0
        if sigma_1m > 0.0 and len(closes) >= 6 and closes[-6] > 0.0:
            z_5m = math.log(closes[-1] / closes[-6]) / (sigma_1m * math.sqrt(5.0))

        z_15m = 0.0
        if sigma_1m > 0.0 and len(closes) >= 16 and closes[-16] > 0.0:
            z_15m = math.log(closes[-1] / closes[-16]) / (sigma_1m * math.sqrt(15.0))

        tot_v = sum(v for v, _ in self._btc_5m_vol_buy)
        tot_buy = sum(b for _, b in self._btc_5m_vol_buy)
        dr_5m = max(-1.0, min(1.0, (2.0 * tot_buy - tot_v) / tot_v)) if tot_v > 1e-12 else 0.0

        ref_ts = float(now_s) if now_s is not None else (
            (self._btc_last_1m_ts / 1000.0)
            if self._btc_last_1m_ts > 1_000_000_000_000
            else (
                (self._btc_last_15m_ts / 1000.0)
                if self._btc_last_15m_ts > 1_000_000_000_000
                else 0.0
            )
        )
        reclaim_bull = (ref_ts > 0.0 and ref_ts <= self._btc_reclaim_bull_until)
        reclaim_bear = (ref_ts > 0.0 and ref_ts <= self._btc_reclaim_bear_until)

        bull_cnt = sum(1 for m in SNIPER_MAJORS_5 if self._majors_15m_ret.get(m, 0.0) > self._ret_thresh)
        bear_cnt = sum(1 for m in SNIPER_MAJORS_5 if self._majors_15m_ret.get(m, 0.0) < -self._ret_thresh)

        return BTCLeadLagSnapshot(
            sigma_1m=round(sigma_1m, 6),
            z_btc_5m=round(z_5m, 3),
            z_btc_15m=round(z_15m, 3),
            dr_btc_5m=round(dr_5m, 3),
            btc_close=btc_close,
            btc_vwap=btc_vwap,
            btc_ema20_15m=self._btc_15m_ema20,
            btc_reclaim_bull_active=reclaim_bull,
            btc_reclaim_bear_active=reclaim_bear,
            majors_bull_count=bull_cnt,
            majors_bear_count=bear_cnt,
            is_ready=(n_r >= 5 or bool(self._majors_15m_ret) or reclaim_bull or reclaim_bear),
        )


def evaluate_btc_lead_lag_veto(
    pair: str,
    direction: str,
    snap: BTCLeadLagSnapshot | None,
    *,
    z_5m_veto: float = 1.50,
    z_15m_veto: float = 1.25,
    dr_5m_veto: float = 0.22,
    breadth_majors_min: int = 4,
) -> tuple[bool, str]:
    """Evaluate hard gate G_BTC_LEAD_LAG.

    Returns (vetoed, reason_code). Excludes XAUUSDT (T4_GOLD).
    """
    if snap is None or not snap.is_ready:
        return False, ""
    coin = _extract_coin_fast(pair)
    if coin == "XAU":
        return False, ""
    d_u = (direction or "").upper()
    if coin == "BTC":
        if d_u == "SHORT" and snap.z_btc_5m >= z_5m_veto:
            return True, f"VETO_BTC_BULL_IMPULSE_5M_{snap.z_btc_5m:.2f}Z"
        if d_u == "LONG" and snap.z_btc_5m <= -z_5m_veto:
            return True, f"VETO_BTC_BEAR_IMPULSE_5M_{snap.z_btc_5m:.2f}Z"
        return False, ""

    # Non-BTC altcoins
    if d_u == "SHORT":
        if (
            snap.z_btc_5m >= z_5m_veto
            or snap.z_btc_15m >= z_15m_veto
            or (snap.btc_reclaim_bull_active and snap.z_btc_5m > 0.25 and snap.dr_btc_5m > 0.0)
            or (snap.dr_btc_5m >= dr_5m_veto and snap.btc_vwap > 0.0 and snap.btc_close > snap.btc_vwap)
            or (snap.majors_bull_count >= breadth_majors_min and snap.z_btc_5m > 0.25 and snap.dr_btc_5m > 0.0)
        ):
            return True, (
                f"VETO_BTC_BULL_IMPULSE_Z5M_{snap.z_btc_5m:.2f}_Z15M_{snap.z_btc_15m:.2f}"
                f"_DR5M_{snap.dr_btc_5m:.2f}_BREADTH_{snap.majors_bull_count}"
            )
    elif d_u == "LONG":
        if (
            snap.z_btc_5m <= -z_5m_veto
            or snap.z_btc_15m <= -z_15m_veto
            or (snap.btc_reclaim_bear_active and snap.z_btc_5m < -0.25 and snap.dr_btc_5m < 0.0)
            or (snap.dr_btc_5m <= -dr_5m_veto and snap.btc_vwap > 0.0 and 0.0 < snap.btc_close < snap.btc_vwap)
            or (snap.majors_bear_count >= breadth_majors_min and snap.z_btc_5m < -0.25 and snap.dr_btc_5m < 0.0)
        ):
            return True, (
                f"VETO_BTC_BEAR_IMPULSE_Z5M_{snap.z_btc_5m:.2f}_Z15M_{snap.z_btc_15m:.2f}"
                f"_DR5M_{snap.dr_btc_5m:.2f}_BREADTH_{snap.majors_bear_count}"
            )
    return False, ""
