# EDGE | INR Quant — Data Dictionary & Message Schema Specification
> **Data Contracts, NATS Event Hierarchy & SQLite Database Schema**  
> *Author: Arun — The Crypto Researcher*  
> *Language: Benglish (Romanized Bengali) with Standard Technical English Terms*

---

## 1. Core Data Models (`edge/bus/schemas.py`)

Amader system-e microservices-er moddhe data exchange-er jonno memory-efficient ebong ultra-fast `msgspec.Struct` use kora hoy. Shob model strictly typed ebong binary serialization support kore.

### ক. Market Data Contracts (Bazaarer Data Models)

| Struct Name | Primary Fields & Types | Units / Format | Description |
| :--- | :--- | :--- | :--- |
| **`Bar`** | `symbol: str`<br>`open, high, low, close: float`<br>`volume: float`<br>`open_ts, close_ts: int`<br>`is_closed: bool` | Prices in USDT/INR<br>Timestamps in ms (`np.int64`) | Single canonical closed candle. Sudhu `is_closed=True` candle indicators calculate korte use hoy. |
| **`Tick`** | `symbol: str`<br>`price: float`<br>`qty: float`<br>`side: str`<br>`ts: int` | Side: `"buy"` \| `"sell"`<br>Timestamp: ms | Real-time aggressor trade execution tick. |
| **`DepthEvent`** | `symbol: str`<br>`bid_px, ask_px: float`<br>`bid_qty, ask_qty: float`<br>`spread_bps: float`<br>`depth_05pct_usd: float` | Spread in basis points<br>Depth in USD | L2 Order book top-of-book ebong $\pm 0.5\%$ depth snapshot. Liquidity check-e use hoy. |
| **`MarkPriceEvent`**| `symbol: str`<br>`mark_price: float`<br>`index_price: float`<br>`basis_bps: float`<br>`ts: int` | Basis in bps | Perpetual mark price ebong spot index price divergence event. |
| **`FundingEvent`** | `symbol: str`<br>`funding_rate: float`<br>`funding_time: int`<br>`interval_h: int` | Signed float (e.g. `0.0001` = 1 bp) | 8-hour perpetual funding rate snapshot. |

---

### খ. Quantitative & Feature Contracts (Alpha Models)

| Struct Name | Primary Fields & Types | Description |
| :--- | :--- | :--- |
| **`FeatureEvent`** | `symbol: str`<br>`tf: str`<br>`close: float`<br>`atr_14: float`<br>`rvol_20: float`<br>`rsi_14: float`<br>`ema_50, ema_200: float`<br>`trend_state, vol_state: str` | Technical features emitted by FeatureEngine on closed bars (O(1) Ring buffer theke calculated). |
| **`Candidate`** | `sig_id: str`<br>`pair: str`<br>`dir: str` (`"LONG"` \| `"SHORT"`)<br>`strat: str` (`"s1_basis"`, `"s2_sweep"`, etc.)<br>`entry_lo, entry_hi: float`<br>`sl: float`<br>`tp: list[float]`<br>`risk_pct: float`<br>`conf_raw: float`<br>`ttl_s: int` | Raw strategy trade proposal prior to Veto Engine evaluation. |
| **`VetoDecision`** | `sig_id: str`<br>`passed: bool`<br>`action: str` (`"FIRE_T1"`, `"FIRE_T2"`, `"FIRE_T3"`, `"VETO"`)<br>`conf_final: float`<br>`size_multiplier: float`<br>`approved_notional: float`<br>`veto_reasons: list[str]`<br>`veto_hash: str` | Veto Engine decision containing cryptographic Merkle audit hash and calibrated probability. |

---

### গ. Execution & State Lifecycle Contracts

| Struct Name | Primary Fields & Types | Description |
| :--- | :--- | :--- |
| **`OrderFill`** | `sig_id: str`<br>`trade_id: str`<br>`fill_px: float`<br>`fill_qty: float`<br>`fee_inr: float`<br>`side: str`<br>`action: str` | Manual fill payload published from Telegram bot to `edge.execution.fill`. |
| **`TrackerEvent`** | `sig_id: str`<br>`state: str` (`"PENDING"`, `"ACTIVE"`, `"CLOSED"`)<br>`symbol: str`<br>`dir: str`<br>`current_price: float`<br>`entry_price: float`<br>`current_sl: float`<br>`r_multiple: float` | Trade state machine update event broadcasted to Telegram bridge. |
| **`Kill`** | `active: bool`<br>`actor: str`<br>`reason: str`<br>`ts: int` | Emergency master killswitch control payload. |
| **`Heartbeat`** | `proc_id: str`<br>`host: str`<br>`ts: int`<br>`rss_kb: int`<br>`status: str` | 5-second health ping from all 9 canonical services to Watchdog. |

