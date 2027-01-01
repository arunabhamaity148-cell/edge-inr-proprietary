"""EDGE/INR Bus Schemas.

Strict, high-performance serialization contracts using msgspec.
Covers Bar, Tick, Candidate, VetoDecision, NewsEvent, Heartbeat, Kill, JournalAck.
Frozen structs enforce immutability across processes.
"""

from enum import StrEnum
from typing import Final, TypeVar

import msgspec

SCHEMA_VERSION: Final[str] = "2.0.0"

T = TypeVar("T", bound=msgspec.Struct)


class VetoAction(StrEnum):
    FIRE_T1 = "FIRE_T1"
    FIRE_T2 = "FIRE_T2"
    FIRE_T3 = "FIRE_T3"
    FIRE_FULL = "FIRE_FULL"
    FIRE_HALF = "FIRE_HALF"
    WATCHLIST = "WATCHLIST"
    VETO = "VETO"


PASSING_VETO_ACTIONS: Final[set[str]] = {
    "FIRE_T1",
    "FIRE_T2",
    "FIRE_T3",
    "FIRE_FULL",
    "FIRE_HALF",
}


class Bar(msgspec.Struct, frozen=True):
    """OHLCV Bar data contract for Binance Futures and CoinDCX feeds."""

    venue: str  # "binance" | "coindcx"
    symbol: str  # "BTC/USDT:USDT" | "BTCINR"
    timeframe: str  # "1m" | "5m" | "15m" | "1h" | "4h"
    open_ts: int  # UTC ms timestamp at bar open
    close_ts: int  # UTC ms timestamp at bar close
    open: float
    high: float
    low: float
    close: float
    volume: float
    quote_volume: float = 0.0
    trades: int = 0
    is_closed: bool = True
    stale: bool = False  # Stale data mask (Blueprint §1.5, never interpolate)
    version: str = SCHEMA_VERSION
    taker_buy_vol: float = 0.0  # Taker buy base asset volume for imbalance


class FundingEvent(msgspec.Struct, frozen=True):
    """USDT-M Perpetual Futures Funding Rate snapshot."""

    venue: str  # "binance" | "coindcx"
    symbol: str
    funding_rate: float
    funding_timestamp: int  # UTC ms
    next_funding_timestamp: int  # UTC ms
    funding_rate_ann: float  # Annualized funding rate
    mark_price: float
    ts: int  # Event timestamp UTC ms
    version: str = SCHEMA_VERSION


class OpenInterestEvent(msgspec.Struct, frozen=True):
    """USDT-M Perpetual Futures Open Interest snapshot."""

    venue: str
    symbol: str
    open_interest: float  # Base currency notional
    open_interest_value: float  # Quote USD value
    ts: int
    version: str = SCHEMA_VERSION


class MarkPriceEvent(msgspec.Struct, frozen=True):
    """Perpetual Futures Mark and Index Price snapshot."""

    venue: str
    symbol: str
    mark_price: float
    index_price: float
    basis_bps: float
    ts: int
    version: str = SCHEMA_VERSION


class LiquidationEvent(msgspec.Struct, frozen=True):
    """Perpetual Futures Liquidation / Cascade event."""

    venue: str
    symbol: str
    side: str  # "buy" (short liq) | "sell" (long liq)
    price: float
    qty: float
    cascade_intensity: float = 0.0
    ts: int = 0
    version: str = SCHEMA_VERSION


class DepthEvent(msgspec.Struct, frozen=True):
    """L2 Order Book Depth Event published on v2.depth.<venue>.<sym>.

    Blueprint §1.2, §3.2. Provides spread and 0.5% depth notional for Gate G11.
    """

    ts: int  # UTC ms timestamp
    venue: str  # "binance" | "coindcx"
    sym: str  # canonical symbol e.g. "BTC_USDT"
    spread_bps: float  # Top-of-book bid-ask spread in basis points
    depth_05pct_notional: float  # Total cumulative bid+ask notional within 0.5% of mid
    best_bid: float = 0.0
    best_ask: float = 0.0
    mid: float = 0.0
    version: str = SCHEMA_VERSION


