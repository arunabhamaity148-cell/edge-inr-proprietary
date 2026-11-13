# Document 02: The 9-Agent Cognitive Swarm Guide (Benglish)

Amader system-ti kono ektana boro gadhaguchhi script noy. Eta holo 9-ti autonomous, specialized AI agents-er ekta team!
Jemon ekta boro investment bank-e alada alada lok alada kaaj kore (ekjon data dekhe, ekjon research kore, ekjon risk check kore), thik temon-i amader bot-e 9-ti Agent kaaj kore.

---

## 1. Quick Summary Table of All 9 Agents

| Agent ID | Agent-er Naam | Kothay Thake? | Main Kaaj Ki? |
|---|---|---|---|
| **A0** | **Cognitive Orchestrator** | VPS B (Gate) | Shob agent-er network traffic control kore ar heartbeat monitor kore. |
| **A1** | **Feed Steward** | VPS A (Core) | `mcp-ccxt` diye Binance & CoinDCX theke live tick ar order book data ane. |
| **A2** | **Alpha Researcher** | VPS A (Core) | S1, S2, S3, S4 strategy scan kore profitable candidate signal khonje. |
| **A4** | **Risk & Veto Architect** | VPS B (Gate) | 20-Gate security engine run kore dangerous trades reject kore. |
| **A5** | **Cost Modeler & Execution** | VPS A (Core) | Slippage, spread, 1% TDS, ar 31.2% tax drag hisheb kore order execute kore. |
| **A6** | **Context Analyst** | VPS B (Gate) | `mcp-news` diye US FOMC, CPI, RBI meeting, ar FII/DII flow check kore. |
| **A7** | **SRE & Watchdog** | VPS B (Gate) | RAM memory monitor kore, lag check kore, crash hole alert dey. |
| **A8** | **Ledger & Trade Tracker** | VPS B (Gate) | SQLite database maintain kore ar live price dekhe TP1, TP2, Breakeven track kore. |
| **A9** | **Eval Curator** | VPS B (Gate) | Telegram signal card sundor kore sajay ar interactive buttons banay. |

---

## 2. A to Z Detailed Breakdown of Each Agent

### Agent A0: Cognitive Orchestrator (The Air Traffic Controller)
- **Role:** Central Traffic Controller.
- **File:** `edge/bus/orchestrator.py`
- **Ki Kaaj Kore:**
  1. A0 holo system-er conductor. Eta dekhe je baki 8-ti agent shobai beche ache kina.
  2. Prottek agent theke `edge.health.beat` topic-e heartbeat ashe.
  3. **The 90-Second Rule (Fail-Closed):** Kono critical agent (jemon A1 feed ba A4 veto) jodi 90 seconds-er moddhe heartbeat na pathay, A0 sathe sathe system-ke `DEGRADED` mark kore dey ebong A4-ke alert kore sob signal block kore dey.

---

### Agent A1: Feed Steward (The Market Data Ingestor)
- **Role:** Live Data Collector.
- **Files:** `edge/mcp/ccxt_client.py`, `edge/ingest/binance.py`, `edge/ingest/coindcx.py`
- **Ki Kaaj Kore:**
  1. Binance Futures WebSocket theke 1m, 5m, 15m, 1h candle, tick, funding rate, ar liquidation data pull kore.
  2. CoinDCX theke BTCINR, ETHINR, USDTINR spot data pull kore.
  3. **Staleness Guard:** Jodi dekhe data 60 seconds-er besi purono, sathe sathe oi data-ke `stale: True` tag kore dey jate kono purono price-e vul signal na toiri hoy.
  4. Memory banchate shob data float32 format-e fixed 1000-candle ring buffer-e store kore (zero pandas, strict memory limit).

---

### Agent A2: Alpha Researcher (The Quant Strategist)
- **Role:** Quantitative Setup Scanner.
- **Files:** `edge/strategies/` (`s1_basis.py`, `s2_sweep.py`, `s3_coil.py`, `s4_positioning.py`)
- **Ki Kaaj Kore:**
  1. Closed-bar data niye indicator calculate kore (EMA, RSI, ATR, VWAP). Kono unclosed live candle indicator-e use kore na (zero lookahead bias!).
  2. 4-ti mathematical models (S1 theke S4) scan kore.
  3. Jodi kono valid setup paowa jaay, tobe ~2 KB size-er ekta `Candidate` message toiri kore NATS bus-e pathiye dey.

---