---

## 2. NATS JetStream Subject Hierarchy

Transport layer-e duto specific NATS plane ache:

### ক. Core NATS (In-Memory Ephemeral Topics)
Ultra-high frequency data, kono disk persistence lage na:
- `v2.bar.<venue>.<symbol>.<tf>`: 1m, 5m, 1h, 4h closed bars.
- `v2.tick.<venue>.<symbol>`: Trade execution ticks.
- `v2.depth.<venue>.<symbol>`: L2 order book top depth.
- `v2.mark.<venue>.<symbol>`: Mark price & basis.
- `v2.funding.<venue>.<symbol>`: Funding rate updates.
- `v2.feature.<venue>.<symbol>.<tf>`: Indicator calculated streams.
- `edge.health.beat`: Telemetry heartbeats.

### খ. JetStream Persistent Streams (24-Hour Disk-Backed Retention)
State transitions ebong audit trail records:
- `edge.signal.candidate`: Strategy proposal candidate queue.
- `edge.veto.decision`: Veto engine approval/rejection decisions.
- `edge.cmd.killswitch`: Emergency control commands.
- `edge.tracker.event`: Position lifecycle events.
- `edge.execution.fill`: Verified order fills.
- `edge.news.event`: Adverse macro headlines.

---

## 3. SQLite Database Schema (`data/edge.db`)

Puro persistent state single centralized SQLite database-e WAL mode-e store hoy.

### Table: `signals`
Proposed ebong approved candidate signals-er master table.
```sql
CREATE TABLE IF NOT EXISTS signals (
    sig_id TEXT PRIMARY KEY,
    state TEXT NOT NULL DEFAULT 'PENDING',
    venue TEXT NOT NULL,
    symbol TEXT NOT NULL,
    dir TEXT NOT NULL,
    strat TEXT NOT NULL,
    entry_lo REAL,
    entry_hi REAL,
    entry_price REAL,
    initial_sl REAL,
    current_sl REAL,
    tp1 REAL,
    tp2 REAL,
    tp1_pct REAL DEFAULT 0.50,
    tp2_pct REAL DEFAULT 0.30,
    approved_notional REAL,
    approved_risk_pct REAL,
    conf_final REAL,
    sub_scores TEXT,
    veto_reasons TEXT,
    veto_hash TEXT,
    fill_ts INTEGER,
    close_ts INTEGER,
    created_ts INTEGER NOT NULL,
    updated_ts INTEGER NOT NULL
);
```

### Table: `pnl_ledger`
Realized profit/loss, Indian 30% tax, 1% TDS ebong fee audit trail.
```sql
CREATE TABLE IF NOT EXISTS pnl_ledger (
    trade_id TEXT PRIMARY KEY,
    sig_id TEXT NOT NULL,
    symbol TEXT NOT NULL,
    dir TEXT NOT NULL,
    entry_px REAL NOT NULL,
    exit_px REAL NOT NULL,
    notional_inr REAL NOT NULL,
    realized_pnl_inr REAL NOT NULL,
    fees_inr REAL NOT NULL,
    funding_inr REAL NOT NULL,
    r_multiple REAL NOT NULL,
    close_reason TEXT NOT NULL,
    ts INTEGER NOT NULL
);
```

### Table: `config`
Persistent system state flags (Killswitch & Risk multiplier overrides).
```sql
CREATE TABLE IF NOT EXISTS config (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at INTEGER NOT NULL
);
```

### Table: `news_events`
Adverse news headlines ebong regulatory blackout logs.
```sql
CREATE TABLE IF NOT EXISTS news_events (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    category TEXT NOT NULL,
    urgency TEXT NOT NULL,
    affected_tokens TEXT,
    action TEXT,
    ttl_s INTEGER,
    summary TEXT,
    ts INTEGER NOT NULL
);
```

### Table: `telemetry`
Process health, RSS memory usage ebong watchdog heartbeats.
```sql
CREATE TABLE IF NOT EXISTS telemetry (
    proc_id TEXT NOT NULL,
    host TEXT NOT NULL,
    rss_kb INTEGER NOT NULL,
    status TEXT NOT NULL,
    ts INTEGER NOT NULL
);
```

---
*Data Dictionary version 2.0.0 — Fully Verified for Dual-VPS Production.*