class FuturesState(msgspec.Struct, frozen=True):
    """Combined atomic snapshot of perpetual futures market state."""

    venue: str
    symbol: str
    price: float
    mark_price: float
    index_price: float
    basis_bps: float
    basis_ann: float
    funding_rate: float
    funding_rate_ann: float
    open_interest: float
    open_interest_delta_15m: float
    ts: int
    stale: bool = False
    version: str = SCHEMA_VERSION


class Tick(msgspec.Struct, frozen=True):
    """Real-time trade / tick event contract."""

    venue: str  # "binance" | "coindcx"
    symbol: str  # e.g. "BTCINR", "BTCUSDT"
    ts: int  # UTC ms timestamp
    price: float
    size: float
    side: str  # "buy" | "sell"
    is_buyer_maker: bool = False
    version: str = SCHEMA_VERSION


class FeatureEvent(msgspec.Struct, frozen=True):
    """Calculated technical features and regime state emitted by Features (P3)."""

    venue: str
    symbol: str
    timeframe: str
    ts: int
    close: float
    atr_14: float
    rvol_20: float
    rsi_14: float
    ema_50: float
    ema_200: float
    trend_state: str  # "TREND_UP" | "TREND_DOWN" | "CHOP"
    vol_state: str  # "VOL_LOW" | "VOL_MED" | "VOL_HIGH"
    is_ready: bool = True  # False while ATR/RSI/RVOL warmup masks are still active
    version: str = SCHEMA_VERSION


class InrFlowEvent(msgspec.Struct, frozen=True):
    """India USDT/INR premium and CoinDCX conversion snapshot. Published only when S9 is enabled."""

    ts: int
    usdt_inr_mid: float
    usd_inr_fx: float
    conv_price: float
    usdt_prem_pct: float
    prem_roc_24h: float
    conv_gap_pct: float
    stale: bool = False
    version: str = SCHEMA_VERSION


class SubScores(msgspec.Struct, frozen=True):
    """Sub-scores contributing to raw composite confidence C_raw (Blueprint §3.6)."""

    setup: float = 0.0  # S_setup: geometry quality (sweep depth, FVG/ATR, compression)
    align: float = 0.0  # S_align: HTF EMA stack + slope + VWAP
    regime: float = 0.0  # S_regime: vol state, trend strength, BTC-beta breadth
    rail: float = 0.0  # S_rail: depth, spread, session, premium executability
    news: float = 0.0  # S_news: 1 - (structural + velocity + freshness penalties)


class Candidate(msgspec.Struct, frozen=True):
    """Signal candidate emitted by Strategist (P4) to Veto Engine (P7).

    Carries ~2 KB payload with meta and 64-float feature vector (Blueprint §1.2, §4.3).
    """

    sig_id: str  # e.g. "2026-0147"
    ts: int  # UTC ms creation timestamp
    venue: str  # "coindcx"
    pair: str  # "BTC/INR", "ETH/INR"
    dir: str  # "LONG" | "SHORT"
    strat: str  # "S1-BASIS" | "S3-COIL" | "S5-VWAP" | "S6-ORB" | "S7-CASCADE" (legacy ids such as S2-SWEEP still load)
    ver: str  # Strategy version, e.g. "3.1"
    entry_lo: float  # Limit entry zone lower bound
    entry_hi: float  # Limit entry zone upper bound
    sl: float  # Initial hard stop loss
    tp: list[float]  # [tp1, tp2, tp3] target prices
    tp_pct: list[float]  # [0.5, 0.3, 0.2] size allocation per target
    risk_pct: float  # Proposed risk % of equity (e.g. 0.005)
    notional_inr: float  # Proposed INR/USDT notional size
    conf_raw: float  # C_raw composite score before isotonic calibration
    sub_scores: SubScores  # Individual component sub-scores
    ttl_s: int  # Signal time-to-live seconds
    max_hold_h: int  # Maximum holding time before time-stop exit
    reason: str  # Rationale summary
    is_futures: bool  # Required: True for perpetual/futures, False for spot
    inval: list[str] = msgspec.field(default_factory=list)  # Invalidation rules
    feature_vector: list[float] = msgspec.field(default_factory=list)  # 64-float vector
    leverage: float = 1.0  # Effective futures leverage
    tier: str = "T2"  # Risk tier: "T1" | "T2" | "T3"
    ev_net: float = 0.0  # Carry and fee adjusted net expected value in bps
    hurdle: float = 0.0  # Minimum EV hurdle in bps
    quote_currency: str = "USDT"
    settle_currency: str = "USDT"
    contract_type: str = "perpetual"
    version: str = SCHEMA_VERSION
    atr_15: float = 0.0  # 15m ATR for max-chase ceiling calculation
    max_chase_px: float = 0.0  # Hard max-chase ceiling price
    rvol_tod: float = 0.0  # v1.1 UTC quarter-hour Time-of-Day RVOL
    bar_dr: float = 0.0  # v1.1 kline normalized bar delta ratio in [-1, +1]
    regime_state: str = ""  # v1.1.2 4H macro regime snapshot e.g. 'TREND_UP/VOL_MED'


