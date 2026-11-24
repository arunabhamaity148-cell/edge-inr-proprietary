# EDGE | INR Quant — Quantitative Strategies & Veto Gates Guide
> **S1–S4 Alpha Strategies, I1–I14 Quantitative Indicators & G01–G20 Risk Gates**  
> *Author: Arun — The Crypto Researcher*  
> *Target Execution: 7 Traded Pairs (BTC, ETH, SOL, XRP, DOGE, LINK, ADA)*  
> *Language: Benglish (Romanized Bengali) with Standard Technical English Terms*

---

## 1. Traded Universe & Core Philosophy

Amader system 7-ti primary liquid cryptocurrency derivatives pair-e trade evaluate kore:
- `BTC/USDT`, `ETH/USDT`, `SOL/USDT`, `XRP/USDT`, `DOGE/USDT`, `LINK/USDT`, ebong `ADA/USDT`.

Amader philosophy holo: **"Alpha is a proposal, Risk is a veto."**  
Strategist engine candidate trade setup propose korle seta direct live hoy na. Prothome seta 20-ti hard veto gate ebong 6-ti soft degrader-er samne porikkha dey. Jodi shob test pass kore ebong PAVA calibrator safe win probability confirm kore, tobei sei setup Telegram-e signal hishabe emit hoy.

---

## 2. The 4 Quantitative Strategies (S1–S4)

### S1: Basis Dislocation (`s1_basis`)
- **Hypothesis:** CoinDCX INR synthetic USDT price ebong Binance USDT-M perpetual mark price-er moddhe temporary divergence create hole seta 6 theke 36 ghontar moddhe mean-revert kore.
- **Warmup Rule:** Minimum 5-ti genuine rolling basis observation thaka baddhyotamulok. Synthetic fallback prohibited.
- **Trigger Conditions:**
  - Robust z-score $|z_{\text{basis}}| \ge 2.0$.
  - 4-Hour trend regime confirmation.
  - Funding rate symmetry check (funding rate trade direction-er biporite jeno excessively high na hoy).
- **Execution:** Dislocation mean reversion target-e TP set kora hoy ebong extreme structural divergence-e stop loss thake.

### S2: Liquidity Sweep (`s2_sweep`)
- **Hypothesis:** Smart money ba institutional traders ager 20-bar-er key support ba resistance pool-e stop-loss hunt kore price abar opposite direction-e aggressively reclaim kore, jaake Fair Value Gap (FVG) bola hoy.
- **Symmetric Long & Short Rules:**
  - **Bullish Sweep (`LONG`):** Prior 20-bar low-ke wick diye sweep korar por strong bullish candle close hoy ($body \ge 1.5 \times \text{ATR}$) ebong FVG retest kore.
  - **Bearish Sweep (`SHORT`):** Prior 20-bar high-ke sweep korar por strong displacement drop candle close hoy ($body \ge 1.5 \times \text{ATR}$) ebong bearish FVG retest kore.
- **Volume Filter:** Relative Volume $\text{RVOL} > 1.5$ thaka baddhyotamulok.

### S3: Volatility Coil Release (`s3_coil`)
- **Hypothesis:** Volatility compression (coiling) hole market energy accumulate kore, jar pore explosive directional breakout hoy.
- **Compression Detection:**
  - Bollinger Bandwidth $\le 0.08$ athoba rolling 200-bar percentile rank $\le 0.35$.
- **Breakout Trigger:**
  - Donchian Channel breakout confirming expansion:
    - Coil high-er opore close hole $\to$ **`LONG`**.
    - Coil low-er niche close hole $\to$ **`SHORT`**.
- **Stop Loss & Target:** SL coil-er opposite boundary-te thake ebong dynamic ATR expansion-e TP1/TP2 set hoy.

### S4: Structural Positioning Fade (`s4_positioning`)
- **Hypothesis:** Excessive retail crowding (extreme funding rate $|z| \ge 2.0$ ebong rising 4H Open Interest $\ge 5\%$) thaka shotteo price consolidate korle sharp liquidation cascade unwind trigger hoy.
- **Directional Logic:**
  - Crowded Longs Fade $\to$ High-sweep rejection dekhe **`SHORT`**.
  - Crowded Shorts Fade $\to$ Low-sweep reclaim dekhe **`LONG`**.
- **Cascade Sizing:** Dimensionless liquidation intensity check kore risk clamp kora hoy.

---

## 3. The 14 Quantitative Indicators (I1–I14)

Feature engine protiti closed candle-e nirdharito 14-ti quantitative metric calculate kore:

