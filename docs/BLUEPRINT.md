# EDGE | INR Quant — System Blueprint (SSOT) & Quant Math

> **Single Source of Truth: Axioms A1–A8, Capital Protection & Indian VDA Tax Math**  
> *Author & System Architect: Arun — The Crypto Researcher*  
> *Language: Beginner-Friendly Benglish*

---

## 1. The 8 Non-Negotiable Axioms (`A1`–`A8`)

Ei 8-ta niyom **EDGE | INR Quant**-er foundation. Kono notun feature ba code change jodi ei niyom bhange, seta production-e accept kora hoy na:

1. **Axiom A1 — Strictly `SIGNAL_ONLY` (Zero Automated Orders):**  
   System kokhono exchange-e API secret key niye auto-trade kore na (`LiveExecutionEngine.execute_order` strictly `NotImplementedError` raise kore). Human trader Telegram-e signal card dekhe 15–45 second-e manual **Post-Only Limit Order** bosay Delta Exchange India ba CoinDCX-e.
2. **Axiom A2 — Cost Floor First, Alpha Second (Fee + Slippage + Tax):**  
   Indian crypto tax (**30% + 4% cess = 31.2%** + **1% TDS**) ebong spread/fee cross na korte parle trade kora mane sure loss. Tai protiti strategy-r target **Hybrid Cost-Floored ATR Hurdle** (`65–120 bps` floor or `k_tf * atr_pct`) clear korte hoy.
3. **Axiom A3 — Fail-Closed Safety Always:**  
   Kono data missing thakle, feed `> 60s` stale hole, DB unreadable hole, ba process heartbeat `> 90s` missing thakle system **default "NO TRADE"** (instant VETO) kore — kokhono guess kore signal pathay na.
4. **Axiom A4 — Calibration Before Thresholds (PAVA + Soft-Confluence):**  
   Sudhu raw signal score diye fire hoy na. Phase 2-te **Core-Anchored Soft-Confluence** raw setup quality map kore, ebong **PAVA Isotonic Calibrator** historical win probability calculate kore Brier Score diye track rakhe.
5. **Axiom A5 — Zero `pandas` / Zero Heavy ML in Production:**  
   Dual 1 GB RAM VPS-e `pandas`, `PyTorch`, ba `TensorFlow` forbidden. Shob Phase 2 alpha/risk modules (`confluence.py`, `s5_vwap.py`, `s6_orb.py`, `risk_caps.py`) pure-Python `__slots__` ebong `O(1)` math diye lekha.
6. **Axiom A6 — Versioned Config (`config/edge.yaml`) + Cohort A/B Audit:**  
   Shob parameters ek jaygay versioned thake ebong live adjustments zero hindsight cherry-picking chara track hoy. `signals.cohort` ("A" vs "B") diye legacy baseline ar scaled rules-er performance compare kora hoy.
7. **Axiom A7 — News Can ONLY Veto (Never Buy):**  
   Good news dekhe FOMO entry neya prohibited. News Engine (`edge-news`) sudhu structural adverse news ba macro blackout-e trade **stop** korte pare.
8. **Axiom A8 — Honest Capital & Portfolio Drawdown Invariance:**  
   Base risk ekhon **`0.50%` per trade** (hard cap **`<= 2.0%`**). Portfolio-te Daily (`-3.0%`), Weekly (`-6.0%`), ebong Monthly (`-10.0%`) realized loss limit breach hole system auto killswitch lock kore.

---

## 2. Core Mathematical Formulas (With Simple Examples)

### 2.1 Position Risk & Liquidation Buffer
Protiti trade-e koto taka loss risk hobe ta fix thake:
$$\text{Risk Amount} = \text{Equity} \times \text{risk\_pct} \times \text{size\_multiplier}$$

*Example:* Apnar paper equity ₹`5,00,000` (`~$5,555.56` USDT @ `90.0` INR/USDT).
- Base risk = `0.50%` (`0.005`) $\implies$ **Tier-1 (`1.00x`)** risk = ₹`2,500` (`$27.78` USDT).
- Jodi signal **Tier-2 (`0.65x`)** hoy ebong ekta soft degrader (`0.60x`) thake, tahole `combined_multiplier = 0.65 * 0.60 = 0.39` ($\ge 0.25$ floor pass), tai risk = ₹`2,500 * 0.39 = ₹975`.
- **Liquidation Distance Safety (`G07`):**
  $$d_{\text{liq}} = \text{entry} \times \max\left(0.005, \frac{1}{L} - 0.005\right)$$
  Stop-Loss distance ($d_{\text{sl}}$)-er cheye liquidation distance kompokkhe **`8x`** dure thakte hobe (`d_liq / d_sl >= 8.0`), jate spike-e exchange liquidation na khete hoy.

