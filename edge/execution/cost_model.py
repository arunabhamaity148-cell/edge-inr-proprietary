"""A5 (Cost Modeler) - SNIPER v2 Futures Friction & EV Hurdle Engine.

Calculates Futures fees, funding carry drag, square-root market impact,
and enforces the strict institutional EV_net hurdle from Section 2.6 of
RESEARCH_AND_OPTIMIZATION_REPORT.md:
  EV_net = p * E[win_bps] - (1-p) * E[loss_bps] - [2*fee + slippage + carry] >= h_min

Futures EV does not subtract spot TDS or VDA tax. Those stay in Kelly sizing and are
tagged UNVERIFIED_LIVE until a CA confirms CoinDCX / Delta India treatment.
GST 18% on fees is also UNVERIFIED_LIVE and is not added as a live quote.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class CostBreakdown:
    notional_inr: float
    taker_fee_inr: float
    spread_cost_inr: float
    slippage_impact_inr: float
    tds_inr: float
    total_friction_inr: float
    friction_bps: float
    gross_target_pct: float
    tax_drag_inr: float
    net_expected_profit_inr: float
    is_viable: bool
    rejection_reason: str = ""


@dataclass(frozen=True)
class FuturesEVResult:
    ev_net_bps: float
    hurdle_bps: float
    fee_bps: float
    spread_bps: float
    slippage_bps: float
    carry_bps: float
    gross_edge_bps: float
    carry_to_edge_ratio: float
    approved: bool
    rejection_reason: str = ""


DEFAULT_TIER_FLOORS_BPS: dict[str, float] = {
    "BTC": 60.0,
    "XAU": 25.0,
    "ETH": 60.0,
    "BNB": 75.0,
    "SOL": 75.0,
    "XRP": 75.0,
    "DOGE": 75.0,
    "LTC": 75.0,
    "BCH": 75.0,
    "AVAX": 75.0,
    "NEAR": 75.0,
    "LINK": 85.0,
    "ADA": 85.0,
    "UNI": 85.0,
    "AAVE": 85.0,
    "T1_ALT": 75.0,
    "T2_ALT": 85.0,
}

V11_TIER_SL_FLOORS_BPS: dict[str, float] = {
    "T1": 60.0,
    "T2": 75.0,
    "T3": 85.0,
    "T4_GOLD": 25.0,
}

V11_RT_COST_BPS: dict[str, float] = {
    "T1": 11.3,
    "T2": 13.3,
    "T3": 15.3,
    "T4_GOLD": 4.9,
}

V12_TIER_EV_HURDLE_BPS: dict[str, float] = {
    "T1": 12.0,
    "T2": 15.0,
    "T3": 15.0,
    "T4_GOLD": 6.5,
}

_TIER_T1_COINS: frozenset[str] = frozenset({"BTC", "ETH"})
_TIER_T2_COINS: frozenset[str] = frozenset({"SOL", "XRP", "DOGE", "BNB", "LTC", "BCH", "AVAX", "NEAR"})
_TIER_T3_COINS: frozenset[str] = frozenset({"LINK", "ADA", "UNI", "AAVE"})
_TIER_T4_COINS: frozenset[str] = frozenset({"XAU"})

_T1_ALTS: frozenset[str] = _TIER_T2_COINS
_T2_ALTS: frozenset[str] = _TIER_T3_COINS


def extract_base_coin(symbol: str) -> str:
    """Normalize any venue pair symbol into canonical base asset ('BTC', 'XAU', etc.)."""
    raw = (symbol or "").upper().strip()
    if raw.startswith(("B-", "B_")):
        raw = raw[2:]
    if ":" in raw:
        raw = raw.split(":", 1)[0]
    for sep in ("/", "-", "_"):
        if sep in raw:
            raw = raw.split(sep, 1)[0]
    for quote in ("USDT", "INR", "USD"):
        if raw.endswith(quote) and len(raw) > len(quote):
            raw = raw[: -len(quote)]
            break
    return raw


def resolve_symbol_tier(symbol: str) -> str:
    """Map symbol to Indian Futures cost tier: T1, T2, T3, or T4_GOLD."""
    coin = extract_base_coin(symbol)
    if coin in _TIER_T1_COINS:
        return "T1"
    if coin in _TIER_T4_COINS:
        return "T4_GOLD"
    if coin in _TIER_T2_COINS:
        return "T2"
    return "T3"


def get_tier_sl_floor_bps(
    symbol: str,
    tier_sl_floor_bps: dict[str, float] | None = None,
) -> float:
    """Return institutional SL floor in bps for symbol (T1=60, T2=75, T3=85, T4_GOLD=25)."""
    tier = resolve_symbol_tier(symbol)
    src = tier_sl_floor_bps if tier_sl_floor_bps else V11_TIER_SL_FLOORS_BPS
    val = float(src.get(tier, V11_TIER_SL_FLOORS_BPS.get(tier, 85.0)))
    return val if math.isfinite(val) and val > 0.0 else 85.0


def get_tier_sl_floor_dist(
    symbol: str,
    entry_px: float,
    tier_sl_floor_bps: dict[str, float] | None = None,
) -> float:
    """Convert tier SL floor bps into absolute price distance at entry_px."""
    if not math.isfinite(entry_px) or entry_px <= 0.0:
        return 0.0
    bps = get_tier_sl_floor_bps(symbol, tier_sl_floor_bps=tier_sl_floor_bps)
    return entry_px * (bps / 10000.0)


def get_rt_cost_bps(
    symbol: str,
    rt_cost_bps: dict[str, float] | None = None,
) -> float:
    """Return default Indian futures round-trip cost in bps for symbol."""
    tier = resolve_symbol_tier(symbol)
    src = rt_cost_bps if rt_cost_bps else V11_RT_COST_BPS
    val = float(src.get(tier, V11_RT_COST_BPS.get(tier, 15.3)))
    return val if math.isfinite(val) and val >= 0.0 else 15.3


def get_tier_ev_hurdle_bps(
    symbol: str,
    tier_ev_hurdle_bps: dict[str, float] | None = None,
) -> float:
    """Return asset-tier-specific futures EV hurdle in bps (T1=12, T2/T3=15, T4_GOLD=6.5)."""
    tier = resolve_symbol_tier(symbol)
    src = tier_ev_hurdle_bps if tier_ev_hurdle_bps else V12_TIER_EV_HURDLE_BPS
    val = float(src.get(tier, V12_TIER_EV_HURDLE_BPS.get(tier, 15.0)))
    return val if math.isfinite(val) and val > 0.0 else 15.0


@dataclass(frozen=True)
class B0CostGateResult:
    """Result of Hard Cost Gate B0: reject if c_R = RT_cost_bps / SL_bps > max_cost_ratio."""

    passed: bool
    tier: str
    rt_cost_bps: float
    sl_bps: float
    c_r: float
    max_c_r: float
    rejection_reason: str = ""


def evaluate_b0_cost_gate(
    symbol: str,
    entry_px: float,
    sl_px: float,
    *,
    max_cost_ratio: float = 0.20,
    rt_cost_bps_map: dict[str, float] | None = None,
) -> B0CostGateResult:
    """Evaluate Hard Cost Gate B0 (c_R = RT_cost_bps / SL_bps <= 0.20)."""
    tier = resolve_symbol_tier(symbol)
    rt_bps = get_rt_cost_bps(symbol, rt_cost_bps=rt_cost_bps_map)
    if (
        not (math.isfinite(entry_px) and math.isfinite(sl_px) and math.isfinite(max_cost_ratio))
        or entry_px <= 0.0
        or sl_px <= 0.0
        or max_cost_ratio <= 0.0
    ):
        return B0CostGateResult(
            passed=False,
            tier=tier,
            rt_cost_bps=rt_bps,
            sl_bps=0.0,
            c_r=1.0,
            max_c_r=max_cost_ratio,
            rejection_reason="B0_INVALID_PRICE_OR_RATIO",
        )
    sl_bps = (abs(entry_px - sl_px) / entry_px) * 10000.0
    if not math.isfinite(sl_bps) or sl_bps <= 0.0:
        return B0CostGateResult(
            passed=False,
            tier=tier,
            rt_cost_bps=rt_bps,
            sl_bps=0.0,
            c_r=1.0,
            max_c_r=max_cost_ratio,
            rejection_reason="B0_ZERO_SL_DISTANCE",
        )
    c_r = rt_bps / sl_bps
    if not math.isfinite(c_r) or c_r > max_cost_ratio + 1e-12:
        return B0CostGateResult(
            passed=False,
            tier=tier,
            rt_cost_bps=rt_bps,
            sl_bps=round(sl_bps, 2),
            c_r=round(c_r, 4) if math.isfinite(c_r) else 999.0,
            max_c_r=max_cost_ratio,
            rejection_reason=f"B0_COST_RATIO_EXCEEDED: c_R={c_r:.3f} > {max_cost_ratio:.2f}",
        )
    return B0CostGateResult(
        passed=True,
        tier=tier,
        rt_cost_bps=rt_bps,
        sl_bps=round(sl_bps, 2),
        c_r=round(c_r, 4),
        max_c_r=max_cost_ratio,
    )


@dataclass(frozen=True, slots=True)
class BreakoutFeasibility:
    passed: bool  # what the live path must obey (legacy unless the v2 flag is on)
    legacy_ok: bool  # 3.0R target vs 3.5 x ATR_1h (the historical gate)
    v2_ok: bool  # the trade's REAL TP2 multiple vs the same 3.5 x ATR_1h
    atr_to_sl: float  # ATR_1h / SL distance (legacy needs >= 0.857, v2 needs tp2_r/3.5)
    p_touch_tp1: float  # informational only (never used for the decision)
    p_touch_tp2: float


def _p_touch(dist: float, atr_1h: float, hold_h: float, atr_to_sigma: float = 1.6) -> float:
    """Driftless random-walk probability of touching +dist within hold_h (reflection principle). Informational."""
    if not (dist > 0.0 and atr_1h > 0.0 and hold_h > 0.0):
        return 0.0
    sigma_h = (atr_1h / atr_to_sigma) * math.sqrt(hold_h)
    return float(math.erfc((dist / sigma_h) / math.sqrt(2.0)))


def evaluate_breakout_feasibility(
    sl_dist: float,
    atr_1h: float,
    tp1_r: float,
    tp2_r: float,
    *,
    v2_enabled: bool = False,
    max_atr_1h_mult: float = 3.5,
    hold_h: float = 4.0,
) -> BreakoutFeasibility:
    """S3/S6 feasibility. Legacy tests a hard-coded 3.0R target although sniper breakouts exit 50% at tp1_r and
    50% at tp2_r (2.5R). v2 tests the real TP2 multiple against the same ATR_1h budget. Never raises."""
    try:
        legacy_ok = check_tp2_feasibility(sl_dist, atr_1h)
        v2_ok = check_tp2_feasibility(sl_dist, atr_1h, tp2_r_mult=float(tp2_r), max_atr_1h_mult=max_atr_1h_mult)
        ok_in = math.isfinite(sl_dist) and math.isfinite(atr_1h) and sl_dist > 0.0 and atr_1h > 0.0
        return BreakoutFeasibility(
            passed=bool(v2_ok if v2_enabled else legacy_ok),
            legacy_ok=bool(legacy_ok),
            v2_ok=bool(v2_ok),
            atr_to_sl=(atr_1h / sl_dist) if ok_in else 0.0,
            p_touch_tp1=_p_touch(tp1_r * sl_dist, atr_1h, hold_h) if ok_in else 0.0,
            p_touch_tp2=_p_touch(tp2_r * sl_dist, atr_1h, hold_h) if ok_in else 0.0,
        )
    except Exception:
        return BreakoutFeasibility(False, False, False, 0.0, 0.0, 0.0)


def check_tp2_feasibility(
    sl_dist: float,
    atr_1h: float,
    tp2_r_mult: float = 3.0,
    max_atr_1h_mult: float = 3.5,
) -> bool:
    """TP2 Feasibility Gate (S3/S6 breakouts): skip if 3.0 * SL_dist > 3.5 * ATR_1h."""
    if not (math.isfinite(sl_dist) and math.isfinite(atr_1h)) or sl_dist <= 0.0 or atr_1h <= 0.0:
        return False
    return (tp2_r_mult * sl_dist) <= (max_atr_1h_mult * atr_1h) + 1e-12


def resolve_tier_floor_pct(
    symbol: str,
    tier_floors_bps: dict[str, float] | None = None,
    fallback_pct: float = 0.010,
) -> float:
    """Resolve cost-floored minimum expected move fraction for a symbol."""
    floors = tier_floors_bps if tier_floors_bps else DEFAULT_TIER_FLOORS_BPS
    raw = (symbol or "").upper().strip()
    if raw.startswith(("B-", "B_")):
        raw = raw[2:]
    if ":" in raw:
        raw = raw.split(":", 1)[0]
    for sep in ("/", "-", "_"):
        if sep in raw:
            raw = raw.split(sep, 1)[0]
    for quote in ("USDT", "INR", "USD"):
        if raw.endswith(quote) and len(raw) > len(quote):
            raw = raw[: -len(quote)]
            break

    bps: float | None = None
    if raw in floors:
        bps = floors[raw]
    elif raw in _T1_ALTS and "T1_ALT" in floors:
        bps = floors["T1_ALT"]
    elif raw in _T2_ALTS and "T2_ALT" in floors:
        bps = floors["T2_ALT"]
    elif raw == "BTC":
        bps = DEFAULT_TIER_FLOORS_BPS["BTC"]
    elif raw == "ETH":
        bps = DEFAULT_TIER_FLOORS_BPS["ETH"]
    elif raw in _T1_ALTS:
        bps = DEFAULT_TIER_FLOORS_BPS["T1_ALT"]
    elif raw in _T2_ALTS:
        bps = DEFAULT_TIER_FLOORS_BPS["T2_ALT"]

    if bps is not None and math.isfinite(bps) and bps > 0.0:
        return float(bps) / 10000.0
    return float(fallback_pct) if (math.isfinite(fallback_pct) and fallback_pct > 0.0) else 0.010


def compute_hybrid_atr_hurdle(
    symbol: str,
    timeframe: str,
    atr_val: float | None,
    entry_price: float | None,
    risk_cfg: Any = None,
) -> float:
    """Compute Hybrid Cost-Floored ATR Expected-Move Hurdle: max(k_tf * atr_pct, tier_floor_pct).

    Falls back gracefully to tier_floor_pct when ATR or entry_price is missing/zero/non-finite.
    """
    hurdle_mode = str(getattr(risk_cfg, "hurdle_mode", "hybrid_atr") or "hybrid_atr").lower()
    if hurdle_mode == "static":
        static_min = float(getattr(risk_cfg, "min_expected_move_pct", 0.015) or 0.015)
        return static_min if (math.isfinite(static_min) and static_min > 0.0) else 0.015

    tier_floors = getattr(risk_cfg, "hurdle_tier_floors_bps", None)
    fallback_pct = float(getattr(risk_cfg, "hurdle_fallback_pct", 0.010) or 0.010)
    tier_floor_pct = resolve_tier_floor_pct(symbol, tier_floors_bps=tier_floors, fallback_pct=fallback_pct)

    tf = (timeframe or "1h").strip().lower()
    k_15m = float(getattr(risk_cfg, "k_15m", 1.8) or 1.8)
    k_1h = float(getattr(risk_cfg, "k_1h", 1.2) or 1.2)
    k_tf = k_15m if tf in ("5m", "15m") else k_1h

    if (
        atr_val is None
        or entry_price is None
        or not math.isfinite(atr_val)
        or not math.isfinite(entry_price)
        or atr_val <= 0.0
        or entry_price <= 0.0
    ):
        return tier_floor_pct

    atr_pct = atr_val / entry_price
    if not math.isfinite(atr_pct) or atr_pct <= 0.0:
        return tier_floor_pct

    return max(k_tf * atr_pct, tier_floor_pct)


class CostModeler:
    """Agent A5: Institutional Transaction Cost, Carry & EV Hurdle Gatekeeper."""

    def __init__(
        self,
        default_taker_fee_pct: float = 0.0020,  # Spot 0.20% per leg
        futures_taker_fee_bps: float = 5.0,  # UNVERIFIED_LIVE repo assumption; CoinDCX live taker observed ~5.9 bps
        futures_maker_fee_bps: float = 2.0,  # UNVERIFIED_LIVE repo assumption; do not treat as a live quote
        tds_rate_pct: float = 0.010,  # UNVERIFIED_LIVE: 1% TDS applicability to CoinDCX/Delta futures is disputed
        vda_tax_rate_pct: float = 0.312,  # UNVERIFIED_LIVE: 30% VDA + cess; kept out of futures EV, used in Kelly only
        min_expected_move_pct: float = 0.015,  # 1.5% minimum expected move (150 bps spot hurdle)
        impact_coefficient: float = 0.01,  # gamma for sqrt market impact
        min_ev_hurdle_bps: float = 15.0,  # Institutional Futures hurdle: h_min >= 15.0 bps
        min_spot_hurdle_bps: float = 150.0,  # Institutional Spot hurdle: h_min >= 150.0 bps
    ) -> None:
        self.default_taker_fee_pct = default_taker_fee_pct
        self.futures_taker_fee_bps = futures_taker_fee_bps
        self.futures_maker_fee_bps = futures_maker_fee_bps
        self.tds_rate_pct = tds_rate_pct
        self.vda_tax_rate_pct = vda_tax_rate_pct
        self.min_expected_move_pct = min_expected_move_pct
        self.impact_coefficient = impact_coefficient
        self.min_ev_hurdle_bps = min_ev_hurdle_bps
        self.min_spot_hurdle_bps = min_spot_hurdle_bps

    def evaluate_cost(
        self,
        notional_inr: float,
        entry_price: float,
        tp1_price: float,
        spread_bps: float,
        adv_1h_inr: float = 5000000.0,
        is_maker: bool = False,
        hurdle_pct_override: float | None = None,
    ) -> CostBreakdown:
        """Spot/Legacy cost evaluation with TDS and VDA tax drag."""
        if notional_inr <= 0 or entry_price <= 0:
            return CostBreakdown(
                notional_inr=max(0.0, notional_inr),
                taker_fee_inr=0.0,
                spread_cost_inr=0.0,
                slippage_impact_inr=0.0,
                tds_inr=0.0,
                total_friction_inr=0.0,
                friction_bps=0.0,
                gross_target_pct=0.0,
                tax_drag_inr=0.0,
                net_expected_profit_inr=0.0,
                is_viable=False,
                rejection_reason="Invalid notional or entry price (<= 0)",
            )

        fee_rate = 0.0005 if is_maker else self.default_taker_fee_pct
        taker_fee = notional_inr * fee_rate * 2.0
        effective_spread_bps = max(0.0, spread_bps)
        spread_cost = notional_inr * (effective_spread_bps / 10000.0)

        adv = max(100000.0, adv_1h_inr)
        participation = min(1.0, notional_inr / adv)
        slippage_pct = self.impact_coefficient * math.sqrt(participation)
        slippage_cost = notional_inr * slippage_pct

        tds_cost = notional_inr * self.tds_rate_pct
        total_friction = taker_fee + spread_cost + slippage_cost + tds_cost
        friction_bps = (total_friction / notional_inr) * 10000.0 if notional_inr > 0 else 0.0

        target_distance = abs(tp1_price - entry_price)
        gross_target_pct = target_distance / entry_price if entry_price > 0 else 0.0
        gross_profit_inr = notional_inr * gross_target_pct

        tax_drag = gross_profit_inr * self.vda_tax_rate_pct if gross_profit_inr > 0 else 0.0
        net_profit = gross_profit_inr - total_friction - tax_drag

        eff_min_move = (
            hurdle_pct_override
            if (hurdle_pct_override is not None and math.isfinite(hurdle_pct_override) and hurdle_pct_override > 0.0)
            else self.min_expected_move_pct
        )
        is_viable = True
        rejection_reason = ""
        if gross_target_pct < eff_min_move:
            is_viable = False
            rejection_reason = (
                f"Gross target move {gross_target_pct*100:.2f}% below min threshold "
                f"{eff_min_move*100:.2f}%"
            )
        elif net_profit <= 0:
            is_viable = False
            rejection_reason = (
                f"Negative net EV ({net_profit:.2f} INR) after friction "
                f"({total_friction:.2f} INR) and tax drag ({tax_drag:.2f} INR)"
            )

        return CostBreakdown(
            notional_inr=notional_inr,
            taker_fee_inr=round(taker_fee, 2),
            spread_cost_inr=round(spread_cost, 2),
            slippage_impact_inr=round(slippage_cost, 2),
            tds_inr=round(tds_cost, 2),
            total_friction_inr=round(total_friction, 2),
            friction_bps=round(friction_bps, 1),
            gross_target_pct=round(gross_target_pct, 4),
            tax_drag_inr=round(tax_drag, 2),
            net_expected_profit_inr=round(net_profit, 2),
            is_viable=is_viable,
            rejection_reason=rejection_reason,
        )

    def evaluate_futures_ev(
        self,
        side: str,  # "LONG" | "SHORT"
        entry_price: float,
        target_price: float,
        stop_price: float,
        win_prob: float,
        funding_rate_8h: float,
        expected_hold_h: float = 6.0,
        funding_interval_h: int = 8,
        spread_bps: float = 2.0,
        notional_usd: float = 10000.0,
        adv_20d_usd: float = 50000000.0,
        is_maker: bool = False,
        rt_cost_bps_override: float | None = None,
        hurdle_bps_override: float | None = None,
    ) -> FuturesEVResult:
        """Evaluate SNIPER v2 Institutional EV_net Hurdle for USDT-M Futures.

        EV_net = p*E[win_bps] - (1-p)*E[loss_bps] - [2*fee + slippage + carry]
        """
        if (
            not (
                math.isfinite(entry_price)
                and math.isfinite(target_price)
                and math.isfinite(stop_price)
                and math.isfinite(win_prob)
                and math.isfinite(funding_rate_8h)
                and math.isfinite(expected_hold_h)
                and math.isfinite(spread_bps)
                and math.isfinite(notional_usd)
                and math.isfinite(adv_20d_usd)
            )
            or entry_price <= 0
            or target_price <= 0
            or stop_price <= 0
            or notional_usd <= 0
            or expected_hold_h < 0
            or adv_20d_usd < 0
        ):
            return FuturesEVResult(
                ev_net_bps=0.0,
                hurdle_bps=self.min_ev_hurdle_bps,
                fee_bps=0.0,
                spread_bps=0.0,
                slippage_bps=0.0,
                carry_bps=0.0,
                gross_edge_bps=0.0,
                carry_to_edge_ratio=1.0,
                approved=False,
                rejection_reason="Invalid or non-finite inputs",
            )

        side_upper = side.upper()
        # 1. Gross target and stop distances in bps
        if side_upper == "LONG":
            target_bps = ((target_price - entry_price) / entry_price) * 10000.0
            stop_bps = ((entry_price - stop_price) / entry_price) * 10000.0
        else:
            target_bps = ((entry_price - target_price) / entry_price) * 10000.0
            stop_bps = ((stop_price - entry_price) / entry_price) * 10000.0

        if target_bps <= 0 or stop_bps <= 0:
            return FuturesEVResult(
                ev_net_bps=0.0,
                hurdle_bps=self.min_ev_hurdle_bps,
                fee_bps=0.0,
                spread_bps=0.0,
                slippage_bps=0.0,
                carry_bps=0.0,
                gross_edge_bps=0.0,
                carry_to_edge_ratio=1.0,
                approved=False,
                rejection_reason="Target or stop distance is non-positive",
            )

        p = max(0.01, min(0.99, win_prob))
        gross_edge_bps = p * target_bps - (1.0 - p) * stop_bps

        # 2. Futures Trading Fees (2 legs) & Spread (use tier rt_cost_bps_override when supplied)
        if rt_cost_bps_override is not None and math.isfinite(rt_cost_bps_override) and rt_cost_bps_override >= 0.0:
            roundtrip_fee_bps = float(rt_cost_bps_override)
            effective_spread_bps = 0.0
        else:
            per_leg_fee = self.futures_maker_fee_bps if is_maker else self.futures_taker_fee_bps
            roundtrip_fee_bps = per_leg_fee * 2.0
            effective_spread_bps = max(0.5, spread_bps)

        # 4. Square-root market impact slippage in bps
        adv = max(1000000.0, adv_20d_usd)
        participation = min(1.0, notional_usd / adv)
        slippage_bps = self.impact_coefficient * math.sqrt(participation) * 10000.0

        # 5. Funding carry in bps:
        # Long pays positive funding, short receives positive funding
        interval_h = max(1.0, float(funding_interval_h))
        hold_periods = max(0.125, expected_hold_h / interval_h)
        fr_bps = funding_rate_8h * 10000.0
        if side_upper == "LONG":
            carry_bps = fr_bps * hold_periods  # Long pays if FR > 0
        else:
            carry_bps = -fr_bps * hold_periods  # Short pays if FR < 0

        # Total friction in bps
        total_friction_bps = roundtrip_fee_bps + effective_spread_bps + slippage_bps + carry_bps

        # Net EV in bps
        ev_net_bps = gross_edge_bps - total_friction_bps

        # Carry-to-gross-edge ratio
        carry_to_edge = (abs(carry_bps) / gross_edge_bps) if gross_edge_bps > 0 else 1.0

        approved = True
        reason = ""

        eff_hurdle_bps = (
            float(hurdle_bps_override)
            if (hurdle_bps_override is not None and math.isfinite(hurdle_bps_override) and hurdle_bps_override > 0.0)
            else self.min_ev_hurdle_bps
        )
        # Section 2.6 checks:
        if carry_bps > 0 and carry_to_edge > 0.30:
            approved = False
            reason = f"Funding carry bleed ({carry_bps:.1f} bps) exceeds 30% of gross edge ({gross_edge_bps:.1f} bps)"
        elif ev_net_bps < eff_hurdle_bps:
            approved = False
            reason = f"EV_net ({ev_net_bps:.1f} bps) below hurdle ({eff_hurdle_bps:.1f} bps)"

        return FuturesEVResult(
            ev_net_bps=round(ev_net_bps, 2),
            hurdle_bps=round(eff_hurdle_bps, 2),
            fee_bps=round(roundtrip_fee_bps, 2),
            spread_bps=round(effective_spread_bps, 2),
            slippage_bps=round(slippage_bps, 2),
            carry_bps=round(carry_bps, 2),
            gross_edge_bps=round(gross_edge_bps, 2),
            carry_to_edge_ratio=round(carry_to_edge, 3),
            approved=approved,
            rejection_reason=reason,
        )