| Indicator Code | Indicator Name | Mathematical Definition & Purpose |
| :--- | :--- | :--- |
| **I1: Basis Z-Score** | $z_{\text{basis}}$ | Rolling median ও MAD dara standard basis dislocation. |
| **I2: RVOL (20)** | $\text{RVOL}_{20}$ | 20-bar volume median-er tulonay current volume-er ratio. |
| **I3: ATR (14)** | $\text{ATR}_{14}$ | Average True Range, volatility ebong SL/TP distance nirdharon kore. |
| **I4: FVG Clearance** | $\text{FVG}_{\text{clear}}$ | 3-bar candle sequence-er imbalance gap measurement. |
| **I5: BB Bandwidth** | $\text{BBW}$ | $\frac{\text{Upper} - \text{Lower}}{\text{Middle}}$ ratio dara compression measure kore. |
| **I6: Donchian Range** | $\text{DC}_{20}$ | Highest high ও lowest low boundaries breakout detection. |
| **I7: 4H OI Delta** | $\Delta \text{OI}_{4h}$ | Open Interest expansion ba contraction percentage. |
| **I8: Cascade Intensity**| $I_{\text{liq}}$ | Dimensionless metric measuring liquidation volume spikes. |
| **I9: Funding Z-Score** | $z_{\text{funding}}$ | 8-hour funding rate extremity tracking. |
| **I10: VWAP Stretch** | $d_{\text{vwap}}$ | Session VWAP theke price displacement standard deviation. |
| **I11: Realized Vol** | $\sigma_{\text{realized}}$ | High-frequency bar close variance annualized volatility. |
| **I12: Mark-Index Spread**| $\text{BPS}_{\text{mark}}$ | Perpetual mark price ebong index price basis in basis points. |
| **I13: Top-Book Depth** | $\text{Depth}_{0.5\%}$ | Order book-er $\pm 0.5\%$ range-e total cumulative USD liquidity. |
| **I14: ADL Band State** | $\text{ADL}_{\text{risk}}$ | Auto-deleveraging tier queue risk estimation. |

---

## 4. The 20 Hard Veto Gates (G01–G20)

Jodi kono candidate signal ei 20-ti gate-er moddhe ektao fail kore, tobe seta **FAIL-CLOSED** hoye instantly reject (VETO) hoye jay:

1. **G01 (Stale Feed):** Market candle ba tick data 1 second-er beshi stale hole veto.
2. **G02 (Uncalibrated Model):** PAVA calibrator model missing thakle ba win probability threshold-er niche thakle veto.
3. **G03 (Margin / Leverage Cap):** Maintenance margin buffer অপর্যাপ্ত hole ba effective leverage safely adjust na hole veto.
4. **G04 (Max Drawdown Breach):** 4-hour rolling drawdown limit breach hole veto.
5. **G05 (Adverse News / Macro Event):** Relevant token ba global macro bad news event active thakle veto.
6. **G06 (Funding Rate Asymmetry):** Trade direction-er against-e funding rate exorbitant ($>0.05\%$) hole veto.
7. **G07 (Basis Inversion):** Spot ebong perpetual mark price-er basis irrational inversion dekha dile veto.
8. **G08 (Thin Orderbook Depth):** $\pm 0.5\%$ depth liquidity minimum required notional-er cheye kom thakle veto.
9. **G09 (High Volatility Spill / Spread):** Bid-ask spread normal limit-er cheye beshi wide hole veto.
10. **G10 (Execution Latency Breach):** Candidate generation theke evaluation latency 500 ms cross korle veto.
11. **G11 (Liquidation Cascade Active):** Uncontrolled liquidation cascade cholte thakle veto.
12. **G12 (ADL Top Band Danger):** Exchange insurance fund drawdown ba high ADL risk thakle veto.
13. **G13 (Max Concurrent Positions):** Ekshathe 5-tir beshi position active thakle veto (`max_concurrent_positions: 5`).
14. **G14 (Dead Zone / Quiet Hours):** Low liquidity night window (23:00 theke 04:00 IST)-te veto.
15. **G15 (Macro Blackout Window):** US CPI, FOMC, ba RBI announcement-er 30-minute window-te veto.
16. **G16 (Weekly / Daily Signal Budget):** Paper trading budget 100 signals cross korle veto (`max_signals_per_week: 100`).
17. **G17 (Fiat Premium Disparity):** Domestic INR/USDT premium extreme standard deviation show korle veto.
18. **G19 (Directional Inventory Skew):** Portfolio ekmukhi over-leveraged long ba short skew hole veto.
19. **G18 (Low Win Probability / Loss Limits):** Calibrated win rate minimum threshold-er niche hole ba daily/weekly loss breach hole veto.
20. **G20 (Emergency Killswitch Active):** `/kill` ba `/pause` flag database-e active thakle veto.

---

## 5. The 6 Soft Degraders (S1–S6) & Merkle Audit Hash

Hard gate charao system-e 6-ti Soft Degrader ache. Era signal direct reject kore na, kintu risk amount ebong size multiplier (e.g. $1.0 \to 0.7 \to 0.5$) komiye dey:
- **S1 (Chaotic Volatility):** Realized volatility unusually high hole sizing 30% reduction.
- **S2 (High Fragility):** Order book depth normal-er cheye kom thakle sizing penalty.
- **S3 (Quadrant Instability):** OI ebong funding regime shift unsteady hole sizing penalty.
- **S4 (Calibration Drift):** Brier score baseline theke drift korle sizing reduction.
- **S5 (Consecutive Losses):** Portfoliote 2 ba 3-ti por por loss hole defensive sizing.
- **S6 (Probationary Instrument):** Notun pair ba low liquidity asset-e reduced risk ceiling.

### Cryptographic Merkle Audit Hash
Protiti Veto decision-e deterministic audit trail create kora hoy:
$$\text{veto\_hash} = \text{SHA256}(\text{sig\_id} + \text{action} + \text{sorted\_reasons} + \text{calibrated\_p})$$
Ei hash SQLite database-er `veto_log` table-e record hoy, jar fole pore kono dispute ba post-mortem analysis-e mathematical proof pawa jay je system kono bias chara deterministic vabe kaj koreche.

---
*Strategy & Gates document version 2.0.0 — Fully Aligned with Production Engine.*
