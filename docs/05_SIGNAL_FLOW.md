# Document 05: Complete Signal Flow (A to Z) (Benglish)

Ei document-e amra step-by-step bujhbo kivabe exchange-er ekta choto tick ba price movement sesh obdi tomar Telegram app-e ekta verified, actionable signal card hoye ashe.

---

## 1. High-Level 6-Step Signal Lifecycle

```
[ Step 1: Exchange Ingestion ] ──► Binance & CoinDCX live ticks
              │
              ▼
[ Step 2: Feature & Regime ]   ──► Indicators (EMA, RSI, ATR, VWAP) closed bar
              │
              ▼
[ Step 3: Candidate Generation]──► S1-S4 Strategy Scanner emits Candidate
              │
              ▼
[ Step 4: Cost & Friction ]    ──► A5 Cost Modeler checks EV & 31.2% tax
              │
              ▼
[ Step 5: 20-Gate Veto Check ] ──► A4 Veto Engine runs G0-G6 security gates
              │
              ▼
[ Step 6: Dispatch & Track ]   ──► A9 formats Telegram card & A8 starts tracking
```

---

## 2. Step-by-Step Deep Dive (Step 1 to Step 6)

### Step 1: Exchange Ingestion (Agent A1)
1. Binance Futures WebSocket theke 1m, 5m, 15m, 1h candle ar live trades ashe.
2. CoinDCX REST/WebSocket theke INR pairs (BTCINR, ETHINR, USDTINR) data ashe.
3. Agent A1 dekhe data fresh ache kina (`age <= 60s`). Fresh thakle fixed ring buffer-e store hoy.

### Step 2: Feature & Regime Calculation (Agent A2)
1. Candle officially close hole, indicator calculation shuru hoy.
2. 14-period RSI, 20/50/200 EMA, 14-period ATR, VWAP, ar Bollinger Bands calculate hoy.
3. Market Regime detect hoy:
   - `TREND_UP` (EMA stack bullish, ADX > 25)
   - `TREND_DOWN` (EMA stack bearish, ADX > 25)
   - `CHOP` (Range-bound market, ADX < 20)
   - `VOL_EXPANSION` (Bandwidth expanding after compression)

### Step 3: Candidate Generation (Agent A2)
1. 4-ti strategy (S1 theke S4) scan hoy.
2. Mone koro BTC/INR-e S2 (Sweep-Fail) setup toiri holo:
   - Prior day low sweep kore ekta clean 15m FVG toiri hoyeche.
3. Agent A2 ekta structured `Candidate` payload toiri kore:
   - `sig_id`: "2026-0147"
   - `pair`: "BTC/INR"
   - `dir`: "LONG"
   - `entry_lo`: 5,198,000 INR
   - `entry_hi`: 5,204,000 INR
   - `sl`: 5,052,000 INR
   - `tp`: [5,447,000, 5,662,000]
   - `risk_pct`: 0.01 (1% equity)
   - `conf_raw`: 0.88
4. Ei message-ta NATS subject `edge.signal.candidate`-e publish hoy.

### Step 4: Friction & Cost Evaluation (Agent A5)
1. Agent A5 candidate dekhe check kore:
   - Target gain: $|5,447,000 - 5,201,000| / 5,201,000 = +4.73\%$
   - Taker fees (0.20% x 2) = 0.40%
   - Spread (15 bps) = 0.15%
   - Slippage model = 0.14%
   - Indian TDS = 1.00%
   - 31.2% VDA tax drag on net gain
2. Total friction baad diye Net Expected Value (EV) positive kina? **YES (+₹1,840 INR)!**
3. Candidate proceed kore Step 5-e.

### Step 5: The 20-Gate Veto Evaluation (Agent A4)
Candidate VPS B-r Veto Engine-e pouchale A4 por por 7-ti gate group run kore:
1. **G0:** Killswitch off? Yes. Feed fresh (<60s)? Yes. Shob 9 agent beche ache? Yes.
2. **G1:** Volatility normal? Yes. BTC crash korche na? Yes. USDT stable? Yes.
3. **G2:** Order book-e 6x depth ache? Yes. Spread < 35 bps? Yes. Dead-zone (raat 11-4) noy? Yes.
4. **G3:** Funding rate neutral? Yes.
5. **G4:** Kono hack news nei? Blackout window nei? Yes.
6. **G5:** Open position < 2? Yes. Weekly signals < 8? Yes.
7. **Score Evaluation:** Isotonic calibrated score $0.88 \ge 0.85$ $\to$ **ACTION: FIRE_FULL!**

### Step 6: Dispatch & Real-Time Tracking (Agent A9 & A8)
1. **Agent A9 (Eval Curator):**
   - Signal Card generate kore interactive buttons shobha diye (`⚡ Confirm Fill`, `🚫 Cancel`, `❌ Emergency Close`).
   - Telegram Bot API diye tomar phone-e instant notification pathiye dey!
2. **Agent A8 (Ledger & Trade Tracker):**
   - SQLite database-e signal save kore `ACTIVE` status-e.
   - Live price monitor kora shuru kore.
   - Price TP1 hit korle instant alert dey ar Stop Loss-ke Breakeven-e tene ney!
