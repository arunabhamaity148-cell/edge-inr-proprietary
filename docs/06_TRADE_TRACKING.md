# Document 06: Trade State Machine & Position Tracking (Benglish)

Ei document-e amra bujhbo amader **Trade Tracker Agent (A8)** kivabe kaaj kore, ar kivabe eta prottekta active trade-ke monitor kore tomar capital $100\%$ safe rakhe.

---

## 1. Tracker Agent (A8) Keno Eto Important?

Onk trader entry toh ney, kintu tarpor ki hoy:
- Market 2% profit-e jete jete abar ghure loss-e chole ashe!
- Manush ghumie pore ba laptop bondho thake, ar market reverse kore capital udhiye dey!

**Amader Tracker Agent (A8) kokhono ghumaay na!**
- ETA 24 ghonta live ticker dekhte thake.
- Ekbar signal Telegram-e fire hole, eta SQLite-e `ACTIVE` status-e register hoy.
- Price jokhon-i Take Profit 1 (TP1) touch korbe, Tracker instant bot theke alert pathabe ebong **Stop Loss-ke Entry price-e tene nebe!**

---

## 2. Complete Trade State Machine Lifecycle

```
           ┌──────────┐
           │  ACTIVE  │
           └────┬─────┘
                │
     ┌──────────┴──────────┐
     │ Price <= SL         │ Price >= TP1 (+1.5R)
     ▼                     ▼
┌──────────┐         ┌───────────┐
│  SL_HIT  │         │  TP1_HIT  │ ──► [GOLDEN SHIFT: Move SL to Breakeven (Entry)!]
└──────────┘         └─────┬─────┘
 (Loss = -1.0R)            │
 (Closed)       ┌──────────┴──────────┐
                │ Price <= Breakeven  │ Price >= TP2 (+3.0R)
                ▼                     ▼
          ┌──────────┐          ┌───────────┐
          │  BE_HIT  │          │  TP2_HIT  │ ──► [ACTION: Trail SL to TP1 level]
          └──────────┘          └─────┬─────┘
          (0.0R Loss,                 │ Remaining 20% Trails 1H EMA20
           Capital Safe)              ▼
                                ┌───────────┐
                                │ FULL_EXIT │
                                └───────────┘
```

---

## 3. The 4 Main State Transitions

### Transition 1: ACTIVE $\to$ TP1_HIT (+1.5R Gain)
- **Kokhono Hoy:** Price jokhon TP1 target touch kore.
- **Bot Alert:** `🚀 TP1 HIT (+1.5R)! Book 50%. Move SL to Entry (Breakeven).`
- **What Happens:**
  1. Tumi position-er 50% profit book korbe.
  2. Tracker local memory ar SQLite database-e Stop Loss-ke change kore **Entry Price (Breakeven)** kore dey.
  3. **The Result:** Ei trade-e ar 1 paisa-o loss houar chance nei! Downside risk zero ($0.0\%$).

### Transition 2: TP1_HIT $\to$ BE_HIT (Breakeven Exit)
- **Kokhono Hoy:** TP1 hit houar por jodi market sudden reverse kore abar entry price-e chole ashe.
- **Bot Alert:** `🛡️ Breakeven Hit. Trade closed at 0R after TP1. Capital protected.`
- **What Happens:**
  1. Baki 50% position entry price-e (0 loss) close hoye jaay.
  2. TP1-e je 50% profit book hoyechilo, seta tomar pocket-e theke gelo!
  3. Net result: Market collapse korleo trade-ti overall profitable roilo!

### Transition 3: TP1_HIT $\to$ TP2_HIT (+3.0R Gain)
- **Kokhono Hoy:** Market jodi aro powerful momentum niye TP2 touch kore.
- **Bot Alert:** `🔥 TP2 HIT (+3.0R)! Book 30%. Trail SL to TP1 level.`
- **What Happens:**
  1. Aro 30% position profit-e book kora hoy.
  2. Stop Loss-ke aro upore tene **TP1-er level-e trail** kora hoy.
  3. Baki 20% runner position 1H EMA20 trail kore chole joto khon trend cholbe.

### Transition 4: ACTIVE $\to$ SL_HIT (-1.0R Risk Stop)
- **Kokhono Hoy:** Trade neouar por jodi setup fail kore ar price direct initial Stop Loss touch kore.
- **Bot Alert:** `🛑 SL HIT (-1.0R)! Trade closed. Manage your risk.`
- **What Happens:**
  1. Position immediately close hoye jaay.
  2. Loss strictly capped at initial planned risk ($1\%$ equity).
  3. Konodin account blow-up hoy na!

---

## 4. Mathematical Formula for R-Multiple (Zero-Division Safe)

R-multiple mane holo: Initial risk-er koto gun profit ba loss holo.

### LONG Trade Formula:
$$R = \frac{P_{\text{current}} - P_{\text{entry}}}{P_{\text{entry}} - P_{\text{SL, initial}}}$$

### SHORT Trade Formula:
$$R = \frac{P_{\text{entry}} - P_{\text{current}}}{P_{\text{SL, initial}} - P_{\text{entry}}}$$

- **Zero Division Guard:** Jodi kono karone $P_{\text{entry}} == P_{\text{SL}}$ hoy (risk distance zero), code ZeroDivisionError throw kore na, safe default `0.0R` return kore fail-closed hoye jaay!