### 2.2 Core-Anchored Soft-Confluence (`edge/strategies/confluence.py`)
Ager system-e sob condition `True` hole tobei trade hoto (ebong ekta metric 0.01 kom thaklei 100% setup reject hoye jeto). Ekhon:
1. **100-Bar EWMA Standardization:** Protiti continuous metric `x_i` rolling EWMA mean/std diye standardize hoy ebong `[-1.0, +3.0]` range-e clip hoy.
2. **Core Anchor Check:** Protiti strategy-r ekta structural Core Anchor thaktei hobe (`z_core >= 1.2` for **T1**, `z_core >= 1.0` for **T2**; `< 1.0` hole direct **REJECT**).
3. **Weighted Confluence Logistic Score:**
   $$S = \frac{\sum w_i z_i}{\sum w_i}, \qquad \text{Confidence} = \min\left(0.95,\; \frac{1}{1 + e^{-k(S - m)}}\right)$$
   (`k = 1.8`, `m = 0.35`). Ete strong primary edge thakle choto-khato noisy metric-e puro setup nosto hoy na.

### 2.3 Hybrid Cost-Floored ATR Expected-Move Hurdle (`edge/execution/cost_model.py`)
Ager static `1.5%` move requirement quiet market-e BTC/ETH signals block korto. Ekhon dynamic formula holo:
$$\text{hurdle\_pct} = \max\left(k_{\text{tf}} \times \frac{\text{ATR}_{\text{tf}}}{\text{Entry Price}},\;\; \text{tier\_floor\_pct}\right)$$
- `k_15m = 1.8`, `k_1h = 1.2`
- Tier Floors: `BTC/XAU = 65 bps (0.65%)`, `ETH/BNB = 75 bps (0.75%)`, `SOL/XRP/DOGE/LTC/BCH/AVAX/NEAR = 100 bps (1.00%)`, `LINK/ADA/UNI/AAVE = 120 bps (1.20%)`.
- *Safety Guard:* ATR missing ba `0` hole crash na kore direct `tier_floor_pct`-te fallback kore.

### 2.4 Indian VDA Tax (`31.2%`) & `1% TDS` Reality
- Spot/unregulated rails-e protiti sell-e `1% TDS` track hoy (`tds_rate: 0.01`).
- Realized trading gains-er upor `31.2%` (`30% VDA + 4% health & education cess`) ledger-e adjust hoy jate `/pnl`-e apni **true post-tax return** dekhen.
- Futures execution-e (`Delta India / CoinDCX INR-M` USDT perp) round-trip fee (~5 bps taker / ~2 bps maker per leg) + funding carry + expected slippage bad diye `EV_net >= 15.0 bps` thakte hobe.

---

## 3. End-to-End Pipeline Flow (Phase 2)

```
[Binance WSS: depth20@500ms + kline + !markPrice@arr@1s]
                          │
                          ▼
               (edge-ingest -> NATS)
                          │
                          ▼
          (edge-features: Closed Bars Only)
                          │
                          ▼
   (edge-strategist: S1 1h · S2–S6 15m + Hybrid ATR Hurdle)
                          │  `edge.signal.candidate` (+ atr_15, max_chase_px)
                          ▼
  (edge-veto: G01–G20 + 6-Cluster/BTC-Beta Caps + PAVA + Cohort)
        ├── [VETO / WATCHLIST] ──► `veto_log` + `kill_funnel`
        └── [FIRE_T1 / FIRE_T2] ─► `edge.veto.decision`
                                         │
                                         ▼
              (edge-tg: T+15s Post-Close Check via v2.tick/mark)
                    ├── [SL Breached] ──► Abort + `INVALIDATED_DELAY`
                    └── [Intact] ──────► Telegram Limit-Zone Card -> `SENT`
                                               │
                                 [Trader places Post-Only Limit & clicks ACK/FILL]
                                               │
                                               ▼
                        (edge-tracker -> SQLite WAL: signals/fills/audit/pnl)
```

---

## 4. Sole-Writer SQLite Discipline

`/var/lib/edge/edge.db`-te concurrent lock ar corruption atkate:
- **Sole-Writer for `signals` / `pnl_ledger`:** Sudhu **`edge-tracker`** core trade lifecycle tables (`signals`, `fills`, `trade_transitions`, `pnl_ledger`) write kore (TG emergency/manual handlers chara).
- **Scoped Audit Writers:** `edge-veto` sudhu `veto_log` ebong `kill_funnel`-e write kore; `edge-tg` sudhu `tg_broadcasts` ebong `signal_execution_audit` update kore; `edge-watchdog` sudhu `metrics` ar `config (k, v)` killswitch latch handle kore.

---
*Blueprint Version: Phase 2 Production Baseline (`edge-inr-proprietary`).*
