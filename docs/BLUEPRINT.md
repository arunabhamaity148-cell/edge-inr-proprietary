# EDGE | INR Quant — Single Source of Truth (SSOT) Blueprint
> **Institutional Quantitative Crypto Derivatives Engine**  
> *Author & System Architect: Arun — The Crypto Researcher*  
> *Target Execution: CoinDCX Futures / Delta Exchange India (INR Capital Tracking) & Binance USDT-M (Market Data Reference)*  
> *Language: Benglish (Romanized Bengali) with Standard Technical English Terms*

---

## 1. System Philosophy & Design Axioms (A1–A8)

Ei document ta holo puro **EDGE | INR Quant** platform-er Single Source of Truth (SSOT). Codebase-e kono notun change, feature ba refactor korar aage ei axioms gulo follow kora mandatory. Kono code jodi ei rules gulo violate kore, seta system-e reject kora hobe.

### Axiom A1 — Manual Execution Horizon (Signal-Only Model)
- Amader system holo completely `SIGNAL_ONLY`. System kokhono kono exchange-er API private trading key store kore na ba nijer theke auto-order execute kore na.
- Code-er moddhe `LiveExecutionEngine.execute_order` strictly `NotImplementedError` raise kore.
- Karon: Ekjon human operator ba trader Telegram-e signal card dekhe porashona kore exchange-e manual order place korte minimum 60 theke 180 seconds time ney. Tai sub-second high-frequency scalping ekhane worthless. Amader shob strategy 1H theke 24H horizon-er swing ebong position capture korar jonno design kora.

### Axiom A2 — Cost Floor First, Edge Second (VDA Tax & Fee Reality)
- Indian crypto exchange (CoinDCX / Delta India)-te trade korte gele round-trip taker fee (~0.20% × 2), spread (~0.10%), 1% TDS per leg ebong 30% flat tax (+4% cess = 31.2% gross tax without loss offset) thake.
- Tai minimum expected move 1.5% theke 2.0%-er niche hole sei trade kora arithmetics-e loss. Tai low-frequency, high-conviction setup (weekly 3 theke 8 signals in production, max 100 signals per day in paper testing) amader feature, kono limitation noy.

### Axiom A3 — Fail-Closed Safety Architecture
- System-er protiti subsystem-er default behavior holo "no signal", kokhono "force signal" noy.
- Jodi NATS connection drop kore, market feed 1 second-er beshi stale hoye jay, Veto engine crash kore ba Telegram ack delay hoy—system sathe sathe fail-closed mode-e jabe ebong shob candidate signal reject korbe.

### Axiom A4 — Calibration Before Thresholds (PAVA Calibration)
- Sudhumatro raw composite score (jemon `confidence > 0.85`) diye real trading hoy na. Raw score ke empirical win probability-te convert korte pure NumPy Pool Adjacent Violators Algorithm (PAVA) isotonic calibrator use kora hoy. Calibrated probability ebong Brier score verify na kore kono live signal Telegram-e pathano hoy na.

### Axiom A5 — Zero Pandas & No Heavy ML in Hot Path
- Dual 1 GB RAM low-cost VPS-e system run korar jonno production hot-path-e `pandas` ba heavy machine learning library (PyTorch, TensorFlow) completely prohibited.
- Shob calculation standard library Python, `msgspec`, `numpy`, ebong `aiosqlite`-e deterministic O(1) time complexity-te kora hoy. Heavy ML model sudhu offline research machine-e cholte pare.

### Axiom A6 — Versioned & Frozen Parameters
- Shob parameters `config/edge.yaml`-e centrally version kora thake. Backtest ba OOS (Out-of-Sample) data dekhe manual cherry-picking ba overfit parameters prottahar kora hoyeche.

### Axiom A7 — Asymmetry of News (News Only Vetoes)
- Kono bhalo news ba positive headline kokhono buy trigger korte pare na. Positive news fake pump hote pare. News module (`edge/news/`) sudhumatro adverse/bad macro news ele trade VETO korar odhikar rakhe.

### Axiom A8 — Honest Limits & Capital Invariance
- Realized loss ebong portfolio drawdown limit prottaho monitor kora hoy. Daily limit (-1.5%), Weekly limit (-4.0%), ebong Monthly limit (-8.0%) breach hole system auto killswitch latch kore trade bondho kore dey. Hard maximum risk per trade strictly $\le 2.0\%$ of equity.

---

## 2. Mathematical Axioms & Core Formulas

### 2.1 Capital Protection & Position Sizing
- Equity calculation:
  $$\text{Risk Amount (INR)} = \text{Equity} \times \text{risk\_pct} \times \text{size\_multiplier}$$
- Hard Invariant:
  $$\text{notional} \times d_{\text{sl}} \le 0.02 \times \text{equity} \times (1 + 10^{-9})$$
- Liquidation distance buffer ($d_{\text{liq}}$) leverage $L$-er jonno:
  $$d_{\text{liq}} = \text{entry} \times \max\left(0.005, \frac{1}{L} - 0.005\right)$$
  Eta ensure kore je stop-loss ($d_{\text{sl}}$) kokhono liquidation price-er kache ba pore na jay.