class VetoDecision(msgspec.Struct, frozen=True):
    """Veto Engine (P7) decision published to Telegram Bridge (P8) and Watchdog (P9).

    Blueprint §1.6, §3.1, §3.6.
    """

    sig_id: str  # Associated candidate sig_id
    ts: int  # UTC ms timestamp of evaluation
    passed: bool  # True if all hard gates clear and conf_final >= min_confidence_half_size
    action: str  # "FIRE_T1" (>=0.78), "FIRE_T2" (0.70-0.78), "WATCHLIST" (0.65-0.70), "VETO"
    conf_raw: float  # Uncalibrated composite score
    conf_cal: float  # Calibrated probability via isotonic regression
    conf_final: float  # C_final = C_cal - sum(penalty_i)
    sub_scores: SubScores  # Final evaluated sub-scores
    penalties: dict[str, float] = msgspec.field(default_factory=dict)  # Gate penalties
    veto_reasons: list[str] = msgspec.field(default_factory=list)  # Triggered gate rule IDs
    veto_hash: str = ""  # Merkle hash of all gate states for auditability
    news_clearance_id: str = ""  # News clearance reference or "BLOCKED"
    candidate: Candidate | None = None  # Candidate payload if passed or evaluated
    size_multiplier: float = 0.0  # Combined tier * soft-degrader multiplier
    approved_notional: float = 0.0  # Approved notional in quote/settle currency applying size_multiplier
    approved_risk_pct: float = 0.0  # Approved risk % of equity applying size_multiplier
    cohort: str = ""  # Phase 1 A/B cohort tag ("A" legacy-eligible, "B" unlocked by Phase 1)
    version: str = SCHEMA_VERSION


class NewsEvent(msgspec.Struct, frozen=True):
    """Sentiment classifier (P6) event published to Veto Engine (P7).

    Blueprint §1.6, §1.7, §3.4.
    """

    id: str  # Unique event hash/id
    ts: int  # UTC ms harvest timestamp
    src: str  # Source identifier (e.g. "binance_announcements", "coindesk")
    domain: str  # Source domain for velocity tracking & dedupe
    tier: str  # "T1" (official), "T2" (RSS/aggregators), "T3" (social/on-chain)
    impact: str  # "structural_adverse" | "structural_favorable" | "directional" | "noise"
    pol: float  # Polarity in [-1.0, +1.0]
    vel_10m: int  # Velocity: unique domains reporting on asset in last 600s
    asset: str  # "BTC", "ETH", "USDT", "USDC", "BNB", "GLOBAL"
    ttl_min: int  # TTL in minutes
    title: str = ""  # Headline / title
    raw: str = ""  # Raw text snippet for ledger audit
    scope: str = ""  # v1.1 scope: GLOBAL_MACRO | CRYPTO_SYSTEMIC | GOLD_MACRO | SINGLE_ASSET
    version: str = SCHEMA_VERSION


