# Document 04: Trading Strategies & Veto Gates (Benglish)

Ei document-e amra bujhbo amader 4-ti proprietary trading strategy (S1 theke S4) ki bhabe kaaj kore, ar 20-Gate Veto Security Layer (G0 theke G6) kivabe amader sob taka safe rakhe.

---

## 1. Indian Crypto Tax Reality: Scalping Keno Banned?

Onk beginner trader bhabe: "Ami din-e 50-ta scalping trade korbo, choto choto 0.3% profit nebo."
Kintu India-te Crypto (VDA)-r upor 2022 theke je tax law ache, tar por scalping kora mane **direct suicide!**

1. **31.2% Flat Tax:** Joto trade-e profit hobe, gross gain-er 31.2% government-ke tax dite hobe.
2. **NO LOSS OFFSET (Crucial Rule):** Ekti trade-e ₹10,000 loss hole, ar onno trade-e ₹10,000 profit hole, income tax hishebe tumi 0 profit koro ni! Tumi ₹10,000 profit-er upor ₹3,120 tax debe, kintu losing trade-er ₹10,000 loss adjust korte parbe na!
3. **1% TDS on every transaction:** Cash liquidity freeze thake.
4. **Exchange Fee + Spread:** $\approx 0.50\%$ round trip.

### Amader Solution: High-Conviction Swing & Reversion
Amader system shudhu **1.5% theke 5.0%+ expected move** er swing/reversion trade-e entry ney. Shoptah-e matro 3 theke 8-ti solid trade hoy, kintu prottekta mathematically profitable!

---

## 2. The 4 Proprietary Strategies (S1 - S4)

### Strategy S1: BASIS-SNAP (INR Cross-Venue Premium Reversion)
- **File:** `edge/strategies/s1_basis.py`
- **Concept:** CoinDCX-e BTC/INR er dam Binance-er synthetic fair price ($\text{BTCUSDT} \times \text{USDTINR}$) theke onk shomoy local Indian retail demand ba fiat rail friction-er jonno deviate hoye jaay. Jokhon ei deviation extreme hoye jaay ($|z| \ge 2.0\sigma$), tokhon 6 theke 48 ghonta-r moddhe dam abar fair value-te fire ashe!
- **LONG Setup:** CoinDCX-e BTC discount-e cholche (`premium_z <= -2.0`) AND Higher Timeframe 4H trend UP ache.
- **SHORT Setup:** CoinDCX-e BTC high premium-e cholche (`premium_z >= +2.0`) AND 4H trend DOWN ache.
- **Targets:** TP1 at 1.5R (50%), TP2 at 2.6R (30%). Stop loss 1.5x ATR.

---

### Strategy S2: SWEEP-FAIL (Liquidity Grab + Displacement FVG)
- **Concept:** Retail traders shobai ek jaigay Stop Loss lagay (previous day high ba low-er niche). Big institutions (whales) prothome ekta jhatka diye oi stop loss gulo hunt kore (liquidity grab), tarpor aggressive buying kore ekta Fair Value Gap (FVG) toiri kore.
- **Trigger:**
  1. Sweep Candle: Price pool-er baire jaay, kintu candle-er body pool-er bhetore close hoy (absorption wick). Volume high (RVOL > 1.5).
  2. Next Candle: Displacement candle boro body niye reverse kore Fair Value Gap (FVG) banay.
- **Entry:** FVG-r 50% discount retest-e Limit order.
- **Stop Loss:** Sweep wick-er niche (strictly capped at 1.8% max risk).
- **Targets:** TP1 1.5R (50%), TP2 3.0R (30%), TP3 trail runner.

---

### Strategy S3: COIL-RELEASE (Volatility Contraction Expansion)
- **Concept:** Volatility cycle-e chole: Range compression $\to$ Explosive expansion. Jokhon 20-bar dhore Bollinger bandwidth bottom 15th percentile-e chole ashe (spring-er moto tight coil), tarpor ekta massive directional breakout ashe!
- **Trigger:** 1H bar 20-bar coil range-er baire strong candle close hoy high volume (RVOL > 1.8) niye.
- **Keno Perfect:** Bar already close hoye geche, tai human trader-er kono latency rush nei, aram-se 5-10 minute-e limit order bosano jaay.
- **Targets:** TP1 = +1.0x coil range, TP2 = +2.0x coil range.

---

### Strategy S4: POSN-FADE (Leverage Crowding Fade)
- **Concept:** Jokhon retail traders pagol-er moto high leverage long niye bose thake, funding rate extreme positive hoye jaay ($z \ge +2.0$) ebong Open Interest (OI) bariye feli. Kintu price upore uthte pare na! Tokhon ekta liquidation cascade trigger hoy ar price collapse kore.
- **SHORT Trigger:** Funding rate $z \ge +2.0$ AND 4H Open Interest rising $\ge 5\%$ AND failed sweep of high.
- **Targets:** Funding mean-revert kore neutral $\pm 0.5\sigma$-e, TP1 1.5R, TP2 3.0R.

---

## 3. The 20-Gate Veto Layer (G0 - G6)

Strategist candidate signal emit korleo, Veto Engine pass na korle kono din signal Telegram-e asbe na!

```
Candidate Signal
       │
       ▼
[ G0: Hard Kill Gate ] ── Fail? ──► HARD REJECT (Killswitch, Clock Skew, Stale Feed, Dead Agent)
       │ Pass
       ▼
[ G1: Market State ]   ── Fail? ──► HARD REJECT (Extreme Vol >95th, BTC Crash >10%, Depeg >0.5%)
       │ Pass
       ▼
[ G2: Venue & Rail ]   ── Fail? ──► HARD REJECT (Depth <6x notional, Spread >35 bps, Dead Zone)
       │ Pass
       ▼
[ G3-G6: Penalty Ladder ] ── Apply Penalties (Crowded Funding, Unverified News)
       │
       ▼
Calibrated Confidence >= 0.85?
       ├── YES: FIRE_FULL (100% Size) ──► Telegram Broadcast
       ├── 0.80 - 0.85: FIRE_HALF (50% Size) ──► Half Size Execution
       └── < 0.80: REJECT / WATCHLIST ──► Log to SQLite veto_log
```

### Gate Details:
- **G0 (Hard Kill):** Killswitch active kina, feed stale $>60\text{s}$ kina, clock skew $>1.5\text{s}$ kina, kono agent heartbeat dead kina, daily loss limit breached kina.
- **G1 (Market State):** RVOL 95th percentile-er beshi kina, BTC 4H drawdown $>10\%$ kina, USDT depeg $>0.5\%$ kina.
- **G2 (Venue & Rail):** Order book depth at least 6x target notional kina, bid-ask spread 35 bps-er beshi kina, dead-zone hours (11 PM - 4 AM IST) kina.
- **G3 (Positioning):** Extreme funding crowding penalty.
- **G4 (News):** Structural adverse news ba $\pm 20\text{m}$ macro blackout active kina.
- **G5 (Portfolio):** Max 2 concurrent positions ar max 8 signals/week ceiling cross korche kina.
- **G6 (Operational):** Human operator acknowledgment SLA breach kina.
