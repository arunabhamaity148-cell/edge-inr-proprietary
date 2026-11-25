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
