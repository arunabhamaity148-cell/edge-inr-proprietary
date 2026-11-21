# EDGE/INR Proprietary Quantitative Trading System — Architecture

## 1. System Philosophy & Non-Negotiable Invariants

1. **Axiom A1 — Signal-Only Manual Execution:**
   - The system NEVER touches exchange API private execution keys.
   - `LiveExecutionEngine.execute_order` strictly raises `NotImplementedError`.
   - Signals are emitted to Telegram with structured interactive execution cards and 300–900s TTLs.
2. **Axiom A2 — Zero-Pandas & Strict Memory Budgets:**
   - Designed for dual 1 GB RAM AMD VPS instances (Oracle Cloud / Ubuntu 22.04 LTS).
   - Zero `pandas` imports across the entire runtime codebase (`numpy`, `msgspec`, `aiosqlite` only).
   - Each process enforces an active `MemoryBreaker` at 85% `MemoryMax` with automated flush and exit.
3. **Axiom A3 — Fail-Closed Transport & Security:**
   - Plaintext / unauthenticated message broker connections fail closed outside `"test"`.
   - NATS server is secured via TLS and ed25519 NKey authentication.
   - JetStream durable streams with explicit subjects and 24h retention.
4. **Axiom A4 — Quantitative Honesty & Capital Protection:**
   - Exactly 9 canonical systemd services (no phantom orchestrators).
   - Portfolio risk strictly capped at $\le 2\%$ equity risk per trade.
   - Circuit breakers fed by a persistent realized P&L ledger with daily (-1.5%), weekly (-4.0%), and monthly (-8.0%) halting gates.

---

## 2. Distributed Dual-VPS Topology

The pipeline is split across two 1 GB RAM VPS nodes interconnected via an authenticated SSH/NATS tunnel.

```
                           [ EXTERNAL EXCHANGES ]
                   Binance Futures (USDT-M)  ·  CoinDCX Futures
                                       │
                    ┌──────────────────┴──────────────────┐
                    ▼                                     ▼
        +-----------------------+             +-----------------------+
        |   VPS-A (Ingest/Core) |             |   VPS-B (Gov/State)   |
        | • nats-server (4222)  |             | • nats-tunnel (4222)  |
        | • P1: ingest.binance  |             | • P6: news (Harvester)|
        | • P2: ingest.coindcx  | === TLS ===>| • P7: veto (Gate Stack|
        | • P3: features (Ring) | (Loopback)  | • A8: tracker (FSM)   |
        | • P4: strategist (S1-4|             | • P8: tg.bridge (Bot) |
        |   MemoryMax: 850 MB   |             | • P9: watchdog (SRE)  |
        +-----------------------+             |   MemoryMax: 800 MB   |
                    │                         +-----------------------+
                    └───────────► [ TELEGRAM ] ◄──────────┘
                              (Authenticated Operator)
```

### Node Allocation & Process Mapping

| Process ID | Service Name | Host | MemoryMax | Role |
|---|---|---|---|---|
| `nats` | `edge-nats.service` | VPS-A | 150 MB | Core NATS 2.10 + JetStream message broker with NKey auth |
| `P1:ingest.binance` | `edge-ingest.service` | VPS-A | 130 MB | Binance WebSocket feeds (aggTrade, bookTicker, markPrice, funding, forceOrder) |
| `P2:ingest.coindcx` | `edge-ingest.service` | VPS-A | 130 MB | CoinDCX REST candle poll (closed bars only) & socket order flow |
| `P3:features` | `edge-features.service` | VPS-A | 220 MB | Closed-bar indicators, rolling Ring buffers, RVOL, realized volatility |
| `P4:strategist` | `edge-strategist.service` | VPS-A | 320 MB | S1-S4 scanners, 14 quant edges probabilistic scoring, Kelly sizing |
| `tunnel` | `nats-tunnel.service` | VPS-B | 50 MB | Authenticated persistent SSH tunnel forwarding VPS-B:4222 -> VPS-A:4222 |
| `P6:news` | `edge-news.service` | VPS-B | 110 MB | RSS/macro harvester, regex adverse news lexer, SQLite news log |
| `P7:veto` | `edge-veto.service` | VPS-B | 90 MB | 20 hard gates + 6 soft degraders, isotonic calibration, Merkle audit hash |
| `A8:tracker` | `edge-tracker.service` | VPS-B | 100 MB | Position lifecycle FSM (PENDING->ACTIVE->TP1->TP2->CLOSED), SQLite writer |
| `P8:tg.bridge` | `edge-tg.service` | VPS-B | 250 MB | Telegram interactive bot, user_id authorization, signal cards, commands |
| `P9:watchdog` | `edge-watchdog.service` | VPS-B | 40 MB | 9/9 heartbeat verification, RSS tracking, persisted killswitch monitoring |

---

## 3. Data Pipeline & Pipeline Integrity (Gate A & Gate C)

1. **Bar Ingestion & Dedup:**
   - Single canonical stream: `v2.bar.<venue>.<symbol>.<timeframe>` (no duplicate raw pushes).
   - Ingestion enforces closed-only bars (`is_closed=True`).
   - Timestamps stored strictly as `np.int64` milliseconds (zero `float32` drift).
   - Monotonic `open_ts` enforcement rejects stale candles and detected gaps.
2. **Ring Buffer Storage:**
   - `Ring(cols=6, cap=200)` maintains circular numpy ndarrays.
   - Advanced slicing returns direct views for non-wrapping segments.
