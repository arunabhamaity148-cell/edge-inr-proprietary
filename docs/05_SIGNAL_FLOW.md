# 05_SIGNAL_FLOW.md — The Journey of a Live Signal (Benglish)

Ei document-e amra ekdom chokhe dekhar moto kore bujhbo kivabe Binance-er ekta choto tick theke shuru kore amader Telegram-e ekta high-probability **Signal Card** ashe.

---

## 1. The High-Level Pipeline (ASCII Diagram)

```
[Binance Futures WS]
        |
        v (1. Ingest)
[A1: Feed Steward] (VPS A) ---> Core NATS: v2.tick.BTC_USDT:USDT
        |
        v (2. Math Computation)
[A2: Feature Engine] (VPS A) ---> 14 Quantitative Edges (I1 to I14)
        |
        v (3. Alpha Strategy)
[A3: Strategist] (VPS A) ---> JetStream: v2.signal (Candidate generated)
        |
   =================== AutoSSH Encrypted Tunnel ===================
        |
        v (4. Gate Scrutiny)
[A4: Veto Engine] (VPS B) ---> 20 Hard Gates + 6 Soft Degraders Check
        |
        v (5. Cost & EV Check)
[A5: Cost Modeler] (VPS B) ---> EV_net >= 1.5 bps & Carry bleed <= 30%
        |
        v (6. Dynamic Sizing)
[A6: Dynamic Sizer] (VPS B) ---> Tier Ladder (T1/T2/T3) & Leff <= 3.0x
        |
        +-----------------------------------+
        |                                   |
        v (7A. Paper Simulator)             v (7B. Human Notification)
[A7: Paper Engine / A8: Tracker]     [A9: Telegram Bot]
        |                                   |
   SQLite Database                    User Phone Alert
```

---

## 2. Step-by-Step Breakdown (With Code & Data)

### Step 1: Live Ingestion on VPS A (`edge/ingest`)
1. Binance WebSocket connection theke raw JSON trade message ashe:
   `{"s": "BTCUSDT", "p": "95000.0", "q": "0.15", "T": 1700000000123}`
2. A1 Feed Steward eta receive kore `msgspec` struct `Tick`-e parse kore:
   ```python
   tick = Tick(
       symbol="BTC/USDT:USDT",
       price=95000.0,
       quantity=0.15,
       timestamp_ns=1700000000123000000
   )
   ```
3. Eta **Core NATS topic** `v2.tick.BTC_USDT_USDT`-te broadcast hoy (Instant, < 0.1ms latency, zero disk write).

---

### Step 2: Feature Math Engine on VPS A (`edge/features`)
1. A2 Feature Engine tick receive kore ring buffer update kore.
2. 14-ti quantitative edges calculate hoy:
   - **I1 Funding Fade:** 8h FR = $+0.045\%$ (Heavy positive) $\implies$ Short bias (+0.82)
   - **I2 OI Quadrant:** Long Liquidation regime detect holo $\implies$ Weakening longs (+0.65)
   - **I5 Order Book Imbalance (OBI):** Top 5 levels $\text{OBI} = -0.52$ (Ask side heavy)
3. Microstructure state calculate hoye publish hoy `v2.feature.BTC_USDT_USDT`-te.

---

### Step 3: Strategist Alpha Evaluation on VPS A (`edge/strategist`)
1. A3 Strategist active edges gulo combine kore:
   - Funding Rate extreme over-leveraged long + OBI sell pressure = High conviction Short setup!
   - Composite Confidence Score: $0.78$ (Threshold $0.65$ pass).
2. Strategist ekta **Candidate Signal** pack kore:
   ```python
   candidate = Candidate(
       symbol="BTC/USDT:USDT",
       side="SHORT",
       entry_price=95000.0,
       tp1=94000.0,        # Target 1: -1000 USD (-1.05%)
       tp2=93000.0,        # Target 2: -2000 USD (-2.10%)
       stop_loss=95800.0,  # Stop Loss: +800 USD (+0.84%)
       confidence=0.78,
       active_edges=["I1_FUNDING_FADE", "I5_OBI", "I2_OI_QUADRANT"],
       is_futures=True
   )
   ```
