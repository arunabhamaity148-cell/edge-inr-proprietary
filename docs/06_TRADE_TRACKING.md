# 06_TRADE_TRACKING.md — Trade Tracker v2 & Breakeven Mechanics (Benglish)

Ei document-e amra bujhbo amader **Trade Tracker v2** (`edge/tracker/state_machine.py`) kivabe trade shuru theke shesh porjonto track kore amader labh secure kore ebong capital protect kore.

---

## 1. Trade Tracker-er Mul Uddeshya Ki?

Onek trader ache jara trade neowar por screen-er samne boshe tension kore:
- "Kokhono profit book korbo?"
- "Abar price reverse korle ki hobe?"
- "Profit dekhate dekhate trade loss-e chole gelo!"

SNIPER v2 er Trade Tracker ei shob human psychological problem dur kore. Eta ekta **Automated Finite State Machine (FSM)** jeta 24 ghonta price monitor kore robot-er moto decisions ney:
1. Entry fill confirm kore.
2. Target 1 (TP1) hit hole **50% profit book** kore.
3. Baki 50% position-er Stop-Loss-ke instant **Entry $\pm \epsilon$ (Breakeven)**-te niye jaay.
4. Tarpor price jotoi reverse koruk, **trade-e 1 poisha-o loss hote pare na!**

---

## 2. Dual-Sided Futures Geometry (LONG vs SHORT)

Futures trading-e LONG ar SHORT er price geometry ekdom ultopalta. Tracker v2 duto-i flawlessly handle kore:

### A. LONG Position Geometry:
- **Price Movement:** Amra asha kori price upore jabe.
- **Entry Price:** e.g. $\$95,000$
- **Target 1 (TP1):** $\$96,000$ ($> \text{Entry}$)
- **Target 2 (TP2):** $\$97,500$ ($> \text{Entry}$)
- **Initial Stop Loss:** $\$94,200$ ($< \text{Entry}$)
- **Breakeven Shift:** Jokhon price $\$96,000$ hit kore, Stop Loss $\$94,200$ theke uthe **$\$95,020$** ($\text{Entry} + \epsilon$) hoye jaay!

### B. SHORT Position Geometry:
- **Price Movement:** Amra asha kori price niche porbe (Sell High, Buy Low).
- **Entry Price:** e.g. $\$95,000$
- **Target 1 (TP1):** $\$94,000$ ($< \text{Entry}$)
- **Target 2 (TP2):** $\$92,500$ ($< \text{Entry}$)
- **Initial Stop Loss:** $\$95,800$ ($> \text{Entry}$)
- **Breakeven Shift:** Jokhon price $\$94,000$ hit kore, Stop Loss $\$95,800$ theke neme **$\$94,980$** ($\text{Entry} - \epsilon$) hoye jaay!

---

## 3. The Math Behind Breakeven Buffer ($\pm \epsilon$)

Shadharon retail trader-ra Stop Loss-ke shudhu entry price-e rekhe dey ($SL = Entry$). Kintu eta ekta boro bhul!

### Keno $SL = Entry$ Kharap?
Exchange-e trading korle maker/taker fee ar funding fee thake. Tumi jodi exact Entry price-e exit koro, exchange fee kata jabe ebong trade-ta **net loss**-e shesh hobe!

### The SNIPER v2 Epsilon Formula:
Amra $\epsilon$ buffer use kori jate roundtrip fees ar slippage pura cover hoye jaay:
$$\epsilon = \text{Entry Price} \times \left( \frac{\text{Roundtrip Fee Bps} + \text{Safety Buffer Bps}}{10000} \right)$$

- **LONG Trade Breakeven SL:**
  $$\text{New SL} = \text{Entry Price} + \epsilon$$
  *(Price niche porleo thik Entry-r ektu upore exit hobe, fole fee bad diyeo tumi breakeven ba slight profit-e thakbe).*

- **SHORT Trade Breakeven SL:**
  $$\text{New SL} = \text{Entry Price} - \epsilon$$
  *(Price upore uthleo thik Entry-r ektu niche buy back hobe, fee pura cover thakbe).*

---

## 4. The 4 States of the State Machine

Trade Tracker-er ekta single trade 4-ti state-er moddhe diye jaay:

```
    [PENDING]  -- (Limit price hit) --------> [FILLED]
        |                                        |
        | (Timeout / Cancelled)                  +-----> (Price hits SL) -----> [CLOSED (Loss)]
        v                                        |
    [CANCELLED]                                  v (Price hits TP1)
                                             [TP1_HIT]  (50% closed, SL -> Entry +/- eps)
                                                 |
                                                 +-----> (Price hits TP2) ----> [CLOSED (Max Win)]
                                                 |
                                                 v (Price reverts to BE)
                                             [CLOSED (Risk-Free BE)]
```

### 1. State `PENDING`:
- Signal generate houar por limit order book-e boshe ache.
- Tracker Binance tick stream-er sathe match kore. Price limit cross korle state hoy `FILLED`.

### 2. State `FILLED`:
- Active open position.
- Tracker continuous Bid/Ask ar Mark Price check kore.
- Jodi price Stop-Loss touch kore $\implies$ Position close, Telegram alert: `🔴 STOP LOSS HIT (-0.8%)`.
- Jodi price TP1 touch kore $\implies$ State transitions to `TP1_HIT`.

### 3. State `TP1_HIT`:
- **50% Profit Booked:** Half position execute hoye realized PnL ledger-e jog hoy.
- **Stop-Loss Shift:** Instantly new Stop-Loss calculate hoy ($\text{Entry} \pm \epsilon$) ar database-e update hoy.
- Telegram alert: `🎯 TP1 HIT (+1.05%)! Stop Loss moved to BREAKEVEN + eps. Free roll mode activated!`

### 4. State `CLOSED`:
- Trade complete. SQLite database (`/var/lib/edge/edge.db`)-e final PnL, duration, ar fees write hoy.

---

## 5. Reduce-Only Brackets in Futures (Accidental Flip Protection)

Futures trading-e ekta classic dangerous bug holo **"Accidental Flipped Position"**:
- Dhoro tumi 1 BTC LONG-e achho.
- Tomar Stop Loss order holo 1 BTC SELL.
- Tomar TP1 order holo 0.5 BTC SELL, TP2 holo 0.5 BTC SELL.
- Jodi shob order ekoi sathe thake, kono glitch-e jodi shob sell order execute hoye jaay, tumi hotath kore 1 BTC SHORT hoye jabe!

### Keno SNIPER v2-te Eta Impossible?
Amader execution engine shob exit orders-ke **`reduce_only = True`** flags diye execute kore.
- `reduce_only` order shudhu open position close korte pare; eta kokhono notun position open ba flip korte pare na.
- Position zero hoye gele baki shob bracket orders automatic cancel hoye jaay!

---
*Next: Read [docs/07_MATH_AND_RISK.md](file:///c:/Users/Arun/OneDrive/Desktop/edge-inr-proprietary/docs/07_MATH_AND_RISK.md) to understand Position Sizing, Leverage Limits & EV Math.*
