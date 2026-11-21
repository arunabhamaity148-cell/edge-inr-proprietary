# EDGE/INR Proprietary Quantitative Trading System
> **Deterministic, Institutional-Grade Cross-Venue Crypto Derivatives Trading Engine**
> *Designed for Binance Futures (USDT-M) & CoinDCX (INR) with sub-second execution vigilance and dual 1 GB RAM VPS footprint.*

---

## 1. System Overview

**EDGE/INR** is an institutional quantitative trading platform purpose-built to capture cross-venue inefficiencies between global perpetual swaps (**Binance USDT-M**) and Indian domestic crypto liquidity (**CoinDCX INR**).

The engine operates under an unwavering **Capital-First Philosophy**: every market opportunity is subjected to rigorous mathematical edge quantification, rolling robust z-score standardization, dimensionless cascade evaluation, a 20-gate fail-closed Veto Engine, and dynamic PAVA isotonic probability calibration.

### Non-Negotiable Invariants
1. **`SIGNAL_ONLY` Non-Custodial Architecture**:
   `LiveExecutionEngine.execute_order` strictly raises `NotImplementedError`. Private keys are never loaded into automated execution pathways. Signals are dispatched to an authorized Telegram command console for human-in-the-loop confirmation (`/confirm <signal_id>`).
2. **Zero `pandas` Footprint**:
   The entire system runs on pure standard library Python, `msgspec`, `numpy`, and `aiosqlite`. `pandas` is strictly prohibited to guarantee deterministic $<200$ MB RSS per process across 1 GB RAM nodes.
3. **Fail-Closed Dual-VPS Distribution**:
   Network partitions, stale feeds, uncalibrated models, or killswitch activation immediately halt signal generation and transition existing orders to safe states.

---

## 2. Distributed Architecture (Dual-VPS Topology)

The system is distributed across two low-cost Ubuntu 22.04 LTS (1 GB RAM AMD/ARM) VPS instances connected over an encrypted, host-pinned AutoSSH tunnel.

```
                           [ EXTERNAL MARKET DATA ]
                         Binance USDT-M  ·  CoinDCX INR
                                       │
        ┌──────────────────────────────┴──────────────────────────────┐
        ▼                                                             ▼
┌───────────────────────────────────────┐   AutoSSH Tunnel    ┌───────────────────────────────────────┐
│          VPS-A: Alpha & Data          │  (Encrypted Loopback│           VPS-B: Risk & Gate          │
│          Budget: 1024 MB RAM          │   127.0.0.1:4222)   │          Budget: 1024 MB RAM          │
├───────────────────────────────────────┤                     ├───────────────────────────────────────┤
│ • edge-nats (NATS 2.10 JetStream)     │◄═══════════════════►│ • nats-tunnel (AutoSSH port forward)  │
│ • edge-ingest (WebSocket / REST L2)   │                     │ • edge-news (Macro & Regulatory RSS)  │
│ • edge-features (1m/5m/1h/4h O(1) Bar)│                     │ • edge-veto (20 Hard/Soft Gates)      │
│ • edge-strategist (S1-S4 Alpha Edges) │                     │ • edge-tracker (P&L Ledger & State)   │
│                                       │                     │ • edge-tg (Telegram Command Bot)      │
│                                       │                     │ • edge-watchdog (SRE Heartbeat)       │
└───────────────────────────────────────┘                     └───────────────────────────────────────┘
                                                                              │
                                                                              ▼
                                                                  [ AUTHORIZED TELEGRAM ]
                                                               (Human-in-the-Loop Confirmation)
```

### The 9 Canonical Systemd Services
There is **no phantom orchestrator (zero fake A0)**. Exactly 9 canonical processes run the system:

| Service | Node | Description |
| :--- | :--- | :--- |
| **`edge-nats`** | VPS-A | High-throughput, low-latency event broker with 64 MB JetStream buffer. |
| **`edge-ingest`** | VPS-A | Multi-venue market data feed (agg trades, L2 depth, funding, mark price, open interest). |
| **`edge-features`** | VPS-A | Memory-bounded `Ring` bar engine producing rolling ATR, VWAP, Bollinger, and volume metrics. |
| **`edge-strategist`**| VPS-A | Quantitative alpha generation (S1 Basis, S2 Sweep, S3 Coil, S4 Positioning). |
| **`nats-tunnel`** | VPS-B | Systemd AutoSSH service forwarding VPS-A's `127.0.0.1:4222` to VPS-B's loopback. |
| **`edge-news`** | VPS-B | Adverse news and high-impact macroeconomic event scraper with regex filtering. |
| **`edge-veto`** | VPS-B | 20 hard/soft risk filters, isotonic calibrator, and capital-safe sizing clamp ($\le 2\%$). |
| **`edge-tracker`** | VPS-B | SQLite P&L ledger, trade lifecycle manager (`PENDING` $\to$ `ACTIVE` $\to$ `CLOSED`), and trailing SL. |
| **`edge-tg`** | VPS-B | Secure Telegram interface providing trade notifications and interactive controls. |
| **`edge-watchdog`**| VPS-B | SRE sentry enforcing 85% RSS memory breakers, heartbeats, and killswitch latching. |

---

## 3. Quantitative Strategies & Alpha Edges

The Strategist evaluates candidate setups across 4 primary structural market strategies:

