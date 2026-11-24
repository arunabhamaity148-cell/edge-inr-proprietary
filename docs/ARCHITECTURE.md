# EDGE | INR Quant — Distributed Architecture & 1GB RAM Engineering

> **How 15 Crypto/Gold Pairs Run Smoothly Inside Dual 1GB RAM Oracle Cloud VPS Nodes**  
> *Author: Arun — The Crypto Researcher*  
> *Target Nodes: `amd-micro-1` (VPS-A Core Alpha) & `amd-micro-2` (VPS-B Risk, Gate & Telegram)*  
> *Language: Beginner-Friendly Benglish*

---

## 1. Dual-VPS Topology: Duto Alada Server Keno?

Ekta 1 GB RAM cloud server-e market data download kora, chart indicator banano, database-e lekha, news scrape kora, ar Telegram bot chalano — shob ekshathe korte gele memory full hoye server hang (`OOM Killer`) hoye jay. Tai amader system **duto 1 GB VPS**-e kaj bhag kore ney:

1. **VPS-A (`amd-micro-1` — "Core Alpha & Data Node"):**  
   Ekhane **speed ar throughput** important. Binance ar CoinDCX theke real-time ticks, depth, ebong candle ashe; indicator compute hoy; ebong `S1–S6` strategies potential trade candidate khuje bar kore.
2. **VPS-B (`amd-micro-2` — "Risk, Gate, Storage & Bot Node"):**  
   Ekhane **safety ar persistence** important. News guard, 20-ta Veto Gate, 6-Cluster + BTC-Beta Risk Cap, SQLite WAL database (`/var/lib/edge/edge.db`), Telegram Bot (`edge-tg`), ebong Watchdog ekhane thake.

```
                           [ EXTERNAL DATA SOURCES ]
                 Binance Futures WSS (15 Pairs) · CoinDCX Feeds
                                       │
         ┌─────────────────────────────┴─────────────────────────────┐
         ▼                                                           ▼
┌─────────────────────────────────────┐    AutoSSH Tunnel   ┌─────────────────────────────────────┐
│       VPS-A (amd-micro-1): Core     │     (Encrypted      │       VPS-B (amd-micro-2): Gate     │
│       Total Budget: 1024 MB RAM     │    127.0.0.1:4222)  │       Total Budget: 1024 MB RAM     │
├─────────────────────────────────────┤                     ├─────────────────────────────────────┤
│ 1. edge-nats     (Max  64 MB)       │◄═══════════════════►│ • nats-tunnel   (SSH loopback)      │
│ 2. edge-ingest   (Max 200 MB)       │                     │ 5. edge-news    (Max 110 MB)        │
│ 3. edge-features (Max 160 MB)       │                     │ 6. edge-veto    (Max 125 MB)        │
│ 4. edge-strategist (Max 220 MB)     │                     │ 7. edge-tracker (Max 160 MB)        │
│                                     │                     │ 8. edge-tg      (Max 250 MB)        │
│                                     │                     │ 9. edge-watchdog(Max  90 MB)        │
└─────────────────────────────────────┘                     └─────────────────────────────────────┘
```

**Security Note:** Public internet-e NATS port `4222` kokhono open thake na. VPS-A-te `nats-server` sudhu `127.0.0.1:4222`-e listen kore, ebong VPS-B-er `nats-tunnel.service` SSH key authentication diye encrypted tunnel kore seta nijer `127.0.0.1:4222`-te niye ashe.

---

## 2. 1GB RAM Engineering Secrets (Kivabe 15 Pair <250MB Python RSS-e Chole?)

Beginner-der prothom proshno hoy: *"Python diye 15-ta crypto pair-er real-time orderbook ar candle process korte toh 2–3 GB RAM lagar kotha — ekhane <250 MB-te chole kivabe?"*

Er pichone 5-ta specific engineering guardrail kaj kore:

### 1) `depth20@500ms` Instead of `depth20@100ms`
- **Ager problem:** Orderbook snapshot jodi protiti 100 millisecond-e (second-e 10 bar) ashe ebong 15-ta pair thake, tahole second-e 150-ta JSON packet parse hoy — ete Python Garbage Collector (GC) ar CPU overload hoye jay.
- **Solution (`edge/ingest/binance.py`):** Amra `depth20@500ms` (second-e 2 bar) use kori. Ete **WS CPU ebong memory allocation ~5x kome jay**, kintu manual Telegram execution (15–45 second horizon)-er accuracy ek binduo kome na.

