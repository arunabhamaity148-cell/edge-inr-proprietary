"""EDGE/INR Configuration Subsystem.

Strict dataclasses + YAML configuration with fail-closed validation.
Zero heavy libraries (no pydantic), <400 LOC. Blueprint §0 A3, §1.3.
"""

import logging
import os
from dataclasses import dataclass, field, fields, is_dataclass
from pathlib import Path
from types import UnionType
from typing import Any, TypeVar, Union, get_args, get_origin

import yaml

T = TypeVar("T")
logger = logging.getLogger("edge.config")

# Removed with S2-SWEEP. A stale production edge.yaml may still contain them.
_REMOVED_S2_SNIPER_KEYS = (
    "s2_a_t_sniper_min",
    "s2_rvol_tod_min",
    "s2_sweep_min_atr",
    "s2_sweep_max_atr",
)


class ConfigError(Exception):
    """Base exception for EDGE configuration errors."""


class ConfigFileNotFoundError(ConfigError):
    """Raised when a required configuration file cannot be found (fail-closed)."""


class ConfigValidationError(ConfigError):
    """Raised when configuration values fail validation constraints."""


class ConfigParseError(ConfigError):
    """Raised when configuration content cannot be parsed as valid YAML."""


@dataclass(frozen=True)
class NatsConfig:
    url: str = "nats://127.0.0.1:4222"
    stream_name: str = "EDGE"
    connect_timeout_s: float = 5.0
    reconnect_delay_s: float = 2.0
    max_reconnect_attempts: int = 60
    nkey_seed: str | None = None
    tls_ca: str | None = None
    tls_cert: str | None = None
    tls_key: str | None = None


@dataclass(frozen=True)
class DatabaseConfig:
    path: str = "/var/lib/edge/edge.db"
    wal_mode: bool = True
    busy_timeout_ms: int = 5000
    mmap_size_bytes: int = 0  # Disable mmap so shared pages don't trip MemoryBreaker
    cache_size: int = -8000  # 8 MB negative page cache cap; applied by every SQLite connection
    journal_size_limit: int = 33554432  # 32 MB WAL cap


@dataclass(frozen=True)
class BinanceConfig:
    ws_url: str = "wss://fstream.binance.com/ws"
    fapi_url: str = "https://fapi.binance.com"
    symbols: list[str] = field(default_factory=lambda: ["BTCUSDT", "ETHUSDT"])
    timeframes: list[str] = field(default_factory=lambda: ["1m", "5m", "15m", "1h", "4h"])
    depth_limit: int = 20
    stale_timeout_s: float = 60.0


@dataclass(frozen=True)
class CoinDCXConfig:
    ws_url: str = "wss://stream.coindcx.com"
    api_url: str = "https://api.coindcx.com"
    pairs: list[str] = field(default_factory=lambda: ["BTCINR", "ETHINR", "USDTINR", "XRPINR", "SOLINR", "ADAINR"])
    rate_limit_hz: float = 1.0
    stale_timeout_s: float = 60.0


