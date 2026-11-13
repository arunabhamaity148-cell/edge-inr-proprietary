# EDGE/INR Trading Strategies, 9-Agent Cognitive Plane & Quant Logic (Benglish)

Ei document-e amra bujhbo amader proprietary **9-Agent Cognitive Plane**, **MCP Architecture**, **4-ti Alpha Strategies (S1-S4)**, **20-Gate Veto Stack (G0-G6)**, **Trade State Machine & Position Tracker**, ar **Indian VDA Tax Math**.

---

## 1. The 9-Agent Cognitive Plane + MCP Architecture

Amader trading system-ti 9-ti autonomous specialized agent-e bibhakto. Memory efficiency (1GB RAM per VPS) maintain korar jonno system-ke 2-ti VPS-e distribute kora hoyeche:

```
┌─────────────────────────────────────────────────────────────┐
│                       VPS A: CORE                           │
│  [A1: Feed Steward]  ─── CCXT L3 Ingest, Ticker, Staleness  │
│  [A2: Alpha Researcher] ─ S1-S4 Multi-Timeframe Scanners    │
│  [A5: Cost Modeler]   ── Slippage, Spread, TDS, 31.2% Tax   │
└──────────────────────────────┬──────────────────────────────┘
                               │ NATS (JetStream / Port 4222)
┌──────────────────────────────▼──────────────────────────────┐
│                       VPS B: GATE                           │
│  [A0: Orchestrator]   ── NATS Router, Health Sentinel       │
│  [A4: Risk & Veto]    ── 20-Gate Stack, Killswitch          │
│  [A6: Context Analyst]── MCP News, Macro Blackout, FII/DII  │
│  [A7: SRE & Watchdog] ── RSS Monitor, Process Heartbeats    │
│  [A8: Ledger & Tracker]─ SQLite DB, Trade State Machine     │
│  [A9: Eval Curator]   ── Signal Validation, Telegram Cards  │
└─────────────────────────────────────────────────────────────┘
```

### 9-Agent Roles & Responsibilities:
1. **A0 (Cognitive Orchestrator):** Shob agent-er NATS message routing ar heartbeat monitor kore. Kono agent 90s heartbeat miss korle instantly A4-ke signal pathiye system fail-closed kore.
2. **A1 (Feed Steward):** `mcp-ccxt` adapter diye Binance Futures ar CoinDCX Spot-er L3 order book, depth, ar tickers pull kore. Stale data (60s+ old) hole automatic reject kore.
3. **A2 (Alpha Researcher):** Closed-bar indicator data niye S1 theke S4 strategy scan kore `Candidate` struct emit kore.
4. **A4 (Risk & Veto Architect):** 20-Gate deterministic gate stack chaliye candidate approve ba veto kore.
5. **A5 (Cost Modeler & Execution):** Order execution friction, square-root market impact, 1% TDS, 31.2% VDA tax calculate kore. Paper ar Live (Limit/IOC only) execution handle kore.
6. **A6 (Context Analyst):** `mcp-news` adapter diye US FOMC, Core CPI, RBI Repo rate decisions, FII/DII flows track kore. Blackout window (+/-20 min) active thakle trading halt kore.
7. **A7 (SRE & Watchdog):** Process health, RSS memory (240MB soft / 320MB hard limit) samle rakhe.
8. **A8 (Ledger & Trade Tracker):** SQLite-e trade lifecycle track kore (ACTIVE $\to$ TP1 $\to$ TP2 $\to$ SL $\to$ BE).
9. **A9 (Eval Curator):** Telegram-e pathanor age candidate geometry validate kore, premium Markdown format ar interactive inline buttons (`⚡ Confirm Fill`, `🚫 Cancel`, `❌ Emergency Close`) generate kore.

---

## 2. Trade State Machine & Position Tracker (Agent A8)

Amader system manual execution ar 1-Month Paper Trading phase-e cholche. Ekbar Telegram-e signal fire korle, Tracker agent (A8) oi trade-ke SQLite-e `ACTIVE` status-e register kore ar continuously live price monitor kore.

