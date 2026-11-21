"""EDGE/INR Canonical Instrument Registry (Blueprint §1.2, §1.3, §4.3).

Single Source of Truth (SSOT) mapping exchange-specific tickers, pairs,
and contract types to canonical standardized instruments.
Eliminates heuristic string stripping and price-magnitude guesses (P0-04, P1-12, P1-21, P1-27, P1-38, P2-28).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final


@dataclass(frozen=True)
class Instrument:
    """Canonical instrument metadata contract."""

    canonical_id: str  # e.g. "BTC_USDT", "ETH_USDT", "BTC_INR"
    venue: str  # "binance" | "coindcx"
    raw_symbol: str  # e.g. "BTCUSDT" or "B-BTC_USDT"
    ccxt_symbol: str  # e.g. "BTC/USDT:USDT" or "BTC/INR"
    base: str  # "BTC"
    quote: str  # "USDT" or "INR"
    settle: str  # "USDT" or "INR"
    contract_type: str  # "perpetual" | "spot"
    tick_size: float  # Minimum price increment
    step_size: float  # Minimum order quantity increment
    funding_interval_h: int = 8  # 8 hours default for USDT perpetuals
    is_futures: bool = True


# Canonical Instrument Catalog
_INSTRUMENTS: Final[list[Instrument]] = [
    # Binance USDT Perpetuals
    Instrument(
        canonical_id="BTC_USDT",
        venue="binance",
        raw_symbol="BTCUSDT",
        ccxt_symbol="BTC/USDT:USDT",
        base="BTC",
        quote="USDT",
        settle="USDT",
        contract_type="perpetual",
        tick_size=0.1,
        step_size=0.001,
        funding_interval_h=8,
        is_futures=True,
    ),
    Instrument(
        canonical_id="ETH_USDT",
        venue="binance",
        raw_symbol="ETHUSDT",
        ccxt_symbol="ETH/USDT:USDT",
        base="ETH",
        quote="USDT",
        settle="USDT",
        contract_type="perpetual",
        tick_size=0.01,
        step_size=0.001,
        funding_interval_h=8,
        is_futures=True,
    ),
    Instrument(
        canonical_id="SOL_USDT",
        venue="binance",
        raw_symbol="SOLUSDT",
        ccxt_symbol="SOL/USDT:USDT",
        base="SOL",
        quote="USDT",
        settle="USDT",
        contract_type="perpetual",
        tick_size=0.01,
        step_size=0.01,
        funding_interval_h=8,
        is_futures=True,
    ),
    Instrument(
        canonical_id="XRP_USDT",
        venue="binance",
        raw_symbol="XRPUSDT",
        ccxt_symbol="XRP/USDT:USDT",
        base="XRP",
        quote="USDT",
        settle="USDT",
        contract_type="perpetual",
        tick_size=0.0001,
        step_size=0.1,
        funding_interval_h=8,
        is_futures=True,
    ),
    Instrument(
        canonical_id="DOGE_USDT",
        venue="binance",
        raw_symbol="DOGEUSDT",
        ccxt_symbol="DOGE/USDT:USDT",
        base="DOGE",
        quote="USDT",
        settle="USDT",
        contract_type="perpetual",
        tick_size=0.00001,
        step_size=1.0,
        funding_interval_h=8,
        is_futures=True,
    ),
    Instrument(
        canonical_id="LINK_USDT",
        venue="binance",
        raw_symbol="LINKUSDT",
        ccxt_symbol="LINK/USDT:USDT",
        base="LINK",
        quote="USDT",
        settle="USDT",
        contract_type="perpetual",
        tick_size=0.001,
        step_size=0.01,
        funding_interval_h=8,
        is_futures=True,
    ),
    Instrument(
        canonical_id="ADA_USDT",
        venue="binance",
        raw_symbol="ADAUSDT",
        ccxt_symbol="ADA/USDT:USDT",
        base="ADA",
        quote="USDT",
        settle="USDT",
        contract_type="perpetual",
        tick_size=0.0001,
        step_size=0.1,
        funding_interval_h=8,
        is_futures=True,
    ),
    # CoinDCX USDT Perpetuals (B- prefix)
    Instrument(
        canonical_id="BTC_USDT",
        venue="coindcx",
        raw_symbol="B-BTC_USDT",
        ccxt_symbol="BTC/USDT:USDT",
        base="BTC",
        quote="USDT",
        settle="USDT",
        contract_type="perpetual",
        tick_size=0.1,
        step_size=0.001,
        funding_interval_h=8,
        is_futures=True,
    ),
    Instrument(
        canonical_id="ETH_USDT",
        venue="coindcx",
        raw_symbol="B-ETH_USDT",
        ccxt_symbol="ETH/USDT:USDT",
        base="ETH",
        quote="USDT",
        settle="USDT",
        contract_type="perpetual",
        tick_size=0.01,
        step_size=0.001,
        funding_interval_h=8,
        is_futures=True,
    ),
    Instrument(
        canonical_id="SOL_USDT",
        venue="coindcx",
        raw_symbol="B-SOL_USDT",
        ccxt_symbol="SOL/USDT:USDT",
        base="SOL",
        quote="USDT",
        settle="USDT",
        contract_type="perpetual",
        tick_size=0.01,
        step_size=0.01,
        funding_interval_h=8,
        is_futures=True,
    ),
    Instrument(
        canonical_id="XRP_USDT",
        venue="coindcx",
        raw_symbol="B-XRP_USDT",
        ccxt_symbol="XRP/USDT:USDT",
        base="XRP",
        quote="USDT",
        settle="USDT",
        contract_type="perpetual",
        tick_size=0.0001,
        step_size=0.1,
        funding_interval_h=8,
        is_futures=True,
    ),
    Instrument(
        canonical_id="DOGE_USDT",
        venue="coindcx",
        raw_symbol="B-DOGE_USDT",
        ccxt_symbol="DOGE/USDT:USDT",
        base="DOGE",
        quote="USDT",
        settle="USDT",
        contract_type="perpetual",
        tick_size=0.00001,
        step_size=1.0,
        funding_interval_h=8,
        is_futures=True,
    ),
    Instrument(
        canonical_id="LINK_USDT",
        venue="coindcx",
        raw_symbol="B-LINK_USDT",
        ccxt_symbol="LINK/USDT:USDT",
        base="LINK",
        quote="USDT",
        settle="USDT",
        contract_type="perpetual",
        tick_size=0.001,
        step_size=0.01,
        funding_interval_h=8,
        is_futures=True,
    ),
    Instrument(
        canonical_id="ADA_USDT",
        venue="coindcx",
        raw_symbol="B-ADA_USDT",
        ccxt_symbol="ADA/USDT:USDT",
        base="ADA",
        quote="USDT",
        settle="USDT",
        contract_type="perpetual",
        tick_size=0.0001,
        step_size=0.1,
        funding_interval_h=8,
        is_futures=True,
    ),
    # CoinDCX INR Spot & FX Reference
    Instrument(
        canonical_id="USDT_INR",
        venue="coindcx",
        raw_symbol="USDTINR",
        ccxt_symbol="USDT/INR",
        base="USDT",
        quote="INR",
        settle="INR",
        contract_type="spot",
        tick_size=0.01,
        step_size=0.1,
        funding_interval_h=0,
        is_futures=False,
    ),
    Instrument(
        canonical_id="BTC_INR",
        venue="coindcx",
        raw_symbol="BTCINR",
        ccxt_symbol="BTC/INR",
        base="BTC",
        quote="INR",
        settle="INR",
        contract_type="spot",
        tick_size=1.0,
        step_size=0.00001,
        funding_interval_h=0,
        is_futures=False,
    ),
    Instrument(
        canonical_id="ETH_INR",
        venue="coindcx",
        raw_symbol="ETHINR",
        ccxt_symbol="ETH/INR",
        base="ETH",
        quote="INR",
        settle="INR",
        contract_type="spot",
        tick_size=0.1,
        step_size=0.0001,
        funding_interval_h=0,
        is_futures=False,
    ),
]


class InstrumentRegistry:
    """Fast indexed registry resolving any symbol format to canonical Instrument metadata."""

    _by_key: dict[tuple[str, str], Instrument] = {}
    _by_raw: dict[str, Instrument] = {}
    _by_canonical: dict[str, list[Instrument]] = {}

    @classmethod
    def _init_index(cls) -> None:
        if cls._by_key:
            return
        for inst in _INSTRUMENTS:
            cls._by_key[(inst.venue, inst.raw_symbol.upper())] = inst
            cls._by_key[(inst.venue, inst.canonical_id)] = inst
            cls._by_key[(inst.venue, inst.ccxt_symbol.upper())] = inst

            clean_raw = inst.raw_symbol.upper().replace("-", "").replace("_", "").replace("/", "")
            cls._by_key[(inst.venue, clean_raw)] = inst
            cls._by_raw[inst.raw_symbol.upper()] = inst
            cls._by_raw[clean_raw] = inst
            cls._by_raw[inst.canonical_id] = inst

            cls._by_canonical.setdefault(inst.canonical_id, []).append(inst)

    @classmethod
    def resolve(cls, symbol_or_pair: str, venue: str | None = None) -> Instrument | None:
        """Resolve a raw symbol, pair name, or ccxt symbol to canonical Instrument."""
        cls._init_index()
        sym = symbol_or_pair.strip().upper()

        if venue:
            v = venue.strip().lower()
            if (v, sym) in cls._by_key:
                return cls._by_key[(v, sym)]
            clean = sym.replace("-", "").replace("_", "").replace("/", "")
            if (v, clean) in cls._by_key:
                return cls._by_key[(v, clean)]

        # Lookup across any venue
        if sym in cls._by_raw:
            return cls._by_raw[sym]
        clean_any = sym.replace("-", "").replace("_", "").replace("/", "")
        if clean_any in cls._by_raw:
            return cls._by_raw[clean_any]

        # Handle CoinDCX B- prefix
        if sym.startswith("B-") or sym.startswith("B_"):
            sub = sym[2:]
            return cls.resolve(sub, venue="coindcx")

        return None

    @classmethod
    def to_canonical(cls, symbol_or_pair: str, venue: str | None = None) -> str:
        """Return standardized canonical string ID (e.g. 'BTC_USDT') or normalized fallback."""
        inst = cls.resolve(symbol_or_pair, venue=venue)
        if inst:
            return inst.canonical_id

        # Fallback standard normalizer
        s = symbol_or_pair.upper().strip()
        if s.startswith("B-") or s.startswith("B_"):
            s = s[2:]
        if ":" in s:
            s = s.split(":")[0]
        s = s.replace("/", "_").replace("-", "_")
        if "_" not in s and s.endswith("USDT"):
            s = f"{s[:-4]}_USDT"
        elif "_" not in s and s.endswith("INR"):
            s = f"{s[:-3]}_INR"
        return s

    @classmethod
    def get_funding_interval_h(cls, canonical_id: str, venue: str = "binance") -> int:
        """Return funding interval in hours for an instrument (default 8h)."""
        inst = cls.resolve(canonical_id, venue=venue)
        if inst:
            return inst.funding_interval_h
        return 8
