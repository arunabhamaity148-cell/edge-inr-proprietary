# EDGE | INR Quant — 15 Pairs, Cluster/Beta Caps, Strategies S1–S6 & Veto Gates

> **Complete Beginner Guide: Universe, Portfolio Risk Math, Alpha Logic & G01–G20**  
> *Author: Arun — The Crypto Researcher*  
> *Synced to Production Baseline: `config/edge.yaml`, `edge/strategies/`, `edge/veto/`*  
> *Language: Beginner-Friendly Benglish*

---

## 1. The 15-Pair Universe & 6 Clusters (`C1`–`C6`)

Phase 2-te amader scanner 7-ta pair theke baraiye **15-ta liquid Futures pair** cover kore (Crypto + Tokenized Gold `XAUUSDT`).

### Full 15-Pair Reference Table (`edge/veto/risk_caps.py` & `config/edge.yaml`)

| Cluster | Cluster Name | Symbols (`Binance USDT-M`) | Tier Hurdle Floor | Default BTC-Beta | Trading Personality (Beginner Note) |
| :--- | :--- | :--- | :---: | :---: | :--- |
| **C1** | **Core Majors** | `BTCUSDT`, `ETHUSDT`, `BNBUSDT` | `BTC`: **65 bps**<br>`ETH/BNB`: **75 bps** | `BTC`: `1.00`<br>`ETH`: `1.10`, `BNB`: `0.95` | Deepest liquidity, tighter spread, clean trends. |
| **C2** | **High-Beta L1 / Meme** | `SOLUSDT`, `XRPUSDT`, `DOGEUSDT`, `ADAUSDT` | **100–120 bps**<br>(`ADA`: 120 bps) | `1.15 – 1.35`<br>(`SOL`: 1.35) | Fast movers, ekshathe ekdike spike/dump kore. |
| **C3** | **Alt-L1 / AI** | `AVAXUSDT`, `NEARUSDT` | **100 bps** | `1.35` | High volatility momentum & ORB candidates. |
| **C4** | **DeFi / Oracle** | `LINKUSDT`, `UNIUSDT`, `AAVEUSDT` | **120 bps** | `1.20 – 1.25` | Mid-cap DeFi liquidity; wider hurdle required. |
| **C5** | **Legacy PoW** | `LTCUSDT`, `BCHUSDT` | **100 bps** | `1.05` | Older PoW pairs; independent sweep/coil bursts. |
| **C6** | **Macro Safe-Haven** | `XAUUSDT` (Tokenized Gold) | **65 bps** | **`0.02`** | **Uncorrelated!** Crypto dump holeo XAU crypto-beta khay na. |

### Keno `ARB`, `OP`, `SUI`, ebong `TRX` Strictly Excluded?
- **`ARB` & `OP` (Heavy Token Unlock Dilution):** Regular monthly investor/team unlock-er karone trend sustain kore na, fake breakout besi hoy ebong technical signals noisy hoye jay.
- **`SUI` (Choppy Microstructure / Unlock Overhang):** Orderbook sudden thin hoye slippage baray ebong sharp wick diye stop-loss hunt kore.
- **`TRX` (Ultra-Low Vol / Range-Bound Grind):** ATR eto kom je Indian cost + VDA tax + hurdle cross kore clean 1.6R–2.2R trade pawa hard.

---

## 2. Portfolio Cluster & Net Directional BTC-Beta Risk Caps

**Beginner Problem:** Dhoren apni `BTC LONG`, `SOL LONG`, `DOGE LONG`, ebong `AVAX LONG` — char-te alada trade nilen. Dekhte 4-te alada coin, kintu market-e BTC 4% porle **char-tei ekshathe 6–8% drop korbe**! Eta ashole 1-ta mega-trade, 4-ta independent trade noy.

Ei correlation trap atkate `edge/veto/risk_caps.py` duto live guard chalay:

### A. 6-Cluster Concurrency Rules (`evaluate_portfolio_caps`)
| Rule | Limit | Beginner Example |
| :--- | :---: | :--- |
| **Max Total Concurrent Positions** | **5** | Ekshathe shorboccho 5-ta active/pending trade open thakte parbe. |
| **Max Per Cluster** | **2** | `C1`-e `BTC` + `ETH` open thakle `BNB` veto (`G17_CLUSTER_CONCURRENCY_CAP`). |
| **Max Same-Dir in `C2` (Volatile)** | **1** | `SOL LONG` open thakle `XRP LONG` **VETO**, kintu `XRP SHORT` **ALLOWED** (`G17_C2_SAME_DIR_CAP`). |
| **Max Same-Dir Crypto (`C1–C5`)** | **3** | 3-te crypto `LONG` (`BTC, SOL, LINK`) open thakle 4th crypto `LTC LONG` **VETO**, kintu **`XAUUSDT` (`C6`) `LONG` ALLOWED** (`G17_SAME_DIR_CRYPTO_CAP`)! |

### B. Net Directional BTC-Beta Cap (Simple Math Example!)
System protiti second-e `!markPrice@arr@1s` ebong tick theke `EWMABetaTracker` diye **O(1) memory EWMA BTC-beta ($\beta_i$)** update kore (`XAU` beta $\approx 0.02$). Rule holo:
$$\left| \sum (\text{dir}_i \times \text{risk}_i \times \beta_i) \right| \le 2.5 \times \text{base\_risk\_pct}$$

- At `base_risk_pct = 0.005` (**0.50%**), maximum allowed Net BTC-Beta exposure = `2.5 × 0.50% =` **`1.25%`** (`0.0125`).
- **Real Example:**
  1. Trade 1: `BTC LONG` at `0.50%` risk (`beta = 1.00`) $\to$ `+0.50%`
  2. Trade 2: `SOL LONG` at `0.50%` risk (`beta = 1.35`) $\to$ `+0.675%` (Running Total = **`+1.175%`**, safe $\le 1.25\%$)
  3. Ebar jodi Trade 3 **`AVAX LONG`** (`0.50%`, `beta = 1.35`, adds `+0.675%`) ashe $\to$ Projected Net Beta = `1.175% + 0.675% = 1.85% > 1.25%` $\implies$ **INSTANT VETO (`G17_NET_BTC_BETA_CAP`)!**
  4. Kintu Trade 3 jodi **`ETH SHORT`** (`-0.50% × 1.10 = -0.55%`) hoy $\to$ Projected = `1.175% - 0.55% = +0.625% <= 1.25%` $\implies$ **ALLOWED** (hedge hoye beta komlo!).

---

## 3. Core-Anchored Soft-Confluence & Hybrid ATR Hurdle

### A. Brittle AND-Chains vs Core-Anchored Soft-Confluence (`confluence.py`)
- **Purono Problem:** Ager code-e `cond1 AND cond2 AND cond3 AND cond4` chilo. Dhoren basis dislocation darun (`z = -2.4`), kintu RVOL threshold `1.20`-er jaygay `1.18` — puro signal discard hoye jeto!
- **Phase 2 Solution (2 Layers in O(1) Memory):**
  1. **EWMA Standardization:** Protiti continuous feature rolling 100-bar EWMA mean/std (`sigma_min` floored) diye standardize hoy ar `[-1.0, +3.0]`-te clip hoy.
  2. **Layer 1 — Core Anchor Mandatory:** Strategy-r main edge thaktei hobe (`z_core >= 1.2` for **Tier-1**, `>= 1.0` for **Tier-2**; `< 1.0` hole direct **REJECT**).
  3. **Layer 2 — Confluence Score:** Supporting features weighted sum $S = \sum w_i z_i$ hoye sigmoid/logistic curve (`k=1.8`, `mid=0.35`) diye `[0, 0.95]` raw confidence dey.