### 2.2 Rolling Robust Z-Score Calculation
Outlier-resistant normalization-er jonno rolling median ebong Median Absolute Deviation (MAD) use kora hoy:
$$z = \frac{x - \text{median}(X)}{1.4826 \times \text{MAD}(X) + \epsilon}$$
Jekhane $1.4826$ factor normal distribution standard deviation-er shathe consistency ensure kore ebong $\epsilon = 10^{-8}$ zero-division protect kore.

### 2.3 PAVA Isotonic Win Probability Calibration
Raw candidate composite score $S \in [0, 1]$ theke calibrated empirical probability $P(\text{Win}) \in [0, 1]$ calculate kora hoy Pool Adjacent Violators Algorithm (PAVA) monotonic regression-er sahajye:
$$\min_{\hat{y}} \sum_{i=1}^n w_i (y_i - \hat{y}_i)^2 \quad \text{subject to } \hat{y}_1 \le \hat{y}_2 \le \dots \le \hat{y}_n$$
Calibrator performance check kora hoy Brier Score diye:
$$\text{BS} = \frac{1}{N} \sum_{t=1}^N (f_t - o_t)^2$$
Jekhane $f_t$ holo predicted probability ebong $o_t \in \{0, 1\}$ holo actual binary outcome.

### 2.4 Indian VDA Tax & 1% TDS Accounting
- Har ekta sell leg ba trade close-e 1% TDS kata hoy exchange theke. System-er P&L ledger-e eta balance-sheet receivable hishabe track hoy.
- Net trading gains-er upor flat 30% tax + 4% cess = 31.2% deduct kore net real capital growth ledger update kora hoy, jaate operator shobshomoy true post-tax returns dekhte pay.

---

## 3. End-to-End Pipeline Data Flow

```
[Binance WS / CoinDCX REST]
             │
             ▼
      (edge-ingest) ──────────► v2.bar.<venue>.<symbol>.<tf> (Closed Bars Only)
             │
             ▼
     (edge-features) ─────────► Feature Vector (ATR, VWAP, RVOL, Donchian, BB)
             │
             ▼
    (edge-strategist) ────────► Candidate Proposal (S1, S2, S3, S4)
             │                  via NATS `edge.signal.candidate`
             ▼
        (edge-veto) ──────────► Evaluates G01–G20 Hard Gates + S1–S6 Degraders
             │                  Applies PAVA Isotonic Calibration & Merkle Hash
             ├── [REJECT] ────► `edge.veto.decision` (state=VETO) -> Veto Log
             │
             └── [PASSED] ────► `edge.veto.decision` (state=FIRE_T1/T2/T3)
                                       │
                                       ▼
                                  (edge-tg)
                                       │
                                       ▼
                       [Interactive Telegram Signal Card]
                                       │
                        (Operator Manual Execution)
                                       │
                                       ▼
                   Telegram Command: `/fill <sig_id> <px> <qty>`
                                       │
                                       ▼
                                 (edge-tracker)
                                       │
                        Updates SQLite DB (`signals` & `trades`)
                        Tracks Trailing SL, TP1, TP2 & PnL Ledger
```

---

## 4. Single-Writer SQLite Discipline

Concurrency lock ebong database corruption theke bachte system-e **Sole-Writer SQLite Rule** apply kora hoy:
- Sudhumatro `edge-tracker` (`edge/tracker/main.py`) holo `signals`, `trades`, ebong `pnl_ledger` table-er official authorized writer.
- Baki services (`edge-veto`, `edge-tg`, `edge-watchdog`) sudhu read query chalate pare ba specific isolated audit table (jemon `veto_log`, `telemetry`, `config`) update kore.
- Shob connection-e mandatory SQLite PRAGMAs enforce kora hoy:
  ```sql
  PRAGMA journal_mode = WAL;
  PRAGMA synchronous = NORMAL;
  PRAGMA busy_timeout = 5000;
  PRAGMA foreign_keys = ON;
  ```

---

## 5. Summary of System Constraints

| Item | Constraint Specification | Enforced By |
|---|---|---|
| **Execution Mode** | `SIGNAL_ONLY` (Strict Manual Execution) | `LiveExecutionEngine` (raises `NotImplementedError`) |
| **Data Frame Library** | Pure Python Standard Library, `msgspec`, `numpy` (Zero `pandas`) | AST Scanner in `verify.py` & Codebase Lint |
| **Process RSS Memory** | $<180$ MB per process ($<256$ MB for tracker) | Active `MemoryBreaker` with automatic self-restart |
| **Max Concurrent Positions** | 5 simultaneous active trades (Paper Trading limit) | `config/edge.yaml` & Gate G13 in `edge/veto/gates.py` |
| **Max Weekly Signals** | 100 signals (configured for high throughput paper testing) | `config/edge.yaml` & Gate G16 in `edge/veto/gates.py` |
| **Max Capital Risk** | $\le 2.0\%$ of total equity per trade | Risk clamp in `edge/veto/gates.py` & `edge/risk/` |
| **Emergency Shutdown** | Fail-closed immediate latch | `/kill` & `/pause` Telegram commands + Watchdog |

---
*Blueprint version 2.0.0 — Verified & Confirmed for Institutional Dual-VPS Production.*