### 2) Combined `!markPrice@arr@1s` Stream (Stay Well Under 200 WS Streams)
- **Ager problem:** Protiti pair-er jonno alada `<sym>@markPrice@1s` subscribe korle stream count bere jay, ebong pair barale Binance-er per-connection stream limit (`200`) kachakachi chole ashe.
- **Solution (`edge/ingest/binance.py`):** `/market` socket-e ekta single global `!markPrice@arr@1s` stream thake, ja protiti second-e Binance-er shob symbol array akare pathay (including TradFi tokenized gold **`XAUUSDT`**).
  - `BinanceFeed._active_symbols_upper` O(1) hash-set lookup kore sudhu amader active 15-ta symbol filter kore ney, baki shob ignore kore.
  - Malformed ba non-finite frames safely skip kore warning log hoy (zero crash).
  - Total stream count: `/market`-e `15 × 2 (15m/1h etc. active tf) + !markPrice@arr@1s + !forceOrder@arr` ebong `/public`-e `15 × depth20@500ms` — Binance-er `200`-stream limit theke onek niche!

### 3) Pure-Python `__slots__` & O(1) State (Zero `pandas` Runtime Bloat)
- **`pandas` completely banned:** Ekta simple `import pandas` kortei 80–120 MB RAM khete shuru kore ebong DataFrame copy korle memory spike hoy.
- **O(1) Accumulators:** Phase 2-er shob notun quant module (`edge/strategies/confluence.py`, `edge/strategies/s5_vwap.py`, `edge/strategies/s6_orb.py`, `edge/veto/risk_caps.py`) **100% pure Python** (`__slots__`, `collections.deque`, `math`, `zoneinfo`) diye lekha — **zero `pandas` ebong zero `numpy`**.
- **Keno `__slots__`?** Sadharon Python object protiti instance-e ekta internal `__dict__` dictionary banay (~100–240 bytes extra per object). `__slots__` dile oi dictionary toiri hoy na, memory consumption 40–60% kome jay ebong attribute lookup faster hoy.
- **Welford / EWMA O(1) Memory:** 100-ta candle-er array bar bar store na kore, `EWMAStandardizer` ebong `EWMABetaTracker` sudhu running `mean` ar `var`/`cov` number duto memory-te rakhe (`O(1)` memory!).

### 4) `msgspec` + `uvloop` + `MALLOC_ARENA_MAX=2`
- **`msgspec.Struct`:** JSON parse/encode korte standard `json` ba `pydantic`-er cheye ~5–10x fast ebong ultra-low memory allocate kore.
- **`MALLOC_ARENA_MAX=2`:** Linux glibc default-e CPU core onujayi onek memory arena allocate kore, ja Python process-er virtual/RSS footprint bariye dey. Systemd unit file-e `MALLOC_ARENA_MAX=2` set kora thake memory tight rakhar jonno.

### 5) SQLite WAL Memory Caps (`edge/store/db.py` & `config/edge.yaml`)
Every single SQLite connection (`get_db_connection`) ei 7-ta mandatory PRAGMA execute kore:

```sql
PRAGMA journal_mode = WAL;          -- Concurrent readers while edge-tracker writes
PRAGMA synchronous = NORMAL;        -- Fast commits without risking DB corruption
PRAGMA busy_timeout = 5000;         -- 5s wait before SQLITE_BUSY error
PRAGMA foreign_keys = ON;
PRAGMA cache_size = -16000;         -- Negative maney KiB: Page cache strictly <= 16 MB!
PRAGMA journal_size_limit = 33554432; -- WAL file growth strictly <= 32 MB!
PRAGMA mmap_size = 0;               -- Memory-mapped I/O DISABLED!
```

> [!IMPORTANT]
> **Beginner Question: `PRAGMA mmap_size = 0` keno eto critical?**  
> SQLite-e `mmap` on thakle Linux kernel database file-er boro ekta onsho process-er resident memory/shared pages-e map kore. Tar fole `edge-tracker`-er reported RSS memory dekhte dekhte **160–256 MB** cross kore fele, ebong amader `MemoryBreaker` vabe process memory leak korche — tai bar bar restart hoy! `mmap_size = 0` + `cache_size = -16000` dile SQLite cleanly 16 MB page cache-ei thake ebong OOM/restart loop kokhono hoy na.

---

## 3. All Canonical Systemd Services & Exact Memory Caps (`deploy/*.service`)

