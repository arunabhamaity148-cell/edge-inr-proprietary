"""4-Cluster Portfolio Concurrency, Signed G17 & O(1) EWMA BTC-Beta Risk Caps (v1.1).

Pure Python (`__slots__`, `math`, zero `pandas`/`numpy` runtime bloat).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

CLUSTER_MAP: dict[str, str] = {
    "BTC": "C1_MAJORS",
    "ETH": "C1_MAJORS",
    "BNB": "C1_MAJORS",
    "LTC": "C1_MAJORS",
    "BCH": "C1_MAJORS",
    "SOL": "C2_HIGHBETA",
    "XRP": "C2_HIGHBETA",
    "DOGE": "C2_HIGHBETA",
    "ADA": "C2_HIGHBETA",
    "AVAX": "C2_HIGHBETA",
    "NEAR": "C2_HIGHBETA",
    "LINK": "C3_DEFI",
    "UNI": "C3_DEFI",
    "AAVE": "C3_DEFI",
    "XAU": "C4_GOLD",
}

# Cluster (Net Cap, Gross Cap) limits from v1.1 Section 3.2
CLUSTER_LIMITS_PCT: dict[str, tuple[float, float]] = {
    "C1_MAJORS": (0.0180, 0.0225),
    "C2_HIGHBETA": (0.0150, 0.0200),
    "C3_DEFI": (0.0125, 0.0175),
    "C4_GOLD": (0.0125, 0.0125),
}

DEFAULT_BTC_BETA: dict[str, float] = {
    "BTC": 1.00,
    "ETH": 1.10,
    "BNB": 0.95,
    "SOL": 1.35,
    "XRP": 1.15,
    "DOGE": 1.30,
    "ADA": 1.25,
    "AVAX": 1.35,
    "NEAR": 1.35,
    "LINK": 1.20,
    "UNI": 1.25,
    "AAVE": 1.25,
    "LTC": 1.05,
    "BCH": 1.05,
    "XAU": 0.0,
}


def extract_base_symbol(symbol_or_pair: str) -> str:
    """Resolve canonical base asset (e.g. 'BTC', 'XAU', 'AAVE') from any pair format."""
    s = (symbol_or_pair or "").upper().strip()
    if s.startswith(("B-", "B_")):
        s = s[2:]
    if ":" in s:
        s = s.split(":", 1)[0]
    for sep in ("/", "-", "_"):
        if sep in s:
            s = s.split(sep, 1)[0]
    for quote in ("USDT", "INR", "USD"):
        if s.endswith(quote) and len(s) > len(quote):
            s = s[: -len(quote)]
            break
    return s


def get_cluster_id(symbol_or_pair: str) -> str:
    """Return 4-cluster ID (C1_MAJORS, C2_HIGHBETA, C3_DEFI, C4_GOLD)."""
    base = extract_base_symbol(symbol_or_pair)
    return CLUSTER_MAP.get(base, "C2_HIGHBETA")


@dataclass(frozen=True)
class OpenPositionRisk:
    """Lightweight open-position snapshot for portfolio cluster & BTC-beta caps."""

    pair: str
    direction: str  # "LONG" | "SHORT"
    risk_pct: float


@dataclass(frozen=True)
class SignedG17Result:
    """Result of v1.1 Signed G17 Portfolio Risk & BTC-Beta evaluation."""

    violations: list[tuple[str, str]]
    m_g17: float
    gross_risk_pct: float
    projected_net_btc_beta_pct: float
    cluster_id: str
    cluster_net_pct: float
    cluster_gross_pct: float


class EWMABetaTracker:
    """O(1) per-pair 1h log-return EWMA BTC-beta estimator (HL=72h, lambda=0.99042)."""

    __slots__ = ("_alpha", "_btc_var", "_cov", "_last_btc_px", "_last_px")

    DEFAULT_LAMBDA: float = 0.99042

    def __init__(self, span: int | None = None, lam: float = DEFAULT_LAMBDA) -> None:
        if span is not None:
            self._alpha = 2.0 / (max(5, span) + 1.0)
        else:
            lam_safe = max(0.5, min(0.9999, float(lam)))
            self._alpha = 1.0 - lam_safe
        self._last_btc_px: float = 0.0
        self._btc_var: float = 1e-6
        self._last_px: dict[str, float] = {}
        self._cov: dict[str, float] = {}

    def update(self, symbol_or_pair: str, price: float, btc_price: float | None = None) -> float:
        """Update 1h log-return EWMA covariance/variance in O(1) and return shrunk bounded beta."""
        base = extract_base_symbol(symbol_or_pair)
        if base == "BTC":
            if price > 0.0 and math.isfinite(price):
                if self._last_btc_px > 0.0:
                    ret_b = math.log(price / self._last_btc_px)
                    self._btc_var = max(
                        1e-10,
                        (1.0 - self._alpha) * self._btc_var + self._alpha * ret_b * ret_b,
                    )
                self._last_btc_px = price
            return 1.0

        if not (math.isfinite(price) and price > 0.0):
            return self.get_beta(base)

        if btc_price is not None and math.isfinite(btc_price) and btc_price > 0.0:
            if self._last_btc_px > 0.0:
                ret_b = math.log(btc_price / self._last_btc_px)
                self._btc_var = max(
                    1e-10,
                    (1.0 - self._alpha) * self._btc_var + self._alpha * ret_b * ret_b,
                )
            else:
                ret_b = 0.0
            self._last_btc_px = btc_price
        else:
            ret_b = 0.0

        prev = self._last_px.get(base, 0.0)
        self._last_px[base] = price
        if prev > 0.0 and ret_b != 0.0:
            ret_i = math.log(price / prev)
            prior = 0.0 if base == "XAU" else 1.0
            prev_cov = self._cov.get(base, prior * self._btc_var)
            self._cov[base] = (1.0 - self._alpha) * prev_cov + self._alpha * ret_i * ret_b

        return self.get_beta(base)

    def get_beta(self, symbol_or_pair: str) -> float:
        """Return shrunk EWMA beta (0.5*beta_hat + 0.5*prior) clipped to [-0.50, 2.20]."""
        base = extract_base_symbol(symbol_or_pair)
        if base == "BTC":
            return 1.0
        prior = 0.0 if base == "XAU" else 1.0
        if base in self._cov and self._btc_var > 1e-10:
            raw_est = self._cov[base] / self._btc_var
            if math.isfinite(raw_est):
                shrunk = 0.5 * raw_est + 0.5 * prior
                return max(-0.50, min(2.20, round(shrunk, 4)))
        if base == "XAU":
            return 0.0
        return max(-0.50, min(2.20, DEFAULT_BTC_BETA.get(base, 1.0)))


def evaluate_signed_g17(
    *,
    cand_pair: str,
    cand_dir: str,
    cand_risk_pct: float,
    open_positions: Sequence[OpenPositionRisk],
    beta_tracker: EWMABetaTracker | None = None,
    max_total_positions: int = 5,
    max_gross_risk_pct: float = 0.0350,
    max_net_btc_beta_risk_pct: float = 0.0225,
    btc_beta_taper_start_pct: float = 0.0160,
    cluster_limits: dict[str, tuple[float, float]] | None = None,
) -> SignedG17Result:
    """Evaluate v1.1 Signed G17 portfolio limits (max 5 slots, 1/sym, 3.50% gross, 2.25% net BTC-beta, 4 clusters)."""
    violations: list[tuple[str, str]] = []
    cand_dir_u = cand_dir.upper()
    cand_base = extract_base_symbol(cand_pair)
    cand_cluster = get_cluster_id(cand_pair)
    cand_sign = 1.0 if cand_dir_u == "LONG" else -1.0
    eff_cand_risk = max(0.0, cand_risk_pct) if math.isfinite(cand_risk_pct) else 0.0

    if len(open_positions) >= max_total_positions:
        violations.append(
            ("G08_MAX_POSITIONS_REACHED", f"G08_MAX_{max_total_positions}_CONCURRENT_POSITIONS_{len(open_positions)}")
        )

    same_symbol_open = False
    gross_risk = eff_cand_risk
    current_net_beta = 0.0
    cluster_net_signed = cand_sign * eff_cand_risk
    cluster_gross = eff_cand_risk

    for pos in open_positions:
        p_base = extract_base_symbol(pos.pair)
        if p_base == cand_base:
            same_symbol_open = True
        p_cluster = get_cluster_id(pos.pair)
        p_dir_u = pos.direction.upper()
        p_sign = 1.0 if p_dir_u == "LONG" else -1.0
        p_risk = max(0.0, pos.risk_pct) if math.isfinite(pos.risk_pct) else 0.0
        gross_risk += p_risk

        p_beta = beta_tracker.get_beta(pos.pair) if beta_tracker else DEFAULT_BTC_BETA.get(p_base, 1.0)
        current_net_beta += p_sign * p_risk * p_beta

        if p_cluster == cand_cluster:
            cluster_net_signed += p_sign * p_risk
            cluster_gross += p_risk

    if same_symbol_open:
        violations.append(
            ("G17_MAX_1_PER_SYMBOL", f"G17_MAX_1_POSITION_PER_SYMBOL_{cand_base}")
        )

    if gross_risk > max_gross_risk_pct + 1e-9:
        violations.append(
            (
                "G17_GROSS_RISK_CAP_EXCEEDED",
                f"G17_GROSS_RISK_{gross_risk*100:.2f}PCT_GT_{max_gross_risk_pct*100:.2f}PCT",
            )
        )

    c_net_cap, c_gross_cap = (cluster_limits or CLUSTER_LIMITS_PCT).get(cand_cluster, (0.0150, 0.0200))
    cluster_net_abs = abs(cluster_net_signed)
    if cluster_net_abs > c_net_cap + 1e-9:
        violations.append(
            (
                "G17_CLUSTER_NET_CAP_EXCEEDED",
                f"G17_{cand_cluster}_NET_{cluster_net_abs*100:.2f}PCT_GT_{c_net_cap*100:.2f}PCT",
            )
        )
    if cluster_gross > c_gross_cap + 1e-9:
        violations.append(
            (
                "G17_CLUSTER_GROSS_CAP_EXCEEDED",
                f"G17_{cand_cluster}_GROSS_{cluster_gross*100:.2f}PCT_GT_{c_gross_cap*100:.2f}PCT",
            )
        )

    cand_beta = beta_tracker.get_beta(cand_pair) if beta_tracker else DEFAULT_BTC_BETA.get(cand_base, 1.0)
    proj_net_beta = current_net_beta + (cand_sign * eff_cand_risk * cand_beta)
    abs_proj_beta = abs(proj_net_beta)
    abs_curr_beta = abs(current_net_beta)

    m_g17 = 1.0
    if abs_proj_beta > max_net_btc_beta_risk_pct + 1e-9:
        m_g17 = 0.0
        violations.append(
            (
                "G17_NET_BTC_BETA_CAP",
                f"G17_NET_BTC_BETA_RISK_{abs_proj_beta*100:.2f}PCT_GT_{max_net_btc_beta_risk_pct*100:.2f}PCT",
            )
        )
    elif abs_proj_beta > btc_beta_taper_start_pct and abs_proj_beta > abs_curr_beta:
        denom = max(1e-9, max_net_btc_beta_risk_pct - btc_beta_taper_start_pct)
        m_g17 = max(0.0, min(1.0, (max_net_btc_beta_risk_pct - abs_proj_beta) / denom))

    if violations:
        m_g17 = 0.0

    return SignedG17Result(
        violations=violations,
        m_g17=round(m_g17, 4),
        gross_risk_pct=round(gross_risk, 6),
        projected_net_btc_beta_pct=round(abs_proj_beta, 6),
        cluster_id=cand_cluster,
        cluster_net_pct=round(cluster_net_abs, 6),
        cluster_gross_pct=round(cluster_gross, 6),
    )


def evaluate_portfolio_caps(
    *,
    cand_pair: str,
    cand_dir: str,
    cand_risk_pct: float,
    open_positions: Sequence[OpenPositionRisk],
    beta_tracker: EWMABetaTracker | None = None,
    base_risk_pct: float = 0.005,
    max_total_positions: int = 5,
    max_cluster_positions: int = 2,
    max_c2_same_dir: int = 1,
    max_same_dir_crypto: int = 3,
    max_net_btc_beta_mult: float = 2.5,
    max_gross_risk_pct: float = 0.0350,
    max_net_btc_beta_risk_pct: float = 0.0225,
    btc_beta_taper_start_pct: float = 0.0160,
) -> list[tuple[str, str]]:
    """Evaluate signed G17 4-cluster limits & Net BTC-beta cap; return list of violations."""
    res = evaluate_signed_g17(
        cand_pair=cand_pair,
        cand_dir=cand_dir,
        cand_risk_pct=cand_risk_pct,
        open_positions=open_positions,
        beta_tracker=beta_tracker,
        max_total_positions=max_total_positions,
        max_gross_risk_pct=max_gross_risk_pct,
        max_net_btc_beta_risk_pct=max_net_btc_beta_risk_pct,
        btc_beta_taper_start_pct=btc_beta_taper_start_pct,
    )
    return res.violations
