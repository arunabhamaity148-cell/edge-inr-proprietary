# EDGE | INR Quant — Distributed Architecture Guide
> **Dual-VPS Topology, NATS JetStream Messaging & Process Model**  
> *Author: Arun — The Crypto Researcher*  
> *Target Deployment: 2× Ubuntu 22.04 LTS (1 GB RAM Nodes)*  
> *Language: Benglish (Romanized Bengali) with Standard Technical English Terms*

---

## 1. Dual-VPS Topology Overview

Amader system puro computational pipeline-ke duto low-cost 1 GB RAM VPS-e bhag kore diyeche:
- **VPS-A ("Alpha & Data Node"):** Ekhane high-throughput market data ingestion, candle aggregation, technical feature calculation, ebong S1–S4 alpha strategy evaluation cholchhe.
- **VPS-B ("Risk, Gate & Execution Node"):** Ekhane AutoSSH loopback tunnel, news analysis, 20-gate Veto engine, SQLite P&L state tracking, Telegram bot bridge, ebong SRE Watchdog run korchhe.

Duto node-er moddhe public internet-e kono unencrypted port open thake na. VPS-A-er NATS server sudhumatro `127.0.0.1:4222`-e bind kore, ebong VPS-B ekta persistent **AutoSSH tunnel**-er madhyome VPS-A-er port-ke local loopback-e forward kore.

```
                            [ EXTERNAL MARKET DATA ]
                         Binance USDT-M  ·  CoinDCX INR
                                        │
         ┌──────────────────────────────┴──────────────────────────────┐
         ▼                                                             ▼
 ┌───────────────────────────────────────┐   AutoSSH Tunnel    ┌───────────────────────────────────────┐
 │          VPS-A: Core Alpha           │  (Encrypted Loopback│           VPS-B: Risk & Gate          │
 │          RAM Budget: 1024 MB          │   127.0.0.1:4222)   │          RAM Budget: 1024 MB          │
 ├───────────────────────────────────────┤                     ├───────────────────────────────────────┤
 │ • edge-nats (NATS 2.10 JetStream)     │◄═══════════════════►│ • nats-tunnel (AutoSSH port forward)  │
 │ • edge-ingest (Binance WS & CoinDCX)  │                     │ • edge-news (Macro RSS & Sentiment)   │
 │ • edge-features (O(1) Ring Engine)    │                     │ • edge-veto (20 Hard/Soft Gates)      │
 │ • edge-strategist (S1-S4 Alpha Edges) │                     │ • edge-tracker (P&L Ledger & State)   │
 │                                       │                     │ • edge-tg (Telegram Command Bot)      │
 │                                       │                     │ • edge-watchdog (SRE Sentinel)        │
 └───────────────────────────────────────┘                     └───────────────────────────────────────┘
                                                                               │
                                                                               ▼
                                                                   [ AUTHORIZED TELEGRAM ]
                                                                 (Trader Manual Confirmation)
```

---

## 2. The 9 Canonical Systemd Services (Zero Phantom Orchestrator)

System-e kono fake ba phantom master script nei. Total ৯ti (9) standalone systemd services autonomous vabe run kore:

| Service Name | Host Node | MemoryMax Limit | MemoryBreaker Threshold | Process Role |
| :--- | :--- | :--- | :--- | :--- |
| **`edge-nats.service`** | VPS-A | 150 MB | N/A (Go binary) | High-speed message bus & JetStream event persistence. |
| **`edge-ingest.service`** | VPS-A | 180 MB | 180 MB RSS | Binance WebSocket & CoinDCX REST candle fetcher. |
| **`edge-features.service`** | VPS-A | 220 MB | 180 MB RSS | O(1) circular Ring buffer, rolling ATR, VWAP, Bollinger bands. |
| **`edge-strategist.service`**| VPS-A | 320 MB | 180 MB RSS | S1-S4 quantitative strategies scan kore Candidate proposal banay. |
| **`nats-tunnel.service`** | VPS-B | 50 MB | N/A (SSH daemon) | AutoSSH tunnel forwarding `VPS-B:4222` to `VPS-A:4222`. |
| **`edge-news.service`** | VPS-B | 110 MB | 180 MB RSS | RSS macro feed scraper ebong regex adverse news lexer. |
| **`edge-veto.service`** | VPS-B | 120 MB | 180 MB RSS | 20 hard risk gates, PAVA probability calibration, Merkle audit hash. |
| **`edge-tracker.service`** | VPS-B | 256 MB | 256 MB RSS | Sole-writer SQLite P&L ledger, position state machine, trailing SL. |
| **`edge-tg.service`** | VPS-B | 250 MB | 180 MB RSS | Telegram interactive bot bridge, all 19 command handlers. |
| **`edge-watchdog.service`**| VPS-B | 60 MB | 180 MB RSS | 9/9 process health ping, RSS tracker, emergency killswitch latch. |

