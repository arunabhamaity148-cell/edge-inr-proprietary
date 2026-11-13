# Document 07: Quant Math & Risk Management (Benglish)

Amader system kono gutkha-trader-er moto "mone hocche upore jabe" bhabe trade kore na!
System strictly **Mathematical Probability**, **Kelly Criterion**, **Tax Drag Compensation**, ar **TCR (Theta Coverage Ratio)** follow kore.

---

## 1. After-Tax Quarter-Kelly Criterion

### Kelly Criterion Ki?
Kelly Criterion holo 1956-e John Kelly-r toiri kora ekta famous mathematical formula, ja shob top hedge fund (jemon Renaissance Technologies) use kore dekhe je ekti trade-e koto percent capital risk kora uchit.

### Standard Kelly Formula:
$$f^* = \frac{p \times b - q}{b}$$
- $p$ = Win Probability (amader isotonic calibrated model theke ashe, e.g. 0.60)
- $q = 1 - p$ = Loss Probability (e.g. 0.40)
- $b$ = Payoff Ratio (e.g. 1.6R)

### Indian Tax Drag ($31.2\%$) Adjustment:
India-te 30% VDA flat tax + 4% cess = 31.2% tax kate. Tai net payoff kome jaay:
$$b_{\text{net}} = b \times (1 - 0.312)$$
$$f^*_{\text{net}} = \frac{p \times b_{\text{net}} - q}{b_{\text{net}}}$$

### Keno Quarter-Kelly ($0.25 \times f^*$)?
Full Kelly use korle account-e beshi drawdown ashe. Tai institutional risk management rule holo **Quarter-Kelly**:
$$f_{\text{used}} = 0.25 \times f^*_{\text{net}}$$

### Strict Risk Limits:
- **Default Risk per Trade:** $1.0\%$ of Total Equity. (₹5 Lakh account-e ₹5,000 max risk).
- **Hard Risk Cap:** $2.0\%$ maximum. Kokhono 2% er besi risk neya hoy na, joto boro setup-i hok na keno!
- **Negative Kelly Rejection:** Jodi $f^* \le 0$ hoy (mane trade-ti mathematically losing expectation), system instant reject kore: `NEGATIVE_KELLY`.

---

## 2. TCR: Theta Coverage Ratio (Time Decay & Carry Drag)

### TCR Ki?
Jokhon amra futures ba spot-e position hold kori, prottek 8 ghonta por por funding rate ba time decay (Theta) kate.
**Theta Coverage Ratio (TCR)** hisheb kore dekhe je amader expected profit target ei time decay-ke koto gun cover korche:

$$\text{TCR} = \frac{\text{Expected Gain (bps)}}{\text{Funding Rate per 8h (bps)} \times \text{Holding Periods}}$$

### TCR Benchmark Rule:
- **Rule:** $\text{TCR} \ge 3.0$
- **Mane:** Expected profit at least 3-gun boro hote hobe maximum holding period-er funding carry cost theke!
- Jodi $\text{TCR} < 3.0$ hoy, tar mane funding fee kheye profit sesh kore debe, tai oi trade neya hoy na!

---

## 3. Position Sizing & Liquidity Caps

Mone koro amader ₹5,00,000 starting equity ache. Amra 1% risk nebo (₹5,000).
BTC/INR entry ₹52,00,000, Stop Loss ₹50,52,000.
$$\text{SL Distance} = \frac{52,00,000 - 50,52,00,000}{52,00,000} = 2.85\%$$
$$\text{Raw Notional} = \frac{\text{Risk INR}}{\text{SL Distance}} = \frac{5,000}{0.0285} \approx ₹1,75,438 \text{ INR}$$

### Liquidity Caps (Slippage Safety):
Kintu amra ek sathe eto taka enter korte pari na jodi order book-e volume na thake!
Tai 2-to liquidity cap ache:
1. **20-Day Median Volume Cap:** Notional size 20-day median volume-er $5\%$-er besi hote parbe na.
2. **1-Hour Depth Cap:** Notional size 1-hour depth @ 0.5%-er $10\%$-er besi hote parbe na.

Ei caps ensure kore je tumi jokhon market-e order debe, zero slippage-e order fill hobe!

---

## 4. The Loss Limit Circuit Breakers (The Safety Ladder)

Account prottek din, shoptah, ar mash-e protect korar jonno automatic circuit breaker ache:

| Timeframe | Maximum Loss Ceiling | Action Taken by Bot |
|---|---|---|
| **Daily** | **-3.0% Equity** | Instant Killswitch active! Sei din ar kono trade fire hobe na. 24h cooldown. |
| **Weekly** | **-6.0% Equity** | Sei shoptah-r jonno sob signal scanners freeze hoye jaay. |
| **Monthly** | **-10.0% Equity** | Full system lockdown. Human audit chara bot restart kora jaabe na. |
| **Consecutive** | **8 Consecutive Losses** | Model calibration failure flagged. Re-training required. |
