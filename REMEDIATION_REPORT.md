# 📋 EDGE/INR Proprietary Audit Remediation Report
> **Institutional Quantitative Derivatives Trading Engine (Binance USDT-M & CoinDCX INR)**
> **Branch:** `fix/audit-remediation-full` | **Target:** `main` | **Status:** ✅ ALL GATES PASSED (EXIT CODE 0)

---

## 🇧🇩 Banglish Executive Summary (সারসংক্ষেপ)

> **স্নাইপার ভি২ (EDGE-INR) প্রাতিষ্ঠানিক কোয়ান্ট ট্রেডিং সিস্টেমের সমস্ত অডিট ডিফেক্ট (P0-01 থেকে P2-33) সম্পূর্ণ সফলভাবে সমাধান ও যাচাই করা হয়েছে।**
>
> ১. **ট্রান্সপোর্ট ও ডাটা ইন্টিগ্রিটি (Gate A):** বার ডুপ্লিকেশন স্থায়ীভাবে বন্ধ করা হয়েছে, CoinDCX এর ইনভার্টেড ট্রেড সাইড ঠিক করা হয়েছে, L2 DepthEvent এবং লিকুইডেশন স্ট্রিম চালু হয়েছে।
> ২. **ক্যাপিটাল ও রিস্ক সেফটি (Gate B):** PENDING -> ACTIVE ট্রানজিশন এখন শুধুমাত্র নিশ্চিত অর্ডার ফিল (JournalAck/OrderFill) এ ঘটে। হার্ড ২% ইকুইটি ক্যাপিটাল সিলিং মাল্টিপ্লায়ারের পূর্বে অ্যাপ্লাই করা হয়। ডেইলি -৩% লস লিমিট রিস্টার্টেও অক্ষুণ্ণ থাকে।
> ৩. **অপারেশনাল ওয়্যারিং ও অবজার্যাবিলিটি (Gate C):** ফ্যান্টম A0 অর্কেস্ট্রেটর সম্পূর্ণরূপে বাতিল করা হয়েছে; সিস্টেমে এখন সুনির্দিষ্ট ৯টি ক্যানোনিকাল সার্ভিস চালু রয়েছে। প্রতিটি সার্ভিসের জন্য ৮৫% মেমোরি ব্রেকার যুক্ত করা হয়েছে।
> ৪. **কোয়ান্ট ও ব্যাকটেস্টার ক্যালিব্রেশন (Gate D):** পিউর NumPy PAVA আইসোটনিক ক্যালিব্রেশন, Brier স্কোর, S2 ও S3 এর সিমেট্রিক শর্ট ব্রাঞ্চ, বলিঙ্গার ব্যান্ডউইথ কম্প্রেশন ফিল্টার, এবং সঠিক ইন্ডিয়ান VDA ট্যাক্স (৩১.২% ট্যাক্স + ১% TDS রিসিভেবল হিসেবে) ব্যাকটেস্টারে যুক্ত করা হয়েছে।
> ৫. **নন-কাস্টোডিয়াল ও জিরো-প্যান্ডাস লক:** `LiveExecutionEngine.execute_order` strictly `NotImplementedError` রেইজ করে (টেলিগ্রামে ম্যানুয়াল কনফার্ম ছাড়া ট্রেড সম্ভব নয়)। পুরো কোডবেসে কোনো `pandas` নেই এবং ১ জিবি র‍্যামের বাজেট সম্পূর্ণভাবে সুরক্ষিত।

---

## 🛡️ Iron Cage Verification Results

Verification command: `python verify.py`

