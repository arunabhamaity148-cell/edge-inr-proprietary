"""S9-INR-FLOW: filter and margin shield only. Not a signal generator.

Directional use is UNPROVEN. Thresholds are UNCALIBRATED.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

# UNCALIBRATED
PREM_ROC_FOMO = 1.5
PREM_ROC_CAPITULATION = -1.5
BTC_RSI_FOMO = 70.0
CONV_GAP_ALERT = 8.0
LONG_HURDLE_MULT = 1.20


@dataclass(frozen=True)
class InrFlowSnapshot:
    usdt_inr_mid: float
    usd_inr_fx: float
    conv_price: float
    usdt_prem_pct: float
    prem_roc_24h: float
    conv_gap_pct: float
    ts_ms: int
    stale: bool = False


def compute_metrics(usdt_inr_mid: float, usd_inr_fx: float, conv_price: float, prem_24h_ago: float | None) -> tuple[float, float, float] | None:
    if min(usdt_inr_mid, usd_inr_fx, conv_price) <= 0.0:
        return None
    if not all(math.isfinite(v) for v in (usdt_inr_mid, usd_inr_fx, conv_price)):
        return None
    prem = (usdt_inr_mid / usd_inr_fx - 1.0) * 100.0
    gap = (conv_price / usdt_inr_mid - 1.0) * 100.0
    roc = 0.0 if prem_24h_ago is None else prem - prem_24h_ago
    return prem, roc, gap


def shield_alert(prev_conv: float | None, conv_price: float, conv_gap_pct: float) -> bool:
    if conv_gap_pct > CONV_GAP_ALERT:
        return True
    if prev_conv is not None and prev_conv > 0.0 and abs(conv_price - prev_conv) >= 0.5:
        return True
    return False


def long_hurdle_multiplier(snap: InrFlowSnapshot | None, btc_rsi_4h: float | None) -> float:
    """Return 1.20 when the FOMO filter is active, else 1.0. Missing data does not invent a boost."""
    if snap is None or snap.stale or btc_rsi_4h is None or not math.isfinite(btc_rsi_4h):
        return 1.0
    if snap.prem_roc_24h >= PREM_ROC_FOMO and btc_rsi_4h > BTC_RSI_FOMO:
        return LONG_HURDLE_MULT
    return 1.0


def capitulation_tag(snap: InrFlowSnapshot | None, btc_flush: bool) -> bool:
    if snap is None or snap.stale:
        return False
    return snap.prem_roc_24h <= PREM_ROC_CAPITULATION and btc_flush
