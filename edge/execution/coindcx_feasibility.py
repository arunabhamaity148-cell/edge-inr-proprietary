"""CoinDCX manual-execution feasibility for SIGNAL_ONLY cards.

Binance is the signal reference venue. CoinDCX is the manual execution venue.
This module never places orders and never invents a live CoinDCX price.

Contract specs below were read from the public CoinDCX instrument endpoint on
2026-12-30:
https://api.coindcx.com/exchange/v1/derivatives/futures/data/instrument
Fees are percentages as returned by that endpoint (maker_fee / taker_fee).
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from edge.common.instruments import InstrumentRegistry
from edge.execution.cost_model import extract_base_coin

# Snapshot date for the static contract table. Live prices are never taken from this table.
COINDCX_SPEC_SNAPSHOT_UTC = "2026-12-30"
COINDCX_SPEC_SOURCE = (
    "https://api.coindcx.com/exchange/v1/derivatives/futures/data/instrument"
)

# pair -> (price_increment, quantity_increment, min_quantity, min_notional_usdt, maker_fee_pct, taker_fee_pct, funding_h)
_COINDCX_USDT_SPECS: dict[str, tuple[float, float, float, float, float, float, int]] = {
    "BTC": (0.1, 0.001, 0.001, 60.0, 0.0236, 0.059, 8),
    "ETH": (0.01, 0.001, 0.001, 24.0, 0.0236, 0.059, 8),
    "SOL": (0.01, 0.01, 0.01, 6.0, 0.0236, 0.059, 8),
    "XRP": (0.0001, 0.1, 0.1, 6.0, 0.0236, 0.059, 8),
    "DOGE": (0.00001, 1.0, 1.0, 6.0, 0.0236, 0.059, 8),
    "LINK": (0.001, 0.01, 0.01, 24.0, 0.0236, 0.059, 8),
    "ADA": (0.0001, 1.0, 1.0, 6.0, 0.0236, 0.059, 8),
    "XAU": (0.01, 0.001, 0.001, 6.0, 0.0118, 0.0118, 4),
    "BNB": (0.01, 0.01, 0.01, 6.0, 0.0236, 0.059, 8),
    "UNI": (0.001, 1.0, 1.0, 6.0, 0.0236, 0.059, 8),
    "AAVE": (0.01, 0.1, 0.1, 6.0, 0.0236, 0.059, 8),
    "LTC": (0.01, 0.001, 0.001, 24.0, 0.0236, 0.059, 8),
    "BCH": (0.01, 0.001, 0.001, 24.0, 0.0236, 0.059, 8),
    "AVAX": (0.001, 1.0, 1.0, 6.0, 0.0236, 0.059, 8),
    "NEAR": (0.001, 1.0, 1.0, 6.0, 0.0236, 0.059, 8),
}


@dataclass(frozen=True)
class CoinDCXFeasibility:
    mapped: bool
    instrument: str
    binance_ref_px: float
    coindcx_px: float | None
    coindcx_price_status: str
    divergence_bps: float | None
    entry_lo: float
    entry_hi: float
    max_chase_px: float
    sl: float
    tp1: float
    tp2: float
    maker_fee_bps: float | None
    taker_fee_bps: float | None
    round_trip_taker_bps: float | None
    model_slippage_bps: float | None
    net_rr_tp1: float | None
    tick_size: float | None
    qty_step: float | None
    min_qty: float | None
    min_notional: float | None
    skip_reasons: tuple[str, ...]
    notes: tuple[str, ...]


def coindcx_instrument_id(pair: str) -> str | None:
    """Return CoinDCX USDT-M instrument id (B-BTC_USDT) or None if unmapped."""
    base = extract_base_coin(pair)
    if not base or base not in _COINDCX_USDT_SPECS:
        return None
    inst = InstrumentRegistry.resolve(f"B-{base}_USDT", venue="coindcx")
    if inst is None:
        return f"B-{base}_USDT"
    return inst.raw_symbol


def _pct_to_bps(pct: float) -> float:
    return float(pct) * 100.0


def evaluate_coindcx_feasibility(
    *,
    pair: str,
    direction: str,
    entry_lo: float,
    entry_hi: float,
    sl: float,
    tp1: float,
    tp2: float,
    max_chase_px: float,
    binance_ref_px: float,
    coindcx_px: float | None,
    ttl_s: int,
    model_slippage_bps: float | None = None,
) -> CoinDCXFeasibility:
    """Build a feasibility snapshot. Missing CoinDCX price stays explicitly unverified."""
    base = extract_base_coin(pair)
    spec = _COINDCX_USDT_SPECS.get(base)
    instrument = coindcx_instrument_id(pair) or "UNMAPPED"
    skip: list[str] = []
    notes: list[str] = [
        f"CoinDCX contract snapshot {COINDCX_SPEC_SNAPSHOT_UTC}; re-check before size changes.",
        "Execution remains manual. This card does not place orders.",
        "INR conversion uses the configured USDT/INR fallback unless a live USDTINR tick is present.",
    ]

    if spec is None:
        skip.append("NO_COINDCX_USDT_MAPPING")
        return CoinDCXFeasibility(
            mapped=False,
            instrument=instrument,
            binance_ref_px=binance_ref_px,
            coindcx_px=None,
            coindcx_price_status="UNMAPPED",
            divergence_bps=None,
            entry_lo=entry_lo,
            entry_hi=entry_hi,
            max_chase_px=max_chase_px,
            sl=sl,
            tp1=tp1,
            tp2=tp2,
            maker_fee_bps=None,
            taker_fee_bps=None,
            round_trip_taker_bps=None,
            model_slippage_bps=model_slippage_bps,
            net_rr_tp1=None,
            tick_size=None,
            qty_step=None,
            min_qty=None,
            min_notional=None,
            skip_reasons=tuple(skip),
            notes=tuple(notes),
        )

    tick, step, min_qty, min_notional, maker_pct, taker_pct, _fund_h = spec
    maker_bps = _pct_to_bps(maker_pct)
    taker_bps = _pct_to_bps(taker_pct)
    rt_taker = 2.0 * taker_bps

    px_ok = coindcx_px is not None and math.isfinite(coindcx_px) and coindcx_px > 0.0
    status = "LIVE" if px_ok else "UNVERIFIED"
    divergence = None
    if px_ok and binance_ref_px > 0.0:
        divergence = ((float(coindcx_px) - binance_ref_px) / binance_ref_px) * 10000.0
        if abs(divergence) > 25.0:
            skip.append(f"DIVERGENCE_{divergence:.1f}BPS_GT_25")
    else:
        skip.append("COINDCX_PRICE_UNVERIFIED")
        notes.append("CoinDCX live price was not available. Do not treat the Binance price as the CoinDCX fill price.")

    is_long = direction.upper() == "LONG"
    ref = float(coindcx_px) if px_ok else float(binance_ref_px)
    if ref > 0.0 and max_chase_px > 0.0:
        if is_long and ref > max_chase_px:
            skip.append("PRICE_ABOVE_MAX_CHASE")
        if (not is_long) and ref < max_chase_px:
            skip.append("PRICE_BELOW_MAX_CHASE")

    risk = abs(((entry_lo + entry_hi) / 2.0) - sl)
    reward = abs(tp1 - ((entry_lo + entry_hi) / 2.0))
    net_rr = None
    if risk > 0.0 and ref > 0.0:
        cost_px = ref * ((rt_taker + float(model_slippage_bps or 0.0)) / 10000.0)
        net_rr = max(0.0, reward - cost_px) / risk

    if ttl_s <= 0:
        skip.append("TTL_MISSING")

    return CoinDCXFeasibility(
        mapped=True,
        instrument=instrument,
        binance_ref_px=float(binance_ref_px),
        coindcx_px=float(coindcx_px) if px_ok else None,
        coindcx_price_status=status,
        divergence_bps=None if divergence is None else round(divergence, 2),
        entry_lo=entry_lo,
        entry_hi=entry_hi,
        max_chase_px=max_chase_px,
        sl=sl,
        tp1=tp1,
        tp2=tp2,
        maker_fee_bps=round(maker_bps, 2),
        taker_fee_bps=round(taker_bps, 2),
        round_trip_taker_bps=round(rt_taker, 2),
        model_slippage_bps=model_slippage_bps,
        net_rr_tp1=None if net_rr is None else round(net_rr, 2),
        tick_size=tick,
        qty_step=step,
        min_qty=min_qty,
        min_notional=min_notional,
        skip_reasons=tuple(skip),
        notes=tuple(notes),
    )


def format_feasibility_block(feas: CoinDCXFeasibility) -> str:
    """HTML fragment for the Telegram card. Never claims an unverified CoinDCX price is live."""
    cdx_px = (
        f"{feas.coindcx_px:.6g}"
        if feas.coindcx_px is not None
        else "UNVERIFIED — no fresh CoinDCX tick"
    )
    div = "n/a" if feas.divergence_bps is None else f"{feas.divergence_bps:+.1f} bps"
    fees = (
        "n/a"
        if feas.taker_fee_bps is None
        else f"maker {feas.maker_fee_bps:.2f} / taker {feas.taker_fee_bps:.2f} bps (RT taker {feas.round_trip_taker_bps:.2f})"
    )
    slip = "model n/a" if feas.model_slippage_bps is None else f"{feas.model_slippage_bps:.1f} bps model"
    rr = "n/a" if feas.net_rr_tp1 is None else f"{feas.net_rr_tp1:.2f}R after taker+model slip"
    skip = ", ".join(feas.skip_reasons) if feas.skip_reasons else "none"
    spec = (
        "n/a"
        if feas.tick_size is None
        else f"tick {feas.tick_size:g} · step {feas.qty_step:g} · min qty {feas.min_qty:g} · min notional {feas.min_notional:g} USDT"
    )
    return (
        "🏦 <b>CoinDCX manual execution</b>\n"
        f"• Instrument: <code>{feas.instrument}</code>\n"
        f"• Binance ref: <code>{feas.binance_ref_px:.6g}</code>\n"
        f"• CoinDCX price: <code>{cdx_px}</code> ({feas.coindcx_price_status})\n"
        f"• Divergence: <code>{div}</code>\n"
        f"• Specs: <code>{spec}</code>\n"
        f"• Fees: <code>{fees}</code>\n"
        f"• Slippage: <code>{slip}</code>\n"
        f"• Net TP1 R:R: <code>{rr}</code>\n"
        f"• Skip if: <code>{skip}</code>\n"
        + (
            "• <b>SKIP THIS TRADE:</b> CoinDCX execution is not verified.\n"
            if feas.skip_reasons
            else "• CoinDCX checks passed on the data available to this card.\n"
        )
    )
