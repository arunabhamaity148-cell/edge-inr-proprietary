# EDGE | INR Quant — Data Dictionary (SQLite WAL & NATS `msgspec` Schemas)

> **Exact Database Tables, Column Definitions, PRAGMAs & Binary Wire Contracts**  
> *Author: Arun — The Crypto Researcher*  
> *Synced to: `edge/store/db.py` & `edge/bus/schemas.py`*  
> *Language: Beginner-Friendly Benglish*

---

## 1. SQLite WAL Configuration (`/var/lib/edge/edge.db`)

Amader database single-file SQLite WAL mode-e chole. `edge/store/db.py`-er `get_db_connection()` protiti connection-e **exact ei 7-ta PRAGMA** set kore:

```sql
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA cache_size=-16000;          -- Max 16 MB page cache
PRAGMA journal_size_limit=33554432; -- Max 32 MB WAL file cap
PRAGMA mmap_size=0;                 -- Prevents mmap pages tripping 1GB VPS MemoryBreaker
PRAGMA busy_timeout=5000;
PRAGMA foreign_keys=ON;
```

> [!WARNING]
> **`config` Table Column Rule (`k` & `v`):**  
> Production database `/var/lib/edge/edge.db`-te `config` ebong `risk_state` table duitai **`k`** (key) ebong **`v`** (value) column use kore (`SELECT v FROM config WHERE k = ...`). Kokhono purono `key`/`value` nam diye query likhben na!

---

## 2. All SQLite Tables (`edge/store/db.py` `SCHEMA_SQL`)

### 2.1 `signals` — Master Signal & Lifecycle Table (`edge-tracker` Sole Writer)
| Column | Type | Meaning (Beginner Note) |
| :--- | :--- | :--- |
| `sig_id` | `TEXT PRIMARY KEY` | Unique signal ID (e.g. `S5-LONG-BTC_USDT-173...`). |
| `ts_utc`, `created_at` | `INTEGER` | Creation UTC ms timestamp. |
| `venue`, `pair`, `dir`, `strat_id` | `TEXT` | Venue (`coindcx`/`binance`), pair (`BTC_USDT`), `LONG`/`SHORT`, strategy (`S1`–`S6`). |
| `entry_lo`, `entry_hi`, `sl`, `initial_sl`, `entry_price` | `REAL` | Post-Only Limit Zone bounds, Stop-Loss, actual fill entry. |
| `tp1`, `tp2`, `tp3`, `r_multiple` | `REAL` | Profit targets ebong realized R-multiple. |
| `size_pct`, `approved_notional`, `approved_risk_pct` | `REAL` | Proposed & Veto-approved size/risk % (after tier & soft degraders). |
| `conf_raw`, `conf_cal`, `conf_final`, `sub_scores` | `REAL` / `TEXT` | Raw, PAVA-calibrated, final score ebong JSON sub-scores. |
| `veto_hash`, `news_clearance_id`, `ttl_s`, `state` | `TEXT` / `INTEGER` | Merkle hash, News clearance, TTL seconds, state (`PENDING`, `ACTIVE`, `TP1_HIT`, `TP2_HIT`, `SL_HIT`, `EXPIRED`, `CANCELLED`). |
| **`cohort`** | `TEXT DEFAULT ''` | **Phase 1/2 A/B Tag:** `"A"` if legacy-eligible (`conf>=0.85`, `move>=1.5%`, no demoted gate); `"B"` if unlocked by Phase 1/2 rules! |

### 2.2 `signal_execution_audit` — Slippage & Latency Telemetry (`Phase 2`)
Manual Telegram execution-er real delay ar slippage track kore **Implementation Shortfall (`is_bps`)** ber kore:

| Column | Type | Meaning & Formula |
| :--- | :--- | :--- |
| `signal_id` | `TEXT PRIMARY KEY` | Matches `signals.sig_id`. |
| `symbol`, `strategy` | `TEXT` | Pair name & strategy (`S5-VWAP`, `S6-ORB`, etc.). |
| `t_close` | `INTEGER` | 15m/1h candle close timestamp (UTC ms). |
| `t_tg` | `INTEGER` | Timestamp when Telegram card actually dispatched (after `T+15s` delay). |
| `t_ack`, `t_fill` | `INTEGER` | Trader `[ACK / FILL]` or `/fill` timestamp (UTC ms). |
| `p_signal` | `REAL` | Reference midpoint price `(entry_lo + entry_hi) / 2.0`. |
| `p_fill` | `REAL` | Actual fill price reported by trader. |
| **`is_bps`** | `REAL` | **Implementation Shortfall (bps):**<br>• `LONG`: `((p_fill - p_signal) / p_signal) * 10000`<br>• `SHORT`: `((p_signal - p_fill) / p_signal) * 10000`<br>*(Positive `is_bps` = worse fill/slippage cost; negative = filled better than midpoint!)* |
| `status` | `TEXT` | `PENDING`, `SENT`, `FILLED`, `INVALIDATED_DELAY` (aborted in `T+15s` SL breach). |

### 2.3 `kill_funnel` — Strategy & Gate Funnel Counters
Kon strategy koto-gulo raw candidate banachhe ebong kon gate-e koto-gulo reject hocche tar daily scorecard:
```sql
CREATE TABLE IF NOT EXISTS kill_funnel (
    date_utc TEXT NOT NULL,
    strategy TEXT NOT NULL,
    gate_or_stage TEXT NOT NULL, -- e.g. CAND_RAW, G11_WIDE_SPREAD, G17_NET_BTC_BETA_CAP, FIRE_T1
    count INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL,
    PRIMARY KEY (date_utc, strategy, gate_or_stage)
);
```

