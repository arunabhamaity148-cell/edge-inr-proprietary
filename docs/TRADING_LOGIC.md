# EDGE/INR Trading Strategies & Quant Logic (Benglish)

Ei document-e amra bujhbo amader 4-ti proprietary trading strategies (S1 theke S4), 7-tier Veto Gate stack (G0 theke G6), ar Indian crypto tax math keno amader system-ke eto safe banay.

---

## 1. Indian VDA Tax Regime & The 1.5% Move Requirement

### Keno Scalping Banned?
India-te 2022 theke Crypto (Virtual Digital Assets / VDA)-r upor khub kothin tax rules ache:
1. **30% Flat Tax + 4% Cess = 31.2% Tax:** Tumi profit korle 31.2% tax dite hobe.
2. **NO LOSS OFFSET (Crucial Rule):** Ekti trade-e loss hole, onno trade-er profit theke oi loss deduct kora jaay na! Prottek winning trade-er gross profit-er upor 31.2% tax dite hobe.
3. **1% TDS per transaction:** Entry ar exit-e 1% kore TDS cash freeze thake.
4. **Exchange Taker Fee & Spread:** CoinDCX round trip $\approx 0.50\%$.

### Result:
Choto choto 0.3% ba 0.5% er scalping trade korle arithmetic hishebe tumi seshe tax ar fees-ei sob taka harabe!
Tai amader system shudhu **1.5% theke 5.0%+ expected move** er swing/reversion trade-e entry ney (low frequency: shoptah-e matro 3–8 ti high-conviction trades).

---

## 2. The 4 Proprietary Strategies (S1 - S4)

### S1: BASIS-SNAP (INR Cross-Venue Premium Reversion)
- **Concept:** CoinDCX-e BTC/INR er dam Binance-er synthetic fair price ($\text{BTCUSDT} \times \text{USDTINR}$) theke onk shomoy local retail demand ba fiat rail friction-er jonno deviate hoye jaay. Deviations beyond 2 standard deviations ($\pm 2.0\sigma$) 6 theke 48 ghonta-r moddhe mean-revert kore!
- **LONG Entry:** CoinDCX-e discount hole (`premium_z <= -2.0`) AND 4H trend UP thakle.
- **SHORT Entry:** CoinDCX-e high premium hole (`premium_z >= +2.0`) AND 4H trend DOWN thakle.
- **Targets:** TP1 at 1.5R, TP2 at 2.6R. SL: 1.5x ATR.

---

### S2: SWEEP-FAIL (Liquidity Grab + Displacement FVG)
- **Concept:** Obvious support/resistance pool (prior day high/low, equal lows)-er niche stop-loss hunt korar por price jodi abar pool-er bhetore close hoy (absorption), tokhon sharp reversal ashe.
- **Trigger:**
  1. Sweep candle: Wick pool-er baire jaay, body choto (<40% of range), kintu volume high (RVOL > 1.5).
  2. Next candle: Strong displacement candle (body > 1.5x ATR) ekta Fair Value Gap (FVG) toiri kore.
- **Entry:** Displacement candle-er FVG-r 50% retest-e limit order.
- **SL:** Sweep wick-er niche, capped at 1.8% adverse.
- **Targets:** TP1 1.5R (50%), TP2 3.0R (30%), runner 20% trail.

---

### S3: COIL-RELEASE (Volatility Contraction Expansion)
- **Concept:** Volatility shob shomoy cycle-e chole: high vol $\to$ low vol $\to$ high vol. Jokhon 20-bar dhore range khub tight hoye jaay (Bollinger bandwidth bottom 15th percentile), tarpor ekta massive directional expansion ashe.
- **Trigger:** 1H bar 20-bar coil range-er baire close hoy strong body (>1.2x ATR) ar high volume (RVOL > 1.8) diye.
- **Keno Perfect for Manual:** Bar confirmed close hoye geche, tai human trader relax hoye entry nite pare—latency-r kono pressure thake na.
- **Targets:** TP1 = +1.0x coil height, TP2 = +2.0x coil height.

---

### S4: POSN-FADE (Leverage Crowding Fade)
- **Concept:** Extreme positive funding ($z \ge +2.0$) ar open interest (OI) bere jaowa mane retail traders heavily leveraged long niye bose ache kintu price move korche na. Forced unwinds / liquidation cascade trigger hole price drop kore.
- **SHORT Trigger:** Funding $z \ge +2.0$ AND 4-hour OI rising $\ge 5\%$ AND failed sweep of highs.
- **Targets:** Reversion to neutral funding $\pm 0.5\sigma$, TP1 1.5R, TP2 3.0R.

---

## 3. The Veto Layer (G0 - G6 Gates)

Strategist candidate signal emit korleo, Veto Engine pass na korle kono din signal Telegram-e asbe na!

```
Candidate Signal
       │
       ▼
[ G0: Hard Kill Gate ] ── Fail? ──► HARD REJECT (Killswitch, Clock Skew, Stale Feed)
       │ Pass
       ▼
[ G1: Market State ]   ── Fail? ──► HARD REJECT (Extreme Vol, BTC Crash, Depeg)
       │ Pass
       ▼
[ G2: Venue & Rail ]   ── Fail? ──► HARD REJECT (Thin Order Book, High Spread, Dead Zone)
       │ Pass
       ▼
[ G3-G6: Penalty Ladder ] ── Apply Penalties (Crowded Funding, Unverified News)
       │
       ▼
Calibrated Confidence >= 0.85?
       ├── YES: FIRE_FULL (100% Size) ──► Telegram Broadcast
       ├── 0.80 - 0.85: FIRE_HALF (50% Size) ──► Requires Manual /confirm
       └── < 0.80: REJECT / WATCHLIST ──► Log to SQLite veto_log
```

---

## 4. After-Tax Quarter-Kelly Sizing

Amra gambling kori na, math follow kori!
- Formula: $b_{\text{net}} = b \times (1 - 0.312)$
- Quarter-Kelly: $f_{\text{used}} = 0.25 \times f^*$
- Default Risk per Trade: **1.0% of total capital**.
- Hard Risk Cap: **2.0% maximum** (kokhono 2% er besi risk neya hoy na).
- Daily Loss Limit: Day-te $-3\%$ loss hole shob signals 24h halt hoye jaay.
- Weekly Loss Limit: $-6\%$.
- Monthly Loss Limit: $-10\%$ (automatic full shutdown & human CA review).

Ei strict risk rules amader capital 100% banchiye rakhe.
