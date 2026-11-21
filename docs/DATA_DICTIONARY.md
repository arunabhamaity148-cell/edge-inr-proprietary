# EDGE/INR Data Dictionary & Schema Specification

## 1. Core Data Models (`edge/bus/schemas.py`)

All cross-service messages are strictly typed, memory-efficient `msgspec.Struct` definitions serialized to binary JSON/msgpack.

### Market Data Contracts

| Struct | Key Fields | Units & Types | Description |
|---|---|---|---|
| `Bar` | `symbol: str`, `open/high/low/close: float`, `volume: float`, `open_ts/close_ts: int`, `is_closed: bool` | Prices: float32/64, Timestamps: int64 ms | Single canonical closed candle. |
| `Tick` | `symbol: str`, `price: float`, `qty: float`, `side: str`, `ts: int` | Side: "buy"\|"sell", ts: int64 ms | Individual trade aggressor tick. |
| `DepthEvent` | `symbol: str`, `bid_px/ask_px: float`, `bid_qty/ask_qty: float`, `spread_bps: float`, `depth_05pct_usd: float` | Prices: float64, spread: bps, depth: USD | L2 Top-of-book and 0.5% depth snapshot. |
| `MarkPriceEvent`| `symbol: str`, `mark_price: float`, `index_price: float`, `basis_bps: float`, `ts: int` | Prices: float64, basis: bps | Perpetual mark price and basis divergence. |
| `FundingEvent` | `symbol: str`, `funding_rate: float`, `funding_time: int`, `interval_h: int` | funding_rate: signed float (e.g. 0.0001 = 1 bp) | 8-hour perpetual funding rate. |

---

### Quantitative & Feature Contracts

| Struct | Key Fields | Description |
|---|---|---|
| `FeatureEvent` | `symbol: str`, `tf: str`, `close: float`, `atr_14: float`, `rvol_20: float`, `rsi_14: float`, `ema_50/200: float`, `trend_state: str`, `vol_state: str` | Technical features emitted by FeatureEngine on closed bars. |
| `Candidate` | `sig_id: str`, `pair: str`, `dir: str`, `strat: str`, `entry_lo/hi: float`, `sl: float`, `tp: list[float]`, `tp_pct: list[float]`, `risk_pct: float`, `notional_inr: float`, `conf_raw: float`, `sub_scores: SubScores`, `ttl_s: int`, `is_futures: bool` | Raw strategy trade proposal prior to veto assessment. |
| `VetoDecision` | `sig_id: str`, `passed: bool`, `action: str`, `conf_raw: float`, `conf_cal: float`, `conf_final: float`, `size_multiplier: float`, `approved_notional: float`, `approved_risk_pct: float`, `veto_reasons: list[str]`, `veto_hash: str` | Veto Engine decision: FIRE_T1/T2/T3, DEGRADE, or VETO with Merkle audit hash. |

---

### Execution & State Management Contracts

| Struct | Key Fields | Description |
|---|---|---|
| `SignalAck` | `sig_id: str`, `state: str`, `action: str`, `px: float`, `qty: float`, `source: str`, `ts: int` | Tracker state transition acknowledgment. |
| `JournalAck` | `sig_id: str`, `action: str`, `price: float`, `qty: float`, `source: str`, `ts: int` | Trade execution log event (FILL, TP1, TP2, SL, CLOSE). |
| `OrderFill` | `sig_id: str`, `trade_id: str`, `fill_px: float`, `fill_qty: float`, `fee_inr: float`, `side: str`, `action: str` | Executed fill payload published to `edge.execution.fill`. |
| `TrackerEvent` | `sig_id: str`, `state: str`, `symbol: str`, `dir: str`, `current_price: float`, `entry_price: float`, `current_sl: float`, `tp1/tp2: float`, `r_multiple: float`, `message: str` | Position update event broadcasted to Telegram bridge. |
| `Kill` | `active: bool`, `actor: str`, `reason: str`, `ts: int` | Emergency killswitch control command. |
| `Heartbeat` | `proc_id: str`, `host: str`, `ts: int`, `rss_kb: int`, `status: str` | 5-second process health ping. |

---

## 2. NATS Subject Hierarchy

Transport utilizes Core NATS for high-throughput market feeds and durable JetStream subjects for governance and audit trails.

### Core NATS (In-Memory Ephemeral)
- `v2.bar.<venue>.<symbol>.<timeframe>`: Canonical closed bars.
- `v2.tick.<venue>.<symbol>`: Trade aggressor ticks.
- `v2.depth.<venue>.<symbol>`: L2 order book depth and spreads.
- `v2.mark.<venue>.<symbol>`: Mark and index prices.
- `v2.funding.<venue>.<symbol>`: Perpetual funding rates.
- `v2.feature.<venue>.<symbol>.<timeframe>`: Calculated indicator streams.
- `edge.health.beat`: Process telemetry heartbeats.

### JetStream Durable Streams (Retention: 24h)
- `edge.signal.>`: Candidate trade proposals.
- `edge.veto.>`: Veto Engine approvals and rejections.
- `edge.cmd.>`: Operator commands (`edge.cmd.killswitch`, `edge.cmd.override`).
- `edge.tracker.>`: Position state machine updates and tracker alerts.
- `edge.execution.>`: Order execution and manual fill events.
- `edge.journal.>`: Audit journal entries.
- `edge.news.>`: Adverse headlines and macro events.

---

## 3. SQLite Database Schema (`data/edge.db`)

All tables are optimized for single-writer append-mostly operation under WAL mode.

### Table: `signals`
Stores complete trade candidate and veto metadata.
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
Realized profit/loss audit trail.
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
Persistent system state (killswitch & risk overrides).
```sql
CREATE TABLE IF NOT EXISTS config (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at INTEGER NOT NULL
);
```

### Table: `news_events`
Persisted adverse news and macro blackout logs.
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
Process health, RAM metrics, and heartbeat logs.
```sql
CREATE TABLE IF NOT EXISTS telemetry (
    proc_id TEXT NOT NULL,
    host TEXT NOT NULL,
    rss_kb INTEGER NOT NULL,
    status TEXT NOT NULL,
    ts INTEGER NOT NULL
);
```