1. **S1 Basis Dislocation (`s1_basis`)**:
   Monitors divergence between CoinDCX INR synthetic USDT price and Binance USDT-M perpetual mark price. Requires 5-bar minimum warmup and dynamic confidence scaling based on funding rate symmetry.
2. **S2 Liquidity Sweep (`s2_sweep`)**:
   Identifies stop-run sweeps of key support/resistance levels followed by high-displacement reclaims ($body \ge 1.5 \times ATR$) and fair value gap (FVG) retests. Features fully symmetric Long and Short branches.
3. **S3 Volatility Coil Release (`s3_coil`)**:
   Detects prolonged volatility compression ($bandwidth \le 0.08$ or 200-bar percentile rank $\le 0.35$) followed by directional expansion breakouts across Donchian boundaries.
4. **S4 Structural Positioning (`s4_positioning`)**:
   Quantifies institutional inventory imbalances through open interest quadrant shifts, dimensionless liquidation cascade intensity, and funding rate exhaustion.

---

## 4. Institutional Risk & Sizing Controls

- **Hard Capital Ceiling**: Risk is strictly capped at $\le 2.0\%$ of equity ($notional \times d\_sl \le 0.02 \times equity \times (1 + 10^{-9})$).
- **Maintenance Margin Liquidation Buffer**: Liquidation distance is calculated accurately for leverage $L$: $d\_liq = entry \times \max(0.005, (1/L) - 0.005)$.
- **Indian VDA Tax & TDS Accounting**: 1% TDS deducted at source is tracked as a balance sheet receivable rather than an unrecoverable expense. Net trading gains are modeled with flat 30% tax (plus 4% cess = 31.2%) without cross-trade loss offset.
- **Isotonic Calibration**: Pure NumPy Pool Adjacent Violators Algorithm (PAVA) calibrates raw composite scores into true empirical win probabilities, evaluated with Brier score and log-loss metrics.

---

## 5. Configuration Reference (`.env`)

Every node is configured via `/opt/edge/.env` with strict `chmod 600` permissions:

| Environment Variable | Default | Purpose / Allowed Values |
| :--- | :--- | :--- |
| `EDGE_ENV` | `paper` | Environment stage: `production`, `paper`, or `test`. |
| `EDGE_NODE_ID` | `VPS-A` | Host identity: `VPS-A` or `VPS-B`. |
| `EDGE_CONFIG_PATH` | `/opt/edge/config/edge.yaml` | Absolute path to core YAML configuration. |
| `NATS_URL` | `nats://127.0.0.1:4222` | Core NATS connection URL (always loopback). |
| `VPS_A_IP` | `192.0.2.1` | Public IP of VPS-A (used by VPS-B AutoSSH tunnel). |
| `EDGE_EQUITY_INR` | `500000.0` | Portfolio base capital in INR. |
| `EDGE_MAX_RISK_PCT`| `0.02` | Hard maximum risk per trade (strictly $\le 0.02$). |
| `EDGE_DB_PATH` | `/var/lib/edge/edge.db` | Central SQLite database path (WAL mode enforced). |
| `TELEGRAM_ENABLED` | `false` | Enable/disable Telegram bridge on VPS-B. |
| `TELEGRAM_BOT_TOKEN`| *Empty* | Telegram Bot API token from `@BotFather`. |
| `TELEGRAM_CHAT_ID` | *Empty* | Destination channel/group ID for trade cards. |
| `TELEGRAM_ADMIN_CHAT_IDS` | *Empty* | Comma-separated user IDs authorized for admin commands. |

---

## 6. Verification & Quality Gates

The codebase is protected by the **Iron Cage Verification Gate** (`verify.py`), enforcing:
- **AST Security**: Zero forbidden imports (`pandas`), zero hardcoded credentials, zero blocking sync loops.
- **Code Hygiene**: Strict `ruff check` and formatting compliance.
- **Static Type Safety**: Full `basedpyright` type inspection.
- **Deterministic Pytest Suite**: All tests run under strict `pytest -W error` (treating warnings as fatal defects).

```bash
# Run the complete Iron Cage verification suite
python verify.py
```

### Measured Test Coverage
As of Phase 5 remediation, **126 out of 126 tests** pass deterministically with zero warnings:
- `tests/test_audit_remediation.py`: Core architecture, process invariants, and mock-free state.
- `tests/test_gate_a_pipeline.py`: Ring buffer deduplication, L2 depth, CoinDCX REST candles, instrument registry.
- `tests/test_gate_b_pipeline.py`: PnL ledger, risk multipliers, hypothesis capital invariance, Telegram HTML cards.
- `tests/test_gate_c_pipeline.py`: Memory breakers, RSS tracking, fail-closed GateContext, JetStream consumers.
- `tests/test_gate_d_pipeline.py`: PAVA calibration, Brier score, S2/S3 symmetry, backtester tax & DSR math.

---

## 7. Documentation Index

- [Architecture Specification](docs/ARCHITECTURE.md): Detailed 9-service design, data flow diagrams, and JetStream subjects.
- [Dual-VPS Deployment Guide](docs/VPS_DEPLOY_GUIDE.md): Copy-paste provisioning, AutoSSH tunnel setup, and 1-block update scripts.
- [Operations Runbook](docs/RUNBOOK.md): Telegram command reference, emergency killswitch, and SQLite maintenance.
- [Data Dictionary](docs/DATA_DICTIONARY.md): `msgspec` schema definitions, SQLite table schemas, and event contracts.
