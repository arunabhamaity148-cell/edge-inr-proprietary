"""EDGE | INR Quant v1.4.0 — Zero-GC Microstructure Alpha Kernel (Claude + Neon)."""

from __future__ import annotations

import math

EPS = 1e-9


class WelfordRolling:
    """O(1) memory, O(1) CPU exponentially weighted Z-score (zero history scan)."""

    __slots__ = ("alpha", "mean", "var", "n")

    def __init__(self, halflife_steps: float) -> None:
        self.alpha = 1.0 - math.exp(-math.log(2.0) / max(halflife_steps, 1.0))
        self.mean = 0.0
        self.var = 1.0
        self.n = 0

    def update(self, x: float) -> float:
        if self.n == 0:
            self.mean, self.var, self.n = x, 1e-6, 1
            return 0.0
        diff = x - self.mean
        incr = self.alpha * diff
        self.mean += incr
        self.var = (1.0 - self.alpha) * (self.var + diff * incr)
        self.n += 1
        return diff / (math.sqrt(max(self.var, 1e-12)) + EPS)


def compute_vra_icr(
    o: float, h: float, l: float, c: float,
    vol: float, qv: float, ema20_vol: float,
    atr15: float, ema20_illiq: float, prev_c: float, side: int,
) -> tuple[float, float]:
    """Neon VRA + Impact Collapse Ratio (ICR). side=+1 bottom-long, -1 top-short."""
    rvol = vol / (ema20_vol + EPS)
    if rvol < 1.8:
        return 0.0, 0.0
    body_atr = abs(c - o) / (atr15 + EPS)
    bar_rng = max(h - l, EPS)
    wick_dom = ((min(o, c) - l) / bar_rng) if side == 1 else ((h - max(o, c)) / bar_rng)
    vra = (rvol / max(body_atr, 0.15)) * wick_dom
    cur_illiq = (abs(math.log(max(c, EPS) / max(prev_c, EPS))) + 1e-5) / (qv + EPS)
    icr = ema20_illiq / (cur_illiq + EPS)
    return vra, icr


def compute_pai(
    o: float, h: float, l: float, c: float,
    v_norm: float, atr5: float, dn: float, side: int,
) -> tuple[float, bool]:
    """Claude Passive Absorption Index (PAI) + absorbed flag."""
    vz = min(max(v_norm, 0.0), 4.0)
    rng = max((h - l) / (atr5 + EPS), 0.5)
    bar_rng = max(h - l, EPS)
    body = abs(c - o) / bar_rng
    cl = ((c - l) / bar_rng) if side == 1 else ((h - c) / bar_rng)
    pai = vz * (1.0 - body) * cl / rng
    absorbed = ((dn <= -0.12) and (cl >= 0.55)) if side == 1 else ((dn >= 0.12) and (cl >= 0.55))
    return pai, absorbed


def compute_oifs(
    doi_5m_pct: float, z_doi_5m: float, c_now: float, c_1m_ago: float,
    max_1m_abs_5m: float, atr15: float, oi_thresh_pct: float, side: int,
) -> float:
    """Neon OI Flush + Price Stall (OIFS): separates cascade end from falling knives."""
    if doi_5m_pct > -oi_thresh_pct:
        return 0.0
    adverse_vel = max(0.0, -side * (c_now - c_1m_ago))
    denom = max(max_1m_abs_5m, 0.15 * atr15, EPS)
    stall = max(0.0, min(1.0, 1.0 - (adverse_vel / denom)))
    return max(0.0, -z_doi_5m) * stall


def compute_chase_index(
    ext_atr: float, vwap_stretch_atr: float, rc_adr: float,
    age_5m_bars: float, is_xau: bool = False,
) -> float:
    """Claude Chase Index (CI): <0.40 ok, 0.40-0.70 limit-only, >=0.70 veto."""
    scale = 0.85 if is_xau else 1.0
    c01 = lambda x: 0.0 if x < 0.0 else (1.0 if x > 1.0 else x)
    return (
        0.35 * c01(ext_atr / (0.8 * scale))
        + 0.25 * c01(abs(vwap_stretch_atr) / (2.5 * scale))
        + 0.25 * c01(rc_adr / (0.8 * scale))
        + 0.15 * c01(age_5m_bars / 6.0)
    )


