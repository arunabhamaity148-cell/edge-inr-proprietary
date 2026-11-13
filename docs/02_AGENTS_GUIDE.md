# 02_AGENTS_GUIDE.md — The 9 Cognitive Agents Explained (Benglish)

SNIPER v2-te kaaj kono ekta single gigantic program kore na. Borong ekhane **9-ti specialized Cognitive Agents** ekshathe team hishebe kaaj kore. Protiti agent-er nirdisto responsibility ache ar tara NATS bus diye kotha bole.

Ei document-e amra protiti agent (A0 theke A9) er kaaj, input, output, ar fail-safe bishoy gulo ekdom sohoje bujhbo.

---

## Agent Overview Matrix

| Agent ID | Agent Name | Node | Primary Responsibility |
|---|---|---|---|
| **A0** | **Supervisor** | VPS B | System Health, Memory Watchdog (< 300MB), Agent Heartbeats monitor kora. |
| **A1** | **Feed Steward** | VPS A | Binance USDT-M Futures theke Live Ticks, Mark Price, OI, ar Funding Rate ana. |
| **A2** | **Feature Math** | VPS A | 14-ti Quantitative Institutional Edges (I1 to I14) continuously compute kora. |
| **A3** | **Strategist** | VPS A | Edges combine kore high-conviction Candidate Signal toiri kora. |
| **A4** | **Veto Engine** | VPS B | 20-ti Hard Gate ar 6-ti Soft Degrader diye signal scrutinize kora. |
| **A5** | **Cost Model** | VPS B | Fees, Spread, Slippage, ar Funding Carry bad diye Net EV >= 1.5 bps verify kora. |
| **A6** | **Dynamic Sizer** | VPS B | T1/T2/T3 Tier onushare safe position size ar leverage ($L_{eff} \le 3.0$) calculate kora. |
| **A7** | **Paper Engine** | VPS B | Simulated limit order fills, slippage tracking, ar SQLite ledger maintain kora. |
| **A8** | **Trade Tracker**| VPS B | LONG/SHORT position track kora, TP1 hit hole Breakeven $\pm\epsilon$ shift kora. |
| **A9** | **Telegram Bot** | VPS B | Signal Cards pathano, `/status`, `/fill`, `/kill` commands handle kora. |

---

## 1. VPS A Agents (Core Intelligence)

### Agent A1: Feed Steward (`edge.ingest`)
- **Kaaj:** Market-er real-time data ana.
- **Data Source:** Binance USDT-M Futures (`mcp-ccxt` client er maddhome).
- **Ki Ki Data Aane:**
  - **Trades/Ticks:** Real-time transaction price & quantity (`v2.tick.>`).
  - **Mark & Index Price:** Mark price liquidation ar funding settlement-er jonno lage (`v2.mark.>`).
  - **Open Interest (OI):** Total open contracts in USD (`v2.oi.>`).
  - **Funding Rate:** 8-hour funding rate percentage (`v2.funding.>`).
- **Fail-Safe:** Jodi Binance theke data 3 second-er beshi stale hoy, Feed Steward automatic warning emit kore ar Strategist signal generate kora bondho kore dey.

### Agent A2: Feature Math Engine (`edge.features`)
- **Kaaj:** Pure math computation. Kono prediction ba guesswork nei.
- **Calculations:**
  - 14-ti Quantitative Edges (I1 Funding Fade, I2 OI Quadrants, I3 Cascades, I4 Basis, etc.).
  - Microstructure features: Order Book Imbalance (OBI), Volume Synchronized Probability of Toxicity (VPIN), Realized Volatility.
- **Fail-Safe:** Shob calculation strictly `numpy.float32` arrays-e hoy. Kono lookahead bias nei (shudhu closed bars ba real-time ring buffer use hoy). Denominator kokhono 0 hoy na (`max(val, 1e-9)`).

### Agent A3: Strategist (`edge.strategist`)
- **Kaaj:** Alpha Signal Generation.
- **Ki Kore:** A2-r calculate kora 14-ti Edge-er composite score dekhe. Jokhon minimum 2-ti uncorrelated edges confirm kore (e.g. Funding Fade + Liquidation Exhaustion), tokhon Strategist ekta **Candidate Signal** publish kore (`v2.signal`).
- **Candidate Packet:**
  - `symbol`: e.g. `BTC/USDT:USDT`
  - `side`: `LONG` ba `SHORT`
  - `entry_price`, `tp1`, `tp2`, `stop_loss`
  - `confidence`: 0.0 theke 1.0
  - `active_edges`: e.g. `["I1_FUNDING_FADE", "I3_LIQ_CASCADE"]`