3. Candidate publish hoy **Durable JetStream topic** `v2.signal`-e.

---

### Step 4: Network Transit (AutoSSH Port 4222 Forwarding)
NATS broker VPS A-r localhost:4222-te cholche. VPS B-r AutoSSH tunnel instant ei message transmit kore VPS B-r subscriber-der kache pouchhe dey (< 2ms ping latency).

---

### Step 5: Veto Scrutiny on VPS B (`edge/veto`)
VPS B-r A4 Veto Engine candidate-ke 20-ti Hard Gates-er moddhe chalay:
1. **G01 (Funding Against You):** Trade is SHORT, Funding is $+0.045\%$.
   - Short receives funding! $\implies$ **PASS** (Zero penalty, actually an advantage!).
2. **G02 (OI Collapse):** OI drop is normal (0.4% in 5m) $\implies$ **PASS**.
3. **G03 (Adverse News):** No breaking news on BTC in last 30m $\implies$ **PASS**.
4. **G07 (Liquidation Wall):** Next liquidation cluster is at $93,500$ (far away) $\implies$ **PASS**.
5. **G14 (RAM Guard):** Current VPS B RAM is 184MB ($< 280$MB) $\implies$ **PASS**.
6. **Result:** ALL 20 HARD GATES PASSED!

---

### Step 6: Cost Modeling & EV Hurdle on VPS B (`edge/execution/cost_model`)
A5 Cost Modeler check kore fees, spread, ar slippage bad diye trade viable kina:
- Target distance: $+105$ bps
- Stop distance: $+84$ bps
- Win probability: $62\%$
- Roundtrip Futures Fees: $4.0$ bps (Maker limit fill)
- Effective Spread: $1.0$ bps
- Funding Carry: $-3.5$ bps (Short receives funding!)
- Slippage: $0.2$ bps
- **Net Expected Value ($EV_{net}$):** $+28.4$ bps.
- **Hurdle Check:** $28.4\text{ bps} \ge 1.5\text{ bps}$ $\implies$ **APPROVED!**

---

### Step 7: Dynamic Sizing on VPS B (`edge/risk/sizing`)
A6 Dynamic Sizer trade-er size fix kore:
- Confidence: $0.78$ $\implies$ Maps to **Tier 2 (T2)**.
- Leverage: Set to $1.5\times$ (Effective leverage $1.5 \le 3.0$).
- Soft Degraders: 0 active $\implies$ $100\%$ size allocated (\$1,500 notional).

---

### Step 8: Execution & Telegram Card Delivery (`edge/alert`)
1. **Paper Engine / Tracker:** Simulated order place kore database-e `PENDING` state toiri kore.
2. **Telegram Bot:** Telegram group-e audio ping sahit sundor card pathay:

```
🚨 SNIPER v2 FUTURES SIGNAL DETECTED 🚨
━━━━━━━━━━━━━━━━━━━━━━━━━━
Pair: BTC/USDT:USDT (Perpetual)
Side: 🔴 SHORT (Sell High, Buy Low)
Tier: T2 [Normal Conviction]
Leverage: 1.5x (Safe Institutional Cap)

🎯 Entry Zone: $95,000.00
🛑 Stop Loss:  $95,800.00 (+0.84% Risk)
🏁 Target 1:   $94,000.00 (-1.05% Gain)
🏁 Target 2:   $93,000.00 (-2.10% Gain)

📊 Active Edges:
• I1 Funding Fade (FR: +0.045% / 8h)
• I5 Order Book Imbalance (OBI: -0.52)
• I2 Long Liquidation Regime

💰 Expected Value (Net): +28.4 bps (Approved)
━━━━━━━━━━━━━━━━━━━━━━━━━━
Action: Place Limit Sell at $95,000 in Exchange app.
```

---
*Next: Read [docs/06_TRADE_TRACKING.md](file:///c:/Users/Arun/OneDrive/Desktop/edge-inr-proprietary/docs/06_TRADE_TRACKING.md) to understand how the trade is tracked until profit.*