### Trade State Lifecycle Diagram:
```
           ┌──────────┐
           │  ACTIVE  │
           └────┬─────┘
                │
     ┌──────────┴──────────┐
     │ Price <= SL         │ Price >= TP1 (+1.5R)
     ▼                     ▼
┌──────────┐         ┌───────────┐
│  SL_HIT  │         │  TP1_HIT  │ ──► [ACTION: Move SL to Breakeven (Entry)!]
└──────────┘         └─────┬─────┘
 (Loss = -1.0R)            │
 (Closed)       ┌──────────┴──────────┐
                │ Price <= Breakeven  │ Price >= TP2 (+3.0R)
                ▼                     ▼
          ┌──────────┐          ┌───────────┐
          │  BE_HIT  │          │  TP2_HIT  │ ──► [ACTION: Trail SL to TP1 level]
          └──────────┘          └─────┬─────┘
          (0.0R Loss,                 │ Runner 20% Trails 1H EMA20
           Capital Safe)              ▼
                                ┌───────────┐
                                │ FULL_EXIT │
                                └───────────┘
```

### The Golden Rule: Breakeven Shift
- **TP1 Hit (+1.5R Gain):** System 50% position book korar instruction dey ebong sathe sathe Stop-Loss-ke entry price-e (Breakeven) move kore dey!
- **Zero Downside Guarantee:** TP1 hit hoye gele ei trade-e ar 1 taka-o loss hote pare na! Market jodi reverse-o kore, remaining position `0.0R` Breakeven-e close hobe. Trader-er initial profit 100% secure!
- **TP2 Hit (+3.0R Gain):** Aro 30% position book kora hoy, ebong Stop-Loss-ke TP1-er level-e trail kora hoy. Remaining 20% runner 1H EMA20 trail kore chole.

---

## 3. Indian VDA Tax Regime & The 1.5% Move Math

### Keno Scalping Banned?
India-te 2022 theke Crypto (Virtual Digital Assets / VDA)-r upor kothin tax law:
1. **31.2% Flat Tax (30% VDA + 4% Cess):** Prottek winning trade-er gross gain-e 31.2% tax.
2. **NO LOSS OFFSET (Crucial Invariant):** Winning trade theke losing trade-er loss minus kora allowed na!
3. **1% TDS (Section 194S):** Exit proceeds-e 1% TDS freeze thake.
4. **Exchange Taker Fee + Spread:** $\approx 0.50\%$ round-trip.

### Cost Modeler Mathematical Evaluation:
$$E[\text{Gain}] = \text{Notional} \times \frac{|\text{TP1} - \text{Entry}|}{\text{Entry}}$$
$$\text{Friction} = \text{Taker Fee} + \text{Spread} + \gamma \sqrt{\frac{\text{Notional}}{\text{ADV}}} + \text{TDS}$$
$$\text{Tax Drag} = E[\text{Gain}] \times 0.312$$
$$\text{Net EV} = E[\text{Gain}] - \text{Friction} - \text{Tax Drag}$$

Jodi gross expected move $< 1.5\%$ hoy ba $\text{Net EV} \le 0$ hoy, Agent A5 oi candidate-ke reject kore dey!

---

## 4. The 4 Alpha Strategies (S1 - S4)

### S1: BASIS-SNAP (INR Cross-Venue Premium Reversion)
- **Concept:** CoinDCX BTC/INR fair price theke deviate hole ($|z| \ge 2.0\sigma$), 6 theke 48 ghontar moddhe mean-reversion ashe.
- **Entry:** Limit order at discount with HTF 4H trend confirmation.

### S2: SWEEP-FAIL (Liquidity Grab + Displacement FVG)
- **Concept:** Support/resistance liquidity pool sweep kore displacement FVG toiri korle 50% retest-e limit entry.
- **SL:** Sweep wick-er niche, max 1.8% risk.

### S3: COIL-RELEASE (Volatility Contraction Expansion)
- **Concept:** 20-bar Bollinger bandwidth bottom 15th percentile-e contraction-er por strong directional expansion candle close.

### S4: POSN-FADE (Leverage Crowding Fade)
- **Concept:** Extreme positive funding ($z \ge +2.0$) ar open interest (OI) spike retail leverage trap fade kora.

---

## 5. Execution Engine (Agent A5) & Risk Rules

1. **NO MARKET ORDERS:** System-e market order strictly banned (`MarketOrderProhibitedError`). Shob order Limit IOC hoye exchange-e jaay spread slip theke bachte.
2. **-3% Daily Loss Killswitch:** Din-e total equity-r 3% loss hole system automatic halt hoye jaay.
3. **Default Mode: "paper":** System safe paper mode-e execute kore. Live execution enabled korte chaile `config/edge.yaml`-e `execution_mode: "live"` set korte hobe.
