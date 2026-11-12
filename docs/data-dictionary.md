# EDGE/INR Data Dictionary & Schema SSOT

Blueprint §1.4, §1.5, §1.6, §1.7 Single Source of Truth for schemas, storage, and message contracts.

---

## 1. NATS Subject Topology & Retention

| Subject | Publisher | Subscriber | Payload | QoS / Retention |
|---|---|---|---|---|
| `edge.signal.candidate` | P4: strategist | P7: veto | `Candidate` (~2 KB JSON) | JetStream, max age 1h, backpressure 50 |
| `edge.veto.decision` | P7: veto | P8: tg.bridge, P9: watchdog | `VetoDecision` | JetStream, max age 24h |
| `edge.news.event` | P6: sentiment | P7: veto | `NewsEvent` | JetStream, max age 24h |
| `edge.health.beat` | all processes | P9: watchdog | `Heartbeat` | Core NATS (no JS overhead) |
| `edge.health.degraded` | all processes | P9: watchdog | `Heartbeat` | Core NATS |
| `edge.cmd.killswitch` | P8/P9 | P4, P7 | `Kill` | JetStream, max age 7d |
| `edge.journal.ack` | P8: tg.bridge | P9: watchdog | `JournalAck` | JetStream, max age 30d |

---

## 2. Core Msgspec Struct Contracts

### 2.1 `Bar`
```python
venue: str  # "binance" | "coindcx"
symbol: str  # "BTCUSDT" | "BTCINR"
timeframe: str  # "1m" | "5m" | "15m" | "1h" | "4h"
open_ts: int  # UTC ms at open
close_ts: int  # UTC ms at close
open: float
high: float
low: float
close: float
volume: float
quote_volume: float
trades: int
is_closed: bool
stale: bool  # Blueprint A3: never interpolate
version: str = "1.0.0"
```

### 2.2 `Candidate`
```python
sig_id: str
ts: int  # UTC ms
venue: str  # "coindcx"
pair: str  # "BTC/INR"
dir: str  # "LONG" | "SHORT"
strat: str  # "S1-BASIS" | "S2-SWEEP" | "S3-COIL" | "S4-POSN"
ver: str
entry_lo: float
entry_hi: float
sl: float
tp: list[float]  # [tp1, tp2, tp3]
tp_pct: list[float]  # [0.5, 0.3, 0.2]
risk_pct: float
notional_inr: float
conf_raw: float
sub_scores: SubScores
ttl_s: int
max_hold_h: int
reason: str
inval: list[str]
feature_vector: list[float]  # 64-float vector
version: str = "1.0.0"
```

### 2.3 `VetoDecision`
```python
sig_id: str
ts: int
passed: bool
action: str  # "FIRE_FULL" | "FIRE_HALF" | "WATCHLIST" | "VETO"
conf_raw: float
conf_cal: float
conf_final: float
sub_scores: SubScores
penalties: dict[str, float]
veto_reasons: list[str]
veto_hash: str  # Merkle hash
news_clearance_id: str
candidate: Candidate | None
size_multiplier: float
version: str = "1.0.0"
```

---

## 3. SQLite Storage Schema (VPS-B `data/edge.db`)

- **`signals`**: Fired and evaluated trade candidate history.
- **`fills`**: Real human execution fills, prices, quantities, and slippage.
- **`veto_log`**: Every gate evaluation and rejection reason for anti-overfit audits.
- **`news_events`**: Normalized news headlines, polarity, tier, and velocity.
- **`metrics`**: System telemetry, memory usage, loop lag, and candidate rates.
- **`calib`**: Reliability diagram bins for isotonic calibration monitoring.
- **`config`**: Key-value operational overrides.

---

## 4. Parquet Partitioning Hierarchy (VPS-A `data/parquet`)

```
data/parquet/{venue}/{symbol}/{yyyy}/{mmdd}.parquet
```
- Format: Apache Parquet compressed with `zstd`.
- Precision: `float32` for features/prices; `int64` for UTC millisecond timestamps; `bool` for stale flags.
- Retention: 90 days hot on VPS-A, compressed archive (`tar.zst`) thereafter.
