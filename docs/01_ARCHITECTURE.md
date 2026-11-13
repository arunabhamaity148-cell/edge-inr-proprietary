# Document 01: System Architecture & Infrastructure (Benglish)

Ei document-e amra bujhbo amader trading bot-er hardware, network, ar software structure kivabe toiri kora hoyeche.

---

## 1. Keno Duto VPS Lage? (Why 2 VPS?)

Amader trading system-ke **2-Node Architecture**-e banano hoyeche karon:
1. **Memory Protection (1GB RAM Rule):** Oracle Cloud-er free tier VPS-e matro 1GB RAM thake. Jodi sob services (data stream, database, AI scanners, Telegram bot) ekta VPS-e run kortam, tobe RAM sesh hoye system crash (Out of Memory - OOM Kill) hoye jeto!
2. **Blast Radius Separation (Suraksha):** Data ingestion ar strategy scanner (VPS A) jodi kono karone heavy CPU load ney, tobe Gate, Risk, ar Telegram bot (VPS B) safe thakbe. Risk engine kokhono hang hobe na!
3. **Fail-Closed Design:** VPS A jodi kono karone down hoye jaay, VPS B-r Veto engine instant bujhe jabe je data asche na, ar sathe sathe sob trading halt kore debe!

---

## 2. Complete High-Level Architecture Diagram

```
┌────────────────────────────────────────────────────────────────────────┐
│                        VPS A: CORE (edge-core)                         │
│                                                                        │
│   Binance WS / REST                CoinDCX WS / REST                   │
│          │                                 │                           │
│          ▼                                 ▼                           │
│   [A1: Feed Steward]  ───────────────► Ingestion Ring Buffer (Float32) │
│   (MCP-CCXT Client)                                │                   │
│                                                    ▼                   │
│                                           [A2: Alpha Researcher]       │
│                                           • S1: Basis Reversion        │
│                                           • S2: Liquidity Sweep        │
│                                           • S3: Coil Expansion         │
│                                           • S4: Leverage Fade          │
│                                                    │                   │
│                                                    ▼                   │
│                                           [A5: Cost Modeler]           │
│                                           • Fees, Spread, Slippage     │
│                                           • 1% TDS + 31.2% Tax Drag    │
│                                                    │                   │
│                                                    ▼                   │
│                                           Candidate Message (~2 KB)    │
└────────────────────────────────────────────────────┬───────────────────┘
                                                     │
                                                     │ NATS JetStream
                                                     │ Port 4222
                                                     │ (AutoSSH Encrypted Tunnel)
                                                     │
┌────────────────────────────────────────────────────▼───────────────────┐
│                        VPS B: GATE (gate)                              │
│                                                                        │
│   [A0: Cognitive Orchestrator] ◄── Heartbeat & Swarm Health Sentinel   │
│                 │                                                      │
│                 ▼                                                      │
│   [A6: Context Analyst] ──► Macro Calendar (FOMC/CPI) & FII/DII Flows  │
│                 │                                                      │
│                 ▼                                                      │
│   [A4: Risk & Veto Architect] ── 20-Gate Deterministic Stack (G0-G6)   │
│                 │                                                      │
│                 ├── VETO? ────► Logged in SQLite (veto_log)            │
│                 │                                                      │
│                 └── PASS? ────► Calibrated Confidence >= 0.80          │
│                                        │                               │
│                                        ▼                               │
│                        [A9: Eval Curator & Dispatcher]                 │
│                        • Invariant Check                               │
│                        • Interactive Buttons Generate                  │
│                                        │                               │
│                                        ▼                               │
│                             Telegram Signal Broadcast                  │
│                                        │                               │
│                                        ▼                               │
│                        [A8: Ledger & Trade Tracker]                    │
│                        • SQLite (/var/lib/edge/edge.db)                │
│                        • Real-time Price Tracker against MCP           │
│                        • TP1 -> Move SL to Breakeven                   │
│                        • TP2 -> Trail SL to TP1                        │
│                                                                        │
│   [A7: SRE & Watchdog] ◄────── Memory & Process Lag Monitor (<320MB)   │
└────────────────────────────────────────────────────────────────────────┘
```

---

## 3. NATS Message Bus: Shob Agent-er Telepathy

NATS holo ekta ultra-fast, zero-overhead message bus. ETA kono heavy database noy, eta shudhu ekta process theke onno process-e microsecond speed-e message pathay.

### Main NATS Subjects (Channels):
1. `edge.signal.candidate`: VPS A theke VPS B-te candidate signals pathanor jonno. (JetStream enabled, 1-hour retention).
2. `edge.veto.decision`: Veto engine candidate check kore decision publish kore (`FIRE_FULL`, `FIRE_HALF`, ba `VETO`).
3. `edge.news.event`: News analysis engine sentiment data publish kore.
4. `edge.tracker.event`: Trade Tracker agent live price dekhe TP1, TP2, SL, Breakeven alert publish kore.
5. `edge.health.beat`: Shob 9-ti agent prottek 90s-e "Ami beche achi" bole heartbeat pathay.
6. `edge.cmd.killswitch`: Emergency killswitch broadcast channel.

---

## 4. Oracle Cloud AutoSSH Tunnel Setup

Oracle Cloud-e VPS B theke VPS A-r NATS port (4222) direct internet-e expose kora hoy na (security risk). 
Tar bodole VPS B-te ekta background service chole jar naam `nats-tunnel.service`.

- **AutoSSH Kaaj:** ETA ekta secure SSH tunnel banay VPS B theke VPS A obdi.
- VPS B-r moddhe local port `4222` call korle AutoSSH automatically VPS A-r real NATS port `4222`-te packet forward kore dey.
- Jokhon-i connection drop kore, AutoSSH automatically re-connect kore ney!

---

## 5. Storage Layer: SQLite with WAL Mode

- **Location:** `/var/lib/edge/edge.db` (ownership: `trader:trader`).
- **Mode:** Write-Ahead Logging (WAL) mode. WAL mode-e simultaneously read ar write kora jaay, database kokhono lock hoy na!
- **Memory Map (mmap):** 128 MB fast memory-mapped I/O, jate hard disk query na kore direct RAM theke instant record read kora jaay.
- **Main Tables:**
  - `signals`: Fired ebong active signal-er full metadata.
  - `trade_transitions`: Prottek trade-er state transition history (TP1, TP2, Breakeven, SL).
  - `fills`: Human executed entry price ar quantity.
  - `veto_log`: 20-Gate engine kon signal keno reject koreche tar audit records.
  - `metrics`: RAM usage, latency, ar system health.
