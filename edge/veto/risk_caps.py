"""6-Cluster Portfolio Concurrency & O(1) EWMA BTC-Beta Risk Caps (Phase 2).

Pure Python (`__slots__`, `math`, zero `pandas`/`numpy` runtime bloat).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

CLUSTER_MAP: dict[str, str] = {
    "BTC": "C1",
    "ETH": "C1",
    "BNB": "C1",
    "SOL": "C2",
    "XRP": "C2",
    "DOGE": "C2",
    "ADA": "C2",
    "AVAX": "C3",
    "NEAR": "C3",
    "LINK": "C4",
    "UNI": "C4",
    "AAVE": "C4",
    "LTC": "C5",
    "BCH": "C5",
    "XAU": "C6",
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
    "XAU": 0.02,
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
    """Return cluster C1..C6 for a symbol (fallback 'C2' for unmapped altcoins)."""
    base = extract_base_symbol(symbol_or_pair)
    return CLUSTER_MAP.get(base, "C2")


@dataclass(frozen=True)
class OpenPositionRisk:
    """Lightweight open-position snapshot for portfolio cluster & BTC-beta caps."""

    pair: str
    direction: str  # "LONG" | "SHORT"
    risk_pct: float


class EWMABetaTracker:
    """O(1) per-pair EWMA BTC-beta estimator."""

    __slots__ = ("_alpha", "_btc_var", "_cov", "_last_btc_px", "_last_px")

    def __init__(self, span: int = 60) -> None:
        self._alpha: float = 2.0 / (max(5, span) + 1.0)
        self._last_btc_px: float = 0.0
        self._btc_var: float = 1e-6
        self._last_px: dict[str, float] = {}
        self._cov: dict[str, float] = {}

    def update(self, symbol_or_pair: str, price: float, btc_price: float | None = None) -> float:
        """Update EWMA covariance/variance in O(1) and return bounded beta."""
        base = extract_base_symbol(symbol_or_pair)
        if base == "BTC":
            if price > 0.0 and math.isfinite(price):
                if self._last_btc_px > 0.0:
                    ret_b = (price - self._last_btc_px) / self._last_btc_px
                    self._btc_var = max(
                        1e-8,
                        (1.0 - self._alpha) * self._btc_var + self._alpha * ret_b * ret_b,
                    )
                self._last_btc_px = price
            return 1.0

        if not (math.isfinite(price) and price > 0.0):
            return self.get_beta(base)

        if btc_price is not None and math.isfinite(btc_price) and btc_price > 0.0:
            if self._last_btc_px > 0.0:
                ret_b = (btc_price - self._last_btc_px) / self._last_btc_px
                self._btc_var = max(
                    1e-8,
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
            ret_i = (price - prev) / prev
            prev_cov = self._cov.get(base, DEFAULT_BTC_BETA.get(base, 1.0) * self._btc_var)
            self._cov[base] = (1.0 - self._alpha) * prev_cov + self._alpha * ret_i * ret_b

        return self.get_beta(base)

    def get_beta(self, symbol_or_pair: str) -> float:
        """Return latest EWMA beta or calibrated domain prior."""
        base = extract_base_symbol(symbol_or_pair)
        if base == "BTC":
            return 1.0
        if base == "XAU":
            return DEFAULT_BTC_BETA["XAU"]
        if base in self._cov and self._btc_var > 1e-8:
            est = self._cov[base] / self._btc_var
            if math.isfinite(est):
                return max(0.0, min(3.0, round(est, 4)))
        return DEFAULT_BTC_BETA.get(base, 1.15)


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
) -> list[tuple[str, str]]:
    """Evaluate 6-cluster concurrency limits and Net Directional BTC-Beta Cap.

    Returns list of `(rule_id, reason)` violations (empty list if all caps pass).
    """
    violations: list[tuple[str, str]] = []
    cand_dir_u = cand_dir.upper()
    cand_cluster = get_cluster_id(cand_pair)

    if len(open_positions) >= max_total_positions:
        violations.append(
            ("G08_MAX_POSITIONS_REACHED", f"G08_MAX_{max_total_positions}_CONCURRENT_POSITIONS_{len(open_positions)}")
        )

    cluster_count = 0
    c2_same_dir_count = 0
    same_dir_crypto_count = 0
    net_beta_risk = 0.0

    for pos in open_positions:
        p_cluster = get_cluster_id(pos.pair)
        p_dir_u = pos.direction.upper()
        p_sign = 1.0 if p_dir_u == "LONG" else -1.0
        p_beta = beta_tracker.get_beta(pos.pair) if beta_tracker else DEFAULT_BTC_BETA.get(extract_base_symbol(pos.pair), 1.15)
        net_beta_risk += p_sign * max(0.0, pos.risk_pct) * p_beta

        if p_cluster == cand_cluster:
            cluster_count += 1
            if p_cluster == "C2" and p_dir_u == cand_dir_u:
                c2_same_dir_count += 1

        if p_cluster != "C6" and p_dir_u == cand_dir_u:
            same_dir_crypto_count += 1

    if cluster_count >= max_cluster_positions:
        violations.append(
            ("G17_CLUSTER_CONCURRENCY_CAP", f"G17_CLUSTER_{cand_cluster}_CAP_{cluster_count}_GE_{max_cluster_positions}")
        )

    if cand_cluster == "C2" and c2_same_dir_count >= max_c2_same_dir:
        violations.append(
            ("G17_C2_SAME_DIR_CAP", f"G17_C2_SAME_DIR_{cand_dir_u}_CAP_{c2_same_dir_count}_GE_{max_c2_same_dir}")
        )

    if cand_cluster != "C6" and same_dir_crypto_count >= max_same_dir_crypto:
        violations.append(
            ("G17_SAME_DIR_CRYPTO_CAP", f"G17_SAME_DIR_CRYPTO_{cand_dir_u}_{same_dir_crypto_count}_GE_{max_same_dir_crypto}")
        )

    cand_sign = 1.0 if cand_dir_u == "LONG" else -1.0
    cand_beta = beta_tracker.get_beta(cand_pair) if beta_tracker else DEFAULT_BTC_BETA.get(extract_base_symbol(cand_pair), 1.15)
    projected_net_beta = net_beta_risk + (cand_sign * max(0.0, cand_risk_pct) * cand_beta)
    beta_cap = max_net_btc_beta_mult * max(1e-6, base_risk_pct)
    if abs(projected_net_beta) > beta_cap + 1e-9:
        violations.append(
            (
                "G17_NET_BTC_BETA_CAP",
                f"G17_NET_BTC_BETA_{abs(projected_net_beta)*100:.3f}PCT_GT_{beta_cap*100:.3f}PCT",
            )
        )

    return violations
