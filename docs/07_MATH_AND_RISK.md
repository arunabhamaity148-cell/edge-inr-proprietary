# 07_MATH_AND_RISK.md — Mathematical Rigor, Sizing Tiers & EV Hurdle (Benglish)

Ei document-e amra **SNIPER v2** er mathematical engine, dynamic sizing tiers, funding carry hurdle, ar risk management formulas gulo sohoj bhabe bujhbo.

---

## 1. The Dynamic Tier Sizing System (T1, T2, T3)

Trading-e sobcheye boro bhul holo protiti trade-e ekoi amount-er risk neowa. Kono kono trade-e market condition onek clear thake (High Conviction), abar kono trade-e edge thakleo confirmation ektu kom thake. 

Tai SNIPER v2 Section 3.2 onushare dynamic 3-tier sizing ladder use kore:

| Tier | Conviction Level | Confidence Score | Base Size Multiplier | Max Leverage ($L_{eff}$) | Use Case |
|---|---|---|---|---|---|
| **Tier 1 (T1)** | Low / Standard | $0.50 \le C < 0.65$ | **0.5x** | **1.0x (No Leverage)** | Single-edge confirmation, high market noise. |
| **Tier 2 (T2)** | Normal / Strong | $0.65 \le C < 0.80$ | **1.0x** | **1.5x - 2.0x** | Dual-edge confirmation (e.g. Funding Fade + OBI). |
| **Tier 3 (T3)** | Maximum Conviction | $C \ge 0.80$ | **1.5x** | **2.5x - 3.0x Max** | Triple-edge alignment + Liquidation Cascade exhaustion. |

### The Institutional Leverage Cap:
> **ABSOLUTE RULE:** Effective Leverage $L_{eff} \le 3.0$ AT ALL TIMES.
> Kono obosthatei system $3.0\times$-er beshi leverage allocate korbe na. 99% crypto retail trader 20x-50x leverage niye account zero kore. Amra institutional capital preservation model follow kori.

---

## 2. The Net Expected Value ($EV_{net}$) Hurdle

Kono trade-e shudhu win rate beshi thaklei trade profitable hoy na. Exchange-er fees, spread, slippage, ar funding rate profit-ke kheye fele.

### Formula:
$$\text{EV}_{\text{net}} = \text{Gross Edge} - \text{Total Friction}$$

Jekhane:
1. **Gross Edge:**
   $$\text{Gross Edge} = (P_{\text{win}} \times \text{Target Bps}) - ((1 - P_{\text{win}}) \times \text{Stop Bps})$$
2. **Total Friction:**
   $$\text{Total Friction} = \text{Roundtrip Fees} + \text{Effective Spread} + \text{Slippage} + \text{Funding Carry}$$

### The 1.5 bps Minimum Hurdle:
$$\text{EV}_{\text{net}} \ge 1.5\text{ bps}$$
Jodi shob friction bad dewar por Net EV $1.5\text{ bps}$ ($0.015\%$) er kom hoy, trade-ta **Gate G08 Veto** hoye reject hobe! Choto choto chorer moto labh-er pichone dourano amader policy noy.

---

## 3. The Funding Carry Bleed Cap (Section 2.6)

Futures trading-e ekta hidden danger holo **Funding Rate Carry Bleed**:
- Dhoro tumi ekta swing LONG trade nile jeta 24 ghonta hold korte hobe.
- Market-e 8h funding rate holo $+0.04\%$.
- 24 ghontay 3-bar funding kata jabe: $3 \times 0.04\% = 0.12\%$ ($12\text{ bps}$).
- Tomar gross profit jodi hoy $25\text{ bps}$, kintu funding carry-tei chole gelo $12\text{ bps}$ ($48\%$ of edge!), tahole trade-ta asole exchange-ke taka khawano chhara kichu na!

### The 30% Carry Bleed Rule:
$$\frac{\text{Funding Carry (bps)}}{\text{Gross Edge (bps)}} \le 0.30$$
Jodi funding carry amader gross profit potential-er **30%-er beshi** bleed kore, **Gate G09 Instant Veto** trigger kore trade reject kore debe!

---

## 4. Half-Kelly Criterion with Tax Drag

Position sizing-e amra fractional Kelly Criterion use kori jate account ruin-er probability mathematically zero hoy.

### Formula:
$$f^* = \frac{p(b + 1) - 1}{b}$$
Jekhane:
- $p$ = Win probability ($0 < p < 1$).
- $b$ = Payoff ratio ($\frac{\text{Target Distance}}{\text{Stop Distance}}$).

### Indian Crypto Tax Drag Adjustment:
India-te crypto profits-er upor 30% flat tax + 1% TDS thake, kintu losses offset kora jaay na. Tai amra tax drag factor ($T_{drag} = 0.70$) multiply kori:
$$f_{\text{adj}} = \frac{1}{2} \times f^* \times T_{\text{drag}}$$
- **Half-Kelly ($\frac{1}{2}f^*$):** Volatility shock theke 75% protection dey.
- **Tax Drag:** Tax-er por net growth rate optimize kore.

---

## 5. Theta Coverage Ratio (TCR)

Ekta trade koto ghonta hold kora thik hobe ta mapar jonno amra Theta Coverage Ratio (TCR) use kori:
$$\text{TCR} = \frac{\text{Expected Gross Return (bps)}}{\text{Expected Carry Cost (bps/hour)} \times \text{Hold Time (hours)}}$$
- $\text{TCR} \ge 3.0$: Excellent trade (Gain carry cost-er 3 gun beshi).
- $\text{TCR} < 1.5$: Hazardous trade (Hold korle carry bleed profit kheye fele).

---

## 6. Safe Arithmetic & Zero Division Guards

System-er protiti mathematical function fail-safe:
- Protiti division-e denominator safe clamp kora:
  ```python
  safe_denominator = max(abs(denominator), 1e-9)
  result = numerator / safe_denominator
  ```
- Kono indicator future data dekhe na (No lookahead bias).
- `numpy.float32` use kora hoy jate precision loss na hoy ebong memory compact thake.

---
*Next: Read [docs/08_TELEGRAM_GUIDE.md](file:///c:/Users/Arun/OneDrive/Desktop/edge-inr-proprietary/docs/08_TELEGRAM_GUIDE.md) to learn how to operate the bot via Telegram.*