### B. Hybrid Cost-Floored ATR Hurdle (`edge/execution/cost_model.py`)
$$\text{hurdle\_pct} = \max\left(k_{\text{tf}} \times \frac{\text{ATR}_{\text{tf}}}{\text{Entry Price}},\;\; \text{tier\_floor\_pct}\right)$$
- `k_15m = 1.8`, `k_1h = 1.2`. ATR missing ba zero hole safely `tier_floor_pct`-te fallback kore (never divides by zero!).
- **Real Example:** BTC @ `$90,000`, `ATR_15m = $270` (`0.30%`): `1.8 × 0.30% = 0.54%`, kintu BTC tier floor `0.65%` (`65 bps`) $\implies$ Hurdle = **`0.65%`** (purono static `1.50%`-er jaygay! Tai real BTC setups pass kore, kintu ultra-tiny noise target pass kore na).

---

## 4. The 6 Alpha Strategies (`S1`–`S6`) Step-by-Step

| Code | Strategy Name | Trigger TF & MTF Context | Core Idea (Benglish Explanation) |
| :--- | :--- | :--- | :--- |
| **S1** | **Basis Snap** (`s1_basis.py`) | **1h Close** | CoinDCX INR/USDT perpetual vs Binance fair value divergence (`abs(z)` basis anchor) + EWMA & funding check. Deviation barle mean-reversion capture kore. |
| **S2** | **Liquidity Sweep** (`s2_sweep.py`) | **15m Close** (+ 1h/4h) | Retail stop-loss pool (20-bar high/low) wick diye sweep kore sharp opposite displacement **Fair Value Gap (FVG)** banale FVG 50% zone-e entry dey. |
| **S3** | **Volatility Coil** (`s3_coil.py`) | **15m Close** (+ 1h/4h) | Bollinger Bandwidth compress (tight range / quiet energy build) howar por high-volume breakout candle (`15m` trigger, aligned with `1h` slope & `4h` regime). |
| **S4** | **Positioning Fade** (`s4_positioning.py`) | **15m Close** (+ 1h/4h) | Crowded funding (`abs(funding_z) >= 1.5`) + soaring Open Interest (`4h OI delta`) thaka obosthay price breakout fail korle over-leveraged side-er against-e fade kore. |
| **S5** | **VWAP Exhaustion Fade** (`s5_vwap.py`) | **15m Close** (`O(1)`) | **New Phase 2!** Niche details dekhun. |
| **S6** | **London / NY ORB-Retest** (`s6_orb.py`) | **15m Close** (`O(1)`) | **New Phase 2!** Niche details dekhun. |

### Deep Dive: New Strategy **S5** (Regime-Gated VWAP Extension + Taker-Flow Exhaustion)
- **Kobe Cholbe (Regime Gate):** Sudhu sideways/mean-reverting market-e (`ADX_1h < 25.0`), ebong **UTC midnight (`00:00 UTC`) theke kompokkhe `8`-ta 15m candle (`2 ghonta`)** par hole. Strong trend (`ADX >= 25`) hole S5 off thake!
- **O(1) State (`_VWAPSymbolState`):** Daily UTC cumulative `pv_sum`, `v_sum`, `p2v_sum` diye live `VWAP` ar `sigma_VWAP` track kore, ar 20-bar `deque` diye taker buy/sell imbalance `i_t = (2 * taker_buy_vol / total_vol) - 1` ebong tar z-score `z_imb` ber kore.
- **Trigger:** Jokhon price VWAP theke **$\ge 2.0\sigma$** dure chole jay (`|z_VWAP| >= 2.0`) ebong FOMO takers ekdike exhaust hoye jay (`sign(z_VWAP) * z_imb >= 1.4`) — tokhon VWAP-er dike **mean-reversion fade** dey!
- **Risk/Reward:** Target `VWAP` (`TP1`) ar `-0.5*sigma` (`TP2`), clearing Hybrid ATR hurdle; SL tighter of `3.0*sigma` or `1.2 * ATR15` (`gross R:R >= 1.6`).

### Deep Dive: New Strategy **S6** (DST-Aware London & NY Opening Range Breakout + Retest)
- **Institutional Logic:** Stock/FX/Gold/Crypto institutional volume London open (`08:00–08:30 Europe/London`) ebong New York open (`09:30–10:00 America/New_York`) shomoy market-e ashe. US ar UK-te Summer/Winter **Daylight Saving Time (DST)** change hoy — `S6ORBScanner` stdlib `zoneinfo.ZoneInfo` (with pure-Python DST rules fallback) cache kore automatic exact UTC minute ber kore!
- **Opening Range (OR):** Prothom 30 minute (duita 15m bar)-er `or_high`, `or_low`, ar volume-weighted `or_imb` record hoy.
  - **Skip Filter:** Jodi `or_width > 2.5 * ATR15` (already exploded) ba `or_width < 0.4 * ATR15` (dead flat) hoy, oi session skip kore.