| Service Unit | Node | `MemoryHigh` | `MemoryMax` | Core Responsibility |
| :--- | :--- | :---: | :---: | :--- |
| **`edge-nats.service`** | VPS-A | — | **64M** | Go-based NATS v2.10.22 server + JetStream (64MB mem / 64MB file store). |
| **`edge-ingest.service`** | VPS-A | 180M | **200M** | Binance Futures `/public` (`depth20@500ms`) & `/market` (`kline`, `!markPrice@arr@1s`, `!forceOrder@arr`) + CoinDCX ingest. |
| **`edge-features.service`** | VPS-A | 140M | **160M** | O(1) circular ring buffers calculating `ATR`, `RVOL`, `EMA50/200`, `BB`, `RSI` on closed bars only. |
| **`edge-strategist.service`** | VPS-A | 190M | **220M** | Runs `S1–S6` scanners + Hybrid ATR Hurdle + Soft-Confluence -> publishes `Candidate`. |
| **`nats-tunnel.service`** | VPS-B | — | — | `autossh` encrypted tunnel forwarding `VPS-B 127.0.0.1:4222` $\to$ `VPS-A 127.0.0.1:4222`. |
| **`edge-news.service`** | VPS-B | 90M | **110M** | RSS feed scraper & regex lexicon; **can ONLY veto** adverse macro/coin news (Axiom A7). |
| **`edge-veto.service`** | VPS-B | 105M | **125M** | Evaluates `G01–G20` gates, 6-Cluster & Net BTC-Beta Caps, PAVA calibration, Cohort A/B & Kill-Funnel. |
| **`edge-tracker.service`** | VPS-B | 135M | **160M** | **Sole authorized SQLite writer** for `signals` / `pnl_ledger`; manages TP1/TP2/BE/SL & stale expiry. |
| **`edge-tg.service`** | VPS-B | 200M | **250M** | Aiogram 3 Telegram bot, `T+15s` delay check, Limit-Zone cards, live mid tracking & `signal_execution_audit`. |
| **`edge-watchdog.service`** | VPS-B | 75M | **90M** | Monitors heartbeats (`90s` timeout) ebong RSS health; triggers fail-closed `/kill` on silent failures. |

*(Every Python service also runs an in-process `MemoryBreaker` guard — RSS breach korle DB cleanly flush kore Exit Code `42` diye shutdown hoy ebong systemd 5 second-er moddhe fresh restart kore.)*

---

## 4. NATS Messaging Topology (`edge/bus/subjects.py`)

| Channel Type | Subject Pattern | Purpose & Characteristics |
| :--- | :--- | :--- |
| **Core NATS (RAM Only)** | `v2.tick.<venue>.<sym>` | High-frequency trade ticks (drop-on-overflow, zero disk write). |
| **Core NATS (RAM Only)** | `v2.depth.<venue>.<sym>` | Top-of-book spread (bps) & 0.5% orderbook depth (`depth20@500ms`). |
| **Core NATS (RAM Only)** | `v2.mark.<venue>.<sym>` | Mark price, index price & basis bps from `!markPrice@arr@1s`. |
| **Core NATS (RAM Only)** | `v2.feature.<venue>.<sym>.<tf>` | Closed-candle indicators (`ATR`, `RVOL`, `trend_state`, `vol_state`). |
| **Core NATS (RAM Only)** | `edge.health.beat` | Service heartbeats monitored by `edge-watchdog` & `/status`. |
| **JetStream (Durable 24h)** | `edge.signal.candidate` / `v2.signal` | Strategist (`P4`) proposed setups waiting for Veto (`P7`). |
| **JetStream (Durable 24h)** | `edge.veto.decision` / `v2.veto` | Veto results (`FIRE_T1`, `FIRE_T2`, `WATCHLIST`, `VETO`) with Merkle hash & Cohort tag. |
| **JetStream (Durable 24h)** | `edge.execution.fill` · `edge.journal.ack` | Manual `[ACK / FILL]`, `/fill`, `/tp`, `/sl`, `/close` updates from Telegram (`P8`). |
| **JetStream (Durable 24h)** | `edge.tracker.event` | Live TP1 / TP2 / SL / BE / EXPIRED alerts from Tracker (`A8`) to Telegram (`P8`). |
| **JetStream (Durable 24h)** | `edge.cmd.killswitch` · `edge.news.event` | Master emergency halt (`Kill`) & structural adverse macro news vetoes. |

---

*Architecture Version: Phase 2 Production Baseline (`edge-inr-proprietary`).*