class Heartbeat(msgspec.Struct, frozen=True):
    """Heartbeat emitted by every process to Watchdog (P9) over Core NATS.

    Blueprint §1.4, §1.6. Watchdog halts system if heartbeat gap > 90s.
    """

    proc: str  # Process identifier e.g. "ingest.binance", "strategist", "veto"
    ts: int  # UTC ms heartbeat timestamp
    rss_kb: int  # Resident Set Size in kilobytes
    lag_ms: int  # Process lag in ms
    last_bar_ts: int  # UTC ms timestamp of last bar/tick processed
    status: str = "OK"  # "OK" | "DEGRADED" | "OOM_WARNING"
    version: str = SCHEMA_VERSION
    bus_connected: bool = True  # P0-05: True if transport is healthy, False if severed
    tick_rate: float = 0.0  # Ingested ticks/sec since previous heartbeat sample


class Kill(msgspec.Struct, frozen=True):
    """Emergency kill-switch command published to Strategist (P4) and Veto (P7).

    Blueprint §1.6, §4.2. Persisted in JetStream for 7 days.
    """

    state: bool  # True = KILL_SWITCH_ACTIVE (halt all trading), False = RESUME
    reason: str  # e.g. "manual_telegram", "daily_loss_3pct", "feed_stale_60s"
    actor: str  # "human", "watchdog", "memmon", "gate_g0"
    ts: int  # UTC ms timestamp of command
    version: str = SCHEMA_VERSION
    action: str = ""


class JournalAck(msgspec.Struct, frozen=True):
    """Human execution acknowledgment from Telegram Bridge (P8) to Journal DB.

    Blueprint §1.6, §4.2, §4.3.
    """

    sig_id: str  # Target signal id
    action: str  # "FILL" | "SL" | "TP" | "CANCEL"
    price: float = 0.0  # Execution price reported by human
    qty: float = 0.0  # Quantity filled
    tp_stage: int = 0  # 1, 2, 3 for TP stages
    actor: str = "human"
    ts: int = 0  # UTC ms timestamp of acknowledgment
    version: str = SCHEMA_VERSION


class TrackerEvent(msgspec.Struct, frozen=True):
    """Trade state transition event emitted by A8 (Tracker Agent)."""

    sig_id: str
    state: str  # "ACTIVE" | "TP1_HIT" | "TP2_HIT" | "SL_HIT" | "BE_HIT" | "EXPIRED" | "CANCELLED"
    symbol: str
    dir: str  # "LONG" | "SHORT"
    current_price: float
    entry_price: float
    current_sl: float
    tp1: float
    tp2: float
    r_multiple: float
    message: str
    ts: int = 0
    filled_ts: int = 0  # UTC ms when the paper trade left PENDING; 0 if unknown
    version: str = SCHEMA_VERSION


class OrderRequest(msgspec.Struct, frozen=True):
    """Order execution request for A5 (Execution Engine)."""

    order_id: str
    sig_id: str
    symbol: str
    venue: str  # "binance" | "coindcx"
    side: str  # "buy" | "sell"
    order_type: str  # "limit" | "ioc"
    price: float
    qty: float
    ts: int = 0
    version: str = SCHEMA_VERSION


class OrderFill(msgspec.Struct, frozen=True):
    """Order fill report emitted by A5 (Execution Engine)."""

    order_id: str
    sig_id: str
    symbol: str
    venue: str
    fill_price: float
    fill_qty: float
    fee_inr: float = 0.0
    status: str = "FILLED"  # "FILLED" | "PARTIAL" | "REJECTED" | "CANCELLED"
    reason: str = ""
    ts: int = 0
    version: str = SCHEMA_VERSION


# High-performance encoding and decoding helpers using msgspec.json
_encoder = msgspec.json.Encoder()


def encode(obj: msgspec.Struct) -> bytes:
    """Serialize any EDGE msgspec Struct to JSON bytes."""
    return _encoder.encode(obj)


def decode(data: bytes | str, type_: type[T]) -> T:
    """Strictly deserialize JSON bytes to the specified EDGE msgspec Struct."""
    return msgspec.json.decode(data, type=type_)