- **Breakout + Limit-Zone Retest:** Next 3 ghontar moddhe 15m candle `or_high + 0.15*ATR15`-er opore close hole (with `or_imb > +0.08` & non-hostile 4H slope; SHORT opposite) — immediate chase na kore **OR breakout boundary-te 60-min TTL Limit-Zone Retest Card** issue kore (SL at OR midpoint, targets `1.8x` & `2.2x` risk).

---

## 5. Veto Engine (`G01`–`G20`), Soft Degraders & Confidence Tiers

### Hard Catastrophic Gates (KOKHONO Komano Hoy Na)
- **`G11` Spread / Depth:** Spread `>= 35 bps` ba orderbook depth `< 0.3 × min_depth_mult` (`< 1.8x` notional) $\to$ Hard VETO.
- **`G15` News Guard:** Structural adverse news ba macro blackout (`±20m`) active thakle Hard VETO.
- **`G18` Circuit Loss Limits & Killswitch:** Daily `-3.0%`, Weekly `-6.0%`, Monthly `-10.0%` loss limits ba `/kill` latch $\to$ Hard VETO.
- **`G19` Feed Stale / Dead Heartbeats:** Feed age `> 60s` (`2x`) ba agent heartbeat `> 90s` missing $\to$ Hard VETO (Fail-Closed).
- **`G04` BTC 4H Crash Guard:** `btc_4h_drawdown >= 10%` hole shob new entry Hard VETO.

### Phase 1 Refactored Strategy-Aware Soft Degraders (No More Self-Sabotage!)
Ager system valo contrarian ba breakout trades nijer hatei veto korto. Ekhon smartly scale kore:

1. **`G01` Directional Funding Crowding:**
   - **Contrarian entry** (crowded LONG-der against-e SHORT, jemon `S1`/`S4`) $\to$ **`1.00x` NO PENALTY!**
   - **Trading WITH crowded side:** `|z| > 3.0` hole Hard VETO; `2.0 < |z| <= 3.0` hole soft **`0.60x`** size multiplier.
2. **`G04` OI Collapse Split:**
   - Catastrophic flush (`15m OI drop > 12%` or `1h OI drop > 20%`) $\to$ Hard VETO.
   - Moderate `4%–12%` 15m OI drop: **`S2` Sweep = `1.00x` pass** (flush-ei toh sweep hoy!), **`S4` = `0.75x`**, **`S1/S3` = `0.50x`**.
3. **`G14` Dead Zone Split:**
   - Weekend UTC trough (Sat–Sun)-e sudhu **`S3` Breakout** Hard VETO.
   - Weekday Asian quiet hours (`23:00–04:00 IST` dead zone)-e soft **`0.65x`** (jodi `G11` spread & depth gates pass kore).
4. **`G05` Volatility / OI Spike Split (`rvol_pctl > 0.95` & `oi_spike_z`):**
   - Extreme spike (`oi_spike_z > 4.5`) $\to$ Hard VETO.
   - High RVOL (`> 95th percentile`) ba `3.0 < oi_spike_z <= 4.5` $\to$ Soft **`0.75x`** scaler instead of blind rejection!

### Full `G01`–`G20` Gates Quick Map (`edge/veto/gates.py`)

