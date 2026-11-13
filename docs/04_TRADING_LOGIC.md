# 04_TRADING_LOGIC.md — 14 Quantitative Edges & 20 Veto Gates (Benglish)

Ei document-e amra **SNIPER v2** er brain bujhbo:
1. **14-ti Quantitative Institutional Edges (I1 theke I14)** ja profit opportunity toiri kore.
2. **20-ti Hard Veto Gates (G01 theke G20) + 6-ti Soft Degraders** ja amader loss theke banchay.

---

## Part 1: The 14 Quantitative Institutional Edges (I1 to I14)

Tradition retail traders shudhu simple RSI ba MACD dekhe trade kore ebong 90% loss kore. Institutional quants market-er microstructure ar derivatives mechanics use kore trade kore. SNIPER v2-te amra 14-ti institutional edges 3-ti wave-e bhag korechi:

### Wave 1: Derivatives Mechanics (Foundation)
Derivatives market-e leverage thakar karone extreme imbalances toiri hoy:

#### 1. I1: Funding Rate Fade (`compute_i1_funding_fade`)
- **Concept:** Jokhon market-e shobai ek side-e bhorsha kore (e.g. shobai Long), Funding Rate extreme high hoye jaay (e.g. > +0.05% per 8h). Longs-der protek 8 ghontay bhari fee dite hoy. Ek somoy long positions liquidate ba close hote shuru kore ebong price reverse kore!
- **Edge Rule:**
  - Jodi 8h Funding Rate $> +0.03\%$ (extreme positive) $\implies$ **SHORT Signal** (Fade the over-leveraged longs).
  - Jodi 8h Funding Rate $< -0.03\%$ (extreme negative) $\implies$ **LONG Signal** (Fade the over-leveraged shorts).

#### 2. I2: Open Interest (OI) Quadrants (`compute_i2_oi_quadrant`)
- **Concept:** Price movement-er shathe Open Interest (OI) barche na komche tar upor bhitti kore 4-ti regime toiri hoy:
  1. **Long Buildup:** Price $\uparrow$, OI $\uparrow$ (Bullish trend strong).
  2. **Short Buildup:** Price $\downarrow$, OI $\uparrow$ (Bearish trend strong).
  3. **Long Liquidation / Squeeze:** Price $\downarrow$, OI $\downarrow$ (Longs being liquidated, bottom forming).
  4. **Short Covering / Squeeze:** Price $\uparrow$, OI $\downarrow$ (Shorts being squeezed, top forming).
- **Edge Rule:** Trend continuation ar squeeze reversal detect kore signal generate kora.

#### 3. I3: Liquidation Cascade Exhaustion (`compute_i3_liquidation_cascade`)
- **Concept:** Price jokhono ektana crash kore, hajaro trader-er liquidation trigger hoy. Liquidation engine market order mere price-ke temporary extreme under-priced kore dey. Cascade shesh holei market rubber band-er moto bounce back kore!
- **Edge Rule:**
  - Sudden OI drop $> 3\%$ in 5 mins + Mark Price z-score $<-2.5\sigma \implies$ **LONG Reversal (Bounce)**.
  - Sudden OI drop $> 3\%$ in 5 mins + Mark Price z-score $>+2.5\sigma \implies$ **SHORT Reversal (Rejection)**.

#### 4. I4: Spot-Perp Basis Mean Reversion (`compute_i4_basis_reversion`)
- **Concept:** Basis $= \frac{\text{Perp Price} - \text{Spot Price}}{\text{Spot Price}}$.
  Normal somoy perp ar spot price pray soman thake. Kintu mania ba panic-e basis extreme diverge kore.
- **Edge Rule:** Basis $> +0.20\%$ hole Perp overvalued $\implies$ **SHORT Perp**. Basis $< -0.20\%$ hole Perp undervalued $\implies$ **LONG Perp**.

---

### Wave 2: Microstructure Alpha (Order Flow & Volatility)

#### 5. I5: Order Book Imbalance (OBI) (`compute_i5_obi`)
- **Concept:** Order book-er top 5 levels-e Bid volume ar Ask volume-er tulona:
  $$\text{OBI} = \frac{\sum V_{\text{bid}} - \sum V_{\text{ask}}}{\sum V_{\text{bid}} + \sum V_{\text{ask}}}$$
- **Edge Rule:** $\text{OBI} > +0.40$ hole buyers dominant; $\text{OBI} < -0.40$ hole sellers dominant.

#### 6. I6: Trade Flow Imbalance & Toxic Flow (`compute_i6_trade_flow_imbalance`)
- **Concept:** Aggressive market buy volume vs market sell volume track kore. Institutional "toxic" informed flow kon dike jacche ta detect kore.

#### 7. I7: Liquidity Density & Slippage Asymmetry (`compute_i7_liquidity_density`)
- **Concept:** Bid side ar Ask side-e depth koto thick ta mapay. Jodi bid side empty hoy, choto sell order-e price bhalo crash korbe.

#### 8. I8: Multi-Timeframe Volatility Regime (`compute_i8_vol_regime`)
- **Concept:** Garman-Klass ar Parkinson volatility use kore market regime categorize kora:
  - `COMPRESSION`: Volatility squeeze (Breakout preparing).
  - `EXPANSION`: Strong trend movement.
  - `EXHAUSTION`: Climax move, mean-reversion preparing.

#### 9. I9: Microstructure Fragility Indicator (MFI) (`compute_i9_fragility`)
- **Concept:** High spread + Low depth = Fragile market. Ei shomoy trade kora hazardous. MFI high hole trade size automatic komano hoy.

