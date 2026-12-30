# Data dictionary

Synced to `edge/store/db.py` and `edge/bus/schemas.py`.

## SQLite PRAGMAs

Applied by `get_db_connection()`:

| PRAGMA | Value |
|---|---|
| `busy_timeout` | 10000 |
| `journal_mode` | WAL |
| `synchronous` | NORMAL |
| `cache_size` | -8000 |
| `journal_size_limit` | 33554432 |
| `mmap_size` | 0 |
| `foreign_keys` | ON |

`config` and `risk_state` use columns `k` and `v`.

## Tables

| Table | Role |
|---|---|
| `signals` | Signal lifecycle. Tracker is the writer. |
| `fills` | Manual fill rows. |
| `trade_transitions` | State changes. |
| `pnl_ledger` | Realized PnL. |
| `veto_log` | Veto reasons for `/vetolog` and `/why`. |
| `kill_funnel` | Per-day strategy/gate counters, including `S4_SHADOW_ONLY`. |
| `signal_execution_audit` | T+15s send, fill, `is_bps`, `INVALIDATED_DELAY`. |
| `tg_broadcasts` | Telegram send dedupe. |
| `news_events` | News / macro log. |
| `calib` | Calibration buckets. |
| `config` | Killswitch and risk override. |
| `risk_state` | Risk ledger flags. |
| `metrics` | Watchdog snapshots. |

`signal_execution_audit.is_bps`:

- LONG: `((p_fill - p_signal) / p_signal) * 10000`
- SHORT: `((p_signal - p_fill) / p_signal) * 10000`

## NATS structs

Messages are `msgspec.Struct` values. Important types: `Bar`, `Candidate`, `VetoDecision`, `DepthEvent`, `MarkPriceEvent`, `FundingEvent`, `OpenInterestEvent`, `FeatureEvent`, `OrderFill`, `TrackerEvent`, `Heartbeat`, `Kill`.

`Heartbeat.status` may be `OK` or `DEGRADED`. Features and strategist mark `DEGRADED` when loop lag exceeds 120 seconds.