| Gate | Name | Enforcement Rule |
| :--- | :--- | :--- |
| **G01** | Directional Funding Crowding & Bleed | Directional `z` (`>3.0` with-crowd Hard, `2–3` `0.60x`); annualized funding bleed penalty if `>15%–45%`. |
| **G02** | Funding Flip Risk | Recent funding sign flip $\to$ score penalty `0.25`. |
| **G03** | Institutional EV Hurdle | `ev_net < max(15 bps futures / 150 bps spot, hurdle)` $\to$ penalty / Hard VETO if missing (`<= 0`). |
| **G04** | OI Collapse & BTC 4H Crash | `>12%` 15m / `>20%` 1h flush or `BTC 4h DD >= 10%` $\to$ Hard; `4–12%` strategy-aware soft. |
| **G05** | OI Spike & RVOL Soft Scaler | `oi_spike_z > 4.5` Hard; `rvol_pctl > 0.95` or `3 < oi_z <= 4.5` $\to$ `0.75x`. |
| **G06** | Liquidation Cascade Intensity | `CI > 4.0` Hard VETO; `2.0–4.0` graduated score penalty. |
| **G07** | Liquidation Distance Geometry | `liq_dist / d_sl < 6.0` Hard VETO; `6.0–8.0` penalty. |
| **G08** | Leverage, Positions & Weekly Quota | `eff_lev > 3.5x`, `margin_util > 35%`, open positions `>= max (5)`, or weekly signals `>= 100` $\to$ Hard. |
| **G09** | Basis / Fiat Premium Dislocation | `max(|basis_z|, |fiat_z|) > 3.5` Hard VETO; `2.5–3.5` penalty. |
| **G10** | Mark-Index Dislocation | `|mark - index| > 35–50+ bps` graduated penalty up to `1.0`. |
| **G11** | Orderbook Spread & Depth | Spread `>= 35 bps` or depth `< 0.3 * 6.0x` Hard VETO; softer bands give penalties. |
| **G12** | 20d ADV Participation | Notional `> 2%` of ADV Hard VETO; `1%–2%` penalty `0.30`. |
| **G13** | Friction vs Gross Edge | `total_friction_bps >= gross_edge_bps` graduated penalty up to `1.0`. |
| **G14** | Session / Weekend Dead Zone | `S3` weekend UTC Hard VETO; weekday dead-zone `0.65x` if liquidity passes. |
| **G15** | News Guard & Macro Blackout | Adverse coin/global news or macro event (`±20m`) $\to$ Hard VETO (`news_guard_enabled: true`). |
| **G16** | ADL Queue Top Band | `adl_top_band_active=True` $\to$ Hard VETO. |
| **G17** | Cluster & Net BTC-Beta Caps | Cluster `>= 2`, `C2 same_dir >= 1`, `same_dir_crypto >= 3`, `|Net BTC-Beta| > 2.5x` $\to$ Hard VETO. |
| **G18** | Loss Limits & Killswitch | Daily `-3%`, Weekly `-6%`, Monthly `-10%`, or `/kill` $\to$ Hard VETO. |
| **G19** | Data Staleness & Heartbeats | Feed `> 60s` or missing data or dead agent heartbeat (`> 90s`) $\to$ Hard VETO. |
| **G20** | Opposite Position Conflict | Same pair-e opposite active position (`LONG` vs `SHORT`) $\to$ Hard VETO. |

### Confidence Tiers & Minimum Combined Size Floor
1. **`final_score >= 0.78`** $\implies$ **`FIRE_T1`** (**`1.00x`** of `0.50%` base risk)
2. **`0.70 <= final_score < 0.78`** $\implies$ **`FIRE_T2`** (**`0.65x`** of `0.50%` base risk)
3. **`0.65 <= final_score < 0.70`** $\implies$ **`WATCHLIST`** (logged in DB for telemetry, **NO Telegram alert**)
4. **`final_score < 0.65` OR any Hard VETO (`p >= 1.0`)** $\implies$ **`VETO`**
5. **Combined Floor Guard (`min_combined_multiplier: 0.25`):**  
   Dhoren **T2 (`0.65x`)** + Dead Zone (`0.65x`) + OI Soft (`0.50x`) = `0.65 × 0.65 × 0.50 = 0.211 < 0.25` $\implies$ **Automatic `VETO` (`SOFT_DEGRADER_FLOOR`)!** Ete ultra-tiny negative-EV trades filter out hoye jay.

---
*Strategy & Gates Guide Version: Phase 2 Production Baseline.*