---

## 2. VPS B Agents (Gate, Risk & Execution)

### Agent A0: Supervisor (`edge.supervisor`)
- **Kaaj:** Amader 24x7 Digital Guard Dog.
- **Monitoring Tasks:**
  - **Heartbeats:** Shob agent-ke protiti 5-10 second por por heartbeat pathate hoy. Kono agent 15 second dead thakle Supervisor alert daak day.
  - **RAM Watchdog:** Cross-platform RSS memory monitor kore. Soft alert at 280MB; Hard kill at 300MB.
- **Fail-Safe:** Kono critical issue dekhle Supervisor instant NATS topic `v2.kill` trigger kore shob trading freeze kore dey.

### Agent A4: Veto Engine (`edge.veto`)
- **Kaaj:** Candidate reject kora!
- **Philosophy:** Veto Engine-er kaaj trade approve kora noy, borong kharap trade reject kora. 100-ta signal ashle tar moddhe 90-ta signal Veto Engine reject kore dey!
- **Checks:** 20 Hard Gates (G01 theke G20) + 6 Soft Degraders (S1 theke S6). (Details in `04_TRADING_LOGIC.md`).

### Agent A5: Cost Model & EV Hurdle (`edge.execution.cost_model`)
- **Kaaj:** Reality check for profit.
- **Calculation:**
  $$\text{EV}_{\text{net}} = \text{Gross Edge} - (\text{Fees} + \text{Spread} + \text{Slippage} + \text{Funding Carry})$$
- **Rules:**
  - $\text{EV}_{\text{net}} \ge 1.5\text{ bps}$ (Minimum hurdle).
  - Funding carry bleed gross edge-er 30%-er beshi hote parbe na! Jodi funding carry 30% chhadie jaay, trade instant veto.

### Agent A6: Dynamic Sizer (`edge.risk.sizing`)
- **Kaaj:** Koto dollar-er trade hobe ta thik kora.
- **Dynamic Tier System:**
  - **Tier 1 (T1) Low Conviction:** $0.5\times$ base size, $1.0\times$ leverage (Cash mode).
  - **Tier 2 (T2) Normal Conviction:** $1.0\times$ base size, $1.5\times$ leverage.
  - **Tier 3 (T3) Maximum Conviction:** $1.5\times$ base size, $2.0\times - 3.0\times$ leverage.
- **Absolute Rule:** Effective Leverage $L_{eff} \le 3.0$ maximum! Kono gambling leverage allowed noy.

### Agent A7: Paper Execution Engine (`edge.execution.paper_engine`)
- **Kaaj:** Paper trading simulator with institutional realism.
- **Key Rules:**
  - **Zero Market Orders:** Market order completely banned! Only passive limit orders.
  - **Fill Reality:** Price touch korlei fill hoy na; price-ke limit price cross korte hoy (volume clearance).
  - **Daily Loss Killswitch:** Din-e portfolio 2%-er beshi loss hole trading automatically shei din-er jonno bondho.

### Agent A8: Trade Tracker v2 (`edge.tracker.state_machine`)
- **Kaaj:** Open trades track kora.
- **Dual-Sided Lifecycle:**
  - **LONG:** Stop Loss entry-r niche, TP1/TP2 entry-r upore.
  - **SHORT:** Stop Loss entry-r upore, TP1/TP2 entry-r niche.
  - **Breakeven Shift:** TP1 hit houa matroi Stop-Loss Entry $\pm \epsilon$ buffer-e shift hoye jaay.

### Agent A9: Telegram Steward (`edge.alert.telegram_bot`)
- **Kaaj:** User interface.
- **Action:** Telegram channel-e sundor structured **Signal Cards** pathay jar moddhe Entry, Targets, Stop Loss, Active Edges, ar Leverage lekha thake. User-er command (`/status`, `/fill`, `/kill`) execute kore.

---
*Next: Read [docs/03_MCP_TOOLS.md](file:///c:/Users/Arun/OneDrive/Desktop/edge-inr-proprietary/docs/03_MCP_TOOLS.md) to understand Model Context Protocol & CCXT.*