---

## 3. Strict Memory Management & MemoryBreakers

1 GB RAM-er sosta cloud VPS-e OOM (Out Of Memory) killer theke system bachate amader du-taraf safety thake:
1. **Linux cgroup `MemoryMax` limit:** Protiti systemd unit file-e `MemoryMax` ebong `MemoryHigh` set kora thake.
2. **Application-level `MemoryBreaker`:** Python code-er moddhe `MemoryBreaker` class background thread hishabe running thake. Protiti 5 second por por process-er resident set size (RSS) memory check kore.
   - Jodi memory limit (standard service-e 180 MB, ebong `edge-tracker`-e 256 MB) cross kore, tokhon `MemoryBreaker` clean database flush kore exit code `42` diye gracefully shutdown kore.
   - Systemd unit-e `Restart=always` ebong `RestartSec=2` dewa thake, jar fole process-ti sathe sathe 2 second-er moddhe fresh clean memory niye restart hoy. Konobhabei OS OOM killer pura box freeze korte pare na.

---

## 4. NATS JetStream Message Bus & Subject Hierarchy

Microservices-gulo NATS bus-er maddhome kotha bole. Duto dhoroner message transport ache:

### ক. Core NATS (High-Throughput Ephemeral In-Memory)
High frequency data jekhane disk persistence-er dorkar nei:
- `v2.bar.<venue>.<symbol>.<tf>`: Closed 1m, 5m, 1h, 4h candles.
- `v2.tick.<venue>.<symbol>`: Trade ticks and price aggressor feeds.
- `v2.depth.<venue>.<symbol>`: L2 order book top-of-book and 0.5% depth.
- `v2.mark.<venue>.<symbol>`: Mark price and index price stream.
- `v2.funding.<venue>.<symbol>`: 8-hour perpetual funding rate.
- `v2.feature.<venue>.<symbol>.<tf>`: Calculated technical indicators.
- `edge.health.beat`: 5-second process heartbeat signals.

### খ. JetStream Durable Streams (24-Hour Disk-Backed Persistence)
Audit trail, state tracking ebong risk management-er critical events:
- `edge.signal.candidate`: Strategist theke proposed trade setups.
- `edge.veto.decision`: Veto engine theke approved (FIRE) ba rejected (VETO) decisions.
- `edge.cmd.killswitch`: Emergency shutdown and pause commands.
- `edge.tracker.event`: Position lifecycle state updates (PENDING $\to$ ACTIVE $\to$ CLOSED).
- `edge.execution.fill`: Manual fill acknowledgments.
- `edge.news.event`: High-impact adverse macro news events.

---

## 5. Data Integrity & Candle Engine Discipline

1. **Only Closed Candles (`is_closed=True`):**
   Amader indicators kokhono forming/unclosed bar-e calculate hoy na. Ingest module Binance ba CoinDCX theke candle close confirm holei tokhon `is_closed=True` diye event publish kore.
2. **Nanosecond / Millisecond Integer Timestamps:**
   Float precision loss prevent korte shob timestamps `np.int64` milliseconds hishabe store kora hoy.
3. **Circular Ring Buffers (`edge/store/ring.py`):**
   Feature engine 200-bar rolling numpy circular ring buffer maintain kore. Eta memory-te fixed thake, kono bar bar allocation ba garbage collection overhead thake na (O(1) memory and time).
4. **Symbol Normalization:**
   External exchange format (jemon `BTCUSDT` ba `B-BTC_USDT`) internally uniform canonical format-e convert kora hoy, jaate multiple venues-er moddhe basis ba premium check korte kono confusion na thake.

---

## 6. Security & Host Access Boundary

1. **Network Boundary:**
   - VPS-A-er firewall (UFW) sudhu SSH (port 22) allow kore admin IP ebong VPS-B-er jonno.
   - VPS-B-er firewall sudhu SSH allow kore admin IP-er jonno.
   - NATS port 4222 kokhono public IP-te listen kore na.
2. **AutoSSH Tunnel Reliability:**
   - VPS-B-e `nats-tunnel.service` systemd service hishabe চলে। Connection drop hole AutoSSH sathe sathe tunnel re-establish kore.
3. **Telegram Bot Authorization:**
   - Telegram bridge (`edge-tg`) shob command-e incoming message-er `from_user.id`-ke strictly `.env`-er `TELEGRAM_ADMIN_CHAT_IDS`-er shathe match kore. Kono onamika user ba unauthorized group chat admin privileges pay na.

---
*Architecture document version 2.0.0 — Fully Aligned with Dual-VPS Production.*
