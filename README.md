# SNIPER v2: Institutional Multi-Agent USDT-M Futures Trading System — Master Guide (Benglish)

Namaskar! Ei file-ta holo amader **SNIPER v2 Proprietary Multi-Agent Crypto Trading System** er main homepage ar master guide. 

Tumi jodi trading ba programming-e ekdom beginner hou (jemon ekjon school student notun kono topic sekhe), kono voy nei! Ei document-e amra ekdom zero theke A to Z bujhbo:
1. **SNIPER v2 ki?** Keno amra Spot theke USDT-M Perpetual Futures-e switch korlam?
2. **Kivabe amader taka safe thake?** (Strict 20-Gate Veto Guard + Breakeven Protection).
3. **VPS-e bot-ta kivabe start, stop, ar monitor korbe?**
4. **Telegram diye kivabe bot control korte hoy?**

---

## 1. SNIPER v2 Ki? (Simple Bhabe Bojho)

Sohoj bhashay bolte gele, SNIPER v2 holo ekta institutional-grade automated trading intelligence network ja 24x7 Binance USDT-M Perpetual Futures market scan kore.

### Keno amra Spot theke Futures-e gelam?
- **Spot Trading-er limitation:** Spot market-e shudhu price barle (Bull Market) labh kora jay. Price porle (Bear Market) haat gutiye boshe thakte hoy.
- **Futures er shubidha (Dual-Sided Edge):** USDT-M Futures-e amra **LONG** (price barle profit) ar **SHORT** (price porle profit) duto-i korte pari!
- **Zero Leverage Risk:** Amader system kokhono gambling leverage (10x, 20x, 50x) use kore na. Maximum leverage holo strictly $3.0\times$ ($L_{eff} \le 3.0$), ar default holo **1.0x (Cash equivalent)**.
- **Deep Liquidity & Low Fees:** Futures market-e spread onek kom (1-2 bps) ar slippage zero-r kachakachi.

### System-er 5-ti Mul Pillar (Core Pillars):
1. **14 Quantitative Institutional Edges (I1 to I14):** Market-er funding rate, open interest (OI), liquidation cascades, order book imbalance, ar volatility regime theke mathematically proven profit sujog khuje ber kore.
2. **20 Hard Veto Gates (G01 to G20) + 6 Soft Degraders:** Kono trade neowar age 20-ti kothin security check pass korte hoy. Jodi 1-tao fail kore, trade instant reject (Fail-Closed).
3. **Strict Memory Budget (< 300MB RAM):** `gc.freeze()`, Object Pooling, ar Core NATS use kore RAM strictly 280MB soft / 300MB hard limit-er moddhe rakha hoyeche jate choto 1GB VPS kokhono OOM Crash na hoy.
4. **Trade Tracker v2 (LONG & SHORT):** TP1 hit houar shathe shathe Stop-Loss automatic Entry price $\pm \epsilon$ buffer-e shift hoye jaay. Tarpor market reverse korleo 1 poisha-o loss hoy na!
5. **Human-in-the-Loop Execution:** Bot-er kono private key ba withdrawal rights nei. Signal Telegram-e ashbe, tumi verify kore app-e execute korbe (ba Paper Trading mode-e system nije track korbe).

---

## 2. 2-Node VPS Topology (Kothay Ki Cholche?)

System-ke crash-proof ar ultra-fast rakhar jonno amra 2-ti Ubuntu VPS node-e bhag korechi:

```
+-------------------------------------------------------------------------+
|                               VPS A (CORE NODE)                        |
|   IP: 10.0.0.1 (Internal) | RAM: 1GB (Bot uses < 250MB)                |
|                                                                         |
|   [A1: Feed Steward]  -->  Fetches Futures Ticks, Mark, OI, Funding     |
|   [A2: Feature Math]  -->  14 Quantitative Edges (I1 - I14)             |
|   [A3: Strategist]    -->  Candidate Generator                         |
|   [NATS Server 4222]  -->  Ultra-fast Core NATS message broker          |
+-------------------------------------------------------------------------+
                                    |
                    AutoSSH Encrypted Tunnel (Port 4222)
                                    v
+-------------------------------------------------------------------------+
|                               VPS B (GATE NODE)                        |
|   IP: 10.0.0.2 (Internal) | RAM: 1GB (Bot uses < 280MB)                |
|                                                                         |
|   [A0: Supervisor]    -->  RAM Monitor & Fail-Safe Heartbeats           |
|   [A4: Veto Engine]   -->  20 Hard Gates + 6 Soft Degraders             |
|   [A5: Cost Model]    -->  EV Net Hurdle >= 1.5 bps + Carry Bleed Cap   |
|   [A6: Dynamic Sizer] -->  T1/T2/T3 Ladder & Max 3.0x Leverage          |
|   [A7: Paper Engine]  -->  Limit Order Fills & Ledger DB                |
|   [A8: Trade Tracker] -->  LONG/SHORT TP1/TP2 & Breakeven +/- eps       |
|   [A9: Telegram Bot]  -->  Signal Cards & Push Notifications            |
+-------------------------------------------------------------------------+
```

---

## 3. VPS Terminal Commands (Kivabe Start / Stop Korbe?)