def compute_anti_chase_and_limit(
    side: int, c: float, vwap: float, vwap_std: float, sess_open: float,
    adr14: float, atr15: float, origin_px: float, range_edge: float,
    fvg_mid: float, fvg_distal: float, disp_50: float,
    best_bid: float, best_ask: float, tick: float, min_sl_bps: float,
    is_xau: bool,
) -> dict[str, float | bool | int]:
    """Neon Anti-Chase Veto + Headroom Score + Post-Only Sniper Limit Zone."""
    z_vwap = side * (c - vwap) / max(vwap_std, 0.5 * atr15, EPS)
    e_atr = max(0.0, side * (c - origin_px)) / (atr15 + EPS)
    e_open = max(0.0, side * (c - sess_open)) / (adr14 + EPS)
    z_lim = 1.85 if is_xau else 2.20
    atr_lim = 1.15 if is_xau else 1.35
    veto_chase = (z_vwap > z_lim) or (e_atr > atr_lim) or (e_open > 0.65)
    headroom = 100.0 * max(
        0.0,
        min(1.0, 1.0 - max(z_vwap / (z_lim + 0.4), e_atr / (atr_lim + 0.25), e_open / 0.75)),
    )
    if fvg_mid > 0.0 and abs(range_edge - fvg_mid) <= 0.45 * atr15:
        raw_px = 0.5 * (range_edge + fvg_mid)
    elif fvg_mid > 0.0:
        raw_px = max(range_edge, fvg_mid) if side == 1 else min(range_edge, fvg_mid)
    else:
        raw_px = disp_50
    front = 0.05 * atr15
    if side == 1:
        limit_px = min(raw_px + front, best_bid - tick) if best_bid > 0 else raw_px + front
        sl_struct = min(
            range_edge - 0.55 * atr15,
            (fvg_distal - 0.25 * atr15) if fvg_distal > 0 else 1e18,
        )
        sl_px = min(sl_struct, limit_px * (1.0 - min_sl_bps * 1e-4))
        cancel_px = limit_px + 1.20 * atr15
    else:
        limit_px = max(raw_px - front, best_ask + tick) if best_ask > 0 else raw_px - front
        sl_struct = max(
            range_edge + 0.55 * atr15,
            (fvg_distal + 0.25 * atr15) if fvg_distal > 0 else 0.0,
        )
        sl_px = max(sl_struct, limit_px * (1.0 + min_sl_bps * 1e-4))
        cancel_px = limit_px - 1.20 * atr15
    r_tick = (lambda x: round(x / tick) * tick) if tick > 0 else (lambda x: x)
    return {
        "veto_chase": veto_chase,
        "headroom_score": headroom,
        "limit_entry": r_tick(limit_px),
        "stop_loss": r_tick(sl_px),
        "runaway_cancel": r_tick(cancel_px),
        "ttl_minutes": 60 if is_xau else 30,
    }


def compute_cts(
    z_oi_1h: float, z_fund: float, z_basis: float, ret_1h_atr: float,
) -> tuple[float, float]:
    """Neon 8-Regime Composite Crowding Trap Score -> (CTS_long, CTS_short)."""
    c4 = lambda v: 0.0 if v < 0.0 else (4.0 if v > 4.0 else v)
    cts_l_raw = 0.35 * c4(z_oi_1h) + 0.35 * c4(z_fund) + 0.30 * c4(z_basis)
    stall_l = 1.0 + 0.35 * max(0.0, min(1.0, 1.0 - max(ret_1h_atr, 0.0) / 2.0))
    cts_s_raw = 0.35 * c4(z_oi_1h) + 0.35 * c4(-z_fund) + 0.30 * c4(-z_basis)
    stall_s = 1.0 + 0.35 * max(0.0, min(1.0, 1.0 - max(-ret_1h_atr, 0.0) / 2.0))
    return cts_l_raw * stall_l, cts_s_raw * stall_s


def compute_smt_struct(
    delta_alt: float, delta_btc: float, delta_eth: float,
) -> float:
    """Neon Dual-Anchor Quantitative SMT Score (0-100) for Altcoin sweeps."""
    if delta_alt <= 0.05:
        return 0.0
    c01 = lambda x: 0.0 if x < 0.0 else (1.0 if x > 1.0 else x)
    return 50.0 * c01(delta_btc / 0.35) + 50.0 * c01(delta_eth / 0.35)