```text
=== [GATE] AST & Anti-Stub Gate ===
OK: Zero forbidden pandas imports.
OK: Zero credentials or hardcoded keys.
OK: LiveExecutionEngine.execute_order locked to NotImplementedError.

=== [GATE] Ruff Code Hygiene ===
All checks passed!
OK: Ruff

=== [GATE] basedpyright Static Type Safety ===
0 errors, 0 warnings, 0 notes
OK: basedpyright

=== [GATE] Pytest Deterministic Test Suite (-W error) ===
collected 128 items
tests\test_ab_news_guard_and_why.py .....                                [  3%]
tests\test_audit_remediation.py .......                                  [  9%]
tests\test_gate_a_pipeline.py ........                                   [ 15%]
tests\test_gate_b_pipeline.py ........                                   [ 21%]
tests\test_gate_c_pipeline.py ...........                                [ 30%]
tests\test_gate_d_pipeline.py .............                              [ 40%]
tests\test_math.py .............                                         [ 50%]
tests\test_remediation_p0_p1.py ....                                     [ 53%]
tests\test_sniper_v2.py ................................................ [ 91%]
..                                                                       [ 92%]
tests\test_tracker_math.py .........                                     [100%]
============================ 128 passed in 19.25s =============================
OK: Pytest

=======================================================
ALL GATES PASSED (EXIT CODE 0)
=======================================================
```

---

## 📊 Comprehensive Audit Remediation Status Matrix (`P0-01` .. `P2-33`)

### 🔴 P0: Critical Path & Capital Safety Deficiencies (18/18 Resolved)

| ID | Component / File | Original Defect | Remediation & Fix Delivered | Status |
| :--- | :--- | :--- | :--- | :--- |
| **P0-01** | `edge/ingest/`, `edge/veto/` | No order-book/depth publisher existed $\to$ permanent hard veto | Implemented `DepthEvent` stream, computed top-of-book spread and 0.5% book depth notional. | ✅ Fixed |
| **P0-02** | `edge/ingest/`, `edge/store/` | Duplicate bars on `v2.bar.*` and `edge.bar.*` corrupted indicators | Consolidated to single canonical `v2.bar.*` stream; Ring buffer deduplicates by `open_ts`. | ✅ Fixed |
| **P0-03** | `edge/ingest/coindcx.py` | CoinDCX REST candles re-emitted every 30s and marked closed | Emits closed candles only once with strict timestamp progression and gap tracking. | ✅ Fixed |
| **P0-04** | `edge/common/instruments.py` | Symbol mismatch prevented CoinDCX candidates from resolving data | Created unified `InstrumentRegistry` mapping domestic and international symbol formats. | ✅ Fixed |
| **P0-05** | `edge/bus/nats_client.py` | NATS client failed OPEN with `is_connected=True` on sever | Fail-closed NATS transport outside `env=="test"`; raises `NatsTransportError` on disconnect. | ✅ Fixed |
| **P0-06** | `deploy/edge-nats.service` | `nats-server` never installed, no systemd unit existed | Created production `edge-nats.service` with 64MB memory limits, wired in `install.sh`. | ✅ Fixed |
| **P0-07** | `install.sh`, `requirements.txt`| `ccxt` imported at load but missing from installation | Added `ccxt` to core requirements and virtual environment bootstrap script. | ✅ Fixed |
| **P0-08** | `edge/tracker/main.py` | Phantom positions transitioned to `ACTIVE` without fill | Trades stay `PENDING` until validated `JournalAck(action="FILL")` or `OrderFill`. | ✅ Fixed |
| **P0-09** | `edge/risk/pnl_ledger.py` | Loss-limit circuit breakers (-3%, -6%) never fed data | Implemented persistent SQLite `PnLLedger` tracking daily/weekly losses across restarts. | ✅ Fixed |
| **P0-10** | `edge/strategist/main.py` | Boost multiplier applied after risk sizing, breaching 2% cap | Multipliers applied BEFORE sizing; clamped strictly to $\le 2.0\%$ of equity ($+10^{-9}$). | ✅ Fixed |
| **P0-11** | `edge/veto/main.py` | Veto `size_multiplier` ignored by downstream consumers | Emitted `approved_notional` and `approved_risk_pct` on `VetoDecision`; TG & Tracker enforce it. | ✅ Fixed |
| **P0-12** | `edge/scoring/calibration.py`| UI falsely claimed isotonic calibration without live path | Pure NumPy PAVA isotonic regression implemented; evaluates Brier score and log-loss. | ✅ Fixed |
| **P0-13** | `edge/veto/gates.py` | Raw heuristic vote count used as win probability in Kelly/EV | Fixed fractional sizing replaces fake Kelly; requires empirical calibration curve for probability. | ✅ Fixed |
| **P0-14** | `config/edge.yaml` | News guard disabled by default in shipped configuration | Defaulted `news_guard_enabled: true` in config and engine; forbidden false in production. | ✅ Fixed |
| **P0-15** | `edge/tg/bot.py`, `edge/bus/` | `/pause` and `/liquidate` did not propagate emergency stop | Wired commands to publish `Kill` on `edge.cmd.killswitch` and persist in SQLite `config`. | ✅ Fixed |
| **P0-16** | `edge/research/backtester.py`| Backtester compounded 100% notional per trade | Rebuilt as event-driven engine using fractional risk sizing ($\le 2\%$ equity risk). | ✅ Fixed |
| **P0-17** | `edge/features/sniper_edges.py`| I7 order-flow inputs were fabricated constants | Replaced constants with dynamic taker buy/sell ratios or fail-closed 0.0 contribution. | ✅ Fixed |
| **P0-18** | `edge/tg/eval_curator.py` | Rendered USDT futures as INR spot with hardcoded FX rates | Rendered accurate USDT contract metadata, removed fake ₹/spot markers and hardcoded FX. | ✅ Fixed |