Duto VPS-e shob services Ubuntu `systemd` background process hishebe run hoy. Terminal bondho kore dileo bot 24/7 cholte thakbe.

### VPS A (Core Node) Commands:
```bash
# 1. Shob Core services ekshathe Start kora:
sudo systemctl start edge-ingest edge-features edge-strategist

# 2. Status check kora (Shob gulo Green 'active (running)' thaka chai):
sudo systemctl status edge-ingest edge-features edge-strategist

# 3. Kono dorkare Stop kora:
sudo systemctl stop edge-ingest edge-features edge-strategist

# 4. Live logs dekha:
journalctl -u edge-ingest -f
```

### VPS B (Gate Node) Commands:
```bash
# 1. Shob Gate services ekshathe Start kora:
sudo systemctl start nats-tunnel edge-gate edge-tracker edge-telegram

# 2. Status check kora:
sudo systemctl status nats-tunnel edge-gate edge-tracker edge-telegram

# 3. Kono dorkare Stop kora:
sudo systemctl stop nats-tunnel edge-gate edge-tracker edge-telegram

# 4. Live Telegram bot logs dekha:
journalctl -u edge-telegram -f
```

---

## 4. Telegram Commands Cheat Sheet

Bot-er sathe kotha bolar jonno Telegram-e ei command gulo pathano jaay:

| Command | Ki Kaaj Kore? | Example Output |
|---|---|---|
| `/status` | Shob agent-er live heartbeat ar RAM usage dekhe | `VPS A: 142MB | VPS B: 185MB | All Heartbeats OK` |
| `/positions` | Current open trade gulo dekhe | `[LONG] BTC/USDT: Entry $95,000, Current $95,800 (+0.84%)` |
| `/perf` | Total PnL, Win Rate, ar Trade stats | `Total PnL: +$420.50 | Win Rate: 68.2% | Max DD: 1.4%` |
| `/fill <ID> <price>` | Manually kono trade fill confirm kora | `Trade #TR-402 filled at $95,010. Tracker Activated!` |
| `/close <ID>` | Kono trade manually exit kora | `Trade #TR-402 closed at market price.` |
| `/kill` | Emergency Panic Button (Shob orders cancel, all systems halt) | `KILL SWITCH ACTIVATED. System safely locked down.` |

---

## 5. Documentation Directory Map (Shob Documents er Suchipatra)

Amra 9-ti detailed guide toiri korechi jate kono bishoy-e kono doubt na thake:

1. [docs/01_ARCHITECTURE.md](file:///c:/Users/Arun/OneDrive/Desktop/edge-inr-proprietary/docs/01_ARCHITECTURE.md) — 2-Node VPS Topology, Core NATS vs JetStream, Memory Architecture (< 300MB RAM).
2. [docs/02_AGENTS_GUIDE.md](file:///c:/Users/Arun/OneDrive/Desktop/edge-inr-proprietary/docs/02_AGENTS_GUIDE.md) — 9 Cognitive Agents (A0 theke A9) er complete roles & responsibilities.
3. [docs/03_MCP_TOOLS.md](file:///c:/Users/Arun/OneDrive/Desktop/edge-inr-proprietary/docs/03_MCP_TOOLS.md) — Model Context Protocol (MCP) ki, `mcp-ccxt` futures integration, ar `mcp-news`.
4. [docs/04_TRADING_LOGIC.md](file:///c:/Users/Arun/OneDrive/Desktop/edge-inr-proprietary/docs/04_TRADING_LOGIC.md) — 14 Quantitative Edges (I1 to I14) ar 20 Hard Gates + 6 Soft Degraders.
5. [docs/05_SIGNAL_FLOW.md](file:///c:/Users/Arun/OneDrive/Desktop/edge-inr-proprietary/docs/05_SIGNAL_FLOW.md) — Futures Tick ashona theke Telegram Signal Card banano porjonto step-by-step jatra.
6. [docs/06_TRADE_TRACKING.md](file:///c:/Users/Arun/OneDrive/Desktop/edge-inr-proprietary/docs/06_TRADE_TRACKING.md) — Trade Tracker v2: LONG & SHORT lifecycle, TP1, TP2, Breakeven $\pm\epsilon$ math.
7. [docs/07_MATH_AND_RISK.md](file:///c:/Users/Arun/OneDrive/Desktop/edge-inr-proprietary/docs/07_MATH_AND_RISK.md) — Dynamic Tier sizing (T1, T2, T3), EV Hurdle, Carry Bleed Cap, ar Theta Coverage Ratio (TCR).
8. [docs/08_TELEGRAM_GUIDE.md](file:///c:/Users/Arun/OneDrive/Desktop/edge-inr-proprietary/docs/08_TELEGRAM_GUIDE.md) — Signal Card kivabe porbe, interactive buttons, ar execution safety rules.
9. [docs/09_TROUBLESHOOTING.md](file:///c:/Users/Arun/OneDrive/Desktop/edge-inr-proprietary/docs/09_TROUBLESHOOTING.md) — System emergency triage, RAM leak debugging, NATS disconnect fix, ar FAQ.

---
*Developed with institutional precision for EDGE/INR Proprietary Trading.*