### 2.4 Remaining Core Tables (`edge/store/db.py`)
| Table | Primary Columns | Purpose |
| :--- | :--- | :--- |
| **`config`** | `k` (PK), `v`, `updated_at` | Persistent state (`killswitch`: `'0'`/`'1'`, `risk_override`). |
| **`risk_state`** | `k` (PK), `v`, `updated_at` | Portfolio drawdown & risk ledger flags. |
| **`fills`** | `id`, `sig_id`, `side`, `px`, `qty`, `fee`, `slip_bps`, `ts` | Raw manual execution fill records. |
| **`veto_log`** | `id`, `ts`, `rule_id`, `severity`, `detail`, `blocked_sig`, `conf_final`, `veto_hash`, `cohort` | Every Veto / Soft Reject reason shown by `/vetolog` & `/why`. |
| **`pnl_ledger`** | `id`, `ts`, `sig_id`, `venue`, `symbol`, `side`, `entry_px`, `exit_px`, `qty`, `gross_pnl_usd`, `fee_usd`, `funding_usd`, `net_pnl_usd`, `net_pnl_pct`, `r_multiple`, `date_utc`, `week_utc`, `month_utc` | Authoritative post-cost realized P&L ledger. |
| **`trade_transitions`** | `id`, `sig_id`, `prev_state`, `new_state`, `price`, `sl`, `r_multiple`, `message`, `ts` | Audit trail of `PENDING` $\to$ `ACTIVE` $\to$ `TP1_HIT`/`SL_HIT` shifts. |
| **`calib`** | `id`, `score_bucket`, `total_trades`, `wins`, `losses`, `calibrated_probability`, `updated_at` | PAVA empirical probability buckets shown by `/calib`. |
| **`tg_broadcasts`** | `sig_id` (PK), `ts`, `chat_id`, `status` | Idempotent Telegram deduplication (prevents double alerts on retry). |
| **`news_events`** | `id`, `ts`, `src`, `domain`, `tier`, `impact`, `action`, `pol`, `vel_10m`, `asset`, `ttl_min`, `ttl_s`, `summary`, `raw` | Adverse news & macro blackout log (`G15`). |
| **`metrics`** | `ts`, `rss_kb`, `lag_ms`, `feed_state`, `n_cand`, `n_fired`, `conf_hist`, `tick_rate` | Watchdog system telemetry snapshots. |

---

## 3. NATS Wire Data Contracts (`edge/bus/schemas.py` — `msgspec.Struct`)

All NATS messages use frozen `msgspec.Struct` for zero-bloat JSON/bytes decoding. New Phase 2 fields carry default values so NATS serialization stays **100% backwards-compatible**:

| Struct | Key Fields | Notes |
| :--- | :--- | :--- |
| **`Bar`** | `venue`, `symbol`, `timeframe`, `open_ts`, `close_ts`, `open`, `high`, `low`, `close`, `volume`, `is_closed`, `stale`, **`taker_buy_vol: float = 0.0`** | `taker_buy_vol` extracted from Binance kline `"V"` field for `S5`/`S6` taker imbalance. |
| **`Candidate`** | `sig_id`, `ts`, `venue`, `pair`, `dir`, `strat`, `entry_lo`, `entry_hi`, `sl`, `tp`, `tp_pct`, `risk_pct`, `notional_inr`, `conf_raw`, `sub_scores`, `ttl_s`, `max_hold_h`, `reason`, `is_futures`, `tier`, `ev_net`, `hurdle`, **`atr_15: float = 0.0`**, **`max_chase_px: float = 0.0`** | Strategies `S1`–`S6` populate `atr_15` and `max_chase_px` (`<= 0.25 ATR15`) for Limit-Zone cards. |
| **`VetoDecision`** | `sig_id`, `ts`, `passed`, `action`, `conf_raw`, `conf_cal`, `conf_final`, `penalties`, `veto_reasons`, `veto_hash`, `candidate`, `size_multiplier`, `approved_notional`, `approved_risk_pct`, **`cohort: str = ""`** | Valid `action`: `FIRE_T1`, `FIRE_T2`, `FIRE_T3`, `WATCHLIST`, `VETO`. |
| **`DepthEvent`** | `ts`, `venue`, `sym`, `spread_bps`, `depth_05pct_notional`, `best_bid`, `best_ask`, `mid` | Published from `depth20@500ms` WS updates for Gate `G11`. |
| **`MarkPriceEvent`** | `venue`, `symbol`, `mark_price`, `index_price`, `basis_bps`, `ts` | Parsed from `!markPrice@arr@1s` (including `XAUUSDT`), updates `EWMABetaTracker` & TG live mid. |
| **`FundingEvent` / `OpenInterestEvent`** | `funding_rate`, `funding_rate_ann` / `open_interest`, `open_interest_value` | Used by `G01`–`G05` & `S1`/`S4`. |
| **`FeatureEvent`** | `venue`, `symbol`, `timeframe`, `close`, `atr_14`, `rvol_20`, `rsi_14`, `ema_50`, `ema_200`, `trend_state`, `vol_state` | Emitted on closed candles by `edge-features`. |
| **`OrderFill` / `TrackerEvent`** | `sig_id`, `fill_price`, `fill_qty` / `state`, `current_price`, `current_sl`, `r_multiple` | Manual execution ack & trailing lifecycle updates. |
| **`Heartbeat` / `Kill`** | `proc`, `ts`, `rss_kb`, `lag_ms`, `status` / `state`, `reason`, `actor`, `action` | Process health (`90s` Watchdog limit) & Emergency `/kill`. |

---
*Data Dictionary Version: Phase 2 Production Baseline.*
