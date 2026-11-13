# EDGE/INR Proprietary Multi-Agent Trading System — Top 1% Architect Guide (Benglish)

Namaskar! Eta holo **EDGE/INR Proprietary Multi-Agent Trading System** er complete master guide.
Amader system-ti **9-Agent Cognitive Plane + MCP Architecture** ebong **Real-Time Trade State Machine & Position Tracker** niye gothito.

---

## 1. System Overview & The 9-Agent Cognitive Plane

System-ti 1GB RAM per VPS node boundary maintain kore 2-ti node-e bifurcated:

```
┌─────────────────────────────────────────────────────────────┐
│                       VPS A: CORE                           │
│  [A1: Feed Steward]  ─── MCP-CCXT L3 Depth & Tickers        │
│  [A2: Alpha Researcher] ─ S1-S4 Quant Strategy Scanners     │
│  [A5: Cost Modeler]   ── Slippage, Spread, TDS, 31.2% Tax   │
└──────────────────────────────┬──────────────────────────────┘
                               │ NATS (JetStream / Port 4222)
┌──────────────────────────────▼──────────────────────────────┐
│                       VPS B: GATE                           │
│  [A0: Orchestrator]   ── NATS Router, Swarm Sentinel        │
│  [A4: Risk & Veto]    ── 20-Gate Deterministic Stack        │
│  [A6: Context Analyst]── MCP-News, Macro Blackout, FII/DII  │
│  [A7: SRE & Watchdog] ── RSS Sentinel, Heartbeat Auditor    │
│  [A8: Ledger & Tracker]─ SQLite DB, Trade State Machine     │
│  [A9: Eval Curator]   ── Signal Validation, Interactive TG  │
└─────────────────────────────────────────────────────────────┘
```

### The 9 Autonomous Agents:
1. **A0 (Orchestrator):** Message topology router & swarm sentinel. Fail-closed: 90s heartbeat gap hole trading halt kore.
2. **A1 (Feed Steward):** `mcp-ccxt` adapter diye Binance Futures ar CoinDCX Spot-er L3 order book, depth, ar tickers pull kore.
3. **A2 (Alpha Researcher):** 4-ti proprietary alpha strategies (S1 Basis-Snap, S2 Sweep-Fail, S3 Coil-Release, S4 Posn-Fade) run kore.
4. **A4 (Risk & Veto Architect):** 20-Gate Veto engine (G0-G6). Hard killswitch, staleness checks, drawdown limits.
5. **A5 (Cost Modeler & Execution):** Square-root market impact, 1% TDS, 31.2% VDA tax drag calculation, ebong Paper & Live Execution Engine (Limit/IOC only).
6. **A6 (Context Analyst):** `mcp-news` adapter diye macro calendar (FOMC, CPI, RBI MPC) ar FII/DII flows analyze kore.
7. **A7 (SRE & Watchdog):** Memory caps (240MB soft / 320MB hard) ar systemd process health guard kore.
8. **A8 (Ledger & Trade Tracker):** Real-time Trade State Machine (`ACTIVE`, `TP1_HIT`, `TP2_HIT`, `SL_HIT`, `BE_HIT`).
9. **A9 (Eval Curator):** Telegram interactive notification engine with inline confirmation buttons.

---

## 2. 1-Month Paper Trading & Trade State Machine

Amader bot-ti 1-Month Paper Trading phase-e ache:
- Default execution mode: `execution_mode: "paper"` in `config/edge.yaml`.
- Real money risk zero! Sob signals real-time track hoy:
  - **TP1 Hit (+1.5R):** Telegram alert ashe: `🚀 TP1 HIT (+1.5R)! Book 50%. Move SL to Entry (Breakeven).` Stop Loss automatic Entry price-e shift hoye jaay.
  - **TP2 Hit (+3.0R):** Alert ashe: `🔥 TP2 HIT (+3.0R)! Book 30%. Trail SL to TP1 level.`
  - **Stop Loss Hit (-1.0R):** Alert ashe: `🛑 SL HIT (-1R). Trade closed.` Max loss 1.0R-e strictly capped.
  - **Breakeven Hit (0.0R):** Alert ashe: `🛡️ Breakeven Hit. Trade closed at 0R after TP1. Capital protected.`

---

## 3. VPS Management & Services

Duto VPS-e shob services `systemd` background service hishebe run kore.

### VPS A (Core Node):
```bash
# Services Start kora:
sudo systemctl start edge-ingest edge-features edge-strategist

# Services Status check kora:
sudo systemctl status edge-ingest edge-features edge-strategist

# Restart kora:
sudo systemctl restart edge-ingest edge-features edge-strategist
```

### VPS B (Gate Node):
```bash
# AutoSSH NATS tunnel start kora:
sudo systemctl start nats-tunnel

# Gate services start kora:
sudo systemctl start edge-news edge-veto edge-tg edge-watchdog

# Status check kora:
sudo systemctl status nats-tunnel edge-news edge-veto edge-tg edge-watchdog
```

---

## 4. Telegram Commands & Interactive Inline Buttons

Telegram Bot-e interactive buttons ar text commands duto-i kaj kore:

### Interactive Buttons on Signal Card:
- `⚡ Confirm Fill`: Direct Telegram UI theke fill confirm kore trade tracking start hoy.
- `🚫 Cancel`: Signal order cancel kore journal-e CANCELLED mark kore.
- `❌ Emergency Close`: Position instantly flat kore.
- `📊 Status`: Instant health snapshot dekhar jonno.

### Text Commands:
| Command | Ki Kaaj Kore? | Example Usage |
|---|---|---|
| `/status` | System health, 9-Agent status, memory usage, open trades. | `/status` |
| `/help` | Reference guide dekhar jonno. | `/help` |
| `/pause` | Signal scanners temporary freeze kore dey (active trades tracked). | `/pause` |
| `/resume` | Signal scanners re-enable kore dey. | `/resume` |
| `/liquidate` | **EMERGENCY!** Shob open order cancel & killswitch broadcast. | `/liquidate` |
| `/fill <px>` | Manual fill record kora (e.g. `/fill 5198000`). | `/fill 5198000` |
| `/sl <px>` | Manual stop-loss exit record kora. | `/sl 5052000` |
| `/tp <n> <px>` | Manual target hit record kora (e.g. `/tp 1 5447000`). | `/tp 1 5447000` |
| `/size <pct>` | Trade risk % override kora (e.g. `/size 0.5`). | `/size 0.5` |
| `/calib` | Isotonic probability calibration table dekha. | `/calib` |
| `/vetolog` | Last 10 gate veto events dekha. | `/vetolog` |

---

## 5. Verification Test Suite

Quant math, indicator closed-bar logic, zero division protection, trade state machine, cost modeler, ar execution engine test korte:
```bash
python -m pytest tests/ -v
```
All 20 institutional quant tests pass with 100% success.