3. **Instrument Registry:**
   - Resolves canonical symbol formats (e.g. `B-BTC_USDT`, `BTCUSDT`, `BTC_INR`).
   - Maps instrument-specific funding settlement intervals (8h for Binance/CoinDCX perpetuals).
   - Validates contract type (`is_futures=True`) and tick/step size.

---

## 4. Quantitative Strategy Engine (Gate D)

The system executes four orthogonal strategies designed for cryptocurrency derivatives:

1. **S1: BASIS-SNAP (`edge/strategies/s1_basis.py`):**
   - Hypothesis: Cross-venue perpetual basis deviations between Binance and CoinDCX mean-revert within 6–36 hours.
   - Warm-up guard: Requires $\ge 5$ genuine rolling premium observations; zero synthetic fallbacks.
   - Triggers when basis robust z-score $|z| \ge 2.0$ with confirming 4H regime trend.
2. **S2: SWEEP-FAIL (`edge/strategies/s2_sweep.py`):**
   - Hypothesis: Failed sweep of prior 20-bar liquidity pools followed by strong displacement candle leaving a Fair Value Gap (FVG).
   - Symmetric branches: Bullish sweep of lows + FVG retest (`LONG`), Bearish sweep of highs + FVG retest (`SHORT`).
   - Requires RVOL $> 1.5$ and displacement body $> 1.5 \times \text{ATR}$.
3. **S3: COIL-RELEASE (`edge/strategies/s3_coil.py`):**
   - Hypothesis: Sustained volatility contraction precedes explosive directional expansion.
   - Enforces Bollinger Bandwidth compression: BB bandwidth $\le 0.08$ or lower 35th percentile rank over 200 bars.
   - Symmetric branches: Breakout above coil high (`LONG`), Breakdown below coil low (`SHORT`).
4. **S4: POSITIONING-FADE (`edge/strategies/s4_positioning.py`):**
   - Hypothesis: Crowded positioning (extreme funding $|z| \ge 2.0$ and rising 4H Open Interest $\ge 5\%$) with stalling price triggers sharp liquidation unwinds.
   - Directional sweep logic: Fading crowded longs requires high-sweep rejection (`SHORT`), fading crowded shorts requires low-sweep reclaim (`LONG`).

---

## 5. Risk Engine & Capital Governance (Gate B)

1. **Pre-Sizing Risk Governance:**
   - Notional boosts and size multipliers apply BEFORE notional computation.
   - Risk is strictly clamped to $\le \text{max\_risk\_pct}$ ($0.02$).
   - Property invariant: $\text{notional} \times d_{\text{sl}} \le 0.02 \times \text{equity} \times (1 + 10^{-9})$.
2. **Realized P&L Ledger (`edge/risk/pnl_ledger.py`):**
   - Single-source of truth for realized trading performance.
   - Ingests signed order fills (`action="FILL"`, `"TP1"`, `"TP2"`, `"SL"`, `"CLOSE"`).
   - Tracks daily, weekly, monthly drawdown aggregates and consecutive loss streaks across system restarts.
   - Drives G18 loss-limit hard vetoes: Daily $-1.5\%$, Weekly $-4.0\%$, Monthly $-8.0\%$.
3. **Veto Engine Gate Stack (`edge/veto/gates.py`):**
   - 20 Hard Gates: G01 Funding Against, G02 Funding Flip, G03 EV Hurdle, G04 OI Collapse, G05 OI Squeeze, G06 Cascade Intensity, G07 Liquidation Geometry ($mm=0.5\%$), G08 Effective Leverage, G09 Basis Dislocation, G10 Mark-Index Dislocation, G11 Spread/Depth, G12 ADV Participation, G13 Fee/Tier, G14 Dead Zone (23:00–04:00 IST), G15 Macro Blackout, G16 ADL Top Band, G17 Cluster Cap, G18 Loss Limits, G19 Data Staleness, G20 Opposite Position.
   - 6 Soft Degraders: S1 Chaotic Volatility, S2 High Fragility, S3 Quadrant Instability, S4 Calibration Drift, S5 Consecutive Losses, S6 Probationary Instrument.
   - Merkle Audit Hash: SHA-256 over candidate ID, action, reasons, and sorted gate penalties.

---

## 6. Trade Lifecycle State Machine & Telegram Bridge

```
[Candidate Generated] ──► [Veto Engine] ──► (Passed?)
                                │
                        No ◄────┴────► Yes
                        │              │
                    [VETO Log]     [Publish VetoDecision]
                                       │
                                   [Telegram Card Emitted]
                                       │
                          ┌────────────┴────────────┐
                          ▼                         ▼
                  [Manual Fill Ack]          [TTL Expired / Stale]
                          │                         │
                  [Tracker: ACTIVE]         [Tracker: STALE]
                          │
            ┌─────────────┼─────────────┐
            ▼             ▼             ▼
       [TP1 (50%)]   [TP2 (30%)]   [SL (100%)]
            │             │             │
      (Move SL->BE)  (Trail 20%)   [CLOSED]
            │             │             │
            └─────────────┴─────────────┘
                          │
                 [PnL Ledger Recorded]
```

- Sole-Writer SQLite Discipline: `edge/tracker/main.py` is the single writer to `signals` and `trades` tables using atomic `INSERT ... ON CONFLICT DO NOTHING` and `UPDATE` statements.
- Telegram cards render accurate USDT contract metrics (never INR spot, zero hardcoded FX).
- Authentication: Telegram bot authorizes commands strictly on `user_id` against `TG_ADMIN_CHAT_IDS` (group chats never grant admin access).
