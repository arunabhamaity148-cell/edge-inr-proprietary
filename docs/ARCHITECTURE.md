# Architecture

Two 1 GB Oracle VPS nodes. Market data and scanners stay on VPS-A. Risk, SQLite, Telegram, and the watchdog stay on VPS-B.

## Service map

### VPS-A (`amd-micro-1`)

| Unit | Entry | MemoryHigh | MemoryMax |
|---|---|---:|---:|
| `edge-nats` | `nats-server -c /etc/edge/nats.conf` | — | 64M |
| `edge-ingest` | `python -m edge.ingest.main` | 180M | 200M |
| `edge-features` | `python -m edge.features.main` | 140M | 160M |
| `edge-strategist` | `python -m edge.strategist.main` | 190M | 220M |

Sum of MemoryMax: 644M.

### VPS-B (`amd-micro-2`)

| Unit | Entry | MemoryHigh | MemoryMax |
|---|---|---:|---:|
| `nats-tunnel` | AutoSSH `-L 4222:127.0.0.1:4222` | 20M | 32M |
| `edge-news` | `python -m edge.news.main` | 90M | 110M |
| `edge-veto` | `python -m edge.veto.main` | 105M | 125M |
| `edge-tracker` | `python -m edge.tracker.main` | 240M | 320M |
| `edge-tg` | `python -m edge.tg.main` | 220M | 280M |
| `edge-watchdog` | `python -m edge.health.main` | 75M | 90M |

Sum of MemoryMax: 957M. Owner-reported VPS-B RAM is about 451–479 MB. Tracker RSS is about 190 MB and Telegram RSS is about 189 MB. Those baselines need breaker thresholds above 190 MB.

Python units set `MALLOC_ARENA_MAX=2`, `WorkingDirectory=/opt/edge`, and `EnvironmentFile=/opt/edge/.env`. `MemoryBreaker` resolves its limit from the live cgroup cap first, then service env, `EDGE_MEMORY_MAX_MB`, config, then a default. It exits 42 only above that threshold. Repo units say `User=trader`; live hosts may run as `ubuntu`.

## Data path

```
Binance USDT-M WS + CoinDCX ticks
        -> edge-ingest
        -> NATS (loopback, tunnel to VPS-B)
        -> edge-features (closed bars)
        -> edge-strategist (S1–S6)
        -> edge-veto (G01–G20)
        -> edge-tracker PENDING
        -> edge-tg card (T2 suppressed; S4 dropped)
        -> manual /fill
        -> edge-tracker ACTIVE / TP / SL
```

S4 is disabled in the strategist. The YAML flag `ab_s4_enabled` is left `true` and ignored. Tracker and Telegram still drop any S4 payload that arrives.

## NATS

`deploy/nats.conf` binds `127.0.0.1:4222` and monitoring `127.0.0.1:8222`. JetStream store is `/var/lib/edge/jetstream` with `max_mem_store: 32MB` and `max_file_store: 256MB`. Authorization is not configured.

Subjects used by the live path include:

- Core: `v2.tick.*`, `v2.depth.*`, `v2.mark.*`, `v2.feature.*`, `edge.health.beat`
- JetStream: `edge.signal.candidate`, `v2.signal`, `edge.veto.decision`, `v2.veto`, `edge.execution.fill`, `edge.journal.ack`, `edge.tracker.event`, `edge.cmd.killswitch`, `edge.news.event`

## SQLite

Path: `/var/lib/edge/edge.db`.

`edge/store/db.py` applies these PRAGMAs on connections. `cache_size` comes from `config/edge.yaml` `db.cache_size`:

```
busy_timeout=10000
journal_mode=WAL
synchronous=NORMAL
cache_size=-8000
journal_size_limit=33554432
mmap_size=0
foreign_keys=ON
```

Writers are scoped: tracker owns `signals` / `pnl_ledger` lifecycle, veto owns `veto_log` / `kill_funnel`, Telegram owns `signal_execution_audit`.

## Runtime constraints

- Production scanners use NumPy arrays and ring buffers. Pandas is not imported on the service path.
- Ingest writes daily parquet under the configured data directory.
- Watchdog heartbeat timeout is 90 seconds. Canonical heartbeat names are the nine processes in `CANONICAL_PROCESSES`.