### Agent A4: Risk & Veto Architect (The Chief Risk Officer)
- **Role:** The Gatekeeper & Veto Decision Maker.
- **Files:** `edge/veto/gates.py`, `edge/veto/main.py`
- **Ki Kaaj Kore:**
  1. A2 theke candidate ashar por, A4 tar 20-Gate Veto Stack run kore.
  2. G0 theke G6 gates check kore: Killswitch on ache kina, order book depth at least 6x ache kina, spread 35 bps-er beshi kina, BTC crash korche kina, macro news ache kina.
  3. Calibrated Confidence calculate kore:
     - $\ge 0.85$: `FIRE_FULL` (Full 100% size trade approved).
     - $0.80 - 0.85$: `FIRE_HALF` (50% size approved).
     - $< 0.80$: `VETO` (Trade instantly blocked).

---

### Agent A5: Cost Modeler & Execution (The Financial Accountant)
- **Role:** Friction & Execution Engine.
- **Files:** `edge/execution/cost_model.py`, `edge/execution/engine.py`
- **Ki Kaaj Kore:**
  1. **Cost Modeler:** Signal fire korar age hisheb kore dekhe:
     - Exchange Taker fee ($0.20\%$ per leg = $0.40\%$ total)
     - Bid-Ask Spread cost (in bps)
     - Square-root market impact ($\gamma \sqrt{\text{Size}/\text{ADV}}$)
     - 1% Indian TDS (Section 194S)
     - 31.2% VDA Profit Tax drag
     Jodi dekhe sob khoroch baad diye Net EV positive na hoy ba move $< 1.5\%$ hoy, tobe signal reject kore dey!
  2. **Execution Engine:** Default "paper" mode-e simulated fills execute kore. Strict rule: Market orders strictly prohibited (shudhu Limit IOC allowed).

---

### Agent A6: Context Analyst (The Macro News Detective)
- **Role:** Macro & News Intelligence.
- **Files:** `edge/mcp/news_client.py`, `edge/news/harvester.py`, `edge/news/lexer.py`
- **Ki Kaaj Kore:**
  1. Economic calendar monitor kore (US FOMC rate, Core CPI, RBI MPC).
  2. Blackout Window: Important news event-er $\pm 20$ minute age ar pore trading freeze kore.
  3. Institutional FII/DII flow proxy check kore dekhe domestic liquidity kothay jacche.

---

### Agent A7: SRE & Watchdog (The System Doctor)
- **Role:** Site Reliability & Memory Guard.
- **Files:** `edge/health/watchdog.py`, `edge/common/logger.py`
- **Ki Kaaj Kore:**
  1. Linux cgroup RSS memory monitor kore. Soft limit 240 MB, hard limit 320 MB.
  2. Jodi kono process 85% memory exceed kore, watchdog degraded alert dey ebong safely restart kore jate VPS OOM kill na hoy.
  3. System clock skew ($>1.5\text{s}$) ar network lag ($>500\text{ms}$) track kore.

---

### Agent A8: Ledger & Trade Tracker (The Position Sentinel)
- **Role:** Database & Live Trade Tracker.
- **Files:** `edge/store/db.py`, `edge/tracker/state_machine.py`, `edge/tracker/tracker.py`
- **Ki Kaaj Kore:**
  1. SQLite database-e shob trade ar fill persist kore.
  2. Fired trades-ke `ACTIVE` status-e live track kore.
  3. **The Golden Shift:** Price TP1 hit korle automatically Stop Loss-ke Entry-te (Breakeven) tene ney! Trade 100% safe hoye jaay.
  4. TP2 hit hole TP1 level-e SL trail kore dey.
  5. Jodi price pullback kore Entry chue dey, trade `BE_HIT` (0.0R loss) hishebe safely close kore.

---

### Agent A9: Eval Curator & Dispatcher (The Telegram Producer)
- **Role:** Card Validation & Telegram Bot.
- **Files:** `edge/tg/eval_curator.py`, `edge/tg/bot.py`
- **Ki Kaaj Kore:**
  1. A4 theke approved decision ashle, card format korar age geometrical sanity check kore (e.g. Long-e SL entry-r niche kina, TP entry-r upore kina).
  2. Telegram-e pathanor jonno visual emoji tags, risk %, confidence score, ar interactive inline action buttons (`⚡ Confirm Fill`, `🚫 Cancel`, `❌ Emergency Close`) generate kore.
  3. Human trader Telegram-e button click korle callback receive kore journal update kore.