---

### Wave 3: Cross-Asset & Meta-Layer

#### 10. I10: Cross-Perp Funding Dispersion (`compute_i10_funding_dispersion`)
- **Concept:** BTC, ETH, SOL-er moddhe funding rate divergence track kore outperforming ba underperforming asset khuje ber kora.

#### 11. I11: Dynamic Funding-Carried Basis (`compute_i11_carried_basis`)
- **Concept:** Basis ar 8h funding yield combine kore annualized carry rate calculate kora.

#### 12. I12: Composite Institutional Edge Confidence (`compute_i12_composite_confidence`)
- **Concept:** Shob active edges gulo-ke mathematically combine kore 0.0 theke 1.0 porjonto unified confidence score calculate kora.
- **Rule:** Minimum 2-ti uncorrelated edges confirm na korle trade trigger hobe na.

#### 13. I13: Asymmetric Target & Bracket Placement (`compute_i13_asymmetric_targets`)
- **Concept:** Fixed percentage TP/SL use na kore ATR (Average True Range) ar liquidation cluster anusare TP1 (1.0x ATR), TP2 (2.0x ATR), ar SL (1.2x ATR) dynamically set kora.

#### 14. I14: Adverse Selection Defense (`compute_i14_adverse_selection`)
- **Concept:** Limit order fill houar por price immediate against-e jaowa theke protect kore.

---

## Part 2: The 20 Hard Veto Gates (G01 to G20)

Trade approve korar age Veto Engine (`edge/veto/gates.py`) 20-ti gate check kore:

| Gate | Name | Threshold | Description |
|---|---|---|---|
| **G01** | **Funding Against You** | FR > 0.03% (Long) / < -0.03% (Short) | Heavy funding fee jate na dite hoy. |
| **G02** | **OI Collapse In Progress** | OI drop > 2.5% in 5m | Forced liquidation cascade-e entry nisedh. |
| **G03** | **Adverse News Shock** | Severe negative headline < 30m | Breaking bad news thakle trade veto. |
| **G04** | **Basis Dislocation Shock** | \|Basis\| > 0.40% | Abnormal spot-perp gap (Exchange glitch/panic). |
| **G05** | **Order Book Toxicity (VPIN)** | VPIN > 0.70 | HFT toxic informed flow active thakle trade veto. |
| **G06** | **Cascade In Progress** | Cumulative liq > $5M in 3m | Price waterfall cholakale chaku dhorar cheshta bondho. |
| **G07** | **Liquidation Geometry Trap** | Distance to major liq wall < 0.5% | Liquidation magnet trap theke bacha. |
| **G08** | **Negative / Sub-Hurdle EV** | $EV_{net} < 1.5$ bps | Khub choto labh-er trade reject. |
| **G09** | **Excessive Funding Carry** | Carry > 30% of Gross Edge | Profit funding fee-te ure jabe emon trade veto. |
| **G10** | **Bid-Ask Spread Blowout** | Spread > 5.0 bps | High spread-e entry tei loss hoy, tai reject. |
| **G11** | **Macro Event Lockdown** | CPI / FOMC release $\pm 15$ mins | High volatility announcement time-e trade bandho. |
| **G12** | **Maximum Correlation Cap** | Portfolio correlation > 0.75 | Ekoi direction-e BTC + ETH duto high trade bondho. |
| **G13** | **Daily Loss Circuit Breaker** | Realized daily loss > 2.0% | Din-er max loss hit hole bot 24 ghonta sleep mode. |
| **G14** | **System RAM Watchdog** | VPS RAM > 280MB | Memory safe limit cross korle new orders block. |
| **G15** | **Data Staleness Trap** | Feed latency > 3.0 sec | Purono market data-te trade kora criminal. |
| **G16** | **Agent Heartbeat Failure** | Any agent timeout > 15s | Kono sub-agent dead hole fail-closed lockout. |
| **G17** | **Excessive Leverage Cap** | Effective Leverage $L_{eff} > 3.0$ | Gambler leverage strictly blocked. |
| **G18** | **Zero / Negative Risk Distance**| TP $\le$ Entry or SL $\ge$ Entry (Long) | Mathematical sanity check on brackets. |
| **G19** | **Market Fragility Shock** | MFI > 0.80 | Extreme thin book liquidity conditions. |
| **G20** | **Duplicate Directional Exposure**| Existing open trade on same symbol | Over-concentration block. |

---

## Part 3: The 6 Soft Degraders (S1 to S6)

Hard gate trade reject kore, kintu Soft Degrader trade reject kore na — borong position size 20% theke 50% komiye dey:

| Degrader | Trigger Condition | Size Penalty |
|---|---|---|
| **S1: Mild Funding Drag** | Funding against position by 0.01% - 0.03% | Size $-25\%$ |
| **S2: Moderate OBI Resistance**| OBI moderately opposing candidate side | Size $-20\%$ |
| **S3: Elevated Volatility** | ATR > 85th percentile | Size $-30\%$ |
| **S4: Spread Widening** | Spread between 2.5 bps and 5.0 bps | Size $-20\%$ |
| **S5: Low Historical Sample** | Strategy sample size < 50 trades | Size $-35\%$ |
| **S6: Weekend Thin Liquidity**| Saturday/Sunday Asian session hours | Size $-20\%$ |

---
*Next: Read [docs/05_SIGNAL_FLOW.md](file:///c:/Users/Arun/OneDrive/Desktop/edge-inr-proprietary/docs/05_SIGNAL_FLOW.md) to follow a live tick's path to Telegram.*