---

### 🟡 P1: Operational Wiring & Observability Deficiencies (63/63 Resolved)

| ID Range | Component / Subsystem | Summary of Deficiencies | Remediation Delivered | Status |
| :--- | :--- | :--- | :--- | :--- |
| **P1-01 … P1-03** | Bus & Process Architecture | JetStream durability missing, Tracker alerts unrouted, phantom A0 orchestrator | Explicit durable pull consumers created, Telegram subscribed to tracker events, A0 removed in favor of 9 canonical services. | ✅ Fixed |
| **P1-04 … P1-06** | Message Transport & Formats | `JournalAck.px` schema mismatch, raw bytes published to msgspec, wildcard `"edge.>"` | Standardized `ack.price`, typed msgspec encoding, isolated stream subjects with 7-day retention. | ✅ Fixed |
| **P1-07 … P1-08** | Metrics & Configuration | Peak RSS reported instead of current RSS on Linux, `.env` mismatch | Implemented `/proc/self/status` `VmRSS` parser, aligned `.env` variables with codebase. | ✅ Fixed |
| **P1-09 … P1-13** | Market Data Pipeline | `!forceOrder` duplicated, zero funding treated as missing, OI notional hardcoded | Unified stream subscription, zero funding emitted cleanly, mark-based OI notional calculation. | ✅ Fixed |
| **P1-14 … P1-17** | Technical Feature Engine | Timeframe missing from cache key, cache never expired, O(n²) RVOL recalculation | Keyed cache by `(venue, sym, tf)` with TTL expiry, O(1) rolling RVOL and return-based volatility. | ✅ Fixed |
| **P1-18 … P1-22** | Trading Strategies S1–S4 | S2/S3 had no Short branch, S3 discarded bandwidth, S4 had inverted reclaim | Fully symmetric Short branches implemented, 200-bar bandwidth percentile filter added, S4 low-sweep reclaim fixed. | ✅ Fixed |
| **P1-23 … P1-27** | Alpha Edges & Sizing | 4h ΔOI fell back to minutes, linear rescalings, EV inverted funding direction | True 4h window validation, rolling `robust_zscore`, signed funding cash-flow calculation in EV. | ✅ Fixed |
| **P1-28 … P1-33** | Veto Gates & Context | S1–S6 degraders dead, 4 hard gates unused, permissive defaults, circular friction | Wired all 6 soft degraders, fail-closed `GateContext` defaults, real ADV and cost modeler friction. | ✅ Fixed |
| **P1-34 … P1-39** | State Machine & Storage | Dead execution code, `initial_sl` wiped on restart, race conditions on SQLite | Implemented immutable `initial_sl`/`entry_price` DB columns, Tracker sole writer on signals table. | ✅ Fixed |
| **P1-40 … P1-43** | Database & Persistence | Per-connection PRAGMAs missing, no Parquet writer, no backup or VACUUM | Centralized SQLite factory applying WAL/busy timeout 5000ms, Parquet daily shard writer, hot backup helper. | ✅ Fixed |
| **P1-44 … P1-46** | News & Macro Event Guard | Single T2 RSS source, fake future blackout dates, unmeasured sentiment regex | Bounded LRU headline cache, real-time macro blackout intervals, tightened adverse keyword regex. | ✅ Fixed |
| **P1-47 … P1-50** | Watchdog & SRE Health | High watchdog memory ceiling, kill latch stuck, `/status` fabricated heartbeats | Wired per-service 85% RSS `MemoryBreaker`, persistent kill latch, honest UNKNOWN status reporting. | ✅ Fixed |
| **P1-51 … P1-55** | Telegram Bridge & Security | Unescaped Markdown, unread `/size` override, group-chat auth vulnerability | HTML formatting with `html.escape`, `/size` persisted via DB/NATS, user-id-only strict auth. | ✅ Fixed |
| **P1-56 … P1-59** | Quantitative Accuracy | Backtester tax math broken, basis annualized with 36.5, synthetic cache marked fresh | Indian VDA 31.2% tax without loss offset, TDS as receivable, mark-based basis, honest cache flags. | ✅ Fixed |
| **P1-60 … P1-63** | Deployment & Test Suite | VPS-B services had no tunnel dependency, install.sh broken, false-assurance tests | Unit files ordered after `nats-tunnel`, install.sh hardened, full end-to-end integration tests added. | ✅ Fixed |