@dataclass(frozen=True)
class RiskLimitsConfig:
    equity_inr: float = 0.0  # Must be set > 0 in production
    default_risk_pct: float = 0.005  # 0.50% equity default per trade (Phase 1 scaling)
    max_risk_pct: float = 0.02  # 2% hard equity cap (Blueprint §4.1)
    quarter_kelly: bool = True  # Enforce 0.25 * Kelly cap
    tax_drag_rate: float = 0.312  # 30% VDA tax + 4% cess (Blueprint §4.1)
    tds_rate: float = 0.01  # 1% TDS per leg (Blueprint §0 A2)
    daily_loss_limit_pct: float = 0.03  # -3% equity halts for day (Blueprint §3.2, §4.2)
    weekly_loss_limit_pct: float = 0.06  # -6% equity halts for week
    monthly_loss_limit_pct: float = 0.10  # -10% equity halts system + audit
    consecutive_loss_limit: int = 8  # 8 consecutive losses trigger killswitch
    max_concurrent_positions: int = 2  # Max concurrent open positions
    max_signals_per_week: int = 8  # Manual execution ceiling (Blueprint §0 A2)
    hurdle_mode: str = "hybrid_atr"  # "hybrid_atr" | "static"
    k_15m: float = 1.8
    k_1h: float = 1.2
    hurdle_tier_floors_bps: dict[str, float] = field(
        default_factory=lambda: {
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
    )
    hurdle_fallback_pct: float = 0.010  # 100 bps fallback for unknown tier
    min_expected_move_pct: float = 0.015  # 1.5% legacy static fallback
    tier_sl_floor_bps: dict[str, float] = field(
        default_factory=lambda: {
            "T1": 60.0,
            "T2": 75.0,
            "T3": 85.0,
            "T4_GOLD": 25.0,
        }
    )
    rt_cost_bps: dict[str, float] = field(
        default_factory=lambda: {
            "T1": 11.3,
            "T2": 13.3,
            "T3": 15.3,
            "T4_GOLD": 4.9,
        }
    )
    tier_ev_hurdle_bps: dict[str, float] = field(
        default_factory=lambda: {
            "T1": 12.0,
            "T2": 15.0,
            "T3": 15.0,
            "T4_GOLD": 6.5,
        }
    )
    max_cost_ratio: float = 0.20  # Hard Cost Gate B0: reject if RT_cost_bps / SL_bps > 0.20
    max_adv_fraction: float = 0.05  # 5% of 20d median volume (Blueprint §4.1)
    adv_20d_inr: float = 500_000_000.0  # 50 Cr INR (~$5.5M USD) 20d median institutional volume
    default_usdt_inr: float = 90.0  # Live fallback USDT/INR FX rate (P1-13)
    max_depth_fraction: float = 0.10  # 10% of ADV 1h depth @ 0.5%
    win_prob_floor: float = 0.55  # Conservative hit-rate floor until empirical calibration exists


@dataclass(frozen=True)
class VetoConfig:
    news_guard_enabled: bool = True  # A/B test toggle for News Guard (Blueprint §3.5)
    min_confidence_fire: float = 0.78  # T1 (1.00x base risk) firing threshold
    min_confidence_half_size: float = 0.70  # T2 (0.65x base risk) firing threshold
    min_confidence_watchlist: float = 0.65  # Watchlist/telemetry-only threshold
    min_combined_multiplier: float = 0.35  # Hard veto if M_total < 0.35 (v1.1)
    clock_skew_max_s: float = 1.5  # Skew threshold before G0 halt (Blueprint §1.5)
    feed_stale_max_s: float = 60.0  # Feed staleness threshold before G0 halt
    heartbeat_timeout_s: float = 90.0  # Max gap without heartbeat before halt
    max_spread_bps: float = 35.0  # Max book spread in bps (Blueprint §3.2)
    min_depth_mult: float = 6.0  # Minimum 6x target notional within 0.5% depth
    funding_abs_z_hard: float = 3.0  # Directional crowding hard veto when trading WITH crowded side
    funding_abs_z_penalty: float = 2.0  # Directional crowding 0.60x soft scaler threshold
    oi_spike_z_hard: float = 4.5  # Extreme OI spike hard veto (> 3.0 is soft 0.75x)
    rvol_pctl_hard: float = 0.95  # Volatility percentile soft 0.75x threshold
    oi_drop_15m_hard_pct: float = 0.12  # Catastrophic 15m OI flush (>12% drop)
    oi_drop_1h_hard_pct: float = 0.20  # Catastrophic 1h OI flush (>20% drop)
    oi_drop_soft_pct: float = 0.04  # Moderate 15m OI collapse soft degrader threshold (4%+)
    btc_dd_4h_hard: float = 0.10  # 10% drawdown from 20d high hard veto
    max_cluster_positions: int = 2
    max_c2_same_dir: int = 1
    max_same_dir_crypto: int = 3
    max_net_btc_beta_mult: float = 2.5
    max_gross_risk_pct: float = 0.035  # Signed G17 gross portfolio risk cap (3.50%)
    max_net_btc_beta_risk_pct: float = 0.0225  # Signed G17 net BTC-beta cap (2.25%)
    btc_beta_taper_start_pct: float = 0.016  # Linear taper start (1.60%)
    budget_q_base: float = 72.0
    budget_q_min: float = 62.0
    budget_q_max: float = 88.0
    budget_target_n24: int = 5
    budget_dead_zone_q_boost: float = 10.0
    min_global_spacing_min: int = 45
    max_strategy_per_24h: int = 2
    max_symbol_per_4h: int = 1
    max_symbol_per_24h: int = 2
    sl_cooldown_mult: float = 2.0
    pair_consec_sl_lock_hours: float = 24.0
    premium_z_stress: float = 3.2  # Basis stress veto (rail breakdown)
    usdt_inr_prem_stress: float = 0.02  # 2% USDT/INR premium stress
    macro_blackout_min: int = 20  # +/- 20 min around Tier-1 prints
    dead_zone_start_ist: str = "02:30"  # Dead-zone start IST (v1.1)
    dead_zone_end_ist: str = "06:30"  # Dead-zone end IST (v1.1)


@dataclass(frozen=True)
class TelegramConfig:
    enabled: bool = False
    bot_token: str = ""
    chat_id: str = ""
    admin_chat_ids: list[str] = field(default_factory=list)
    post_close_delay_sec: int = 15
    manual_margin_inr: int = 2000
    manual_leverage: int = 10
    send_t2_to_telegram: bool = False


@dataclass(frozen=True)
class SystemResourceConfig:
    memory_high_mb: int = 240  # Soft limit for edge-tracker
    memory_max_mb: int = 320  # Hard cgroup limit for edge-tracker
    memory_kill_ratio: float = 0.85  # Restart at 85% of MemoryMax (Blueprint §1.4)

@dataclass(frozen=True)
class ConfluenceConfig:
    ewma_window: int = 100
    anchor_t1_z: float = 1.2
    anchor_t2_z: float = 1.0
    logistic_k: float = 1.8
    logistic_mid: float = 0.35



@dataclass(frozen=True)
class SniperV13Config:
    """v1.3.0 High-Accuracy Sniper Mode configuration."""

    enabled: bool = True
    btc_lead_lag_enabled: bool = True
    btc_z_5m_veto: float = 1.50
    btc_z_15m_veto: float = 1.25
    btc_dr_5m_veto: float = 0.22
    btc_reclaim_cooldown_s: int = 900
    breadth_majors_min: int = 4
    breadth_return_15m_pct: float = 0.0035
    clv_min: float = 0.60
    wick_ratio_min: float = 0.45
    s5_a_t_sniper_min: float = 0.45
    s5_rvol_tod_min: float = 1.50
    s5_dr_min: float = 0.22
    s5_htf_ker_1h_block: float = 0.35
    s5_htf_adx_1h_block: float = 25.0
    s3_ker_10_15m_min: float = 0.36
    s6_ker_10_15m_min: float = 0.38
    s6_body_outside_orb_min: float = 0.65
    fire_t1_min_score: float = 85.0
    subscore_floor_setup: float = 82.0
    subscore_floor_align: float = 78.0
    subscore_floor_regime: float = 75.0
    subscore_floor_rail: float = 80.0
    confluence_bonus_2: float = 4.0
    confluence_bonus_3plus: float = 7.0
    confluence_window_s: int = 900
    send_t2_to_telegram: bool = False
    ab_basis_eps_v2: bool = False
    ab_macro_calendar_enforce: bool = False
    ab_s3_s6_feasibility_v2: bool = False
    s3s6_tp2_atr1h_mult: float = 3.5
    ab_funding_z_unify: bool = False
    max_daily_signals: int = 3
    symbol_cooldown_minutes: int = 90
    global_cooldown_minutes: int = 30
    sl_corridor_enabled: bool = True
    min_liq_buffer_ratio: float = 2.30
    sl_bounds_pct: dict[str, list[float]] = field(
        default_factory=lambda: {
            "BTC": [0.0100, 0.0220],
            "ETH": [0.0115, 0.0250],
            "SOL": [0.0130, 0.0280],
            "DEFAULT": [0.0140, 0.0280],
            "MEME": [0.0140, 0.0300],
        }
    )
    mr_tp1_r: float = 1.2
    brk_tp1_r: float = 1.5
    brk_tp2_r: float = 2.5
    be_offset_r: float = 0.12
    time_stop_hours: float = 4.0
    time_stop_max_r: float = 0.50
    time_stop_abs_pnl_r: float = 0.25


@dataclass(frozen=True)
class Edges2027Config:
    """Optional 2027 research edges. Every flag defaults false. Thresholds are UNCALIBRATED."""

    s7_cascade_enabled: bool = False
    s8_funding_oi_enabled: bool = False
    s9_inr_flow_enabled: bool = False
    s10_macro_session_enabled: bool = False


@dataclass(frozen=True)
class EdgesSwing2027Config:
    """Paper swing edges. Every flag defaults false. Thresholds are UNCALIBRATED."""

    e1_donchian_6h_enabled: bool = False
    e1_use_x2_partial_be: bool = False
    e2_ctrend_1d_enabled: bool = False


@dataclass(frozen=True)
class VetoesSwing2027Config:
    """Optional swing vetoes. Every flag defaults false."""

    v1_venue_basis_shadow: bool = False
    v1_venue_basis_enforce: bool = False
    v2_swing_min_sl_floor: bool = False
    v4_weekend_gate_enabled: bool = False
    v5_swing_max_open_enabled: bool = False
    v7_funding_carry_gate: bool = False


@dataclass(frozen=True)
class ExecutionCard2027Config:
    """Optional Telegram execution hint. Defaults false."""

    x4_order_type_hint_enabled: bool = False


@dataclass(frozen=True)
class EdgeConfig:
    env: str = "paper"  # "production" | "paper" | "test" | "backtest"
    execution_mode: str = "paper"  # "paper" | "live"
    node_id: str = "VPS-A"  # "VPS-A" (edge-core) | "VPS-B" (gate)
    nats: NatsConfig = field(default_factory=NatsConfig)
    db: DatabaseConfig = field(default_factory=DatabaseConfig)
    binance: BinanceConfig = field(default_factory=BinanceConfig)
    coindcx: CoinDCXConfig = field(default_factory=CoinDCXConfig)
    risk: RiskLimitsConfig = field(default_factory=RiskLimitsConfig)
    veto: VetoConfig = field(default_factory=VetoConfig)
    confluence: ConfluenceConfig = field(default_factory=ConfluenceConfig)
    telegram: TelegramConfig = field(default_factory=TelegramConfig)
    resources: SystemResourceConfig = field(default_factory=SystemResourceConfig)
    sniper_v13: SniperV13Config = field(default_factory=SniperV13Config)
    edges_2027: Edges2027Config = field(default_factory=Edges2027Config)
    edges_swing_2027: EdgesSwing2027Config = field(default_factory=EdgesSwing2027Config)
    vetoes_swing_2027: VetoesSwing2027Config = field(default_factory=VetoesSwing2027Config)
    execution_card_2027: ExecutionCard2027Config = field(default_factory=ExecutionCard2027Config)
    warmstart_enabled: bool = True  # Rebuild cold scanner state after a strategist restart
    default_usdt_inr: float = 90.0  # Live fallback USDT/INR FX rate (P1-13)


def _coerce_field(target_type: Any, val: Any, field_name: str) -> Any:
    """Coerce and validate a single scalar/composite field value fail-closed."""
    if val is None:
        origin = get_origin(target_type)
        if origin in (Union, UnionType):
            args = get_args(target_type)
            if type(None) in args:
                return None
        raise ConfigValidationError(f"Field '{field_name}' cannot be None")

    if is_dataclass(target_type):
        if isinstance(val, dict):
            return _populate_dataclass(target_type, val)
        if isinstance(val, target_type):
            return val
        raise ConfigValidationError(f"Field '{field_name}' must be a mapping, got {type(val).__name__}")

    origin = get_origin(target_type)
    if origin in (Union, UnionType):
        args = get_args(target_type)
        # Handle Optional[X] / X | None
        non_none_args = [a for a in args if a is not type(None)]
        for arg in non_none_args:
            try:
                return _coerce_field(arg, val, field_name)
            except ConfigValidationError:
                continue
        raise ConfigValidationError(f"Field '{field_name}' with value '{val}' could not match union types {args}")

    if target_type is bool:
        if isinstance(val, bool):
            return val
        if isinstance(val, str):
            low = val.strip().lower()
            if low in ("true", "1", "yes", "on"):
                return True
            if low in ("false", "0", "no", "off"):
                return False
            raise ConfigValidationError(f"Field '{field_name}' invalid boolean string: '{val}'")
        if isinstance(val, (int, float)):
            return bool(val)
        raise ConfigValidationError(f"Field '{field_name}' expects bool, got {type(val).__name__}")

    if target_type is int:
        if isinstance(val, bool):
            raise ConfigValidationError(f"Field '{field_name}' expects int, got bool")
        try:
            return int(val)
        except (ValueError, TypeError) as exc:
            raise ConfigValidationError(f"Field '{field_name}' invalid int: '{val}'") from exc

    if target_type is float:
        if isinstance(val, bool):
            raise ConfigValidationError(f"Field '{field_name}' expects float, got bool")
        try:
            return float(val)
        except (ValueError, TypeError) as exc:
            raise ConfigValidationError(f"Field '{field_name}' invalid float: '{val}'") from exc

    if target_type is str:
        return str(val)

    if origin is list:
        elem_types = get_args(target_type)
        elem_type = elem_types[0] if elem_types else Any
        if isinstance(val, str):
            items = [s.strip() for s in val.split(",") if s.strip()]
            if elem_type is str or elem_type is Any:
                return items
            return [_coerce_field(elem_type, item, f"{field_name}[]") for item in items]
        if isinstance(val, (list, tuple)):
            if elem_type is Any:
                return list(val)
            return [_coerce_field(elem_type, item, f"{field_name}[]") for item in val]
        raise ConfigValidationError(f"Field '{field_name}' expects list, got {type(val).__name__}")

    if origin is dict:
        if not isinstance(val, dict):
            raise ConfigValidationError(f"Field '{field_name}' expects dict, got {type(val).__name__}")
        key_type, val_type = (*get_args(target_type), Any, Any)[:2]
        out_dict: dict[Any, Any] = {}
        for dk, dv in val.items():
            ck = _coerce_field(key_type, dk, f"{field_name}.key") if key_type is not Any else dk
            cv = _coerce_field(val_type, dv, f"{field_name}[{dk}]") if val_type is not Any else dv
            out_dict[ck] = cv
        return out_dict

    return val


def _populate_dataclass(dc_cls: type[T], data: dict[str, Any]) -> T:
    """Recursively instantiate and coerce a dataclass from a nested dict."""
    if not is_dataclass(dc_cls):
        raise TypeError(f"{dc_cls} is not a dataclass")

    kwargs: dict[str, Any] = {}
    for f in fields(dc_cls):
        val = data.get(f.name)
        if val is None:
            # Let default or default_factory populate it if not present
            continue
        kwargs[f.name] = _coerce_field(f.type, val, f.name)
    return dc_cls(**kwargs)


def validate_config(config: EdgeConfig) -> None:
    """Validate EdgeConfig fail-closed against Blueprint invariants.

    Raises ConfigValidationError if any constraint is violated.
    """
    valid_envs = {"production", "paper", "test", "backtest"}
    if config.env not in valid_envs:
        raise ConfigValidationError(f"Invalid env '{config.env}'. Must be one of {valid_envs}")

    valid_exec_modes = {"paper", "live"}
    if config.execution_mode not in valid_exec_modes:
        raise ConfigValidationError(f"Invalid execution_mode '{config.execution_mode}'. Must be one of {valid_exec_modes}")

    # News guard requirement: cannot be false outside backtest or test
    if config.env not in ("backtest", "test") and not config.veto.news_guard_enabled:
        raise ConfigValidationError("veto.news_guard_enabled cannot be false outside backtest/test")

    # Fail closed on Production requirements
    if config.env == "production":
        if config.risk.equity_inr <= 0:
            raise ConfigValidationError("Production requires risk.equity_inr > 0")
        if config.telegram.enabled:
            if not config.telegram.bot_token or not config.telegram.chat_id:
                raise ConfigValidationError("Telegram enabled in production requires bot_token and chat_id")

    # Risk Limits validation
    risk = config.risk
    if not (0.0 < risk.default_risk_pct <= risk.max_risk_pct <= 0.05):
        raise ConfigValidationError(
            f"Risk percentages invalid: require 0 < default_risk_pct ({risk.default_risk_pct}) "
            f"<= max_risk_pct ({risk.max_risk_pct}) <= 0.05"
        )
    if not (0.0 < risk.daily_loss_limit_pct < risk.weekly_loss_limit_pct < risk.monthly_loss_limit_pct <= 0.50):
        raise ConfigValidationError(
            f"Loss limit ladder invalid: require 0 < daily ({risk.daily_loss_limit_pct}) "
            f"< weekly ({risk.weekly_loss_limit_pct}) < monthly ({risk.monthly_loss_limit_pct}) <= 0.50"
        )
    if risk.consecutive_loss_limit < 1:
        raise ConfigValidationError("consecutive_loss_limit must be >= 1")
    if risk.max_concurrent_positions < 1:
        raise ConfigValidationError("max_concurrent_positions must be >= 1")
    if risk.max_signals_per_week < 1:
        raise ConfigValidationError("max_signals_per_week must be >= 1")
    if risk.hurdle_mode not in {"hybrid_atr", "static"}:
        raise ConfigValidationError(f"Invalid hurdle_mode '{risk.hurdle_mode}'. Must be 'hybrid_atr' or 'static'")
    if risk.k_15m <= 0 or risk.k_1h <= 0:
        raise ConfigValidationError("k_15m and k_1h must be > 0")
    if risk.hurdle_fallback_pct <= 0:
        raise ConfigValidationError("hurdle_fallback_pct must be > 0")
    if risk.min_expected_move_pct <= 0:
        raise ConfigValidationError("min_expected_move_pct must be > 0")
    if not (0.0 <= risk.tax_drag_rate < 1.0):
        raise ConfigValidationError("tax_drag_rate must be in [0.0, 1.0)")
    if not (0.0 <= risk.tds_rate < 1.0):
        raise ConfigValidationError("tds_rate must be in [0.0, 1.0)")
    if not (0.0 < risk.win_prob_floor <= 1.0):
        raise ConfigValidationError(f"win_prob_floor ({risk.win_prob_floor}) must be in (0.0, 1.0]")
    if not (0.0 < risk.max_cost_ratio <= 1.0):
        raise ConfigValidationError(f"max_cost_ratio ({risk.max_cost_ratio}) must be in (0.0, 1.0]")
    for tier_k, floor_v in risk.tier_sl_floor_bps.items():
        if floor_v <= 0.0:
            raise ConfigValidationError(f"tier_sl_floor_bps[{tier_k}] ({floor_v}) must be > 0")
    for tier_k, rt_v in risk.rt_cost_bps.items():
        if rt_v < 0.0:
            raise ConfigValidationError(f"rt_cost_bps[{tier_k}] ({rt_v}) must be >= 0")
    for tier_k, ev_h in risk.tier_ev_hurdle_bps.items():
        if ev_h <= 0.0:
            raise ConfigValidationError(f"tier_ev_hurdle_bps[{tier_k}] ({ev_h}) must be > 0")

    # Veto validation
    veto = config.veto
    if not (0.50 <= veto.min_confidence_watchlist <= veto.min_confidence_half_size <= veto.min_confidence_fire <= 1.0):
        raise ConfigValidationError(
            f"Confidence ladder invalid: require 0.50 <= watchlist ({veto.min_confidence_watchlist}) "
            f"<= half_size ({veto.min_confidence_half_size}) <= fire ({veto.min_confidence_fire}) <= 1.0"
        )
    if not (0.0 < veto.clock_skew_max_s <= 10.0):
        raise ConfigValidationError(f"clock_skew_max_s ({veto.clock_skew_max_s}) must be in (0, 10.0]")
    if not (0.0 < veto.feed_stale_max_s <= 300.0):
        raise ConfigValidationError(f"feed_stale_max_s ({veto.feed_stale_max_s}) must be in (0, 300.0]")
    if veto.heartbeat_timeout_s <= 0:
        raise ConfigValidationError("heartbeat_timeout_s must be > 0")
    if veto.max_spread_bps <= 0:
        raise ConfigValidationError("max_spread_bps must be > 0")
    if veto.min_depth_mult <= 0:
        raise ConfigValidationError("min_depth_mult must be > 0")
    if not (0.0 < veto.min_combined_multiplier <= 1.0):
        raise ConfigValidationError(
            f"min_combined_multiplier ({veto.min_combined_multiplier}) must be in (0, 1.0]"
        )
    if veto.funding_abs_z_penalty > veto.funding_abs_z_hard:
        raise ConfigValidationError(
            f"funding_abs_z_penalty ({veto.funding_abs_z_penalty}) cannot exceed hard ({veto.funding_abs_z_hard})"
        )
    if not (0.0 < veto.oi_drop_soft_pct < veto.oi_drop_15m_hard_pct <= 1.0):
        raise ConfigValidationError(
            f"OI drop thresholds invalid: require 0 < soft ({veto.oi_drop_soft_pct}) "
            f"< 15m hard ({veto.oi_drop_15m_hard_pct}) <= 1.0"
        )
    if not (0.0 < veto.oi_drop_1h_hard_pct <= 1.0):
        raise ConfigValidationError(f"oi_drop_1h_hard_pct ({veto.oi_drop_1h_hard_pct}) must be in (0, 1.0]")
    if veto.max_cluster_positions < 1 or veto.max_c2_same_dir < 1 or veto.max_same_dir_crypto < 1:
        raise ConfigValidationError("Cluster and directional position caps must be >= 1")
    if veto.max_net_btc_beta_mult <= 0.0:
        raise ConfigValidationError("max_net_btc_beta_mult must be > 0")
    if not (0.0 < veto.max_gross_risk_pct <= 0.25):
        raise ConfigValidationError("max_gross_risk_pct must be in (0.0, 0.25]")
    if not (0.0 < veto.btc_beta_taper_start_pct <= veto.max_net_btc_beta_risk_pct <= 0.25):
        raise ConfigValidationError("btc_beta_taper_start_pct <= max_net_btc_beta_risk_pct must be in (0, 0.25]")
    if not (0.0 <= veto.budget_q_min <= veto.budget_q_base <= veto.budget_q_max <= 100.0):
        raise ConfigValidationError("budget_q bounds invalid")
    if veto.min_global_spacing_min < 0:
        raise ConfigValidationError("min_global_spacing_min must be >= 0")
    if config.telegram.post_close_delay_sec < 0:
        raise ConfigValidationError("telegram.post_close_delay_sec must be >= 0")
    if config.confluence.ewma_window < 10 or not (0.0 < config.confluence.anchor_t2_z <= config.confluence.anchor_t1_z):
        raise ConfigValidationError("confluence config invalid")

    # Resource validation
    res = config.resources
    if res.memory_high_mb >= res.memory_max_mb:
        raise ConfigValidationError(
            f"memory_high_mb ({res.memory_high_mb}) must be strictly less than memory_max_mb ({res.memory_max_mb})"
        )
    if not (0.50 < res.memory_kill_ratio <= 1.0):
        raise ConfigValidationError(f"memory_kill_ratio ({res.memory_kill_ratio}) must be in (0.50, 1.0]")


    # v1.3 Sniper Mode validation
    s13 = config.sniper_v13
    if not (50.0 <= s13.fire_t1_min_score <= 100.0):
        raise ConfigValidationError(f"sniper_v13.fire_t1_min_score ({s13.fire_t1_min_score}) must be in [50, 100]")
    if s13.min_liq_buffer_ratio < 1.0:
        raise ConfigValidationError(f"sniper_v13.min_liq_buffer_ratio ({s13.min_liq_buffer_ratio}) must be >= 1.0")
    if s13.max_daily_signals < 1:
        raise ConfigValidationError("sniper_v13.max_daily_signals must be >= 1")
    for sym_k, bounds in s13.sl_bounds_pct.items():
        if len(bounds) != 2 or bounds[0] <= 0.0 or bounds[0] >= bounds[1]:
            raise ConfigValidationError(f"sniper_v13.sl_bounds_pct[{sym_k}] invalid: {bounds}")

    # NATS & DB paths
    if not config.nats.url:
        raise ConfigValidationError("nats.url cannot be empty")
    if not config.db.path:
        raise ConfigValidationError("db.path cannot be empty")


def _apply_env_overrides(raw: dict[str, Any]) -> dict[str, Any]:
    """Apply environment variable overrides onto raw configuration dictionary."""
    out = dict(raw)
    if env_val := os.getenv("EDGE_ENV"):
        out["env"] = env_val
    if exec_val := os.getenv("EDGE_EXECUTION_MODE"):
        out["execution_mode"] = exec_val
    if node_val := os.getenv("EDGE_NODE_ID"):
        out["node_id"] = node_val

    # NATS overrides
    nats_data = dict(out.get("nats", {}))
    if nats_url := os.getenv("NATS_URL"):
        nats_data["url"] = nats_url
    if nkey := os.getenv("NATS_NKEY_SEED"):
        nats_data["nkey_seed"] = nkey
    out["nats"] = nats_data

    # Telegram overrides: support TELEGRAM_* and TG_*
    tg_data = dict(out.get("telegram", {}))
    if token := (os.getenv("TELEGRAM_BOT_TOKEN") or os.getenv("TG_BOT_TOKEN")):
        tg_data["bot_token"] = token
    if chat_id := (os.getenv("TELEGRAM_CHAT_ID") or os.getenv("TG_CHAT_ID")):
        tg_data["chat_id"] = chat_id
    if admin_ids := (os.getenv("TELEGRAM_ADMIN_CHAT_IDS") or os.getenv("TG_ADMIN_CHAT_IDS")):
        tg_data["admin_chat_ids"] = [s.strip() for s in admin_ids.split(",") if s.strip()]
    if enabled_str := (os.getenv("TELEGRAM_ENABLED") or os.getenv("TG_ENABLED")):
        tg_data["enabled"] = enabled_str.strip().lower() in ("true", "1", "yes", "on")
    out["telegram"] = tg_data

    # Risk overrides
    risk_data = dict(out.get("risk", {}))
    if eq_str := os.getenv("EDGE_EQUITY_INR"):
        try:
            risk_data["equity_inr"] = float(eq_str)
        except ValueError as exc:
            raise ConfigValidationError(f"Invalid EDGE_EQUITY_INR: {eq_str}") from exc
    out["risk"] = risk_data

    # Database overrides
    db_data = dict(out.get("db", {}))
    if db_path := os.getenv("EDGE_DB_PATH"):
        db_data["path"] = db_path
    out["db"] = db_data

    # Resource overrides
    res_data = dict(out.get("resources", {}))
    if mem_high := os.getenv("EDGE_MEMORY_HIGH_MB"):
        try:
            res_data["memory_high_mb"] = int(mem_high)
        except ValueError as exc:
            raise ConfigValidationError(f"Invalid EDGE_MEMORY_HIGH_MB: {mem_high}") from exc
    if mem_max := os.getenv("EDGE_MEMORY_MAX_MB"):
        try:
            res_data["memory_max_mb"] = int(mem_max)
        except ValueError as exc:
            raise ConfigValidationError(f"Invalid EDGE_MEMORY_MAX_MB: {mem_max}") from exc
    if mem_ratio := os.getenv("EDGE_MEMORY_KILL_RATIO"):
        try:
            res_data["memory_kill_ratio"] = float(mem_ratio)
        except ValueError as exc:
            raise ConfigValidationError(f"Invalid EDGE_MEMORY_KILL_RATIO: {mem_ratio}") from exc
    out["resources"] = res_data

    return out


def _drop_removed_s2_keys(data: dict[str, Any]) -> None:
    """Ignore leftover S2 sniper keys so a stale production YAML cannot crash-loop."""
    sniper = data.get("sniper_v13")
    if not isinstance(sniper, dict):
        return
    dropped = [key for key in _REMOVED_S2_SNIPER_KEYS if key in sniper]
    if not dropped:
        return
    for key in dropped:
        sniper.pop(key, None)
    logger.warning(
        "Ignoring removed S2 config keys in sniper_v13: %s. S2-SWEEP is purged; these keys are unused.",
        ", ".join(dropped),
    )


def load_config(path: str | Path | None = None) -> EdgeConfig:
    """Load, parse, override, and fail-closed validate EDGE configuration from YAML.

    Raises ConfigFileNotFoundError if the target config file does not exist.
    Raises ConfigParseError if the file contains invalid YAML.
    Raises ConfigValidationError if any constraint fails.
    """
    target_path: Path | None = None

    if path is not None:
        target_path = Path(path)
    elif env_path := os.getenv("EDGE_CONFIG_PATH"):
        target_path = Path(env_path)
    else:
        # Default resolution paths
        for candidate in (Path("config/edge.yaml"), Path("edge.yaml")):
            if candidate.is_file():
                target_path = candidate
                break

    if target_path is None or not target_path.is_file():
        raise ConfigFileNotFoundError(
            f"Configuration file not found (path: {target_path}). "
            "Set EDGE_CONFIG_PATH or create config/edge.yaml. System fails closed."
        )

    try:
        content = target_path.read_text(encoding="utf-8")
        data = yaml.safe_load(content)
    except Exception as exc:
        raise ConfigParseError(f"Failed to read/parse YAML from {target_path}: {exc}") from exc

    if not isinstance(data, dict):
        raise ConfigParseError(f"YAML configuration at {target_path} must be a mapping, got {type(data).__name__}")

    data_with_overrides = _apply_env_overrides(data)
    _drop_removed_s2_keys(data_with_overrides)
    config = _populate_dataclass(EdgeConfig, data_with_overrides)
    validate_config(config)
    return config