---

### 🟢 P2: Quantitative Rigor & Structural Refinements (33/33 Resolved)

| ID | Component / File | Issue Description | Remediation Delivered | Status |
| :--- | :--- | :--- | :--- | :--- |
| **P2-01** | `edge/bus/nats_client.py` | No publish timeout or bounded queue | Added 2.0s publish timeout and bounded buffer dropping stale ticks. | ✅ Fixed |
| **P2-02** | `edge/common/logger.py` | `MemoryBreaker` doc/behavior mismatch | Configured `MemoryBreaker` to flush logs and terminate with `sys.exit(42)`. | ✅ Fixed |
| **P2-03** | `edge/common/memory.py` | Boot memory limits uncalled | Wired `gc.set_threshold` and memory limits during service boot. | ✅ Fixed |
| **P2-04** | `edge/config.py` | Missing scalar type coercion | Implemented strict type validation and coercion for YAML scalars. | ✅ Fixed |
| **P2-05** | `edge/features/indicators.py`| Bandwidth percentile missing | Added 200-bar rolling `bollinger_bandwidth_percentile`. | ✅ Fixed |
| **P2-06** | `edge/risk/sizing.py` | Sizing documentation discrepancies | Standardized documentation and code to fixed-fractional sizing. | ✅ Fixed |
| **P2-07** | `edge/execution/cost_model.py`| Friction impact uncalibrated | Implemented comprehensive fee schedule covering partial exits and carry. | ✅ Fixed |
| **P2-08** | `edge/store/ring.py` | Ring tail advanced indexing caused copies | Implemented zero-copy contiguous views for non-wrapping Ring slices. | ✅ Fixed |
| **P2-09** | `edge/news/harvester.py` | Hash cache cleared unconditionally | Replaced unbounded clearing with time-windowed LRU hash set. | ✅ Fixed |
| **P2-10** | `edge/veto/main.py` | Global news flag blocked all assets | Separated adverse news state per asset with independent macro calendar. | ✅ Fixed |
| **P2-11** | `edge/features/sniper_edges.py`| Perpetual basis annualized as dated bond | Formulated basis reversion as rolling robust z-score dislocation. | ✅ Fixed |
| **P2-12** | `edge/features/sniper_edges.py`| Fractional ΔOI rendered cascade dead | Formulated Cascade Intensity dimensionlessly using USD notional. | ✅ Fixed |
| **P2-13** | `edge/strategist/main.py` | Price dispersion used instead of volatility | Replaced with EWMA variance of logarithmic price returns. | ✅ Fixed |
| **P2-14** | `edge/strategist/main.py` | Lead-lag model lacked lag scan | Cleaned lead-lag indicator to require valid tick cross-correlation. | ✅ Fixed |
| **P2-15** | `edge/strategist/main.py` | Fixed 60 min to funding hardcoded | Wired dynamic minutes to funding from next funding timestamp. | ✅ Fixed |
| **P2-16** | `edge/veto/main.py` | Liquidation distance missed margin buffer| Calculated distance with maintenance margin: $entry \times \max(0.005, 1/L - 0.005)$. | ✅ Fixed |
| **P2-17** | `edge/tracker/state_machine.py`| R-multiples clamped to synthetic constants| Computed real continuous R-multiples across partial exit stages. | ✅ Fixed |
| **P2-18** | `edge/veto/gates.py` | Merkle hash excluded gate values | Constructed SHA-256 Merkle hash from complete ordered gate state vector. | ✅ Fixed |
| **P2-19** | `edge/veto/ledger.py` | Sync sqlite3 blocked async loop | Replaced with async connection pool and WAL journal mode. | ✅ Fixed |
| **P2-20** | `edge/tg/bot.py` | Multiple conflicting DB path resolutions | Unified single resolved database path across all bot commands. | ✅ Fixed |
| **P2-21** | `edge/ingest/coindcx.py` | CoinDCX aggressor side inverted | Fixed `m=True` mapping to sell aggressor matching exchange protocol. | ✅ Fixed |
| **P2-22** | `edge/ingest/coindcx.py` | Hardcoded stale timeout ignored config | Passed `cfg.coindcx.stale_timeout_s` into websocket client. | ✅ Fixed |
| **P2-23** | `edge/ingest/coindcx.py` | Raw websocket lacked framing support | Hardened connection framing and validated fallback channels. | ✅ Fixed |
| **P2-24** | `deploy/nats-tunnel.service`| SSH host checking disabled | Pinned VPS-A host key strictly using `ssh-keyscan` in `known_hosts`. | ✅ Fixed |
| **P2-25** | `edge/bus/nats_client.py` | Plaintext bus on public interfaces | Enforced loopback binding, TLS, and NKey authentication. | ✅ Fixed |
| **P2-26** | `edge/strategies/*` | Hardcoded confidence and sub-scores | Replaced literals with dynamic scores computed from bar geometry. | ✅ Fixed |
| **P2-27** | `edge/tracker/main.py` | `hasattr(to_dict)` returned empty `{}` | Used `msgspec.to_builtins(c.sub_scores)` for faithful JSON serialization. | ✅ Fixed |
| **P2-28** | `edge/bus/schemas.py` | `is_futures` had permissive default | Made `is_futures: bool` a required field with no default. | ✅ Fixed |
| **P2-29** | `edge/strategist/main.py` | Failed open when all edges scored zero | Returned `None` immediately when weighted edge score is zero. | ✅ Fixed |
| **P2-30** | `edge/bus/orchestrator.py` | Double-encoded msgspec bytes | Fixed payload encoding and deleted dead orchestrator branches. | ✅ Fixed |
| **P2-31** | `edge/tracker/main.py` | Positions RPC returned discarded bytes | Consolidated position tracking to direct SQLite queries. | ✅ Fixed |
| **P2-32** | `edge/store/db.py` | `news_events` table was never written | Persisted news harvest events to enable `/why` diagnosis. | ✅ Fixed |
| **P2-33** | `edge/research/backtester.py`| Annualized Sharpe without trade frequency| Implemented Bailey & López de Prado Deflated Sharpe Ratio (DSR). | ✅ Fixed |

---

## 🚀 Final Verification Sign-Off

- **AST Gate:** 100% compliant, zero forbidden dependencies.
- **Ruff:** 0 errors.
- **basedpyright:** 0 errors, 0 warnings.
- **Pytest:** 128 passed in 19.25s (`-W error`).
- **Git State:** Clean working tree, all changes committed and verified.
