# ভূমিকা (Banglish note)

Bhai, audit ta complete korechi — puro source code line-by-line pore, execution chain trace kore. Short e bolি: **ei system ekhon live signal emit kortei parbe na**, ar tar cheyeo boro kotha — jodi keu "fix" kore signal chalu kore dey, tahole **je risk protections gulo document e ache segulo runtime e exist kore na**. Notional boost diye 2% cap bypass hoy, loss-limit breakers kokhono update hoy na, tracker fill chara-i position ACTIVE dhore ney, ar `/pause`/`/liquidate` killswitch publish kore na. Duটো strategy (S2, S3) duplicate bar ingestion er jonno **mathematically fire kortei pare na**. Calibration module ta keu import kore na. Backtester ta asole backtester-i na.

Full technical report ta English e dicchi — precision, source evidence ar remediation spec er jonno. Niche ekটাই master report, Block 1 + Stage 2 dutoi cover kora.

---

# EDGE/INR — INDEPENDENT INSTITUTIONAL QUANTITATIVE AUDIT & REMEDIATION MASTER REPORT

**Auditor role:** Independent quant researcher / trading systems architect / Python auditor / derivatives risk engineer
**Target:** `edge-inr-proprietary` (export: `bot_full_code.txt`)
**Report date:** 2026-11-18
**Classification:** Independent adverse audit — no developer affiliation

---

## 0. AUDIT SCOPE, METHOD, AND LIMITATIONS (read first)

### 0.1 What was actually available

| Requested | Actually provided | Consequence |
|---|---|---|
| ZIP archive to extract | A single consolidated **text export** (`bot_full_code.txt`) with an INDEX of 106 files | No archive extraction performed. Audit is on the exported text. Files listed in INDEX but absent from the export body: **none** — all indexed files appear present. |
| Execute tests / run code | No execution environment | **Zero code was executed. Zero tests were run. No performance metric in this report is measured.** All findings are static-analysis deductions. |
| Line numbers | Export contains **no line numbers** | Findings are anchored by `file → class/function → verbatim code quote`. Line numbers are deliberately omitted rather than fabricated. |
| Live exchange verification | No network access | Exchange endpoint/schema claims are marked **[VERIFY]** with confidence levels. |

### 0.2 Redaction artifacts (cannot be audited)

The export replaced credential-like substrings with `YOUR_TOKEN_HERE`, which **destroyed three code fragments**:

1. `edge/bus/nats_client.py::nats_subject_matches` — `pat_tokens = YOUR_TOKEN_HERE".")` / `sub_tokens = YOUR_TOKEN_HERE".")` (almost certainly `pattern.split(".")`).
2. `edge/config.py::_apply_env_overrides` — `if token :YOUR_TOKEN_HERE os.getenv("TELEGRAM_BOT_TOKEN"):`
3. `edge/config.py::TelegramConfig` — `bot_token: YOUR_TOKEN_HERE = ""`

These are **export artifacts, not confirmed syntax errors**. I audited the surrounding logic and flag them as *unverifiable lines*.

### 0.3 Files referenced by docs but **absent from the archive**

`pyproject.toml`, `requirements.txt`, `.env.example`, `edge/news/registry.yaml`, `edge/news/model.onnx`, `edge/strategies/registry.py`, `edge/veto/rules.py`, `edge/ingest/clock.py`, `docs/runbook.md`, `docs/data-dictionary.md`, `bin/healthz-preflight.sh`, `edge/feeders/*` (referenced by `docs/02_Agents_Guide.md`), `edge/risk/governor.py` (same doc), `edge/bus/nats_bus.py` (referenced by `docs/09_Troubleshooting.md`).

### 0.4 Audit ledger — module coverage (nothing skipped)

| Module | Files read | Findings raised | Status |
|---|---|---|---|
| `edge/bus/` | 4 | P0-05, P1-01…P1-06, P2-01 | ✅ Complete |
| `edge/common/` | 4 | P1-07, P2-02, P2-03 | ✅ |
| `edge/config.py` + `config/edge.yaml` | 2 | P0-14, P1-08, P2-04 | ✅ |
| `edge/ingest/` | 4 | P0-02, P0-03, P0-04, P1-09…P1-13 | ✅ |
| `edge/features/` | 5 | P0-02, P1-14…P1-17, P2-05 | ✅ |
| `edge/strategies/` | 5 | P0-02, P1-18…P1-22 | ✅ |
| `edge/strategist/` | 3 | P0-10, P0-13, P0-17, P1-23…P1-27 | ✅ |
| `edge/scoring/` | 2 | P0-12 | ✅ |
| `edge/veto/` | 4 | P0-01, P0-09, P0-11, P0-14, P1-28…P1-33 | ✅ |
| `edge/risk/` | 2 | P0-09, P0-10, P2-06 | ✅ |
| `edge/execution/` | 3 | P1-34, P2-07 | ✅ |
| `edge/tracker/` | 4 | P0-08, P1-35…P1-39 | ✅ |
| `edge/store/` | 4 | P1-40…P1-43, P2-08 | ✅ |
| `edge/news/` | 5 | P1-44…P1-46, P2-09 | ✅ |
| `edge/health/` | 4 | P1-47…P1-50 | ✅ |
| `edge/tg/` | 5 | P0-15, P0-18, P1-51…P1-55 | ✅ |
| `edge/research/` | 2 | P0-16, P1-56 | ✅ |
| `edge/mcp/` | 3 | P1-57…P1-59 | ✅ |
| `deploy/` + `install.sh` | 10 | P0-06, P0-07, P1-60…P1-62 | ✅ |
| `tests/` | 5 | P1-63 (false-assurance tests) | ✅ |
| Docs (Blueprint/README/docs 01–09) | 12 | Section K | ✅ |

---

# BLOCK 1

## A. EXECUTIVE TECHNICAL ASSESSMENT

### A.1 The headline finding

**The deployed pipeline is incapable of emitting a single live trade signal, and simultaneously incapable of protecting capital if it ever did.**

These are not contradictory statements. They describe two independent failure layers:

**Layer 1 — Structural inertness (the system is dead).**
`edge/veto/main.py::_build_context` requires `spread_bps` and `depth_mult` to be present, else returns `missing_data=True` → hard veto. **No component anywhere in the repository publishes to `v2.depth.*`.** The order-book stream is parsed for sequence IDs and then thrown away. Therefore `_latest_spread_bps` and `_latest_depth_mult` are permanently empty dictionaries, and *every* candidate is hard-vetoed with `G11_MISSING_DATA_SPREAD`. Independently, CoinDCX candidates are already killed one stage earlier in the strategist because of a symbol-normalization mismatch that makes funding data unresolvable.

**Layer 2 — Latent capital destruction (the system is unsafe).**
The moment an operator "fixes" Layer 1 (e.g., by wiring a depth publisher, or by relaxing the fail-closed branch), the following become live simultaneously:

- Position notional is multiplied by an unbounded boost **after** risk sizing, while the reported `risk_pct` stays at the pre-boost value → the 2% hard ceiling is breachable and the Telegram card lies about risk.
- The veto's `size_multiplier` (T2 = 0.75×, T3 = 0.50×, chaotic-vol = 0.50×) is **never applied to anything**.
- Daily/weekly/monthly loss breakers are **never fed a P&L number** — `RiskManager.record_trade_result()` has zero callers outside tests.
- The tracker marks every veto-cleared signal `ACTIVE` **before any human fill**, so `/positions`, TP/SL alerts and R-multiples describe trades that do not exist.
- `/pause` and `/liquidate` mutate a local boolean and **never publish a killswitch**.
- Signal cards render USDT-margined futures prices with `₹` and the word "spot".

### A.2 What this means commercially

The documentation describes a calibrated, fail-closed, tax-aware institutional signal engine. The code implements:

- a **heuristic boolean vote counter** (14 edges, ~48% of the weight structurally always-on),
- labelled **"Calibrated Isotonic"** while `conf_cal = conf_raw` verbatim,
- feeding that heuristic into **Kelly as a win probability**,
- with **no out-of-sample evidence of any kind**, because the "backtester" consumes pre-labelled `(entry, exit)` dicts and never replays a bar.

There is **no evidence in this repository that any edge exists**. There is strong evidence that several claimed edges are computed from **fabricated constants**.

### A.3 Verdict summary

| Question | Answer |
|---|---|
| Can it run end-to-end as deployed? | **No** (P0-01, P0-04, P0-06, P0-07) |
| Can it emit a signal? | **No** |
| If unblocked, is capital protected? | **No** (P0-08…P0-11, P0-15) |
| Is any edge statistically validated? | **No** |
| Is it safe for live trading? | **Absolutely not** |
| Is it safe for paper trading? | **Not yet** — paper results would be meaningless because indicators are computed on duplicated bars |

---

## B. COMPLETE ARCHITECTURE ASSESSMENT

### B.1 Actual (as-coded) process topology

```
┌──────────────────────── VPS-A (intended) ────────────────────────┐
│                                                                  │
│  [nats-server]  ← ✗ NOT INSTALLED, ✗ NO UNIT FILE  (P0-06)        │
│        ▲                                                         │
│        │ (nothing listens on 4222)                               │
│  edge-ingest.service (130M)                                      │
│    ├ BinanceFeed  ── WS /public /market  ── ✗ no book built       │
│    └ CoinDCXFeed  ── WS(socket.io mismatch) + REST fallback      │
│         publishes: v2.bar.* AND edge.bar.*  ← DUPLICATE (P0-02)  │
│                    v2.tick.* v2.mark.* v2.funding.* v2.oi.*      │
│                    v2.liq.*                                      │
│                    ✗ v2.depth.*  NEVER PUBLISHED (P0-01)          │
│                    ✗ ParquetDailyWriter NEVER INSTANTIATED       │
│  edge-features.service (220M)                                    │
│    subs v2.bar.> AND edge.bar.>  → 2× ring.push (P0-02)          │
│    pubs v2.feature.<venue>.<sym>   (timeframe NOT in subject)    │
│  edge-strategist.service (320M)                                  │
│    subs v2.bar.> AND edge.bar.>  → 2× scan → 2× candidates       │
│    pubs edge.signal.candidate AND v2.signal → 2× delivery        │
│    ✗ ExecutionEngine never instantiated (dead package)           │
└──────────────────────────────────────────────────────────────────┘
                    ║ SSH tunnel (nats-tunnel.service, B only)
                    ║ ✗ no After=/Requires= on B services (P1-60)
┌──────────────────────── VPS-B (intended) ────────────────────────┐
│  edge-news (110M)   → edge.news.event   [1 RSS source only]      │
│  edge-veto (90M)    → edge.veto.decision AND v2.veto (2×)        │
│  edge-tracker (100M)→ edge.tracker.event  ✗ NO SUBSCRIBER (P1-02)│
│  edge-tg (250M)     → reads veto.decision only                   │
│  edge-watchdog (40M)→ edge.cmd.killswitch                        │
│  ✗ A0 CognitiveOrchestrator: NEVER STARTED (P1-03)                │
└──────────────────────────────────────────────────────────────────┘
```

### B.2 Module dependency graph (import-level, verified)

```
config ──────────────┬──────────────────────────────────────────┐
                     │                                          │
bus.schemas ◄── bus.subjects ◄── bus.nats_client                │
      ▲              ▲                 ▲                        │
      │              │                 │                        │
  ┌───┴────┬─────────┴────┬────────────┴─────┬──────────┐        │
ingest  features     strategist          veto        tracker    │
  │        │             │                 │            │       │
  │        │        ┌────┴─────┐           │            │       │
  │        │   strategies  sniper_edges    │            │       │
  │        │        │          │           │            │       │
  │        └── indicators/regime           │            │       │
  │                   │                    │            │       │
  │              risk.sizing ◄─────────────┘            │       │
  │              execution.cost_model                   │       │
  │                                                     │       │
  └──────────────── store.db ◄──────────────────────────┘
                        ▲
                   tg.bot ── tg.eval_curator
                        ▲
                   veto.ledger (sqlite3, sync)
                   
ORPHANS (no importer in any runtime path):
  scoring.calibration      ← imported only by scoring/__init__
  execution.engine         ← imported only by tests
  bus.orchestrator         ← imported only by tests
  store.parquet_writer     ← imported only by store/__init__
  common.memory            ← ObjectPool/MemoryManager used only by tests
  common.logger.MemoryBreaker ← zero instantiations
  risk.sizing.calculate_futures_tier_size ← zero callers
  risk.sizing.calculate_tcr ← zero callers
  mcp.news_client          ← zero callers
```

### B.3 Critical execution path (what actually happens to one bar)

```
Binance WS kline(x=true)
  → BinanceFeed.process_message → Bar(is_closed=True, stale=False)
  → ingest.on_bar
      ├ publish v2.bar.binance.btcusdt.1h
      └ publish edge.bar.binance.btcusdt.1h        ← 2 messages, 1 bar
  → features.on_bar_msg  ×2  → ring.push ×2        ← CORRUPTED SERIES
  → strategist.on_bar_msg ×2 → ring.push ×2
       → _evaluate_scanners ×2
            S1: possible   S2: IMPOSSIBLE   S3: IMPOSSIBLE   S4: possible
       → _process_and_publish_candidate ×2
            funding lookup by _norm_sym(pair)
              CoinDCX "B-BTC_USDT" → "bbtc_usdt"  ≠ "btcusdt"  → None
              → is_futures=True → RETURN (rejected)            ← ALL CoinDCX DIES
            Binance "BTCUSDT" → "btcusdt" → funding found
              → 14 edges (~0.48 always-on + I2 sign-of-price)
              → conf_weighted ≈ 0.58–0.68
              → RiskManager.calculate_size (INR equity, USDT price)
              → notional × boost(1.2 … 2.18)   ← RISK CAP BYPASS
              → CostModeler.evaluate_futures_ev(win_prob=heuristic)
              → publish edge.signal.candidate + v2.signal   ← 2 messages
  → veto.on_candidate_msg ×2 (per candidate) → ×4 total
       → _build_context: spread=None, depth=None
       → GateContext(missing_data=True)
       → VetoEngine.evaluate → penalties["G11_MISSING_SPREAD"]=1.0
       → VETO  (×4 ledger rows, ×4 VetoDecision messages)
  → tg.on_veto_decision_msg ×4 → decision.passed=False → nothing sent
  → tracker.on_veto_decision_msg ×4 → not passed → nothing registered

NET RESULT: 0 signals, 4 audit rows, 8 duplicate bar pushes, 2 duplicate candidates.
```

### B.4 Implemented vs documented feature matrix

| Documented capability | Code reality | Verdict |
|---|---|---|
| 10-agent swarm, `/status` 10/10 | 9 canonical emitters; **A0 never started** | ❌ Misleading |
| NATS JetStream durable, per-subject retention 1h/24h/7d/30d | Single stream, `max_age` **never set**; all subs are **ephemeral core subs**, no consumers | ❌ Not implemented |
| Tick bus = core NATS, no JS | `JETSTREAM_SUBJECTS` contains `"edge.>"` → **bars + heartbeats persisted** | ❌ Inverted |
| L2 depth, spread, 6× notional gate | **No depth publisher exists** | ❌ Absent |
| Order-book sync / checksum | Only `pu` sequence check; book discarded | ⚠️ Partial |
| Parquet archive, 90d hot | `ParquetDailyWriter` never instantiated | ❌ Absent |
| Isotonic calibration, ECE ≤ 0.05 | `CompositeScorer` unused; `conf_cal = conf_raw` | ❌ Absent |
| 14 continuous edges E∈[0,1] | All binary 0/1; I7 inputs fabricated; ~0.48 weight always-on | ⚠️ Degraded |
| 20 hard gates | 6 are dead fields (`rvol_pctl`, `btc_4h_drawdown`, `open_positions`, `signals_this_week`, `funding_flipped_recently`, `is_counter_trend`) | ⚠️ Partial |
| 6 soft degraders S1–S6 | **All permanently inactive** — context never populated | ❌ Absent |
| Daily −3% / weekly −6% / monthly −10% halts | `record_trade_result` never called | ❌ Absent |
| Quarter-Kelly + 2% cap | Boost applied post-sizing → cap breachable | ❌ Broken |
| Half-Kelly (README/docs 07) | Code is quarter-Kelly | ❌ Doc conflict |
| Trade tracker PENDING→ACTIVE on fill | No PENDING state; ACTIVE on veto clearance | ❌ Broken |
| TP1/TP2/SL/BE Telegram alerts | `edge.tracker.event` has **no subscriber** | ❌ Absent |
| `/pause`, `/liquidate` killswitch | Local boolean only, no NATS publish | ❌ Broken |
| `/size` risk override | Stored, never read by any other process | ❌ Inert |
| News T1 sources, macro calendar, depeg | 1 CoinDesk RSS; macro events are mocks at now+24h | ❌ Absent |
| ONNX Tier-B sentiment | Stub delegating to regex | ❌ Absent |
| News guard fail-closed | `news_guard_enabled: false` in shipped YAML | ❌ Disabled |
| Backtester: CPCV, PBO, deflated Sharpe, purge/embargo, funding, partials | None exist; `evaluate_trades` consumes labelled dicts | ❌ Absent |
| RSS breaker `sys.exit(42)` | `MemoryBreaker` never instantiated; returns bool, never exits | ❌ Absent |
| `gc.freeze()`/`gc.disable()` boot policy | `setup_boot_limits()` never called | ❌ Absent |
| Manual execution only (A1) | `LiveExecutionEngine` raises NotImplementedError | ✅ Correct |
| Fail-closed Telegram auth | Empty admin list rejects all | ✅ Correct (but group bypass, P1-55) |

---

## C. MODULE-BY-MODULE AUDIT — CONFIRMED DEFECT REGISTER

> Template: **ID · Severity · File · Symbol · Evidence · Mechanism · Failure scenario · Financial impact · Fix · Verification**

---

### P0 — CRITICAL

---

#### **P0-01 · No order-book/depth publisher exists → permanent hard veto**

**File:** `edge/ingest/main.py`, `edge/ingest/binance.py::process_message`, `edge/veto/main.py::_build_context`
**Evidence:**

```python
# binance.py — depthUpdate branch, in full:
elif event_type == "depthUpdate":
    sym = str(data.get("s", "")).upper()
    stream_key = f"{sym}_depth"
    u  = int(data.get("u", 0))
    pu = int(data.get("pu", 0))
    last_u = self._last_u.get(stream_key)
    if last_u is not None and pu != last_u:
        self._stale_until = time.time() + 60.0
    self._last_u[stream_key] = u
    # ← bids/asks NEVER read, NOTHING published, no callback invoked
```

```python
# ingest/main.py imports — DEPTH prefix is absent:
from edge.bus.subjects import (SUBJECT_HEALTH_BEAT, SUBJECT_V2_FUNDING_PREFIX,
    SUBJECT_V2_LIQ_PREFIX, SUBJECT_V2_MARK_PREFIX, SUBJECT_V2_OI_PREFIX,
    SUBJECT_V2_TICK_PREFIX)
```

```python
# veto/main.py::_build_context
if spread_bps is None or depth_mult is None:
    logger.warning(f"[VETO] Fail-Closed: Missing spread/depth for {candidate.pair}")
    return GateContext(is_context_initialized=False, missing_data=True, ...)
```

**Mechanism:** `SUBJECT_V2_DEPTH_PREFIX` is defined in `subjects.py` and consumed in `veto/main.py` (`await bus.subscribe("v2.depth.>", svc.on_depth_msg)`), but a repository-wide search finds **zero publishers**. `on_depth_msg` is therefore never invoked.
**Failure scenario:** Every candidate, forever, receives `penalties["G11_MISSING_SPREAD"]=1.0` and `G11_MISSING_DEPTH=1.0` → `has_hard_veto=True` → `action="VETO"`.
**Financial impact:** Zero direct loss; **total system non-function**. Indirect impact is severe: an operator debugging "no signals" is highly likely to relax this branch, which instantly activates P0-08…P0-11.
**Fix:** Build a maintained L2 book in `BinanceFeed` (snapshot + `pu` continuity), compute `spread_bps` and `depth_notional_within_0.5pct / target_notional`, publish `DepthEvent` on `v2.depth.<venue>.<sym>` at ≥1 Hz. Do the same for CoinDCX. Add a `DepthEvent` msgspec struct (currently absent from `schemas.py`).
**Verification:** Integration test: two processes over real NATS; assert `veto._latest_depth_mult` non-empty within 5 s of ingest start; assert a synthetic valid candidate reaches `FIRE_T3`.

---

#### **P0-02 · Every bar is ingested twice → indicator corruption; S2 and S3 are mathematically incapable of firing**

**Files:** `edge/ingest/main.py::on_bar`, `edge/features/main.py::main`, `edge/strategist/main.py::main`, `edge/strategies/s2_sweep.py`, `edge/strategies/s3_coil.py`
**Evidence:**

```python
# ingest/main.py::on_bar — one bar, two subjects
v2_subject   = f"v2.bar.{bar.venue}.{norm}.{bar.timeframe}"
edge_subject = f"edge.bar.{bar.venue}.{norm}.{bar.timeframe}"
await bus.publish(v2_subject, bar)
await bus.publish(edge_subject, bar)
```

```python
# features/main.py::main
await bus.subscribe("v2.bar.>",  svc.on_bar_msg)
await bus.subscribe("edge.bar.>", svc.on_bar_msg)
# strategist/main.py::main — identical pair
```

`on_bar_msg` unconditionally executes `ring.push(row)` with no `open_ts` dedup.

**Mechanism (deductive, not executed):**
For ring key `K`, two consecutive pushes contain the **same bar**. Therefore `tail[-2] == tail[-1]`.

- **S2:** `sweep_h = highs[-2]`, `disp_c = closes[-1]`. Entry requires `disp_c > sweep_h`. Since `[-2]` and `[-1]` are the same bar, this is `close > high` — **impossible for any valid OHLC bar**. → `SweepFailScanner.evaluate` returns `None` on every invocation.
- **S3:** `coil_high = np.max(highs_1h[-21:-1])` now **includes the breakout bar itself** (its duplicate at index −2). Entry requires `last_c > coil_high` ⇒ `close > own high` — **impossible**. → `CoilReleaseScanner.evaluate` returns `None` always.
- **All indicators:** EMA50 spans 25 real bars, EMA200 spans 100 real bars, RVOL(20) spans 10 real bars, `RegimeClassifier` reaches its 200-bar minimum after 100 real bars. Every lookback is **halved in wall-clock time** while claiming the documented period.
- **Duplicate candidates:** `_evaluate_scanners` runs twice per bar → two `sig_id`s (ms-timestamp based; may collide within the same millisecond → `INSERT OR REPLACE` overwrite).

**Failure scenario:** Two of four advertised strategies are silently dead; the other two operate on lookbacks that are half the specified length; the audit log inflates 4× per logical signal.
**Financial impact:** Invalid indicator geometry → wrong ATR → wrong stop distance → wrong position size. Duplicate signals → duplicate manual orders → **2× intended exposure**.
**Fix:** (a) Publish each bar to exactly **one** subject (`v2.bar.*`); keep `edge.bar.*` as a deprecated alias with **no subscriber**. (b) Add idempotency in `on_bar_msg`: `if ring.n and ring.latest()[0] == bar.open_ts: return` — but note P1-41 (float32 timestamp) must be fixed first, or keep a separate `dict[key, int] last_open_ts`.
**Verification:** Unit test: push the same `Bar` twice through `FeaturesService.on_bar_msg`; assert `ring.n == 1`. Integration test asserting exactly one `Candidate` per closed bar per strategy.

---

#### **P0-03 · CoinDCX REST candles re-emitted every 30 s and unconditionally marked closed**

**File:** `edge/ingest/coindcx.py::poll_rest_candles`, `_execute_rest_poll`
**Evidence:**

```python
params = {"pair": pair, "interval": interval, "limit": 5}
...
for c in candles:
    bar = Bar(..., open_ts=int(c.get("time", 0)),
              close_ts=int(c.get("time", 0)) + 60000,
              is_closed=True,          # ← unconditional
              stale=self.is_stale)
    await self.on_bar_cb(bar)
```

```python
# _execute_rest_poll
if now - self._last_candle_poll_ts >= self._candle_poll_interval:  # 30.0
    for p in self.pairs: await self.poll_rest_candles(p, "1m")
```

**Mechanism:** Every 30 s the last **5** candles are fetched and **all 5** re-emitted as closed bars. Four of the five are duplicates of previously emitted bars; the fifth is typically the **currently forming** candle. Combined with P0-02 this yields **10 ring pushes per 30 s** for a 1-minute series.
**Failure scenario:** REST-only mode (entered after 3 WS failures, lasting 15 minutes) fills the ring with a repeating 5-bar pattern. ATR collapses toward the range of a single bar; RVOL ≈ 1; EMA becomes a 2.5-bar average. Meanwhile the incomplete candle's `close` is a live tick — features and strategies act on **unavailable-at-decision-time information**.
**Financial impact:** Look-ahead contamination in live trading; stops sized from a collapsed ATR → oversized notional (`notional = risk / d_sl`).
**Fix:** Track `last_emitted_open_ts` per (pair, interval); emit only bars with `open_ts > last_emitted` **and** `open_ts + interval_ms <= now_ms`. Derive `close_ts` from the actual interval, not a hardcoded `+60000`.
**Verification:** Feed a fixture REST response twice; assert exactly one emission per unique closed bar and zero emissions for the forming bar.

---

#### **P0-04 · Symbol normalization mismatch — CoinDCX candidates can never resolve funding/OI/mark**

**Files:** `edge/strategist/main.py::_norm_sym`, `edge/veto/main.py::_norm_sym`, `edge/ingest/main.py::_norm_sym`
**Evidence:**

```python
def _norm_sym(sym: str) -> str:
    s = sym.upper().replace("/", "").replace("-", "")
    if ":" in s: s = s.split(":")[0]
    return s.lower()
```

- Binance mark/funding symbol `"BTCUSDT"` → **`"btcusdt"`**
- Configured CoinDCX pair `"B-BTC_USDT"` → `"B-BTC_USDT"` → remove `-` → `"BBTC_USDT"` → **`"bbtc_usdt"`**

```python
# strategist::_process_and_publish_candidate
funding_rate_val = self._latest_funding.get(norm_sym)     # norm_sym = "bbtc_usdt"
if raw_cand.is_futures and funding_rate_val is None:
    logger.info("... rejected: missing funding rate for futures")
    return
```

**Mechanism:** All CoinDCX-derived candidates (`is_futures=True` for S1 explicitly, and by `Candidate` default for S2/S3/S4) are rejected before publication. Downstream, `veto._build_context` would also fail on `funding_ann is None`.
**Secondary damage:** `funding_z = 0` ⇒ I1 never fires, S4 never fires; `delta_oi = 0` ⇒ I2 degenerates to `sign(Δprice)`; `basis_z = 0` ⇒ I4 never fires, I5 always scores 1.
**Financial impact:** Total inertness for the execution venue; **and** the scoring engine loses its discriminative features while retaining its always-on ones (see P0-13).
**Fix:** Introduce a canonical instrument registry: `{canonical_id, venue, raw_symbol, base, quote, settle, contract_type, tick_size, step_size, funding_interval_h}`. Normalize via lookup, never via string surgery. Add `InstrumentKey` to `schemas.py`.
**Verification:** Parametrized unit test mapping every configured pair on both venues to the same canonical key; assert `strategist._latest_funding` resolves for a CoinDCX candidate.

---

#### **P0-05 · NATS client fails OPEN — reports `is_connected=True` on total connection failure**

**File:** `edge/bus/nats_client.py::AsyncNatsBus.connect`
**Evidence:**

```python
if not HAVE_NATS:
    logger.warning("... Operating in in-memory simulation mode.")
    self.is_connected = True      # ← no transport at all
    return True
...
logger.error(f"[NATS] Exhausted {self.max_reconnect_attempts} reconnect attempts. Falling back to in-memory bus.")
self.is_connected = True          # ← failure path sets connected
return False
```

Every `main()` does `await bus.connect()` and **ignores the return value**.
**Mechanism:** Each service is a separate OS process. The in-memory fallback (`self._in_memory_subs`) is **process-local**. When NATS is unreachable, all 8 services believe they are connected, publish into a private void, and receive nothing. Heartbeats vanish → watchdog fires a killswitch into its own void → nothing halts.
**Failure scenario:** NATS restarts, or the SSH tunnel drops (see P1-60). Strategist keeps scanning, veto keeps vetoing nothing, tracker keeps its phantom positions, Telegram shows a stale `/status`. **No component reports degradation.**
**Financial impact:** Complete loss of the fail-closed guarantee (Axiom A3). Open positions become unmonitored while the operator believes the system is healthy.
**Fix:** Delete the in-memory fallback from production code paths (guard behind `cfg.env == "test"`). On connect failure: log CRITICAL, set `is_connected=False`, publish nothing, and `sys.exit(1)` so systemd restarts. Add a `bus_connected` field to `Heartbeat` and make the watchdog kill on `bus_connected=False`.
**Verification:** Chaos test: stop nats-server; assert every service exits non-zero within 10 s and `systemctl` shows `activating (auto-restart)`, not `active (running)`.

---

#### **P0-06 · `nats-server` is never installed and has no systemd unit**

**Files:** `install.sh`, `deploy/` (10 unit files)
**Evidence:**

```bash
apt-get install -y --no-install-recommends \
  python3-minimal python3-venv python3-pip \
  chrony zram-tools curl git ca-certificates \
  build-essential libsqlite3-dev sqlite3 autossh
```

No `nats-server`. `deploy/` contains `nats-tunnel.service` (an SSH **client** forwarding to `trader@${VPS_A_IP}:4222`) but **no `edge-nats.service`**. Blueprint §1.1 assigns P0 `nats-server` to VPS-A with a 45 MB budget.
**Mechanism:** Nothing listens on VPS-A:4222. The tunnel's `ExitOnForwardFailure yes` may still succeed (SSH local forward binds regardless of remote reachability), so B connects to a local port that resets. Combined with P0-05 → silent universal severance.
**Financial impact:** As P0-05.
**Fix:** Add `deploy/edge-nats.service` running `nats-server -c /etc/edge/nats.conf` with `max_mem_store`, `jetstream {store_dir, max_file_store: 64M}`, TLS + NKey auth, bound to `127.0.0.1`. Install the binary in `install.sh`. Add `After=edge-nats.service` / `Requires=` to A services and `After=nats-tunnel.service` to B services.
**Verification:** `systemctl is-active edge-nats` on A; `nats server check connection` from B; assert all 9 heartbeats visible in watchdog within 60 s.

---

#### **P0-07 · `ccxt` is not installed, but is imported at module load by the tracker**

**Files:** `install.sh`, `edge/mcp/ccxt_client.py`, `edge/tracker/tracker.py`, `edge/tracker/main.py`
**Evidence:**

```python
# mcp/ccxt_client.py — top-level, unguarded
import ccxt.async_support as ccxt_async
```

```python
# tracker/tracker.py
from edge.mcp.ccxt_client import MCPCCXTClient
```

`install.sh` pip list: `numpy polars pyarrow msgspec pyyaml aiosqlite structlog aiogram websockets aiohttp nats-py uvloop` — **no `ccxt`, no `psutil`, no `pytest`**.
**Mechanism:** `edge-tracker.service` raises `ModuleNotFoundError` at import → systemd restarts 5× in 300 s → unit enters `failed` permanently. **A8 never runs.** No position tracking, no TP/SL evaluation, no state persistence.
**Financial impact:** Open manual positions are entirely unmonitored while `/status` may still report the fleet as healthy (P1-49 fabricates the heartbeat count).
**Fix:** Pin dependencies in `pyproject.toml` + `requirements.txt` (both absent). Install `ccxt`, `psutil`. Add `ExecStartPre` import smoke test. Add `Restart=always` with `StartLimitIntervalSec=0` for critical units, plus a watchdog alert on `systemctl is-failed`.
**Verification:** `python -c "import edge.tracker.main"` in the production venv must exit 0.

---

#### **P0-08 · Phantom positions — signals become `ACTIVE` without any fill**

**Files:** `edge/tracker/tracker.py::register_signal`, `edge/tracker/main.py::on_veto_decision_msg`, `edge/tg/bot.py::broadcast_signal`
**Evidence:**

```python
# tracker.py
async def register_signal(self, sig):
    sig["state"] = TradeState.ACTIVE.value      # ← no PENDING exists
    sig["current_sl"] = float(sig["sl"])
    sig["entry_price"] = float(sig.get("entry_price") or (sig["entry_lo"]+sig["entry_hi"])/2.0)
    self._active_trades[sig_id] = sig
```

```python
# TradeState enum — complete
ACTIVE / TP1_HIT / TP2_HIT / SL_HIT / BE_HIT / EXPIRED / CANCELLED
# no PENDING, no FILLED-pending-ack
```

Both tracker and TG write `state="ACTIVE"` on veto clearance.
**Mechanism:** The Blueprint (§4.3) mandates `no ack within TTL ⇒ STALE`. There is no TTL expiry logic anywhere. A signal the human never executed is tracked as a live position, generates TP1/SL alerts (if P1-02 were fixed), and pollutes `/positions`.
**Failure scenario:** Operator receives 4 duplicate signals (P0-02), executes one. Tracker holds 4 "positions". Three phantom SL_HIT events later, the operator believes they lost 3R they never risked; or a phantom TP1_HIT prompts them to "book 50%" of a position that is 100% still open.
**Financial impact:** Direct — erroneous manual sizing decisions based on fabricated position state.
**Fix:** Add `PENDING` state. Register on veto clearance as `PENDING` with `expiry_ts = ts + ttl_s*1000`. Transition to `ACTIVE` **only** on a validated `JournalAck(action="FILL")`. Expire `PENDING` → `STALE` via a timer. Deduplicate writers: **only the tracker** owns `signals.state`; TG must never write it.
**Verification:** Test: publish a passing `VetoDecision`, advance clock past TTL, assert state `STALE` and `_active_trades` empty; assert no TP/SL event emitted.

---

#### **P0-09 · Loss-limit circuit breakers are never fed data — −3% / −6% / −10% halts do not exist**

**Files:** `edge/risk/sizing.py::RiskManager`, `edge/veto/main.py`, `edge/veto/gates.py::G18`
**Evidence:**

```python
# risk/sizing.py
def record_trade_result(self, pnl_pct): self.daily_pnl_pct += pnl_pct; ...
def reset_daily(self): self.daily_pnl_pct = 0.0
```

Repository-wide: `record_trade_result`, `reset_daily`, `reset_weekly`, `reset_monthly` have **zero callers outside `tests/`**. The strategist constructs `RiskManager(config.risk)` fresh at startup; `daily_pnl_pct` is therefore permanently `0.0`.

```python
# veto/gates.py — G18 in full
if ctx.loss_limit_breached or ctx.kill_switch_active:
    penalties["G18_LOSS_LIMIT"] = 1.0
```

`ctx.loss_limit_breached` is **never assigned** in `_build_context` (default `False`).
**Mechanism:** The entire limits ladder (Blueprint §3.2/§4.2, README, docs/07 §4) is decorative. No component computes realized P&L at all — `signals.r_multiple` is written as `0.0` at insert and never updated; `fills.qty` is a hardcoded `1.0`/`0.5`/`0.3`.
**Failure scenario:** A −15% week produces zero system response. The operator relies on a halt that will never come.
**Financial impact:** Unbounded drawdown. This is the single most direct capital-destruction mechanism in the codebase.
**Fix:** Implement a `PnLLedger` service: on every terminal transition compute realized P&L from actual fill quantities, fees and funding; persist to a `pnl` table; expose daily/weekly/monthly aggregates; feed `ctx.loss_limit_breached` and `RiskManager` from it. Add day/week/month rollover jobs (currently absent).
**Verification:** Inject 3 synthetic −1.2% closed trades; assert `ctx.loss_limit_breached=True` and `G18_LOSS_LIMIT=1.0`; assert restart preserves the aggregate.

---

#### **P0-10 · Notional boost applied AFTER risk sizing → 2% ceiling breachable; reported risk is false**

**File:** `edge/strategist/main.py::_process_and_publish_candidate`
**Evidence:**

```python
sizing = self.risk_manager.calculate_size(equity_inr=equity, entry_px=entry_mid,
                                          sl_px=raw_cand.sl, win_prob_cal=c_calibrated, payoff_b=1.6)
final_risk_pct = min(sizing.risk_pct, self.config.risk.max_risk_pct)

total_boost = crowding.get("cluster_boost",1.0) * vol_scaler * frag_scaler * seasonality_mult
if refill_entry: total_boost *= 1.15
provisional_notional = sizing.notional_inr * total_boost      # ← risk already fixed
final_notional_capped, _ = evaluate_i14_adl_tilt(..., current_notional=provisional_notional)
final_notional = round(final_notional_capped, 2)

cand = Candidate(..., risk_pct=final_risk_pct, notional_inr=final_notional, ...)
```

**Bound analysis (from the edge functions):**
- `crowding["cluster_boost"] ≤ 1.25` (`evaluate_crowding_cluster` hard cap)
- `vol_scaler ≤ 1.2` (`classify_i8_vol_regime` clip; with `rv_5 = std(closes)/mean(closes) ≈ 0.002`, `0.015/0.002 = 7.5` → clipped to **1.2 essentially always**)
- `frag_scaler ≤ 1.0`
- `seasonality_mult ≤ 1.15 × 1.10 = 1.265`
- `refill_entry` multiplier `1.15`

Worst case: `1.25 × 1.2 × 1.265 × 1.15 ≈ 2.18×`. Typical case: `1.0 × 1.2 × 1.0 × 1.0 = 1.20×`.

**Mechanism:** Actual risk = `final_notional × d_sl / equity` = `risk_pct × total_boost`. At the 1% default this yields **1.2% routinely and up to 2.18%**. `Candidate.risk_pct` still reports 1.00%. `EvalCurator.validate_candidate` checks `candidate.risk_pct > max_risk_pct` → passes. The Telegram card prints `Risk: 1.00% equity → notional ₹X` where X is 1.2–2.18× larger than 1% implies.
**Financial impact:** Systematic 20%+ over-risk on every trade; tail breach of the hard ceiling; the human cannot detect it from the card.
**Fix:** Apply all multipliers to the **risk fraction before** notional derivation, then re-clamp: `risk_pct = clamp(base_risk * boost, 0, max_risk_pct)`; `notional = risk_pct*equity/d_sl`; re-apply ADV/depth caps **after** boosting; recompute `final_risk_pct` from the capped notional. Add an assertion `notional*d_sl <= max_risk_pct*equity*(1+1e-9)`.
**Verification:** Property test over the full boost parameter grid asserting `notional*d_sl/equity <= 0.02` and `Candidate.risk_pct == notional*d_sl/equity`.

---

#### **P0-11 · Veto `size_multiplier` is computed, published, and then ignored by every consumer**

**Files:** `edge/veto/gates.py::evaluate`, `edge/tg/bot.py::broadcast_signal`, `edge/tg/eval_curator.py::curate`, `edge/tracker/main.py`
**Evidence:** `VetoDecision.size_multiplier` is set to `1.0 / 0.75 / 0.50` (tier) times soft-degrader scalers. Consumers:

```python
# tg/bot.py::broadcast_signal
"size_pct": float(c.risk_pct),          # candidate, not decision
# eval_curator.py::curate
f"• *Risk Sizing:* `{c.risk_pct*100:.2f}%` equity (₹{c.notional_inr:,.0f} notional)"
# tracker/main.py::on_veto_decision_msg
"size_pct": float(c.risk_pct),
```

No reference to `decision.size_multiplier` in any sizing/display path.
**Mechanism:** The entire tier-downsizing doctrine (docs/05: T2 = 0.75×, T3 = 0.50×) and the soft-degrader halving are **non-binding**. A `FIRE_T3` "defensive 50%" trade is presented at 100% notional.
**Financial impact:** 2× intended exposure on the lowest-conviction tier — precisely the trades that most need downsizing.
**Fix:** Make the veto the single authority: emit `approved_notional = candidate.notional_inr * size_multiplier` and `approved_risk_pct` in `VetoDecision`; TG and tracker must render/persist **only** those fields. Add a schema field so it cannot be silently dropped.
**Verification:** Test asserting `FIRE_T3` card notional == `0.5 × candidate.notional_inr`.

---

#### **P0-12 · No calibration in the live path; UI falsely claims isotonic calibration**

**Files:** `edge/veto/gates.py::_build_decision`, `edge/scoring/calibration.py`, `edge/tg/eval_curator.py`
**Evidence:**

```python
# gates.py::_build_decision
return VetoDecision(..., conf_raw=candidate.conf_raw,
                         conf_cal=candidate.conf_raw,     # ← identity
                         conf_final=round(conf_final,3), ...)
```

`CompositeScorer` is imported **only** by `edge/scoring/__init__.py`. No service imports it. `calculate_ece` has zero runtime callers. The `calib` table is written only by `tests/test_sniper_v2.py`.

```python
# eval_curator.py
f"• *Confidence:* `{decision.conf_final:.2f}` (Calibrated Isotonic)"
```

**Mechanism:** Axiom A4 ("no live signal may fire until the reliability diagram exists") is violated by construction. Even the offline `CompositeScorer.calibrate` is `np.interp` over **hand-picked knots** — that is piecewise-linear interpolation, **not isotonic regression**, and the knots are priors, not fitted values.
**Financial impact:** Thresholds 0.75/0.78/0.85 have no probabilistic meaning; Kelly and EV consume an uncalibrated heuristic (P0-13).
**Fix:** Remove the "(Calibrated Isotonic)" label immediately. Implement a genuine calibration pipeline (see §Phase 9). Until ≥200 out-of-sample labelled outcomes exist, hard-block `FIRE_*` and emit `WATCHLIST` only.
**Verification:** Assert `conf_cal != conf_raw` only when a fitted calibration artifact with a recorded fit-fold and ECE is loaded; otherwise assert action ∈ {WATCHLIST, VETO}.

---

#### **P0-13 · A heuristic vote count is used as a win probability in Kelly and EV**

**Files:** `edge/strategist/main.py`, `edge/features/sniper_edges.py::calculate_i12_composite_confidence`, `edge/execution/cost_model.py::evaluate_futures_ev`
**Evidence:**

```python
c_calibrated = calculate_i12_composite_confidence(
    model_score=raw_cand.conf_raw,          # hardcoded 0.86 / 0.887 / 0.875 / 0.88
    regime_score=0.90 if vol_regime!="CHAOTIC" else 0.50,
    ev_score=0.85,                          # constant
    liquidity_score=liquidity_score,        # 0.92 or 0.80, from fabricated I7
    veto_margin=0.90,                       # constant
    recency_score=0.85,                     # constant
)   # wins/losses NOT passed → defaults wins=15, losses=10 forever
...
sizing = self.risk_manager.calculate_size(..., win_prob_cal=c_calibrated, ...)
ev_eval = self.cost_modeler.evaluate_futures_ev(..., win_prob=c_calibrated, ...)
```

**Mechanism:** `calculate_i12_composite_confidence` is a weighted average of six numbers, five of which are constants. The "Bayesian shrinkage" uses a **fixed fictional prior of 15 wins / 10 losses** that is never updated from trade outcomes. The output (~0.82) is then used as `p` in `f* = (p·b_net − q)/b_net` and in `EV = p·target − (1−p)·stop`.
**Financial impact:** Kelly sizing and EV gating are driven by a number with **no relationship to empirical win frequency**. This is the core methodological defect of the entire system.
**Fix:** Separate `ranking_score` (heuristic, for ordering) from `p_win` (calibrated probability). `p_win` must come from a fitted model with documented OOS ECE. Until then, size at a fixed fractional risk and disable Kelly.
**Verification:** Assert `RiskManager.calculate_size` cannot be called with a `win_prob_cal` that lacks a `calibration_id` provenance field.

---

#### **P0-14 · News guard is disabled in the shipped configuration**

**Files:** `config/edge.yaml`, `edge/veto/gates.py::evaluate`
**Evidence:**

```yaml
veto:
  news_guard_enabled: false
```

```python
else:
    penalties["G15_MACRO_BLACKOUT"] = 0.0
    penalties["G15_ADVERSE_NEWS"]   = 0.0
```

And `news_clearance_id = "PASS"` unconditionally when disabled.
**Mechanism:** Axiom A7 ("news may only veto") and the entire §3.5 rule set are switched off by default. The harvester's staleness event (`structural_adverse`, asset `ALL`) is emitted but ignored. The Telegram signal still prints `News clearance: PASS`, implying a check that never ran.
**Financial impact:** Trading through hacks, depegs, exchange halts and Tier-1 macro prints.
**Fix:** Default `true`; make `false` require `env == "backtest"` and emit a persistent `DEGRADED` banner on every signal card. Never render `PASS` when the guard is off — render `BYPASSED`.
**Verification:** Config validation test: `news_guard_enabled=False` with `env in {paper, production}` must raise `ConfigValidationError`.

---

#### **P0-15 · `/pause` and `/liquidate` do not propagate — the emergency stop is inert**

**File:** `edge/tg/bot.py::cmd_pause`, `cmd_resume`, `cmd_liquidate`
**Evidence:**

```python
async def cmd_liquidate(message):
    ...
    self.paused = True
    warn = ("🚨 *EMERGENCY LIQUIDATION INSTRUCTION*\n"
            "1. Manual Execution: Close all open CoinDCX orders...\n"
            "2. Kill-switch activated system-wide.\n" ...)
    await message.reply(warn, ...)
```

No `bus.publish(SUBJECT_CMD_KILLSWITCH, Kill(...))` anywhere in `tg/bot.py`. `SUBJECT_CMD_KILLSWITCH` is not even imported there.
**Mechanism:** The message *claims* "Kill-switch activated system-wide". In reality only the TG process stops broadcasting. The strategist keeps scanning, the veto keeps clearing, and **the tracker keeps registering new phantom ACTIVE positions that the operator is no longer told about**.
**Failure scenario:** Operator hits `/liquidate` during a crash, closes exchange positions, and believes the system is halted. Ten minutes later the tracker has registered three new "positions" and `/positions` shows exposure that does not exist — or, if the operator re-enters based on stale cards, real exposure.
**Financial impact:** Direct — false assurance during an emergency.
**Fix:** Publish `Kill(state=True, reason="manual_telegram", actor=str(user_id), ts=...)` on `edge.cmd.killswitch`; persist to the `config` table; require an acknowledged round-trip (strategist + veto + tracker each emit a `KILL_ACK` heartbeat field) before replying "activated". `/resume` must verify all acks and a green `/status`.
**Verification:** Integration test: issue `/liquidate`; assert `strategist.paused`, `veto._kill_switch_active`, `tracker.paused` all True within 5 s; assert kill state survives a full fleet restart.

---

#### **P0-16 · The backtester is not a backtester; equity curve assumes 100% notional per trade**

**File:** `edge/research/backtester.py::BacktestEngine.evaluate_trades`
**Evidence:**

```python
for t in trades_input:
    raw_entry = float(t["entry"]); sl = float(t["sl"]); quoted_exit = float(t["exit"])
    filled_entry = self.simulate_human_fill(raw_entry, vol, t["dir"]=="LONG")
    gross_pnl_pct = dir_mult * ((quoted_exit - filled_entry)/filled_entry)
    net_pnl_pct   = gross_pnl_pct - self.total_cost_pct
    ...
    equity *= (1.0 + post_tax_pnl_pct)      # ← full-equity compounding
```

- Input is a list of **already-resolved** `(entry, exit)` pairs. There is **no bar replay, no signal generation, no intrabar path, no TP/SL resolution, no funding accrual, no partial fills, no gap handling**.
- `self.human_delay_s` is stored and **never used**.
- `sharpe = mean(r)/std(r)*sqrt(52)` — annualizes per-trade R by an assumed **52 trades/year**.
- No purge, no embargo, no CPCV, no PBO, no deflation, no bootstrap, no parameter grid logging.
- `HAVE_PYARROW` imported, never used. No data-loading code exists.

**Mechanism:** `equity *= (1+pnl_pct)` treats every trade as risking 100% of equity, while the live system risks 1%. Max drawdown and Sharpe are therefore computed on a curve ~100× more volatile than reality, and `passed_all_gates` (`sharpe>=1.5`, `max_dd<0.20`) is meaningless.
**Financial impact:** Any "validation" produced by this module is invalid. Decisions to go live based on it would be unfounded.
**Fix:** Replace with an event-driven replay engine (spec in §Phase 10). Delete `passed_all_gates` until the full §6.3 gate suite is implemented.
**Verification:** Golden-file test: a synthetic 3-bar scenario where SL and TP1 both occur intrabar must resolve to SL (conservative) and produce a hand-computed R.

---

#### **P0-17 · I7 order-flow inputs are fabricated constants → the edge is permanently zero**

**File:** `edge/strategist/main.py::_process_and_publish_candidate`
**Evidence:**

```python
best_bid = float(self._latest_price.get(norm_sym, bar.close) * 0.9998)
best_ask = float(self._latest_price.get(norm_sym, bar.close) * 1.0002)
i7_res = evaluate_i7_order_flow(
    buy_vol=float(bar.volume * 0.52),
    sell_vol=float(bar.volume * 0.48),
    best_bid=best_bid, best_ask=best_ask,
    bid_qty=10.0, ask_qty=10.0,
)
```

**Mechanism:** `taker_buy_ratio = 0.52` (< 0.58 threshold) and `bid_qty == ask_qty` ⇒ `microprice == mid` ⇒ `micro_offset_bps = 0`. Both `imbalance_bullish` and `imbalance_bearish` are **always False**. `e_i7 = 0` always; `liquidity_score = 0.80` always.
**Contradiction:** `docs/01_Architecture.md` states *"No Fake Defaults … সিস্টেমে কোনো কাল্পনিক ডিফল্ট মান (যেমন spread=2.0 bps বা depth=8.5x) রাখা নিষিদ্ধ"*. This is precisely that, and worse — it is a fabricated **order flow**.
**Financial impact:** 0.10 of the composite weight is permanently unavailable, and the "liquidity score" fed into `c_calibrated` is a constant.
**Fix:** Either wire real aggressor-side volume (Binance `aggTrade.m`, CoinDCX trade side) and real L1 quantities, or **remove I7 and renormalize weights**. Do not synthesize.
**Verification:** Test asserting `e_i7` can take both 0 and 1 given real fixture data; assert no literal `0.52`/`0.48`/`10.0` in the scoring path.

---

#### **P0-18 · Signal cards render USDT futures as INR spot; two different hardcoded FX rates**

**Files:** `edge/tg/bot.py::format_signal_message`, `edge/tg/eval_curator.py::curate`, `edge/strategist/main.py`
**Evidence:**

```python
# bot.py
f"*Pair:* {c.pair} ({c.venue} spot)      *Strat:* {c.strat} (v{c.ver})\n"
f"*Entry zone:* {c.entry_lo:,.0f} – {c.entry_hi:,.0f} INR ..."
f"*SL:* {c.sl:,.0f} INR ..."
```

```python
# eval_curator.py
f"• *Entry Zone:* `₹{c.entry_lo:,.0f} - ₹{c.entry_hi:,.0f}` (Limit IOC)"
```

```python
# strategist/main.py — two different fabricated FX rates
usdt_rate = self._latest_price.get("coindcx:usdtinr", self._latest_price.get("usdtinr", 90.0))
...
notional_usd = final_notional / 88.0
```

Configured pairs are `B-BTC_USDT` (USDT-settled). `Candidate.is_futures` defaults `True`.
**Mechanism:** A BTC perp at 95,000 **USDT** is displayed as `₹95,000`. The notional (computed in a mixed INR/USDT space) is displayed as `₹333,333`. The `venue` is labelled "spot". `docs/08_Telegram_Guide.md` shows a `$`-denominated card, contradicting the code.
**Failure scenario:** A manual trader reads `Entry ₹95,000, notional ₹3,33,333` and either places an INR-spot order for the wrong instrument, or sizes a USDT perp using an INR notional — a ~88× sizing error.
**Financial impact:** Catastrophic mis-sizing on the very first manual execution.
**Fix:** Carry `quote_currency`, `settle_currency`, `contract_type` in `Candidate`; render the correct symbol and unit; source USDT/INR from a live feed or refuse to display INR at all. Remove both hardcoded FX constants.
**Verification:** Snapshot test of a rendered card for a `B-BTC_USDT` candidate asserting the string contains `USDT` and does **not** contain `₹` or `spot`.

---

### P1 — HIGH

---

#### **P1-01 · JetStream durability is claimed but no consumer is ever created**

**File:** `edge/bus/nats_client.py::subscribe`, `_ensure_stream`
**Evidence:** `subscribe()` always calls `self.nc.subscribe(subject, cb=_msg_handler)` — a **core** subscription. There is no `js.pull_subscribe`, no `add_consumer`, no durable name, no `ack_wait`, no `max_ack_pending`. The ack branch (`reply.startswith("$JS.ACK.")`) is therefore unreachable in production.
**Mechanism:** `js.publish` also publishes on the subject, so live core subscribers receive the message **once, ephemerally**. If the veto process is down when a candidate is published, that candidate is **lost permanently** despite `SubjectMeta.retention_s=3600`.
**Impact:** Message loss on any restart; "at-least-once" guarantee is false.
**Fix:** Create explicit durable pull consumers for `edge.signal.candidate`, `edge.veto.decision`, `edge.news.event`, `edge.journal.ack`, `edge.cmd.killswitch`. Set `ack_wait`, `max_deliver`, `max_ack_pending`. Keep ticks/bars on core.
**Verification:** Kill veto, publish 10 candidates, restart veto, assert all 10 processed exactly once.

---

#### **P1-02 · `edge.tracker.event` has no subscriber — TP1/TP2/SL/BE alerts never reach Telegram**

**Files:** `edge/tracker/tracker.py` (publisher), `edge/tg/main.py` (subscriptions)
**Evidence:**

```python
# tracker.py
await self.nats.publish(SUBJECT_TRACKER_EVENT, encode(evt))
```

```python
# tg/main.py — complete subscription list
await bus.subscribe(SUBJECT_VETO_DECISION, on_veto_decision_msg)
await bus.subscribe(SUBJECT_HEALTH_BEAT,  bridge.on_heartbeat_msg)
```

`TelegramBridge.broadcast_tracker_event` and `format_tracker_alert` exist and are fully implemented — **with zero callers**. `v2.trade.event` is never published either.
**Impact:** The entire trade-management notification layer (docs/06, docs/08) is dead. The human is never told to book 50% or move to breakeven.
**Fix:** Subscribe TG to `SUBJECT_TRACKER_EVENT` and `SUBJECT_V2_TRADE_EVENT`; have the tracker publish to both or unify.
**Verification:** Integration test: drive a price through TP1; assert a Telegram send is attempted with the TP1 template.

---

#### **P1-03 · A0 Orchestrator is never started; `/status` can never legitimately show 10/10**

**Files:** `edge/bus/orchestrator.py`, `edge/health/watchdog.py::CANONICAL_PROCESSES`, all `main()`
**Evidence:** `CognitiveOrchestrator` is instantiated only in `tests/test_sniper_v2.py`. `CANONICAL_PROCESSES` contains `"A0:orchestrator"`. Actual emitters: P1, P2, P3, P4, P6, P7, P8, P9, A8 = **9**.
**Impact:** Maximum achievable honest count is 9/10. The test `test_heartbeat_deduplication_and_10_of_10` **manually injects an A0 heartbeat**, so it validates a condition production cannot reach (see P1-63).
**Fix:** Either add `edge-orchestrator.service` or remove A0 from the canonical set and update all docs to 9.
**Verification:** Fleet smoke test asserting `active_heartbeats == len(CANONICAL_PROCESSES)` without synthetic injection.

---

#### **P1-04 · `JournalAck.px` does not exist → manual SL/CLOSE acks silently fail and desynchronize state**

**File:** `edge/tracker/main.py::on_journal_ack_msg`
**Evidence:**

```python
elif ack.action.upper() in ("CLOSE","CLOSED","SL"):
    self.tracker._active_trades.pop(sig_id, None)          # ← executes
    await self.db.update_signal_state(sig_id, "CLOSED", sl=ack.px)   # ← AttributeError
except Exception as e:
    logger.debug(f"[TRACKER] Journal ack decode notice: {e}")        # ← DEBUG level
```

`JournalAck` fields: `sig_id, action, price, qty, tp_stage, actor, ts`. **No `px`.**
**Mechanism:** The in-memory trade is removed, then the DB update raises and is swallowed at DEBUG. DB state remains `ACTIVE`. On restart, `sync_from_db` resurrects the position.
**Impact:** Zombie positions after every manual stop-out; `/positions` lies; R-stats corrupted.
**Fix:** Use `ack.price`. Handle `FILL` and `TP1/TP2` actions (currently ignored entirely). Raise the log level to ERROR and emit a `DEGRADED` heartbeat.
**Verification:** Test: send `JournalAck(action="SL", price=X)`; assert DB state `CLOSED`, `_active_trades` empty, and no resurrection after `sync_from_db`.

---

#### **P1-05 · TG publishes raw bytes to a msgspec-only `publish()` → execution-fill events never sent**

**Files:** `edge/tg/bot.py::cmd_fill` / `handle_callback_query`, `edge/bus/nats_client.py::publish`
**Evidence:**

```python
await self.bus.publish(SUBJECT_EXECUTION_FILL, json.dumps(fill_payload).encode("utf-8"))
```

```python
def publish(self, subject: str, message: msgspec.Struct) -> None:
    payload = encode(message)     # msgspec.json.Encoder().encode(bytes) → TypeError
```

Wrapped in `try/except … logger.warning`.
**Impact:** `tracker.on_execution_fill_msg` never fires; `entry_price` is never set from the actual fill (compounding P0-08 and P1-36).
**Fix:** Use the `OrderFill` struct, or make `publish` accept `bytes` passthrough. Add a type guard that raises loudly rather than silently.
**Verification:** Test asserting a fill ack results in `tracker._active_trades[sig]["entry_price"] == fill_px`.

---

#### **P1-06 · Stream subject `"edge.>"` captures bars and heartbeats into JetStream; no `max_age` set**

**File:** `edge/bus/subjects.py`, `edge/bus/nats_client.py::_ensure_stream`
**Evidence:**

```python
JETSTREAM_SUBJECTS = ["edge.>", "v2.signal", "v2.veto", "v2.trade.event",
                      "v2.risk.ledger", "v2.funding.>", "v2.oi.>", "v2.liq.>"]
...
await self.js.add_stream(name=..., subjects=JETSTREAM_SUBJECTS,
                         max_bytes=JETSTREAM_MAX_BYTES, storage="file")
```

`JETSTREAM_MAX_AGE_DEFAULT_S = 86400` is defined and **never used**. `SubjectMeta.retention_s` values (3600 / 86400 / 604800 / 2592000) are decorative.
**Mechanism:** NATS streams ingest by subject regardless of publish API. `edge.bar.*` (every 1m bar × 7 symbols × 2 venues) and `edge.health.beat` (every 30 s × 9 procs) are written to disk. This directly contradicts the report's §1.3 rule *"never `js.publish` per tick"* and the doc claim that ticks/bars are core-only.
**Impact:** Continuous disk I/O and 64 MB stream churn on a 1 GB ARM VPS; retention policy unenforced.
**Fix:** Enumerate durable subjects explicitly (`edge.signal.candidate`, `edge.veto.decision`, `edge.news.event`, `edge.journal.ack`, `edge.cmd.killswitch`, `edge.tracker.event`). Set `max_age`. Create separate streams where retention differs.
**Verification:** `nats stream info EDGE` must show no `edge.bar.>` or `edge.health.>` overlap; assert `max_age` per stream.

---

#### **P1-07 · `get_rss_kb()` returns PEAK RSS, not current RSS, on Linux**

**File:** `edge/common/logger.py::get_rss_kb`
**Evidence:**

```python
rusage = resource.getrusage(resource.RUSAGE_SELF)
if sys.platform == "darwin": return int(rusage.ru_maxrss/1024)
return int(rusage.ru_maxrss)
```

`ru_maxrss` is the **high-water mark**, monotonically non-decreasing.
**Mechanism:** Every service heartbeat (`ingest`, `features`, `strategist`, `news`, `veto`, `tg`, `tracker`) reports peak RSS. The watchdog's 800 MB check and `/status` RAM display therefore never decrease and eventually reflect a transient spike forever.
**Impact:** False OOM kills; misleading capacity telemetry; the report's §1.8 "growth < 1 MB/10k msgs" leak test cannot be performed with this metric.
**Fix:** Read `/proc/self/status:VmRSS` on Linux (the watchdog already has a correct implementation — reuse it), `psutil` elsewhere.
**Verification:** Allocate 200 MB, free it, force GC; assert reported RSS falls.

---

#### **P1-08 · Documented `.env` variable names are not the ones the code reads**

**Files:** `README.md`, `edge/config.py::_apply_env_overrides`
**Evidence:** README documents `TG_BOT_TOKEN`, `TG_CHAT_ID`, `TG_ADMIN_CHAT_IDS`, `MAX_RISK_PCT`, `DEFAULT_EQUITY_INR`. Code reads only `EDGE_ENV`, `EDGE_NODE_ID`, `NATS_URL`, `NATS_NKEY_SEED`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `EDGE_EQUITY_INR`.
**Mechanism:** Following the README yields a bot with no token (passive mode) and an **empty admin list** → `_is_user_authorized` returns False for everyone → every command rejected. `MAX_RISK_PCT` silently ignored.
**Fix:** Support both prefixes, add `TELEGRAM_ADMIN_CHAT_IDS` parsing (comma-separated), and ship `.env.example`. Add a startup log listing which overrides were applied.
**Verification:** Test setting each documented var and asserting the resulting config field.

---

#### **P1-09 · `!forceOrder@arr` duplicated once per symbol per timeframe**

**File:** `edge/ingest/binance.py::build_market_stream_url`
**Evidence:**

```python
for sym in self.symbols:
    for tf in self.timeframes:
        streams.append(f"{sym}@kline_{tf}")
        streams.append(f"{sym}@markPrice@1s")
        streams.append("!forceOrder@arr")     # ← inside the inner loop
```

With 7 symbols × 5 timeframes this appends the same global stream **35 times**.
**Impact:** Either Binance rejects the subscription, or liquidation events are delivered 35× → `v2.liq.*` flood → veto cascade cache thrash. Also inflates the URL beyond comfortable limits.
**Fix:** Append `!forceOrder@arr` once, outside both loops. Deduplicate the stream list.
**Verification:** Unit test asserting `streams.count("!forceOrder@arr") == 1`.

---

#### **P1-10 · Zero funding rate is treated as missing data**

**File:** `edge/ingest/binance.py::process_message`
**Evidence:** `if self.on_funding_cb and funding_rate != 0.0:`
**Mechanism:** FR = 0.0 is a valid, common observation. Suppressing it leaves `veto._latest_funding_ann` empty → fail-closed veto for futures. Also breaks I1/I14 which need the sign.
**Fix:** Emit whenever the field is present (`"r" in data`), including 0.0.
**Verification:** Fixture with `r="0"` must produce a `FundingEvent`.

---

#### **P1-11 · Open-interest notional hardcoded at price 65,000 for every symbol**

**File:** `edge/ingest/binance.py::_poll_open_interest_loop`
**Evidence:** `open_interest_value=oi_val * 65000.0` (and the mock branch `85000.0 * 65000.0`).
**Impact:** For DOGE (~$0.15) the notional is wrong by ~400,000×. Any ELR/fragility/ADV computation using `open_interest_value` is invalid. Currently only `open_interest` is consumed downstream, so impact is latent — but the published data is wrong and will be trusted later.
**Fix:** Multiply by the live mark price for that symbol, or fetch `/fapi/v1/openInterestHist` which provides `sumOpenInterestValue`.
**Verification:** Assert `oi_value / oi_amount ≈ mark_price` within 1%.

---

#### **P1-12 · Funding annualization assumes an 8-hour interval for all instruments**

**Files:** `edge/ingest/binance.py`, `edge/mcp/ccxt_client.py::get_funding_rate`, `edge/execution/cost_model.py`
**Evidence:** `ann_rate = funding_rate * 3.0 * 365.0` (three places); `hold_periods = expected_hold_h / 8.0`.
**Mechanism:** Binance USDⓈ-M uses 4-hour (and in some cases 1-hour or 8-hour) funding intervals per symbol, published via `/fapi/v1/fundingInfo` and `premiumIndex`. **[VERIFY current per-symbol intervals]**
**Impact:** For a 4h-interval symbol, annualized funding is understated 2×; carry drag over a hold is understated 2×; G01 thresholds (15%/25%/45%) are misapplied.
**Fix:** Fetch and cache `fundingIntervalHours` per symbol; compute `ann = FR × (24/interval) × 365` and `hold_periods = hold_h / interval`.
**Verification:** Parametrized test over intervals {1,4,8} asserting correct annualization.

---

#### **P1-13 · `Bar.stale` is propagated but never enforced; no candle-gap detection**

**Files:** `edge/features/main.py::on_bar_msg`, `edge/strategist/main.py::on_bar_msg`
**Evidence:** Neither handler reads `bar.stale`. Neither compares `bar.open_ts` to the previous bar's `open_ts + interval`. `ingest/clock.py` (Blueprint) does not exist; no exchange-vs-local skew check anywhere despite `veto.clock_skew_max_s=1.5`.
**Impact:** Gaps are silently spliced; indicators computed across missing windows; Blueprint §6.1 ("gaps ⇒ excluded, never forward-filled") violated. Clock skew gate G0 is unimplemented.
**Fix:** Reject `stale=True` bars outright; on `open_ts` discontinuity mark the ring segment invalid and require a full warm-up before scanning; implement a chrony/exchange skew probe.
**Verification:** Inject a 5-bar gap; assert no candidate is emitted until the ring is re-warmed.

---

#### **P1-14 · Features cache ignores timeframe → 1-minute ATR used as 1-hour ATR**

**File:** `edge/strategist/main.py::on_feature_msg`
**Evidence:** `self._latest_features[norm] = feat` — key has **no timeframe and no venue**. `FeatureEvent` is published for every timeframe (1m…4h) on `v2.feature.<venue>.<sym>` (subject also lacks timeframe).
**Mechanism:** The last arriving feature (usually 1m) overwrites the 1h/4h values. `feat.atr_14`, `feat.ema_50/200`, `trend_state` used by the strategist are therefore from an arbitrary timeframe.
**Impact:** Regime classification and any ATR-derived geometry are wrong. (Note: the strategist separately hardcodes `atr_val = bar.close*0.015` for the edges — P1-24 — so the damage is currently masked by a second defect.)
**Fix:** Key by `(venue, canonical_sym, timeframe)`; include timeframe in the subject; require the strategy to declare which timeframe it consumes.
**Verification:** Publish 1m then 1h features; assert the 1h values are retrieved when a 1h strategy asks.

---

#### **P1-15 · Features cache never expires**

**File:** `edge/strategist/main.py`
**Evidence:** `_latest_features`, `_latest_funding`, `_latest_mark`, `_latest_oi` have no timestamp checks anywhere in `_evaluate_scanners` / `_process_and_publish_candidate`.
**Impact:** If the features service dies, the strategist keeps trading on hours-old regime/ATR values. The veto's heartbeat gate only catches it if the features process **previously** reported (P1-31).
**Fix:** Store `(ts, value)` and reject entries older than `2 × timeframe`.
**Verification:** Freeze features for 10 minutes; assert candidates are suppressed.

---

#### **P1-16 · O(n²) RVOL history recomputation on every 1h/4h bar**

**File:** `edge/features/main.py::on_bar_msg`
**Evidence:**

```python
rvol_hist = np.array([rvol(volumes[:i], 20) for i in range(21, len(volumes))], dtype=np.float32)
```

With `len(volumes)=500` this is 480 calls, each performing a `np.median` over up to 500 elements — **per bar, per symbol, per venue, ×2 for duplication**. Additionally EMA/ATR/RSI are recomputed from scratch over the full ring each bar.
**Impact:** On a 1 GB ARM core with a 220 MB cgroup this is a material CPU hot spot and contradicts the report's O(1) sufficient-statistics doctrine (§1.1).
**Fix:** Maintain incremental EMA/ATR/Wilder state and a bounded deque for the RVOL median; update the percentile with a fixed 200-sample ring.
**Verification:** Benchmark: per-bar processing time must be O(1) in ring length.

---

#### **P1-17 · "Volatility" regime is computed from volume; 1h overwrites 4h**

**Files:** `edge/features/regime.py::classify`, `edge/features/main.py`
**Evidence:** `pctl = np.mean(rvol_history_20d <= current_rvol)` where `rvol` is a **volume** ratio. Classification into `VOL_LOW/MED/HIGH` therefore describes volume, not volatility. And:

```python
if bar.timeframe in ("4h", "1h"):
    regime = RegimeClassifier.classify(closes, rvol_hist)
    self._regime_states[regime_key] = regime      # key has no timeframe
```

**Impact:** S1 requires "4H TREND_UP"; it frequently receives a 1H-derived trend. `VOL_HIGH` soft-degrader semantics are wrong.
**Fix:** Compute realized volatility from log returns (EWMA λ=0.94) for the vol state; keep RVOL as a separate volume feature; compute and store the 4H regime only from 4H closes.
**Verification:** Unit test with a high-volume, low-volatility fixture must yield `VOL_LOW`.

---

#### **P1-18 · S2 and S3 have no SHORT branch**

**Files:** `edge/strategies/s2_sweep.py`, `edge/strategies/s3_coil.py`
**Evidence:** Both `evaluate()` methods contain a single bullish block and `return None`. Blueprint §2 and `docs/03` describe mirrored short logic.
**Impact:** The system is structurally long-only for 2 of 4 strategies — a hidden directional beta. In a bear regime the funnel collapses.
**Fix:** Implement symmetric short geometry with the same risk template, plus tests asserting long/short parity.
**Verification:** Mirrored fixtures must produce mirrored candidates with identical R geometry.

---

#### **P1-19 · S3 implements ~40% of its documented conditions; `bw` is computed and discarded**

**File:** `edge/strategies/s3_coil.py::evaluate`
**Evidence:**

```python
bw = bollinger_bandwidth(closes_1h[:-1], 20)
...
feature_vector=[bw, rvol_1h, coil_height, atr_1h]
```

No bandwidth threshold, no ATR percentile, no `20-bar range < 1.0×ATR20` nesting check, no volume-slope check, no 15m confirmation, no BTC drawdown veto. The only extra filter is `if coil_height / r_dist < 1.0: return None`, which is not the documented `R >= 1.5`.
**Impact:** "Coil release" fires on any 20-bar breakout with volume — i.e., a generic breakout, not a compression setup. The economic hypothesis is not actually tested.
**Fix:** Implement the documented percentile-based compression gates (requires a 200-bar percentile history that does not currently exist).
**Verification:** A breakout without prior compression must be rejected.

---

#### **P1-20 · S1 fabricates a premium distribution when history is insufficient**

**Files:** `edge/strategies/s1_basis.py`, `edge/strategist/main.py`
**Evidence:**

```python
# s1_basis.py
if premium_history is None or len(premium_history) < 2:
    premium_history = np.array([-0.005, 0.0, 0.005], dtype=np.float32)
# strategist
prem_hist = prem_ring.tail(...) if prem_ring.n >= 5 else np.array([-0.01, 0.0, 0.01])
```

**Mechanism:** With the synthetic window, `median=0`, `MAD=0.005`, `1.4826·MAD=0.007413`. A current premium of −2% yields `z = −2.70` → **LONG trigger fires from three invented data points**. The documented distribution is 720×1h; the actual ring is fed on **every 15m and 1h evaluation, doubled**, so it is neither 720 samples nor 1h-spaced.
**Impact:** Trades on a fabricated statistical baseline during warm-up — exactly when the system knows least.
**Fix:** Require ≥ 300 real 1h premium observations before S1 may scan; return `None` otherwise. Sample premium strictly on 1h closes.
**Verification:** Warm-up test: with < 300 samples, S1 must return `None` regardless of premium.

---

#### **P1-21 · S1 identifies instrument type by price magnitude heuristic**

**File:** `edge/strategies/s1_basis.py::evaluate` (mirrored in strategist)
**Evidence:**

```python
if mid > binance_mid * 5.0 and usdt_inr_mid > 1.0:
    fair_value = binance_mid * usdt_inr_mid
else:
    fair_value = binance_mid
```

**Impact:** Any INR-quoted instrument priced below 5× the Binance USDT price (e.g., a low-priced alt) is silently treated as same-currency, producing a nonsense premium. Contract type must never be inferred from price.
**Fix:** Use the instrument registry from P0-04.
**Verification:** Test with an INR pair priced at 3× the USDT price must still use FX conversion.

---

#### **P1-22 · S4 long-fade uses a *high*-sweep failure test (directionally inverted)**

**File:** `edge/strategist/main.py::_evaluate_scanners`
**Evidence:**

```python
prior_20_high = float(np.max(tail_1h[-20:-2, 2]))
prev_high  = float(tail_1h[-2, 2]); prev_close = float(tail_1h[-2, 4])
real_sweep_failure = (prev_high > prior_20_high and prev_close < prior_20_high)
c4 = PositioningFadeScanner.evaluate(..., sweep_failure=real_sweep_failure)
```

The same bearish-geometry flag gates **both** the SHORT and the LONG fade. A long fade of crowded shorts requires a **low** sweep and reclaim.
**Impact:** The long branch fires on bearish price structure — the opposite of the stated hypothesis.
**Fix:** Compute direction-specific sweep flags.
**Verification:** Long-fade fixture with a low sweep must pass; with a high sweep must fail.

---

#### **P1-23 · ΔOI "4h" falls back to the oldest available sample (possibly minutes old)**

**File:** `edge/strategist/main.py`
**Evidence:**

```python
old_oi = oi_hist[0][1]
for ts, val in oi_hist:
    if ts <= target_ts: old_oi = val
    else: break
```

If no sample is older than 4 h, `old_oi` remains `oi_hist[0]` — the oldest available, which after a restart may be 60 s old.
**Impact:** A 60-second 5% OI change is treated as a 4-hour 5% change → false S4 crowding signal.
**Fix:** Require an observation within `[target_ts − tolerance, target_ts]`; otherwise return `None`.
**Verification:** Test with 10 minutes of history must yield no S4 candidate.

---

#### **P1-24 · Edge ATR is a hardcoded 1.5% of price**

**File:** `edge/strategist/main.py::_process_and_publish_candidate`
**Evidence:** `atr_val = bar.close * 0.015` — despite `feat.atr_14` being available.
**Impact:** I1 price-stall test, I3 wick/body-vs-ATR test, I6 pierce-depth test and I13 chandelier distance all use a **constant volatility assumption**. In a 0.3%-ATR regime everything looks like a stall; in a 5%-ATR regime nothing does.
**Fix:** Use the real ATR for the correct timeframe; refuse to score if unavailable.
**Verification:** Assert `atr_val == feat.atr_14` for the declared timeframe.

---

#### **P1-25 · Funding "z-score" and basis "z-score" are linear rescalings, not z-scores**

**File:** `edge/strategist/main.py`
**Evidence:**

```python
funding_z = funding_rate * 10000.0 / 1.5
basis_z   = self._latest_mark[norm_sym].basis_bps / 5.0
```

**Mechanism:** Neither uses a rolling median/MAD. `funding_z = 2.0` corresponds to FR = 0.0003 (3 bps/8h ≈ 32.9% APR) **for every asset**, regardless of that asset's funding distribution. The Blueprint specifies a 30-day robust z per asset.
**Impact:** Thresholds 2.0/2.5 (S4, I1, G01-adjacent logic) have no statistical meaning; low-funding assets never trigger, high-funding assets always do. `robust_zscore` exists in `indicators.py` and is not used here.
**Fix:** Maintain 30-day funding and basis histories; use `robust_zscore`.
**Verification:** Two assets with different funding distributions but the same raw FR must produce different z.

---

#### **P1-26 · EV uses `abs(funding_rate)` — shorts are modelled as paying funding they receive**

**File:** `edge/strategist/main.py`
**Evidence:** `eff_funding = abs(funding_rate_val) if funding_rate_val is not None else 0.0001`
**Mechanism:** `CostModeler.evaluate_futures_ev` correctly applies `carry = −FR·periods` for SHORT. Passing `abs(FR)` forces every short to be charged positive carry.
**Impact:** Short EV is systematically understated by `2·FR·periods`; the highest-carry-benefit shorts (the core of I1/S4) are preferentially rejected.
**Fix:** Pass the signed rate.
**Verification:** Short with FR = +0.0008 must show negative `carry_bps` (a credit).

---

#### **P1-27 · Candidate `venue` is hardcoded `"coindcx"` even for Binance-derived bars**

**Files:** all four scanners; `edge/strategist/main.py::on_bar_msg`
**Evidence:** The strategist subscribes to `v2.bar.>` (both venues) and passes `pair=bar.symbol` to scanners that all emit `venue="coindcx"`.
**Impact:** A signal derived entirely from Binance data is labelled as a CoinDCX execution instruction.
**Fix:** Scan only the execution venue's bars; use Binance strictly as a reference input.
**Verification:** Assert no candidate with `venue="coindcx"` has a `pair` absent from the CoinDCX instrument registry.

---

#### **P1-28 · Six soft degraders (S1–S6) are permanently inactive**

**File:** `edge/veto/main.py::_build_context`
**Evidence:** The returned `GateContext` never sets `vol_regime`, `fragility_index`, `quadrant_stable`, `calibration_drift_pct`, `consecutive_losses`, `is_probationary_instrument`. Defaults: `"TRENDING"`, `0.8`, `True`, `0.0`, `0`, `False` — none trigger.
**Impact:** The documented degraded-mode ladder (chaotic vol halving, loss-streak derate, calibration-drift derate) does not exist.
**Fix:** Populate from the features service, the PnL ledger (P0-09) and a calibration-drift monitor.
**Verification:** Force `consecutive_losses=3` via the ledger; assert `S5` penalty 0.20 and `size_multiplier` halved.

---

#### **P1-29 · Four hard gates are dead context fields**

**File:** `edge/veto/gates.py::GateContext` / `evaluate`
**Evidence:** `rvol_pctl`, `btc_4h_drawdown`, `open_positions`, `signals_this_week` are declared and **never referenced** in `evaluate()`. `funding_flipped_recently` and `is_counter_trend` are never populated.
**Impact:** Blueprint G1 (RVOL p95, BTC 4H DD > 10%), G5 (max 2 concurrent, ≤ 8 signals/week) and G02 are unimplemented. **There is no cap on concurrent positions or weekly signal count anywhere in the live path.**
**Fix:** Implement these gates against real portfolio and market state.
**Verification:** With 2 open positions, a third candidate must be vetoed.

---

#### **P1-30 · Documented hard vetoes are implemented as small soft penalties**

**File:** `edge/veto/gates.py`
**Evidence:**

| Blueprint | Code |
|---|---|
| G2 session dead-zone ⇒ hard veto | `penalties["G14_DEAD_ZONE"] = 0.20` |
| G5/G20 conflicting position ⇒ hard | `penalties["G20_OPPOSITE_POSITION"] = 0.50` |
| ADL top band ⇒ cap/notional veto | `penalties["G16_ADL_TOP_BAND"] = 0.25` |
| Funding flip ⇒ re-underwrite | `penalties["G02_FUNDING_FLIP_RISK"] = 0.25` |

**Mechanism:** With `conf_raw = 0.96`, a dead-zone candidate scores `0.76` → **`FIRE_T3` at 23:00–04:00 IST**, the exact window the Blueprint declares untradeable.
**Fix:** Restore these to `1.0` hard penalties, or explicitly document and justify the relaxation with OOS evidence (which does not exist).
**Verification:** Dead-zone fixture must yield `VETO`.

---

#### **P1-31 · Heartbeat gate ignores agents that never reported**

**File:** `edge/veto/main.py::_build_context`
**Evidence:**

```python
if self._agent_heartbeats:
    for p in critical_procs:
        last_beat = self._agent_heartbeats.get(p)
        if last_beat is not None and (now - last_beat) > 90.0:
            dead_agents.append(p)
```

If the ingest process never started, `last_beat is None` → not flagged.
**Impact:** A cold-start fleet where ingest is dead but veto/tg are alive passes the health gate.
**Fix:** After a 90 s grace period, treat missing critical heartbeats as dead (the watchdog already does this — reuse the logic).
**Verification:** Start veto alone; after 90 s assert `agent_heartbeat_dead=True`.

---

#### **P1-32 · `GateContext` defaults are permissive, contradicting the fail-closed doctrine**

**File:** `edge/veto/gates.py::GateContext`
**Evidence:** `is_context_initialized=True`, `spread_bps=15.0`, `depth_mult_05pct=10.0`, `liq_distance_sl_mult=10.0`, `gross_edge_bps=25.0`, `total_friction_bps=8.0`, `adv_participation_ratio=0.005`.
**Mechanism:** Any construction of `GateContext()` without explicit fields yields a **fully passing market context**. Multiple tests rely on this. It is a fail-open default in a fail-closed system.
**Fix:** Make all market-state fields `None` by default and require explicit population; treat `None` as missing → hard veto.
**Verification:** `VetoEngine.evaluate(cand, GateContext())` must return `VETO`.

---

#### **P1-33 · G12/G13 use fabricated or circular inputs**

**File:** `edge/veto/main.py::_build_context`
**Evidence:**

```python
adv_inr = float(getattr(self.engine.config.risk, "adv_20d_inr", 50000000.0))
friction = candidate.hurdle if candidate.hurdle > 0 else (15.0 if candidate.is_futures else 150.0)
```

`RiskLimitsConfig` has **no `adv_20d_inr` field** → always ₹5 crore. `friction` is set to the **EV hurdle**, i.e. the threshold is compared against itself.
**Impact:** ADV participation and friction-vs-edge gates are meaningless.
**Fix:** Compute real 20-day ADV from persisted candles (which are not persisted — P1-42); compute friction from `CostModeler` output, not the hurdle.
**Verification:** Assert `ctx.total_friction_bps == ev_eval.fee_bps + spread + slippage + carry`.

---

#### **P1-34 · The execution package is entirely dead code**

**Files:** `edge/execution/engine.py`, `edge/execution/__init__.py`
**Evidence:** `PaperExecutionEngine` / `LiveExecutionEngine` are instantiated only in tests. There is no `edge/execution/main.py`, no systemd unit, no subscriber to `SUBJECT_EXECUTION_ORDER` (which itself has no publisher).
**Impact:** The "A5 Cost Modeler & Execution" agent does not exist as a process. `PaperExecutionEngine`'s daily-loss killswitch and market-order prohibition are never exercised in production. Paper trading, if attempted, would have **no fill simulation at all**.
**Fix:** Either implement a paper-execution service (needed for §6.5 paper trading) or delete the package and correct the docs.
**Verification:** If retained: an integration test where a cleared signal produces a simulated fill with latency, partial fill and fee.

---

#### **P1-35 · Restart resets `initial_sl` to the current (breakeven) stop → R-multiples destroyed**

**File:** `edge/tracker/tracker.py::sync_from_db`
**Evidence:**

```python
r["current_sl"] = float(r["sl"])
r["initial_sl"] = float(r["sl"])       # ← after TP1, sl == BE
r["entry_price"] = float((r["entry_lo"] + r["entry_hi"]) / 2.0)
```

**Mechanism:** After TP1 the DB `sl` is `entry × 1.0015`. On restart `initial_sl` becomes that value ⇒ `risk = entry − initial_sl < 0` ⇒ `calculate_r_multiple` returns `0.0` for every subsequent evaluation. `entry_price` also reverts to the zone midpoint, discarding the actual fill.
**Impact:** All post-restart performance statistics are wrong; the actual entry price is permanently lost (also P1-05).
**Fix:** Persist `initial_sl` and `entry_price` as separate immutable columns; never re-derive them.
**Verification:** Restart after TP1; assert `initial_sl` unchanged and R computed correctly.

---

#### **P1-36 · Fill quantity is hardcoded; no real position accounting exists**

**File:** `edge/tg/bot.py::cmd_fill`, `cmd_sl`, `cmd_tp`
**Evidence:** `qty=1.0` on fill; `qty=0.5 if target=="1" else 0.3` on TP; `side="BUY"` on fill and `side="SELL"` on exit **regardless of direction**.
**Impact:** For a SHORT, the fill is recorded as BUY and the exit as SELL — inverted. Quantities are unitless placeholders. No P&L can be computed from this data.
**Fix:** Accept `/fill <sig_id> <px> <qty>`; derive side from the signal direction; compute fees from the venue schedule; store signed quantities.
**Verification:** Short lifecycle test asserting correct signed fills and a hand-computed realized P&L.

---

#### **P1-37 · Wick evaluation never considers TP2; cache timestamps mix exchange and local clocks**

**File:** `edge/tracker/tracker.py::evaluate_active_trades`, `_on_tick`
**Evidence:** The `eval_px` selection tests only `current_sl` and `tp1`. `_on_tick` stores `"ts": tick.ts` (exchange ms) while freshness is checked as `now_ms - cached["ts"] < 15000` (local ms).
**Impact:** An intrabar spike to TP2 that retraces is missed. Clock skew makes the freshness window wrong (potentially treating stale ticks as fresh, or vice versa).
**Fix:** Include `tp2` in extremum selection; store both `exchange_ts` and `local_recv_ts`, use local for freshness.
**Verification:** Fixture with an intrabar TP2 spike must produce `TP2_HIT`.

---

#### **P1-38 · Tracker cannot fetch CoinDCX futures prices via ccxt symbol mapping**

**File:** `edge/mcp/ccxt_client.py::_normalize_symbol`
**Evidence:**

```python
elif "coindcx" in venue.lower():
    if clean.startswith("B-"): return clean
```

ccxt unified symbols are of the form `BTC/USDT:USDT`, not the raw REST pair `B-BTC_USDT`. **[VERIFY against the pinned ccxt version — which is not pinned anywhere]**
**Impact:** `fetch_ticker` raises `BadSymbol` → caught → returns `price=0.0` → tracker `continue`s → REST fallback never works. Tracking then depends entirely on the NATS tick cache.
**Fix:** Map through the instrument registry to ccxt unified symbols; pin ccxt.
**Verification:** Live-contract test against ccxt `load_markets()` for every configured pair.

---

#### **P1-39 · Two independent writers use `INSERT OR REPLACE` on `signals` → state races**

**Files:** `edge/tg/bot.py::broadcast_signal`, `edge/tracker/main.py::on_veto_decision_msg`, `edge/store/db.py::insert_signal`
**Evidence:** Both build a full `sig_dict` with `"state": "ACTIVE"` and call `insert_signal`, which is `INSERT OR REPLACE`.
**Mechanism:** If TG's insert lands after the tracker has already advanced the state to `TP1_HIT`, the row is **replaced** back to `ACTIVE`, with `sl` reset to the original stop and `r_multiple` reset to 0.
**Impact:** Loss of stop movement and trade progress; a breakeven-protected trade reverts to full risk in the record.
**Fix:** Single writer (tracker). TG must not write `signals`. Use `INSERT … ON CONFLICT DO NOTHING` for registration and explicit `UPDATE` for transitions.
**Verification:** Concurrency test interleaving TG insert and tracker TP1 update; final state must be `TP1_HIT`.

---

#### **P1-40 · Per-connection SQLite PRAGMAs are set only in `init_schema`**

**File:** `edge/store/db.py`
**Evidence:** `SCHEMA_SQL` (containing `busy_timeout=5000`, `synchronous=NORMAL`, `cache_size`, `mmap_size`) is executed only inside `init_schema()`. Every other method opens a **fresh** `aiosqlite.connect(self.db_path)` with no PRAGMAs. `VetoLedger` uses raw `sqlite3.connect` likewise.
**Mechanism:** `journal_mode=WAL` is persistent, but `busy_timeout` defaults to **0** on new connections and `synchronous` defaults to FULL. With watchdog writing metrics every 5 s, veto writing 4 ledger rows per candidate, tracker writing transitions, and TG writing fills — all in separate processes — `SQLITE_BUSY` is likely.
**Impact:** `insert_signal`/`insert_transition` raise; callers wrap in `try/except … logger.debug` → **silent loss of trade records**.
**Fix:** Centralize a connection factory that applies all PRAGMAs on every connect; or use a single writer process with a queue. Add `busy_timeout` at minimum.
**Verification:** Concurrency soak: 4 processes × 50 writes/s for 10 minutes; assert zero `database is locked` errors and zero missing rows.

---

#### **P1-41 · `float32` ring storage corrupts millisecond timestamps**

**Files:** `edge/store/ring.py`, `edge/features/main.py`, `edge/strategist/main.py`
**Evidence:** `Ring.buf` is `np.float32`; column 0 stores `bar.open_ts` (~1.76 × 10¹² ms).
**Mechanism:** float32 has a 24-bit significand. At 1.76e12 the ULP is 2¹⁷ = **131,072 ms ≈ 2.18 minutes**. Distinct 1-minute bar timestamps collapse to the same value; 15m bars are barely resolvable.
**Impact:** Any timestamp-based dedup or gap detection built on this column will be wrong. (Currently no such check exists — P1-13 — so the defect is latent but blocks the fix.)
**Fix:** Keep timestamps in a parallel `np.int64` ring; keep only OHLCV in float32.
**Verification:** Push two bars 60 s apart; assert their stored timestamps differ by exactly 60000.

---

#### **P1-42 · No historical data is persisted — `ParquetDailyWriter` is never used**

**Files:** `edge/store/parquet_writer.py`, all `main()`
**Evidence:** Zero instantiations outside `store/__init__.py`. No service writes bars to disk.
**Impact:** Blueprint §6.1 (2019→now Binance + CoinDCX archive) is unfulfilled. **Backtesting, calibration, ADV estimation and parameter re-estimation are all impossible** because no data is being collected.
**Fix:** Wire the writer into ingest with batched flushes; fix its O(n²) `read_table + concat` rewrite pattern (append via row-group appends or per-flush shard files).
**Verification:** Run ingest for 1 hour; assert Parquet shards exist with the expected row count and float32 dtypes.

---

#### **P1-43 · No retention, VACUUM, integrity check, or backup**

**Files:** `edge/store/db.py`, `edge/health/watchdog.py::sample_telemetry`
**Evidence:** `metrics` gets a row every 5 s (17,280/day) with `ts` PRIMARY KEY and no pruning. `veto_log` gets ≥4 rows per candidate. No `VACUUM`, no `wal_checkpoint`, no `integrity_check`, no rsync/backup job anywhere.
**Impact:** Unbounded DB growth on a 1 GB VPS; WAL can grow large under concurrent writers; no recovery path after corruption.
**Fix:** Add a maintenance timer (daily prune > 90 d, weekly `wal_checkpoint(TRUNCATE)`, monthly `VACUUM`, nightly `integrity_check` + encrypted off-box copy).
**Verification:** 30-day soak: DB size must plateau.

---

#### **P1-44 · News layer has one T2 RSS source; no T1, no macro calendar, no depeg monitor**

**File:** `edge/news/harvester.py::_poll_feeds`
**Evidence:** The entire fetch is a single `GET https://www.coindesk.com/arc/outboundfeeds/rss/`, parsed by `text.split("<item>")` and `split("<title>")`.
**Impact:** Blueprint §3.3 lists Binance/CoinDCX announcements, Tether/Circle attestations, SEC/RBI/CBDT/ED, BLS/BEA/Fed calendars, CryptoPanic, etc. **None exist.** Exchange halts, INR rail freezes and depegs — the exact events the veto layer is for — are unobservable.
**Fix:** Implement a versioned source registry with per-source freshness SLAs and a real XML parser (`xml.etree` or `feedparser`); add T1 pollers first.
**Verification:** Each registered T1 source must produce a heartbeat and a staleness alert when disabled.

---

#### **P1-45 · Macro blackout is doubly dead: mock future events + no wiring**

**File:** `edge/mcp/news_client.py::get_scheduled_macro_events`, `is_macro_blackout_active`
**Evidence:**

```python
return [MacroEvent(name="US FOMC Rate Decision", timestamp=now_ms + 86400000, ...),
        MacroEvent(name="US Core CPI MoM",     timestamp=now_ms + 172800000, ...),
        MacroEvent(name="RBI MPC Repo Rate",   timestamp=now_ms + 259200000, ...)]
```

Events are always 24/48/72 h in the future ⇒ `is_macro_blackout_active()` can never return True. And `MCPNewsClient` has **zero callers** in any service.
**Impact:** The ±20 min Tier-1 macro blackout does not exist in any form.
**Fix:** Ingest a real economic calendar; wire it into `veto._macro_blackout_until`.
**Verification:** Fixture with an event at `now` must produce a blackout.

---

#### **P1-46 · Sentiment lexer has obvious false-positive patterns; precision is unmeasured**

**File:** `edge/news/lexer.py::CRITICAL_ADVERSE_REGEX`
**Evidence:** Includes `\b(sec|bridge|halt|freeze|investigation|breach)\b`. "SEC" matches the English word "sec"; "bridge" matches bridge financing / cross-chain bridge product launches; "halt" matches "halt to the rally".
**Impact:** `structural_adverse` at polarity −0.90 with a 15-minute TTL blocks all trading on benign headlines. Docs claim ≥0.90 precision — **no measurement exists**.
**Fix:** Context-aware patterns (require a co-occurring asset/entity), a labelled headline corpus, and a measured precision/recall report before enabling.
**Verification:** 200-headline human-labelled audit; require precision ≥ 0.90 on `structural_adverse`.

---

#### **P1-47 · Watchdog memory ceiling (800 MB) is above every service's `MemoryMax`**

**Files:** `edge/health/watchdog.py`, `deploy/*.service`, `edge/common/logger.py::MemoryBreaker`
**Evidence:** `MEMORY_CRITICAL_KB = 800*1024`. Service limits: ingest 130 M, features 220 M, strategist 320 M, news 110 M, veto 90 M, tg 250 M, tracker 100 M, watchdog 40 M. `MemoryBreaker` is never instantiated; its `check()` returns `False` and **does not** `sys.exit(42)` despite the docstring.
**Impact:** The kernel OOM-kills every service long before the watchdog reacts. Blueprint §1.4's graceful "flush journal then exit(42)" never happens → **SQLite can be killed mid-write**.
**Fix:** Per-service RSS breaker at 85% of that service's `MemoryMax`, wired into each service's loop, performing a journal flush before `sys.exit(42)`.
**Verification:** Force allocation in the veto process; assert a clean exit(42) with a flushed journal, not SIGKILL.

---

#### **P1-48 · Watchdog kill latch never clears and kill state is not persisted**

**File:** `edge/health/watchdog.py`
**Evidence:** `self._kill_active = True` in `_trigger_kill`; the only guard is `if dead_procs and not self._kill_active`. The watchdog **does not subscribe to `edge.cmd.killswitch`** and never writes kill state to the DB.
**Impact:** (a) After a transient gap the watchdog stops re-alerting even if the fleet stays dead. (b) On restart, kill state is lost — Blueprint §4.2 requires persistence. (c) A manual resume is invisible to the watchdog.
**Fix:** Subscribe to killswitch; persist `kill_switch` in the `config` table; re-read on boot; re-alert on a cadence while dead.
**Verification:** Kill, restart watchdog, assert kill state restored; resume, assert latch cleared.

---

#### **P1-49 · `/status` fabricates a full heartbeat count when data is absent**

**File:** `edge/tg/bot.py::cmd_status`
**Evidence:**

```python
if active_hb is None:
    active_hb = total_hb if (vps_a_ram > 0 and vps_b_ram > 0) else 0
```

**Impact:** With no heartbeat evidence at all, the bot reports `ALL OK (10/10)` purely because two RAM numbers are non-zero. Combined with P1-03 (A0 never runs) and P1-07 (peak RSS), `/status` is not a trustworthy health signal.
**Fix:** Report `UNKNOWN` when heartbeat data is absent; never synthesize.
**Verification:** Empty-DB test must yield `UNKNOWN`, not `10/10`.

---

#### **P1-50 · Watchdog reports VPS-A memory as its own local RSS when no A heartbeats exist**

**File:** `edge/health/watchdog.py::sample_telemetry`
**Evidence:** `vps_a_rss_kb = sum(active_vps_a_rss) if active_vps_a_rss else local_rss_kb`
**Impact:** VPS-B's ~40 MB watchdog RSS is displayed as VPS-A's total memory. Capacity monitoring is fictional during exactly the failure it should detect.
**Fix:** Report `None`/`UNKNOWN` and raise a `DEGRADED` flag.
**Verification:** Test with no A heartbeats must not report a numeric VPS-A RSS.

---

#### **P1-51 · Unescaped Markdown in signal cards → silent message loss**

**Files:** `edge/tg/bot.py::_send_with_retry`, `edge/tg/eval_curator.py::curate`
**Evidence:** Cards use `ParseMode.MARKDOWN` (legacy) and interpolate `c.reason` and `c.inval` verbatim. Reasons contain `_` (e.g. `B-BTC_USDT`, `delta_OI_4h`), `[` `]` (`[WeightedEdgeScore=0.58]`), and invalidations contain `<` `>`.
**Mechanism:** Unbalanced `_`/`[` triggers `BadRequest: can't parse entities`. `_send_with_retry` classifies this as **non-retryable** → `return False` → the signal is dropped with only an ERROR log.
**Impact:** The highest-confidence signals (long reason strings) are the most likely to be silently dropped.
**Fix:** Escape with `aiogram.utils.formatting` / switch to HTML with `html.escape`, and add a plain-text fallback send on parse failure.
**Verification:** Send a card whose reason contains `_[]<>`; assert delivery succeeds.

---

#### **P1-52 · `/size` override is never read by any other process**

**File:** `edge/tg/bot.py::cmd_size`
**Evidence:** `self.risk_override_pct = new_size` — no NATS publish, no DB write, no reader.
**Impact:** The documented risk-reduction lever is inert. An operator who sets `/size 0.5` during stress gets no change.
**Fix:** Persist to the `config` table and publish a `RiskOverride` event; strategist must apply it.
**Verification:** Set `/size 0.5`; assert the next candidate's risk is halved.

---

#### **P1-53 · Action tag mislabels tiers**

**File:** `edge/tg/eval_curator.py::curate`
**Evidence:** `action_tag = "🚀 FIRE FULL SIZE" if decision.action == "FIRE_FULL" else "⚡ FIRE HALF SIZE"`
**Mechanism:** The engine emits `FIRE_T1/T2/T3`, never `FIRE_FULL`. **Every** signal, including full-size T1, is labelled "FIRE HALF SIZE".
**Fix:** Map T1/T2/T3 explicitly with the actual multiplier.
**Verification:** Snapshot test per tier.

---

#### **P1-54 · No `/confirm` command; TTL never enforced; no signal expiry**

**Files:** `edge/tg/bot.py`, `edge/veto/gates.py`
**Evidence:** Blueprint §3.6 requires `signal_age < TTL` as a FIRE condition and manual `/confirm` for the half-size tier. Neither exists. `ttl_s` is carried and displayed but never checked.
**Impact:** A candidate evaluated minutes after its bar close (e.g. after a NATS reconnect) is still fired. Stale entries at market prices far from the quoted zone.
**Fix:** Enforce `now - candidate.ts < ttl_s*1000` in the veto; add `/confirm` with an expiry-bound token.
**Verification:** A candidate aged > TTL must be vetoed with `SIGNAL_EXPIRED`.

---

#### **P1-55 · Telegram authorization accepts the chat ID → group-chat bypass**

**File:** `edge/tg/bot.py::_is_user_authorized`
**Evidence:**

```python
return (bool(u_str) and u_str in allowed_ids) or (bool(c_str) and c_str in allowed_ids)
```

`allowed_ids` includes `config.telegram.chat_id`.
**Mechanism:** In a group/channel whose ID is configured, **any member** passes authorization because `chat.id` matches — even if their `user.id` is not an admin.
**Impact:** An unauthorized group member can issue `/liquidate`, `/size`, `/fill`.
**Fix:** Authorize on `user_id` **only**; use `chat_id` solely as the broadcast destination.
**Verification:** Test: admin chat ID with a non-admin user ID must be rejected.

---

#### **P1-56 · Backtester tax and R math is incorrect**

**File:** `edge/research/backtester.py`
**Evidence:**

```python
if net_pnl_pct > 0: post_tax = net_pnl_pct*(1-0.312) - 0.01
else:               post_tax = net_pnl_pct - 0.01
r_multiple = post_tax_pnl_pct / r_risk_pct
```

Three errors: (a) TDS is subtracted as a permanent 1% cost on **every** trade including losses; (b) tax is applied to P&L **after** fees, whereas §115BBH permits only cost-of-acquisition deduction; (c) `r_multiple` divides a **post-tax, post-cost** return by a **pre-tax** stop distance, so it is not an R-multiple comparable to the 1R risk unit.
**Fix:** Model TDS as a receivable/cash-drag with a recovery lag; tax gross gains less acquisition cost; compute R on pre-tax price movement against the actual stop distance, and report post-tax R separately.
**Verification:** Hand-computed golden trade with known tax treatment.

---

#### **P1-57 · `get_futures_state` annualizes basis with an arbitrary ×36.5**

**File:** `edge/mcp/ccxt_client.py`
**Evidence:** `basis_ann = basis_bps * 36.5  # Annualized basis %`
**Mechanism:** 36.5 = 365/10, implying a 10-day hold with no justification. `sniper_edges.evaluate_i4_basis_reversion` uses `× 365/holding_days` with `holding_days=1` ⇒ **×365**. Two different annualizations of the same quantity in the same codebase.
**Impact:** Any basis-based gate or tilt is inconsistent depending on which path computed it.
**Fix:** Single canonical helper; and see P2-11 on whether annualizing a perpetual's mark-index deviation is meaningful at all.
**Verification:** Both paths must return identical values for identical inputs.

---

#### **P1-58 · `get_mark_price` silently falls back to `last`, producing basis ≡ 0**

**File:** `edge/mcp/ccxt_client.py::get_mark_price`
**Evidence:**

```python
raw = await (exchange.fetch_mark_price(ccxt_sym) if hasattr(exchange,"fetch_mark_price")
             else exchange.fetch_ticker(ccxt_sym))
mark  = float(raw.get("markPrice") or raw.get("last") or 0.0)
index = float(raw.get("indexPrice") or mark)
```

If the method is absent, a ticker is returned with no `markPrice`/`indexPrice` ⇒ `mark = index = last` ⇒ `basis_bps = 0.0`, reported as **fresh, valid data**.
**Impact:** G09/G10 and I4/I5 receive a fabricated zero basis and pass. This is a fail-open path disguised as a measurement.
**Fix:** Return `stale=True` / `None` when mark or index is genuinely unavailable.
**Verification:** Mock a ticker-only response; assert `stale=True`.

---

#### **P1-59 · Prefilled mock market cache marked `stale: False`; synthetic order book marked fresh**

**File:** `edge/mcp/ccxt_client.py::__init__`, `get_order_book`
**Evidence:** `_futures_cache` contains hardcoded BTC 95000 / ETH 3400 / SOL 210 / BTCINR 8,600,000 / USDTINR 90.50, all `"stale": False`. `get_order_book`'s fallback builds a synthetic ladder and returns `"stale": False`.
**Mechanism:** Guarded by `enable_mock_fallback` (default `False`) — but the flag is a constructor argument any caller can flip, and the synthetic book is explicitly labelled fresh.
**Impact:** A single flag change makes the veto consume invented liquidity as real.
**Fix:** Never label synthetic data as fresh; make mock mode a process-wide, config-gated, loudly-logged state.
**Verification:** Assert every mock return has `stale=True` and `synthetic=True`.

---

#### **P1-60 · VPS-B services have no ordering dependency on the NATS tunnel**

**Files:** `deploy/edge-veto.service`, `edge-tg.service`, `edge-tracker.service`, `edge-news.service`, `edge-watchdog.service`
**Evidence:** All use `After=network-online.target` (plus intra-B ordering). None reference `nats-tunnel.service`.
**Mechanism:** On boot, B services start before the SSH tunnel is up → `nats.connect` fails → **P0-05 fallback engages permanently** (there is no retry-after-fallback path).
**Impact:** Every reboot silently severs the fleet.
**Fix:** `Requires=nats-tunnel.service`, `After=nats-tunnel.service`, plus a readiness `ExecStartPre` that TCP-probes 127.0.0.1:4222. Combined with P0-05's exit-on-failure this becomes self-healing.
**Verification:** Reboot B; assert all services reach a connected state.

---

#### **P1-61 · Ingest memory budget is half the Blueprint allocation**

**Files:** `deploy/edge-ingest.service`, Blueprint §1.1
**Evidence:** Blueprint allocates P1 = 130 MB **and** P2 = 120 MB as separate processes. The implementation runs **both feeds in one process** with `MemoryMax=130M`.
**Impact:** With 7 symbols × 5 timeframes, two WS connections, an aiohttp session and REST candle buffers, 130 MB is likely insufficient → OOM-kill loop → `StartLimitBurst=5` → permanent failure.
**Fix:** Split into two services matching the Blueprint, or raise the budget to ≥250 M and measure.
**Verification:** 24 h soak with `VmRSS` (not peak) sampled every 5 s.

---

#### **P1-62 · `install.sh` never places the code on the path or creates `.env`**

**File:** `install.sh`
**Evidence:** Creates `/opt/edge` and a venv, installs packages, copies units — but never copies the repository, never `pip install -e .`, never creates `.env`. Units use `WorkingDirectory=/opt/edge` and `EnvironmentFile=/opt/edge/.env`.
**Impact:** `python -m edge.ingest.main` fails with `ModuleNotFoundError` unless the operator manually rsyncs; a missing `.env` makes systemd refuse to start the unit.
**Fix:** Add explicit deploy steps and a `.env` template with `0600` permissions.
**Verification:** Clean-VM install followed by `systemctl start edge-ingest` must succeed.

---

#### **P1-63 · The test suite validates conditions production cannot reach**

**Files:** `tests/test_sniper_v2.py`, `tests/test_remediation_p0_p1.py`
**Evidence:**
- `test_heartbeat_deduplication_and_10_of_10` **injects** an `A0:orchestrator` heartbeat that no process emits (P1-03).
- Gate tests construct `GateContext(spread_bps=10.0, depth_mult_05pct=10.0)` — values no production path can supply (P0-01, P1-32).
- Every bus interaction uses `AsyncMock` or the in-memory fallback; **no test runs two processes over real NATS**.
- No test exercises the dual-subscription path, the `_norm_sym` mismatch, or the absent depth publisher.
- `test_strategist_dead_edges_wiring_and_unified_targets` ends with the comment `# Publication occurs only if approved` and **asserts nothing about publication**.

**Impact:** 76 passing tests provide false assurance. The three most severe defects in the system are all invisible to the suite.
**Fix:** Add a process-level integration harness (real nats-server, real ingest against recorded fixtures, real veto/tracker/tg) and assert end-to-end signal emission and state transitions.
**Verification:** The harness must **fail** on the current code for P0-01, P0-02, P0-04.

---

### P2 — MEDIUM (condensed)

| ID | File · Symbol | Evidence | Mechanism / Impact | Fix |
|---|---|---|---|---|
| **P2-01** | `bus/nats_client.py::publish` | no timeout, no queue bound; `websockets.connect` has no `max_queue` | Slow NATS blocks ingest callbacks → unbounded WS buffer growth | `asyncio.wait_for` + bounded outgoing queue with drop-oldest counter; `max_queue=64` |
| **P2-02** | `common/logger.py::MemoryBreaker` | docstring says `sys.exit(42)`; code returns `False` | Doc/behaviour mismatch; no caller | Implement and wire (P1-47) |
| **P2-03** | `common/memory.py::setup_boot_limits` | never called; services only `gc.set_threshold` | `gc.freeze()`/`gc.disable()` doctrine unimplemented; `ObjectPool` unused | Wire at boot or delete the module and correct docs |
| **P2-04** | `config.py::_populate_dataclass` | no type coercion/validation of YAML scalars | A string `equity_inr` reaches `<= 0` comparison → `TypeError` at load | Coerce + validate types per field |
| **P2-05** | `features/indicators.py::bollinger_bandwidth` | returns raw bandwidth; docs claim `percentile(200) < 15` | S3's compression premise untestable | Return a percentile over a 200-bar history |
| **P2-06** | `risk/sizing.py` | quarter-Kelly (`0.25*f*`) vs README/docs-07 "Half-Kelly" | Operator misunderstanding of actual risk | Unify docs to quarter-Kelly |
| **P2-07** | `execution/cost_model.py::evaluate_futures_ev` | `impact_coefficient=0.01` bare constant; TP1-only EV; `expected_hold_h=8.0` hardcoded in caller vs `max_hold_h` 24–48 | Slippage uncalibrated; EV inconsistent with the 50/30/20 exit ladder | Calibrate impact vs realized fills; model the full ladder incl. BE frequency |
| **P2-08** | `store/ring.py::tail` | `self.buf[idx]` advanced indexing → **copy** | "Zero-copy" claim false; per-bar allocation | Return a view for the non-wrapping case; document the wrap copy |
| **P2-09** | `news/harvester.py` | `_seen_hashes.clear()` at 10 000 | Old headlines re-emitted as new adverse events | Use a bounded LRU / time-windowed set |
| **P2-10** | `veto/main.py::on_news_msg` | single global `_has_adverse_news` + `_macro_blackout_until` for all assets; any `structural_adverse` arms a macro blackout | One ETH headline blocks BTC; conflates news and macro | Per-asset state + separate macro calendar |
| **P2-11** | `features/sniper_edges.py::evaluate_i4_basis_reversion` | `basis_ann = basis_bps * 365/holding_days` | A perpetual has no expiry; annualizing mark−index as if it were a dated carry is conceptually invalid | Use basis as a z-scored dislocation, not an annualized yield |
| **P2-12** | `features/sniper_edges.py::evaluate_i3_liquidation_cascade` | `ci = (|ΔOI|/adv * 1000) * (wick/body) * (rv5/rv50)`; caller passes a **fractional** ΔOI and `adv=5e7` | `oi_ratio ≈ 4e-10` ⇒ `ci ≈ 0` always ⇒ I3 numerically dead; ×1000 is arbitrary | Pass ΔOI in **notional USD**, define CI dimensionlessly, calibrate the threshold |
| **P2-13** | `strategist/main.py` | `rv_5 = std(closes[-5:])/mean(...)`, `rv_50 = std(closes)/mean(...)` | Price-level dispersion, **not return volatility**; trending markets look "COMPRESSED" | Use EWMA variance of log returns |
| **P2-14** | `strategist/main.py` I10 | tick-to-tick returns labelled "1s"; no lag scan, no τ* | Not a lead-lag model; `can_confirm_entry` true whenever leader is flat | Implement bucketed cross-correlation or remove I10 |
| **P2-15** | `strategist/main.py` I11 | `minutes_to_funding=60` hardcoded | Funding-window bonus never applies; no shrinkage, no n≥30 | Wire `next_funding_timestamp`; implement pooled estimates |
| **P2-16** | `strategist/main.py` I9 | `elr_z=1.0` hardcoded | ELR never measured | Compute `OI_notional/ADV` and z-score it |
| **P2-17** | `tracker/state_machine.py` | `r_multiple=max(1.0, r)` at TP1, `max(2.2, r)` at TP2; `BE_HIT` reports `0.0` | Realized R misreported; BE+ε actually locks ≈ +0.4R on a 50/30/20 ladder | Report computed R; account partial exits |
| **P2-18** | `veto/gates.py::_build_decision` | `veto_hash = sha256(sig_id+action+reasons)[:16]` | Not a Merkle tree; excludes measured values/thresholds/penalties ⇒ different states can collide | Hash the full ordered gate vector incl. values and thresholds |
| **P2-19** | `veto/ledger.py`, `store/db.py` | synchronous `sqlite3` inside async handlers | Event-loop blocking under load | Use `aiosqlite` or a writer thread |
| **P2-20** | `tg/bot.py::cmd_calib` | `sqlite3.connect(self.config.db.path)` with **no** `data/edge.db` fallback (unlike `/status`, `/why`) | On dev/Windows reads/creates a different DB → always "not enough data" | Single resolved DB path shared by all commands |
| **P2-21** | `ingest/coindcx.py::process_trade` | `side = "buy" if trade_data.get("m") else "sell"` | Binance convention: `m=True` ⇒ buyer is maker ⇒ **sell** aggressor. Inverted | Correct the mapping; verify CoinDCX schema |
| **P2-22** | `ingest/coindcx.py` | `STALE_TIMEOUT_S=15.0` hardcoded; `cfg.coindcx.stale_timeout_s=60.0` never passed. `FUTURES_REST_URL` defined, never used | Config ignored; likely wrong candles host **[VERIFY]** | Wire config; use the correct public host |
| **P2-23** | `ingest/coindcx.py::run` | raw `websockets.connect("wss://stream.coindcx.com")` + `{"event":"join"}` | CoinDCX uses **socket.io** framing (`42[...]`) **[VERIFY]**; raw WS likely yields nothing — consistent with the elaborate 503 fallback | Use a socket.io client or the documented raw endpoint |
| **P2-24** | `deploy/nats-tunnel.service` | `StrictHostKeyChecking no` | MITM on the channel carrying killswitch and signal traffic | Pin the host key |
| **P2-25** | `bus/nats_client.py::connect` | `nats.connect` without `tls`/`nkey_seed`/creds despite `NatsConfig` fields | Bus is unauthenticated plaintext; anyone reaching 4222 can publish `Kill` or fake candidates | Enforce TLS + NKeys; bind to loopback |
| **P2-26** | `strategies/*` | `conf_raw` hardcoded 0.86/0.887/0.875/0.88; `SubScores` all constants; `notional_inr` 150000/184000/160000/140000 | Sub-scores displayed on the card as measurements are literals | Compute from geometry or remove from the card |
| **P2-27** | `schemas.py` + `tg/bot.py` + `tracker/main.py` | `hasattr(c.sub_scores,"to_dict")` — msgspec Struct has no `to_dict`; `isinstance(...,dict)` False | `sub_scores` column is **always `"{}"`** | `msgspec.to_builtins(c.sub_scores)` |
| **P2-28** | `schemas.py::Candidate` | `is_futures: bool = True` default; S2/S3/S4 never set it | Spot INR candidates would be labelled futures | Make it required, no default |
| **P2-29** | `strategist/main.py` | `conf_weighted = max(weighted, raw_conf if weighted==0 else weighted)` | When **all** edges are off, confidence falls back to the hardcoded 0.86 — fail-open | Return `None` when no edge is active |
| **P2-30** | `bus/orchestrator.py::publish_with_timeout` | passes `bytes` to `publish()` which msgspec-encodes | Double-encode `TypeError` (dead code today) | Fix or delete |
| **P2-31** | `tracker/main.py::on_positions_request` | handler returns bytes; core `subscribe` discards return; `AsyncNatsBus` has no `request()` | Positions RPC non-functional (masked by direct DB read) | Implement `request()` or remove |
| **P2-32** | `store/db.py` | `news_events` table never written; `/why` queries it | News diagnosis always empty | Persist news events |
| **P2-33** | `research/backtester.py` | `sharpe = mean/std*sqrt(52)` | Assumes 52 trades/yr; not deflated; not time-annualized | Use per-period returns with actual trade frequency; implement DSR |

### P3 — LOW

`Kill.action` accessed via `getattr` but absent from the schema (dead branch, 3 files) · `heartbeat_loop = _heartbeat_loop` unused alias · unused imports (`Kill`, `TrackerEvent` in `tg/bot.py`; `HAVE_PYARROW` in backtester) · `common/loop.py` duplicated inline in 8 mains · `SCHEMA_VERSION="2.0.0"` vs `__version__="1.0.0"` vs BUILD_ERRORS "frozen v1.0.0" · `dbhub.toml` leaks a local username path · docs use `file:///c:/Users/Arun/...` links · `rsi()` seed double-counts `gains[period-1]` · `_velocity_tracker` dict keys never evicted · `ParquetDailyWriter._buffers` keys never removed · no journald `SystemMaxUse` · zram installed but unconfigured · `docs/09` emergency command references non-existent `edge.bus.nats_bus.get_bus()` and a dict payload that fails `Kill` decoding.

---

## D. DATA PIPELINE INTEGRITY ASSESSMENT

| Check | Result | Evidence |
|---|---|---|
| Duplicate event suppression | ❌ None | P0-02, P0-03; 4× candidate amplification |
| Out-of-order handling | ❌ None | No `open_ts` monotonicity check |
| Missing-candle detection | ❌ None | P1-13 |
| Timestamp consistency | ❌ Broken | float32 corruption (P1-41); exchange vs local clock mixing (P1-37); `FeatureEvent.ts = now` not bar close |
| Clock skew gate (<1.5 s) | ❌ Absent | `ingest/clock.py` missing; `clock_skew_s` never populated |
| Stale-mask enforcement | ❌ Absent | `bar.stale` never read |
| Order-book sync | ❌ Absent | Book discarded (P0-01) |
| Sequence-gap handling | ⚠️ Partial | `pu` check exists; sets a 60 s stale flag nobody reads |
| Spot/futures separation | ❌ Broken | Price-magnitude heuristic (P1-21); venue hardcoded (P1-27); `is_futures` default True |
| Symbol normalization | ❌ Broken | P0-04 |
| Tick/step-size precision | ❌ Absent | No instrument specs anywhere; prices `round(...,2)` regardless of tick size |
| Decimal precision | ⚠️ | float32 for INR prices at 5.2 M gives ~0.5 INR resolution; acceptable for signals, unacceptable for fill accounting |
| Silent failure paths | ❌ Pervasive | `@fail_closed` + `except Exception: logger.debug` in ≥12 hot paths |
| Schema consistency | ⚠️ | `JournalAck.px` (P1-04), bytes-vs-Struct (P1-05), `to_dict` (P2-27) |
| Message loss | ❌ | Ephemeral core subs (P1-01); publish failures swallowed |

**Can the system generate a valid-looking but fundamentally incorrect signal?**
**Yes — unambiguously.** Once P0-01 is unblocked, a candidate would be produced from: duplicated bars, a halved lookback, a fabricated ATR, a fabricated order flow, a linear-rescaled "z-score", a hardcoded strategy confidence, an uncalibrated heuristic used as `p_win`, and a notional inflated 1.2–2.18× beyond the declared risk — then rendered in the wrong currency. Every field on the card would look authoritative.

---

## E. FOUR-STRATEGY AUDIT

| | S1 Basis-Snap | S2 Sweep-Fail | S3 Coil-Release | S4 Posn-Fade |
|---|---|---|---|---|
| **Economic rationale** | Plausible: INR rail friction / local demand cycles are slow (hours–days), matching manual horizon | Plausible but well-trodden; the manual retest variant is a reasonable adaptation | Plausible: vol clustering is one of the most robust crypto stylized facts | Plausible: crowded leverage unwinds |
| **Implemented as documented?** | ~40% | ~50% | ~35% | ~45% |
| **Can fire under current wiring?** | Only for Binance-normed pairs | **Never** (P0-02) | **Never** (P0-02) | Only for Binance-normed pairs |
| **Long/short symmetry** | Both | **Long only** | **Long only** | Both (but long gate inverted, P1-22) |
| **Entry** | z ≤ −2 vs synthetic history; no depth/session/USDT-stress filters | Immediate on displacement close; **no retest logic**; "FVG" is `close − prior_high`, not a 3-candle imbalance | Any 20-bar breakout with body>1.2 ATR & RVOL>1.8; **no compression filter** | funding_z≥2 & ΔOI≥5% & flawed sweep flag |
| **SL** | mid − 1.5 ATR (computed from `mid`, not entry) | wick − 0.25 ATR, then **raised** to entry×0.982 (can sit inside the wick) | tighter of coil edge / 1.2 ATR | 1.5 ATR (docs say 2.0) |
| **TP** | Fixed 1.5R/3R — **premium-based exits absent** | 1.5R/3R | 1.5R/3R (docs: coil-height multiples) | 1.5R/3R |
| **Time stop** | `max_hold_h` carried, **never enforced** | same | same | same |
| **Regime suitability** | Requires 4H trend but receives 1H (P1-17) | `!= TREND_DOWN` only; no EMA200 filter | Requires CHOP from an unstable source | No divergence check |
| **Data dependencies met?** | Premium history is 15m/1h mixed & duplicated | 15m OHLCV duplicated | 1h OHLCV duplicated; percentiles absent | Funding/OI unresolvable for CoinDCX |
| **False-positive risk** | **High** during warm-up (synthetic MAD) | N/A (dead) | **High** — generic breakout | **High** — ΔOI window fallback |
| **Overfitting exposure** | Thresholds are Blueprint priors, never re-estimated; no sensitivity analysis anywhere | — | — | — |
| **Genuine edge?** | **Unproven.** The only venue-specific hypothesis, but the fair-value construction is broken and no IC test exists | **Unproven and untestable as coded** | **Unproven**; the compression premise is not implemented | **Unproven**; funding z is not a z-score |

**Correlation:** All four share the same bar source, the same ATR/SL/TP template, the same regime object, and (for S1/S4) the same 1h close trigger. The Blueprint's orthogonality requirement (pairwise Spearman of entry timestamps < 0.35) is **not implemented and not measurable** — no signals are persisted with entry timestamps in a research-grade store. **Assume high correlation until measured.**

---

## F. FOURTEEN QUANT EDGE AUDIT

### F.1 Weight integrity
Weights sum to exactly **1.00** ✅ (verified arithmetically). This is the only part of the scoring engine that is correct.

### F.2 Per-edge reality check

| Edge | w | Documented input | Actual input | Typical activation | Verdict |
|---|---|---|---|---|---|
| I1 Funding fade | .15 | 30d robust funding z + price stall vs ATR | `FR*10000/1.5`; ATR = `close*0.015` | **0** (funding unresolvable) | Fake z, dead |
| I2 OI quadrant | .10 | ΔOI, ΔP quadrant persistence | ΔOI = 0 for CoinDCX ⇒ degenerates to `sign(ΔP)` | **1** for any up-bar long | Fail-open on missing OI |
| I3 Cascade | .08 | CI from ΔOI notional/ADV | fractional ΔOI, ADV=5e7, `price_reclaimed_vwap=True` hardcoded | **1** always (CI≈0) | Numerically dead → free points |
| I4 Basis reversion | .07 | mark/index z | `basis_bps/5.0`; mark absent for CoinDCX | **0** | Dead |
| I5 Fiat premium | .05 | USDT/INR premium z | `basis_z` reused as premium z; FX hardcoded 90 | **1** | Wrong variable, free points |
| I6 Sweep | .10 | pierce + absorption + CVD | real bars (duplicated), fabricated ATR; **no CVD** | occasional 1 | Partially real |
| I7 Order flow | .10 | CVD, taker ratio, microprice | **all fabricated constants** | **0** always | Fabricated |
| I8 Vol regime | .06 | EWMA RV of returns | `std(closes)/mean(closes)` | **1** | Wrong quantity |
| I9 Fragility | .05 | z(ELR)·z(ΔOI)·z(FR) | `elr_z=1.0` hardcoded | **1** | Free points |
| I10 Lead-lag | .06 | 1s cross-correlation, τ* | tick-to-tick returns | **1** | Not a lead-lag model |
| I11 Seasonality | .04 | pooled hour×weekday edge | `minutes_to_funding=60` hardcoded | **1** (~19h/day) | Free points |
| I12 Calibrated C | .05 | Bayesian posterior | fixed prior 15W/10L, 5 constant inputs | **1** | Free points |
| I13 Payoff | .05 | R:R ≥ 1.8 | targets built from the same SL ⇒ always valid | **1** | Tautological |
| I14 Carry/ADL | .04 | ADL band + carry tilt | `adl_top_band=False`; test `!= "OPPOSE"` (never returned) | **1** | Dead condition |

### F.3 Quantified consequence

**Structurally always-on weight:** I3(.08) + I5(.05) + I8(.06) + I9(.05) + I10(.06) + I11(.04) + I12(.05) + I13(.05) + I14(.04) = **0.48**.
**Genuinely discriminative weight:** I1(.15) + I2(.10) + I4(.07) + I6(.10) + I7(.10) = 0.52, of which I1, I4, I7 are dead ⇒ **effective discriminative weight ≈ 0.20** (I2 sign-of-price + I6 sweep).

Typical CoinDCX long: `S_edge ≈ 0.48 + 0.10 = 0.58`; with a sweep, `0.68`. Both **< 0.75** ⇒ `LOW_SCORE_REJECT` even with zero penalties. This is an independent, arithmetic proof of inertness that does not depend on P0-01.

### F.4 Is the score a probability?

**No.** It is a weighted count of boolean conditions, ~half of which are constants, computed from partly fabricated inputs, with no normalization against outcomes, no independence adjustment, and no calibration. I1/I2/I4 are explicitly recognized as correlated (the `evaluate_crowding_cluster` cap of 1.25 is a good instinct) but **the cluster is still summed in the weighted score** — orthogonalization is applied only to the *size boost*, not to the *score*. I8/I9/I11/I12/I13/I14 are largely deterministic functions of the same price series.

**A score of 0.85 in this system does not mean an 85% win probability. It does not mean any probability at all.**

---

## G. VETO ENGINE AUDIT

### G.1 Gate-by-gate status

| Gate | Implemented | Live inputs? | Hard/Soft | Verdict |
|---|---|---|---|---|
| Sanity (price/geometry/risk) | ✅ | ✅ | Hard | Correct |
| Fail-closed missing data | ✅ | ✅ (always missing) | Hard | Correct but permanently triggered |
| G01 funding against | ✅ | Binance only | Soft→hard at 45% | Threshold assumes 8h |
| G02 funding flip | ✅ | ❌ never set | Soft .25 | Dead |
| G03 EV hurdle | ✅ | heuristic `p` | Hard at 0 | Mathematically unsound input |
| G04 OI collapse | ✅ | Binance only | Soft→hard | z computed from ≤2h of OI |
| G05 OI squeeze | ✅ | `is_counter_trend` never set | Soft→hard | Half-dead |
| G06 cascade | ✅ | CI≈0 always | Soft→hard | Dead (P2-12) |
| G07 liq geometry | ✅ | `leverage` always 1.0 | Hard <6× | **Inert** — mult ≈ 66 always |
| G08 leverage/margin | ✅ | `leverage` 1.0, margin 0.10 | Soft→hard | **Inert** |
| G09 basis dislocation | ✅ | fake z | Soft→hard | Unsound |
| G10 mark-index | ✅ | Binance only | Soft | OK-ish |
| G11 spread/depth | ✅ | **never available** | Hard | Permanent veto |
| G12 ADV | ✅ | fabricated ₹5 cr | Soft→hard | Meaningless |
| G13 friction vs edge | ✅ | friction = hurdle | Soft | Circular |
| G14 dead zone | ✅ | ✅ | **Soft .20** | Should be hard |
| G15 news/macro | ✅ | **disabled by config** | Soft .35/.80 | Off |
| G16 ADL | ✅ | never set | Soft .25 | Dead |
| G17 cluster risk | ✅ | never set (0.005) | Soft→hard | Dead |
| G18 loss limits | ✅ | `loss_limit_breached` never set | Hard | **Dead** |
| G19 staleness/heartbeat | ✅ | partial | Hard | Misses never-reported agents |
| G20 opposite position | ✅ | never set | **Soft .50** | Dead + should be hard |
| S1–S6 degraders | ✅ | never set | Soft | **All dead** |

### G.2 Unsafe bypass paths (concrete)

1. **Dead-zone trade:** `conf_raw=0.96`, `is_dead_zone=True` → `0.96 − 0.20 = 0.76` → `FIRE_T3` at 01:00 IST.
2. **Opposite-position trade:** `conf_raw=0.98`, `opposite_position_exists=True` → `0.98 − 0.50 = 0.48` → vetoed here, but at `conf_raw=1.0` → `0.50` still vetoed. Lower risk than (1), but the gate should be hard by design.
3. **News-disabled trade:** any adverse structural event → penalty 0.0 → unaffected.
4. **Loss-limit trade:** −20% month → `loss_limit_breached=False` → unaffected.
5. **Default-context trade:** any caller constructing `GateContext()` → full pass.
6. **Size bypass:** every `FIRE_T2/T3` ships at 100% notional (P0-11).
7. **Risk-cap bypass:** post-sizing boost (P0-10).

### G.3 Additive-penalty model critique

`final = conf_raw − Σ penalties` is not bounded, not probabilistic, and **not comparable across candidates** with different numbers of active gates. A candidate that trips five 0.05 penalties and one that trips one 0.25 penalty score identically despite very different risk profiles. The Blueprint's multiplicative form `C_final = C_cal · Π(1 − p_i)` (implemented in the unused `CompositeScorer.compute_final`) is better behaved. The code abandoned it without justification.

---

## H. SOFTWARE RELIABILITY AUDIT

| Dimension | Assessment |
|---|---|
| **Asyncio** | Single loop per service ✅. Blocking `sqlite3` in async handlers ❌. `asyncio.create_task` without lifetime tracking in `watchdog.record_heartbeat` and `nats_client.publish` (in-memory path) ❌. No `TaskGroup`/cancellation propagation. |
| **Thread safety** | No threads; all state is loop-local ✅. But **cross-process** state is uncoordinated (two `signals` writers, P1-39). |
| **SQLite** | WAL ✅; per-connection PRAGMAs missing ❌ (P1-40); no pooling; no retention; sync writes in async paths. |
| **NATS** | Fail-open ❌ (P0-05); no server ❌ (P0-06); no durability ❌ (P1-01); no auth ❌ (P2-25); stream capture inverted ❌ (P1-06). |
| **Memory** | Peak-vs-current RSS ❌ (P1-07); breaker unwired ❌ (P1-47); GC policy unwired ❌ (P2-03); O(n²) feature loop ❌ (P1-16); unbounded `_oi_history` list sliced to 300 each event (O(n) churn). |
| **CPU** | Full-ring recomputation per bar ×2 duplication; `np.median` in a Python comprehension. |
| **Logging** | JSON formatter ✅; but `structlog` used unconfigured in 5 modules ⇒ mixed formats; critical failures logged at **DEBUG** (P1-04, P1-05) ❌. |
| **Exception propagation** | `@fail_closed` + broad `except Exception` in ≥12 hot paths ⇒ systematic failures indistinguishable from noise ❌. |
| **Startup ordering** | B services independent of the tunnel ❌ (P1-60); no readiness probes. |
| **systemd** | `Restart=always` ✅; `StartLimitBurst=5/300s` ⇒ permanent failure after a crash loop with no alert ❌; `MemoryDenyWriteExecute`, `ProtectHome` from the Blueprint template absent. |
| **Graceful shutdown** | TG has a 3 s bounded shutdown ✅ (best-engineered part of the codebase). Tracker/strategist have signal handlers ✅. `bus.close()` → `drain()` with **no timeout** ❌. ccxt sessions never closed ❌. |
| **Process recovery** | Kill state not persisted ❌ (P1-48); tracker resurrects closed positions ❌ (P1-04); `initial_sl` reset ❌ (P1-35). |
| **Watchdog** | Wrong RSS metric, ineffective ceiling, one-shot latch, no killswitch subscription, fabricated telemetry ❌. |

**Can all services run simultaneously without deadlock/duplication/exhaustion?**
**No.** As deployed they cannot run at all (P0-06, P0-07). If those are fixed, they run but process every event 2–4× (P0-02), contend on SQLite without busy timeouts (P1-40), and race on `signals` (P1-39).

---

## I. CRITICAL SECURITY FINDINGS

| ID | Severity | Finding | Impact |
|---|---|---|---|
| SEC-01 | **P1** | NATS has **no TLS, no NKeys, no user/password** despite `NatsConfig` fields and Blueprint "TLS, NKeys" | Anyone reaching 4222 can publish `edge.cmd.killswitch` (halt) or forge `edge.signal.candidate` (induce trades) |
| SEC-02 | **P1** | Telegram group-chat authorization bypass (P1-55) | Any group member can `/liquidate`, `/size`, `/fill` |
| SEC-03 | **P2** | `StrictHostKeyChecking no` on the trading-command tunnel | MITM injection of signals/kills |
| SEC-04 | **P2** | Env-var name mismatch (P1-08) pushes operators to put the bot token in `config/edge.yaml` | Token committed to git (`.gitignore` covers `.env`, not the YAML) |
| SEC-05 | **P2** | `dbhub.toml` exposes `execute_sql` (readonly) and a local user path | Info disclosure; SQL surface if the MCP host is shared |
| SEC-06 | **P3** | No audit of *who* issued `/pause`, `/liquidate`, `/size` | No accountability trail |
| SEC-07 | **Positive** | `LiveExecutionEngine.execute_order` raises `NotImplementedError` — **Axiom A1 (no keys, no auto-execution) is genuinely upheld** | ✅ This is the single most important safety property and it is correctly implemented |

---

## J. CONFIRMED vs SUSPECTED

**Confirmed by static reasoning (no execution needed):** P0-01, P0-02, P0-03, P0-04, P0-05, P0-06, P0-07, P0-08, P0-09, P0-10, P0-11, P0-12, P0-13, P0-14, P0-15, P0-16, P0-17, P0-18; all P1 except P1-38 and P2-22/P2-23.

**Suspected — requires live verification [VERIFY]:**
- Binance `/public/stream` and `/market/stream` base paths (P1-09 context). Binance did introduce segmented futures WS endpoints; the split used here (depth on `/public`, kline/markPrice/forceOrder on `/market`) is *plausible*. **The `!forceOrder@arr` duplication is confirmed regardless.**
- CoinDCX socket.io framing and the candles host (P2-22, P2-23).
- ccxt unified symbol format for CoinDCX futures (P1-38).
- Per-symbol funding intervals (P1-12).

**Cannot be determined from the artifact:** actual latency, actual RSS, actual message rates, actual win rate, actual slippage, actual CoinDCX depth. **None of these are claimed anywhere in this report.**

---

## K. DOCUMENTATION vs IMPLEMENTATION DISCREPANCIES

Beyond the §B.4 matrix:

1. `docs/02_Agents_Guide.md` lists module paths `edge/feeders/binance.py`, `edge/risk/governor.py` — **neither exists**. It also maps A5=Trade Tracker and A8=Risk Governor, while the code maps A8=Tracker and A5=Execution. `bus/orchestrator.py` uses a **third** mapping (A2=Alpha Researcher, A5=Cost Modeler). Three incompatible agent numbering schemes across docs, orchestrator and watchdog.
2. `docs/01_Architecture.md` places the Veto Engine on **VPS-A**; Blueprint and `deploy/` place it on **VPS-B**.
3. `docs/01` subject table uses `v2.ticks.*` (plural) and `edge.candidates` / `edge.signals`; code uses `v2.tick.*`, `edge.signal.candidate`, `edge.veto.decision`.
4. `docs/03` gives S1 horizon 15m–2h; Blueprint says 6–48h; code sets `MAX_HOLD_H=36`.
5. `docs/03` S4 triggers on `FR_ann > 35%`; code triggers on `funding_z ≥ 2.0` (a different, non-comparable quantity).
6. `docs/05` claims a `0.85/0.78/0.75` ladder; `config/edge.yaml` sets `0.85/0.80/0.75`; `schemas.VetoAction` contains **both** `FIRE_T1/T2/T3` and `FIRE_FULL/FIRE_HALF` — two competing enums, only one used.
7. `docs/07` states Half-Kelly; code is Quarter-Kelly.
8. `docs/07` states "2 consecutive losses → 30 min cooldown"; code uses 3 losses → 0.5× size (and 8 → halt), with **no cooldown timer anywhere**.
9. `docs/09` emergency command is unrunnable (wrong module, wrong function, wrong payload type).
10. `BUILD_LOG.md` claims `docs/runbook.md` and `docs/data-dictionary.md` were created — **absent**.
11. `README.md` claims 76/76 tests passing. **Not verified here; no tests were run.** Given P1-63, passing tests would not indicate correctness.
12. `RESEARCH_AND_OPTIMIZATION_REPORT.md` §4.6 explicitly forbids "backtest without funding, mark-price liquidation, and tiered MM". The shipped backtester has **none of the three**.

---

## L. PRELIMINARY SEVERITY MATRIX

| Severity | Count | IDs |
|---|---|---|
| **P0** | 18 | P0-01 … P0-18 |
| **P1** | 63 | P1-01 … P1-63 |
| **P2** | 33 | P2-01 … P2-33 |
| **P3** | ~14 | grouped |

**Blocking-for-any-operation:** P0-05, P0-06, P0-07, P1-60, P1-62
**Blocking-for-any-signal:** P0-01, P0-02, P0-03, P0-04
**Blocking-for-capital-safety:** P0-08, P0-09, P0-10, P0-11, P0-15, P0-18
**Blocking-for-statistical-claims:** P0-12, P0-13, P0-16, P0-17, P1-42

---

# SECOND-STAGE AUDIT — QUANTITATIVE VALIDATION & FINANCIAL RISK

## PHASE 8 — MATHEMATICAL FORMULA AUDIT

For each: correct definition → implementation → discrepancy → numeric example → consequence.

---

### 8.1 Basis / premium

**Correct:** for two venues quoting the *same* instrument in the *same* currency, `basis_bps = (P_A − P_B)/P_B × 10⁴`. For cross-currency, `premium = P_INR/(P_USDT × FX_USDTINR) − 1`, and the premium must be z-scored against its own rolling distribution.

**Implementation:** `s1_basis.evaluate` chooses the formula by `mid > binance_mid*5.0` (P1-21). `sniper_edges.evaluate_i4_basis_reversion` computes `basis_bps` correctly but then `basis_ann = basis_bps × 365/holding_days`.

**Numeric example:** mark = 95,200, index = 95,000 ⇒ basis = 21.05 bps. With `holding_days=1`, `basis_ann = 7,684 bps = 76.8%`. A perpetual's 21 bp mark-index deviation is **not** a 76.8% annualized yield — there is no maturity at which it converges by contract. Meanwhile `ccxt_client.get_futures_state` returns `21.05 × 36.5 = 768 bps = 7.68%` for the same input.

**Consequence:** two inconsistent annualizations (P1-57), both conceptually invalid (P2-11). Any G09 threshold on `basis_ann_z` is meaningless.

**Fix:** treat basis as a dimensionless dislocation z-score; if a carry interpretation is wanted, use the **funding rate**, which *is* an actual cash flow.

---

### 8.2 Funding z-score

**Correct:** `z_t = (FR_t − median(FR_{t−30d})) / (1.4826 × MAD(FR_{t−30d}))`, winsorized ±4, per instrument.

**Implementation:** `funding_z = funding_rate × 10000 / 1.5`.

**Numeric example:** FR = 0.0001 ⇒ "z" = 0.667. To reach the S4 trigger z = 2.0 requires FR = 0.0003 (3 bps/8h). For BTC that is ≈ 32.9% APR — a genuine extreme. For a small-cap alt whose median FR is 0.0005 with MAD 0.0002, FR = 0.0003 is **below its median** (true z ≈ −1.35) yet the code reports +2.0 and fires a **short fade against a below-normal funding reading**.

**Consequence:** the strategy fades the wrong side on high-funding assets and never fires on low-funding assets. `robust_zscore` is implemented and unused here.

**Fix:** rolling 30d robust z per instrument; require ≥ 90 observations.

---

### 8.3 Annualized funding

**Correct:** `FR_ann = FR_interval × (24 / interval_hours) × 365`.

**Implementation:** `FR × 3 × 365` in three places, assuming 8h universally.

**Numeric example:** FR = 0.0002 on a 4h-interval symbol: true `FR_ann = 0.0002 × 6 × 365 = 43.8%`; code reports `21.9%`. G01's "against you" threshold is 25% → the code **passes** a trade whose true adverse carry is 43.8%, i.e. in the code's own 0.20–1.00 penalty band.

**Consequence:** systematic under-charging of carry on 4h symbols; EV overstated; G01 under-triggering. **[VERIFY per-symbol intervals]**

---

### 8.4 OI/price quadrants

**Correct:** quadrant from `sign(ΔP)` and `sign(ΔOI)` over a *defined* window, with persistence.

**Implementation:** `classify_i2_oi_quadrant` uses `>= 0` for both, so **ΔOI = 0 is classified as rising**. With OI unresolvable (P0-04), every up-bar becomes `Q1_NEW_LONGS`.

**Numeric example:** ΔP = +0.4%, ΔOI = 0 (missing) ⇒ Q1, `confidence_mult = 1.15`, `e_i2 = 1.0` for a long. The system awards 0.10 of score and a 15% size boost for **absent data**.

**Consequence:** fail-open on missing OI; the quadrant "state machine" has no state (persistence is a caller-supplied constant `2`).

**Fix:** return `UNKNOWN` and score 0 when either delta is unavailable; track actual persistence across bars.

---

### 8.5 Cascade intensity

**Correct (dimensionless):** `CI = (|ΔOI_notional| / ADV_notional) × (wick/body) × (RV_short/RV_long)` — all ratios must be unit-free.

**Implementation:** `ci = (|delta_oi_neg|/adv × 1000) × (wick/body) × (rv5/rv50)`, with the caller passing `delta_oi` as a **fraction** and `adv = 50,000,000`.

**Numeric example:** ΔOI = −2% ⇒ `delta_oi_neg = −0.02`; `oi_ratio = 0.02/5e7 = 4e-10`; `× 1000 = 4e-7`; wick/body = 10; rv ratio = 3 ⇒ **CI = 1.2e-5**. Threshold is 3.0.

**Consequence:** I3 and G06 can never trigger. The `×1000` is an unjustified fudge factor that does not repair the unit error. `e_i3 = 1.0` always (free 0.08).

---

### 8.6 Sweep velocity

**Implementation:** `score = 0.4·(pierce/ATR) + 0.3·min(1, vol_mult/3) + 0.3`. Max = `0.4×0.35 + 0.3 + 0.3 = 0.74`. The `+0.3` constant means **every** detected sweep scores ≥ 0.30 regardless of quality. The documented "reclaim_speed in bars⁻¹" term is replaced by a constant. ATR is fabricated (P1-24).

**Consequence:** the score cannot discriminate a 0.05 ATR pierce from a 0.35 ATR pierce by more than 0.12 — a nearly flat function.

---

### 8.7 CVD imbalance

**Correct:** `CVD_t = Σ sign(aggressor) × volume`, accumulated; divergence = price extreme without CVD extreme.

**Implementation:** `cvd = buy_vol − sell_vol` with `buy_vol = V×0.52`, `sell_vol = V×0.48` ⇒ `cvd = 0.04V` — a **scaled volume**, not a cumulative delta, from fabricated sides.

**Consequence:** I7 is not measuring order flow (P0-17). No cumulative state exists.

---

### 8.8 Microprice

**Formula:** `(bid×ask_qty + ask×bid_qty)/(bid_qty+ask_qty)` — **mathematically correct** ✅.
**Inputs:** `bid_qty = ask_qty = 10.0` ⇒ microprice ≡ mid ⇒ offset ≡ 0. Correct formula, fabricated inputs.

---

### 8.9 Structural fragility

**Implementation:** `FRAG = elr_z × Δoi_z × fr_ann_z`, guarded to require all three > 0 (a genuine improvement over the report's naive product, which could produce positive fragility from two negatives ✅).
**But:** `elr_z = 1.0` hardcoded; `fr_ann_z = fr_ann/0.10` is a rescaling, not a z; `Δoi_z = max(0, ΔOI×10)` likewise.

**Numeric example:** ΔOI = 1%, FR_ann = 10.95% ⇒ FRAG = 1.0 × 0.1 × 1.095 = 0.11 ⇒ scaler 1.0. To exceed 1.5 requires ΔOI ≥ 13.7% in one window — essentially never.

**Consequence:** the fragility governor is inert; `e_i9 = 1.0` always.

---

### 8.10 Volatility regime

**Correct:** EWMA variance of log returns, `λ=0.94` on 15m; `RV_5/RV_50` ratio.
**Implementation:** `std(closes)/mean(closes)` — **price-level dispersion**.

**Numeric example:** a smooth uptrend from 90,000 to 100,000 over 200 bars with tiny per-bar noise: `std/mean ≈ 0.03` over 200 bars, `≈ 0.002` over 5 ⇒ ratio 0.067 ⇒ **"COMPRESSED"**. Realized return volatility could be 4%/day. The system labels a strongly trending, high-vol market as compressed and arms breakout entries at full size.

**Consequence:** I8 inverted in trending markets; `vol_scaler` clips to 1.2 (feeding P0-10).

---

### 8.11 Lead-lag

**Correct:** quantize to 1 s buckets, compute `corr(r_leader[t], r_follower[t+τ])` for τ ∈ [−5, +5] over a rolling day, pick τ*, require stability.
**Implementation:** compares the last two cached prices of each venue, labelled "1s returns". No bucketing, no lag scan, no correlation.
**Consequence:** not a lead-lag model (P2-14). `can_confirm_entry` is True whenever the leader is flat, which is most ticks.

---

### 8.12 Expected Value

**Correct (for a 50/30/20 ladder with BE):**
`EV = p₁·(0.5·1.5R) + p₂·(0.3·3R) + p₃·(0.2·E[runner]) + p_BE·(0.5·1.5R + 0.5·ε) − p_SL·1R − costs − carry`
with the path probabilities estimated from the actual intrabar process.

**Implementation:** `EV_bps = p·target_bps − (1−p)·stop_bps − (2·fee + spread + slippage + carry)` using **TP1 only** and full position.

**Numeric example:** entry 95,000, SL 94,000 (105 bps risk... actually 105.3 bps), TP1 96,500 (157.9 bps). p = 0.82 (heuristic). `gross = 0.82×157.9 − 0.18×105.3 = 129.5 − 19.0 = 110.5 bps`. Fees 10, spread 2, slippage 1.4, carry 1 ⇒ `EV_net = 96.1 bps` ⇒ approved.
But the real ladder books only 50% at TP1; the remaining 50% has a large BE probability. If, say, 40% of TP1-touching trades later hit BE, the true gross is materially lower. And `p = 0.82` is invented.

**Consequence:** EV is simultaneously **overstated** (fabricated p, full-position TP1) and **misstated** (carry sign for shorts, P1-26). The 15 bps hurdle is trivially cleared by an invalid number.

---

### 8.13 Kelly position sizing

**Correct:** `f* = (p·b_net − q)/b_net` with `b_net = b(1−t)`; shrink; cap.
**Implementation:** formula ✅ correct. Inputs: `p` = heuristic (P0-13), `b = 1.6` hardcoded, `q = 1−p`.

**Numeric example (from the test):** p = 0.65, b = 1.6, t = 0.312 ⇒ `b_net = 1.1008`; `f* = (0.7155 − 0.35)/1.1008 = 0.3321`; quarter = 0.0830; clamped to 0.02 then to 0.01. **The Kelly computation is irrelevant** — the 1% default binds for any p ≳ 0.40. The Blueprint correctly notes "Kelly binds almost never"; but then its only remaining job — **veto when f* ≤ 0** — requires a *real* p. With p ≈ 0.82 always, `f*` is always positive ⇒ **the Kelly veto never fires**.

**Consequence:** Kelly contributes nothing except false rigour.

---

### 8.14 Stop-loss distance & liquidation distance

**SL distance:** `d_sl = |entry − sl|/entry` ✅. But S1 computes SL from `mid` while entry is `mid×0.9985` ⇒ a small systematic inconsistency; and S2's cap **raises** the stop toward entry, shrinking `d_sl` and inflating notional (`N = risk/d_sl`).

**Liquidation (isolated, long):** correct approximation `adverse_move_to_liq ≈ 1/L − mm` (ignoring fees and the liquidation buffer).
**Implementation:** `(entry/L)/d_sl` ⇒ implicitly `1/L`, **omitting maintenance margin**.

**Numeric example:** L = 20, mm = 0.004, d_sl = 1.05%. Code: `1/20 = 5%` ⇒ mult = 4.76 ⇒ G07 hard veto ✅ (the test asserts this). Correct: `5% − 0.4% = 4.6%` ⇒ mult = 4.38. At L = 50, mm = 0.004: code 2.0%, true 1.6% — a **25% overstatement of safety**. Since `candidate.leverage` is always 1.0 in production, the gate is inert anyway (P1-29 context).

**Additional:** cross vs isolated is not distinguished; tiered maintenance margin is not modelled; the liquidation *fee* is ignored.

---

### 8.15 Risk-adjusted reward

`construct_i13_targets` returns `rr = tp2_r` (a **parameter**, not a measurement) and `valid = rr >= 1.8`. With the unified `tp2_r = 3.0` this is always True ⇒ `e_i13 = 1.0` always. The documented "minimum p = (1 + cost/R)/(R + 1)" check is **not implemented**.

---

## PHASE 9 — PROBABILISTIC SCORING & CALIBRATION AUDIT

### 9.1 Findings

| Question | Answer |
|---|---|
| Empirical justification for weights? | **None.** No fitting, no ablation, no IC study in the repo. |
| Consistent normalization? | **No.** Binary activations; several inputs are constants. |
| Directionally meaningful? | Partially — I2/I6 only; I5/I8/I9/I10/I11/I12/I13/I14 are direction-agnostic constants. |
| Independent evidence? | **No.** I1/I2/I4 acknowledged as a cluster but still summed; I8/I9/I12 derive from the same price series. |
| Probability or ranking? | **Ranking at best**, and a heavily degenerate one. |
| Genuine OOS calibration? | **None.** `CompositeScorer` unused; knots are hand-picked priors; `np.interp` ≠ isotonic regression. |
| Bayesian terminology correct? | **No.** A Beta(2,2) prior updated with a **fixed fictional 15W/10L** is not a posterior over this strategy's performance. |
| Threshold justification? | **None.** 0.75/0.78/0.85 are Blueprint priors; the Blueprint itself says they are provisional until calibrated — and calibration never happened. |

### 9.2 Metrics present vs required

| Metric | In code? |
|---|---|
| ECE | Function exists (`calculate_ece`), **never called on real data** |
| Brier score | ❌ |
| Log loss | ❌ |
| Reliability diagram | ❌ |
| Precision / Recall | ❌ |
| ROC-AUC / PR-AUC | ❌ |
| Regime-conditional calibration | ❌ |
| Calibration drift monitor | ❌ (`calibration_drift_pct` never set) |

### 9.3 Recommended calibration framework (concrete)

**Label definition (must be frozen before fitting):**
`y = 1` if TP1 is touched **before** SL within `max_hold_h`, evaluated on the execution venue's own trade/quote stream with a conservative intrabar rule (if both touched in the same bar, `y = 0`). Record `y`, `entry_ts`, `exit_ts`, `regime_bucket`, `instrument`, `realized_R`, `costs_bps`.

**Data collection:** every candidate — including vetoed ones — must be persisted with its full feature vector and the eventual outcome. This is the *only* way to audit the veto layer (Blueprint §3.7). Currently `veto_log` stores reasons but **no features and no outcomes**.

**Fitting:**
1. Chronological split: train ≤ T₁, validation (T₁, T₂], test > T₂. No shuffling.
2. Purged K-fold with embargo = `max_hold_h` (36–48 h ⇒ 2-day embargo minimum).
3. Fit **isotonic regression** (`sklearn.isotonic.IsotonicRegression(out_of_bounds="clip")`) on OOS predictions only; refit monthly on an expanding window.
4. Report ECE (10 and 20 bins), Brier, log loss, and a reliability curve **per regime bucket**.
5. Minimum sample: **≥ 200 labelled outcomes per bucket** before the calibration is trusted; below that, use the shrunk prior and force `WATCHLIST`.
6. Drift: rolling 50-trade ECE; if ECE > 0.05 or the reliability curve loses monotonicity, auto-downgrade to the lowest tier and alert.

**Acceptance:** ECE ≤ 0.05 on the untouched test fold; reliability curve monotone; Brier skill score > 0 vs the base-rate predictor; calibration stable across ≥ 3 regime buckets.

**Until then:** the string "(Calibrated Isotonic)" must be removed from every card, and `FIRE_*` must be disabled.

---

## PHASE 10 — BACKTESTING & STATISTICAL VALIDATION

### 10.1 Current capability: **none**

`BacktestEngine.evaluate_trades` is a **P&L accounting function over pre-resolved trades**, not a backtester. There is no data loader, no bar iterator, no signal generator, no intrabar resolution.

| Bias / requirement | Handled? |
|---|---|
| Look-ahead | ❌ (and live has look-ahead via P0-03) |
| Survivorship | ❌ (fixed 7-symbol list, no delisting history) |
| Selection / data snooping | ❌ (no grid logging) |
| Overfitting controls | ❌ |
| Parameter optimization bias | ❌ |
| Overlapping trades | ❌ (sequential compounding assumed) |
| Intrabar execution | ❌ |
| Slippage | ⚠️ fixed `0.001 + 0.1·vol` on entry only |
| Fees | ⚠️ flat 1.5% round trip (3× of 0.5% **spot** cost applied to futures) |
| Funding payments | ❌ |
| Partial fills | ❌ |
| Stop gaps | ❌ |
| Market impact | ❌ in backtest |
| Latency | ❌ (`human_delay_s` unused) |
| Exchange outages | ❌ |

**Additional fatal flaw:** `equity *= (1 + post_tax_pnl_pct)` compounds the **full notional return**, not the risk-fraction return. Drawdown, Sharpe and the acceptance gate are computed on a curve that bears no relation to the live sizing rule.

### 10.2 Data required (none of it is currently collected — P1-42)

| Dataset | Granularity | Span | Purpose |
|---|---|---|---|
| Binance USDⓈ-M klines | 1m/5m/15m/1h/4h | ≥ 3 years | features, regime |
| Binance funding history + `fundingInfo` | per settlement + interval changes | ≥ 3 years | carry, z-scores |
| Binance OI history (`openInterestHist`) | 5m/15m | ≥ 1 year | I2/I9 |
| Binance `aggTrade` (aggressor side) | tick | ≥ 6 months | CVD, I6/I7 |
| Binance L2 snapshots + diffs | ≥ 1 Hz snapshots | ≥ 3 months | spread/depth/impact calibration |
| Binance `forceOrder` | event | ≥ 1 year | I3 |
| **CoinDCX execution-venue** candles | 1m | max available | signal source |
| **CoinDCX** trade stream + L2 snapshots | tick / ≥ 1 Hz | ≥ 3 months | **real spread, depth, slippage — the binding constraint** |
| CoinDCX USDT/INR | 1m | ≥ 1 year | premium, FX |
| CoinDCX fee schedule, MM tiers, funding interval, ADL indicator | static + changes | current | execution & liquidation model |
| Exchange status/announcement archive | event | ≥ 1 year | G15 realism |

**Without CoinDCX L2 data, no execution-realistic backtest of this system is possible at all.** This is the single most important missing asset.

### 10.3 Recommended validation framework

1. **Chronological holdout:** final 6 months never touched until the last step.
2. **Walk-forward:** expanding 180 d train / 60 d test / 30 d stride, ≥ 8 folds, each fold set containing ≥ 1 bear/chop window.
3. **Purged & embargoed CV:** purge = label horizon; embargo = 2 days (≥ `max_hold_h`).
4. **Combinatorial purged CV** → **PBO** (reject > 0.20 per Blueprint; the research report says 0.40 — pick one and justify).
5. **Deflated Sharpe Ratio** with an explicit count of every parameter grid tried (currently zero are logged).
6. **Parameter sensitivity:** heatmaps; require adjacent cells within ±20% mean R (plateau, not spike).
7. **Monte Carlo:** 10,000 block-bootstrapped trade sequences (block length ≈ average cluster duration) → P(DD > 25%) < 5%.
8. **Cost triple-test:** EV ≥ +0.10R at 3× *futures* costs (not 3× spot costs).
9. **Latency sensitivity:** +90 s ± 60 s, plus +2 min and +10 min runs.
10. **Capacity test:** re-run at 0.5%, 1%, 2% ADV participation to find the capacity ceiling.
11. **Regime-stratified reporting:** trend/chop × low/high vol × Asia/EU/US session.
12. **Pre-registration:** every hypothesis and its kill criterion written **before** the backtest (the Blueprint does this well; the code does not implement the kill criteria).

**No performance number is produced in this report because no data and no valid engine exist.**

---

## PHASE 11 — REAL EXECUTION & MARKET MICROSTRUCTURE

| Factor | Modelled? | Evidence / gap |
|---|---|---|
| Maker/taker fees | ⚠️ | `futures_taker_fee_bps=5.0`, `maker=2.0` — **placeholder**, not CoinDCX's schedule **[VERIFY]** |
| Bid-ask spread | ❌ | `spread_bps=2.0` hardcoded in the strategist; real spread never measured |
| Market impact | ⚠️ | `0.01·√(Q/ADV)` with an uncalibrated coefficient and fabricated ADV |
| Order-book depth | ❌ | never observed (P0-01) |
| Slippage realization | ❌ | `slip_bps` column always 0.0 |
| Partial fills | ❌ | quantities hardcoded |
| Funding payments | ⚠️ | modelled in EV, **never accrued on an open position** |
| Order latency | ❌ | `human_delay_s` unused; paper engine sleeps a fixed 50 ms |
| Cancellation latency | ❌ | `cancel_order` returns True immediately |
| Stop execution | ❌ | tracker only *notifies*; no resting exchange bracket is verified |
| Price gaps | ❌ | tracker evaluates at a single `eval_px`; no gap-through-stop accounting |
| API failures | ⚠️ | retries exist for Telegram; ccxt failures return price 0 and skip |

**The critical structural point:** this is a **manual** system. The Blueprint's A1 correctly requires resting reduce-only brackets on the exchange so that a VPS death cannot turn a 0.6% loss into a liquidation. **Nothing in the code verifies that the human actually placed a stop.** The tracker assumes the stop exists and merely sends a message when price crosses it. If the operator ignores Telegram for 20 minutes during a cascade, the loss is unbounded up to liquidation.

**Does positive theoretical EV survive realistic costs?** Unknown and **unknowable from this artifact** — because (a) the EV uses a fabricated `p`, (b) the spread is a constant, (c) CoinDCX futures depth is unmeasured, and (d) the backtester applies **spot** cost assumptions (0.5% × 3 = 1.5%) to a **futures** instrument whose real round trip is likely an order of magnitude smaller. The cost model is not merely imprecise; it is modelling the wrong instrument.

---

## PHASE 12 — INDIAN CRYPTO MARKET ECONOMICS & TAX

> **Standing disclaimer:** I cannot verify the law as of November 2026. The following distinguishes what the code assumes from what must be confirmed with a licensed Indian CA. **No tax position here is advice.**

### 12.1 What the code assumes

`tax_drag_rate = 0.312` (30% + 4% cess), `tds_rate = 0.01`, applied uniformly in `RiskManager`, `CostModeler.evaluate_cost`, and `BacktestEngine`.

### 12.2 Issues

**(a) 31.2% is a floor, not a constant.**
§115BBH levies 30% on income from transfer of a VDA. Health & Education Cess is 4% of tax ⇒ 31.2% **before surcharge**. Surcharge depends on total income and the chosen regime (old vs new §115BAC), and the treatment of §115BBH income for surcharge-cap purposes is not something I can assert for AY 2026-27. **The effective rate can exceed 31.2%.** The code has no surcharge parameter at all.

**(b) §115BBH permits only cost of acquisition.**
No deduction for trading fees, exchange charges, interest, or infrastructure. `BacktestEngine` taxes `net_pnl_pct` **after** subtracting 1.5% costs ⇒ **understates tax**. `CostModeler.evaluate_cost` taxes `gross_profit_inr` (correct base) but computes it from TP1 only.

**(c) TDS is a withholding, not a cost.**
§194S TDS is creditable against final liability (or refundable). `BacktestEngine` subtracts 1% **permanently on every trade including losers**. Over 200 trades/year this fabricates a ~200% annual drag on notional turnover. This single error can flip a backtest from profitable to ruinous or vice versa depending on turnover. Model it as a **cash-flow timing drag** (funds locked until refund/offset), not a P&L expense.

**(d) Loss set-off.**
§115BBH disallows set-off of VDA losses against other income and disallows carry-forward. The code's Kelly uses `b_net = b(1−t)` with untaxed losses — **this part is conceptually right** ✅. But the backtester's per-trade tax application does not aggregate correctly across a year with mixed outcomes.

**(e) The instrument changed and the tax model did not.**
The Blueprint's design was **CoinDCX INR spot** with Binance as data-only. The shipped config trades **CoinDCX USDT-margined futures** (`B-BTC_USDT`). Cash-settled crypto derivatives are **not obviously a "transfer of a VDA"** — the treatment (115BBH vs business income, speculative vs non-speculative, and whether §194S applies at all to a cash-settled contract with no delivery) is materially different and contested. **The code applies spot VDA constants to a derivatives instrument without any legal basis stated.** This is a P1 assumption defect with real financial consequence: the entire EV hurdle and Kelly shrinkage are computed under a possibly inapplicable regime.

**(f) FEMA / LRS / venue access.**
The original design's "no cross-venue hedge with unsettled INR" and "CoinDCX execution only" were sensible. The current design still executes on CoinDCX, but the **reference and signal source is Binance derivatives**. Access to offshore exchange derivatives by Indian residents raises FEMA/LRS questions, and FIU-IND registration status of offshore venues has changed over time. **[VERIFY with counsel]** — I make no assertion about current legality.

### 12.3 USDT/INR premium and FX

- No `USDTINR` instrument is configured (`config/edge.yaml` lists only `B-*_USDT`).
- Two hardcoded FX constants: **90.0** (S1 fair value / I5) and **88.0** (EV notional conversion).
- Historically USDT/INR has traded at a persistent premium to the interbank USD/INR rate. Hardcoding a rate and calling it `usdt_inr` conflates the two.
- **Consequence:** every INR-denominated output (notional, risk ₹, premium) is systematically wrong by an unknown, time-varying amount.

### 12.4 CoinDCX liquidity

**Unmeasured.** No L2 data is collected. The `depth_mult_05pct` gate (6× notional within 0.5%) is the correct *form* of a capacity constraint, but with no data it is either permanently blocking (today) or permanently fabricated (if defaults are used). **CoinDCX futures book depth is the binding constraint on this entire strategy family and it is the one thing the system never observes.**

---

## PHASE 13 — RISK ENGINE & CAPITAL PROTECTION AUDIT

| Control | Documented | Implemented | Effective at runtime |
|---|---|---|---|
| Quarter-Kelly | ✅ (Blueprint) | ✅ | ⚠️ irrelevant — 1% cap always binds; Kelly veto inert because `p` is fake |
| Half-Kelly | ✅ (README/docs07) | ❌ | conflicting docs |
| Max risk/trade 2% | ✅ | ✅ pre-boost | ❌ **breachable to ~2.18%** (P0-10) |
| Default 1% | ✅ | ✅ | ❌ actual 1.2–2.18% |
| Daily −3% halt | ✅ | code exists | ❌ **never fed** (P0-09) |
| Weekly −6% | ✅ | code exists | ❌ never fed |
| Monthly −10% | ✅ | code exists | ❌ never fed |
| 8 consecutive losses | ✅ | code exists | ❌ `consecutive_losses` never incremented |
| 3-loss derate | ✅ (report) | ✅ in gates | ❌ context never set |
| Max 2 concurrent | ✅ | field only | ❌ **no gate** (P1-29) |
| ≤ 8 signals/week | ✅ | field only | ❌ no gate |
| Correlation cluster ≤ 1% | ✅ | field only | ❌ never set |
| Aggregate open risk ≤ 2% | ✅ | ❌ | ❌ absent |
| Venue ≤ 25% of capital | ✅ | ❌ | ❌ absent |
| L_eff ≤ 3.0 | ✅ | ✅ in gates | ❌ `leverage` always 1.0 ⇒ inert |
| Margin util ≤ 25% | ✅ | ✅ in gates | ❌ never set |
| Liq distance ≥ 8× d_sl | ✅ | ✅ | ❌ inert; formula omits MM |
| ADV ≤ 1% / 5% | ✅ | ✅ | ❌ fabricated ADV |
| Vol-target halving | ✅ | `is_vol_extreme` param | ❌ never passed True |
| Min expected move 1.5% | ✅ | ✅ spot path only | ❌ futures path uses 15 bps |

### 13.1 Is risk computed from real account state?

**No, to every sub-question:**
- Actual equity: `config.risk.equity_inr` (a static ₹500,000) — never reconciled with the exchange.
- Available margin: never queried.
- Unrealized P&L: never computed.
- Realized P&L: never computed (P0-09).
- Fees: `fee_inr` written as 0.0 from Telegram acks.
- Funding: never accrued.
- Existing open positions: never counted (`open_positions` unused).

### 13.2 Can the 2% ceiling be exceeded?

**Yes, by three independent mechanisms:**
1. Post-sizing boost (P0-10) — up to ~2.18×.
2. `size_multiplier` ignored (P0-11) — a T3 trade ships at 2× its intended size.
3. Duplicate candidates (P0-02) — the human may execute the same signal twice.

Combined worst case: a "1% T3 trade" executed twice at 2.18× boost = **~4.4% of equity at risk on one idea**, against a stated 2% ceiling and a 2-position limit.

### 13.3 Capital-destruction scenarios

| # | Scenario | Path |
|---|---|---|
| CD-1 | Slow bleed with no halt | P0-09 — breakers never fire |
| CD-2 | Single oversized trade | P0-10 + P0-11 |
| CD-3 | Duplicate manual execution | P0-02 |
| CD-4 | Wrong-currency sizing (~88×) | P0-18 |
| CD-5 | Unmonitored open position after tracker crash | P0-07 + P1-02 |
| CD-6 | Emergency stop that doesn't stop | P0-15 |
| CD-7 | Zombie position re-armed after restart | P1-04 + P1-35 |
| CD-8 | Stop moved back to full risk by a DB race | P1-39 |
| CD-9 | Trading through a depeg/halt | P0-14 + P1-44 |
| CD-10 | No resting exchange stop + Telegram ignored | manual-execution design gap |

---

## PHASE 14 — ADVERSARIAL FAILURE ANALYSIS

| # | Scenario | Current behaviour | Protective mechanism? | Silent? | Worst realistic outcome | Required behaviour |
|---|---|---|---|---|---|---|
| 1 | Binance WS drops mid-signal | `_stale_until = now+60`; `Bar.stale=True` set but **never read**; features cache never expires | ❌ | ✅ | Signal computed on pre-drop regime, fired into a dislocated market | Reject stale bars; expire feature cache; veto on feed age |
| 2 | CoinDCX feed stale | `is_stale` property exists; **not consulted by veto** (veto uses `_last_tick_ts` which does age out ✅) | ⚠️ partial | ⚠️ | Veto correctly blocks after 60 s — but only if ticks ever arrived | Explicit per-venue freshness in `GateContext` |
| 3 | NATS duplicate delivery | No idempotency anywhere; `INSERT OR REPLACE` | ❌ | ✅ | 2–4× signals, 2–4× manual orders | Idempotency key = `(canonical_sym, tf, open_ts, strat)`; dedupe at veto |
| 4 | SQLite temporarily unavailable | `except Exception: logger.debug` in tracker/tg; ledger logs ERROR and continues | ❌ | ✅ | Trade transitions lost; state desync; **signal still fired** | Fail-closed: DB unwritable ⇒ G0 hard veto (Blueprint requires this; `db_writable` field exists and is never used) |
| 5 | Funding data missing | Strategist rejects futures candidates ✅; veto fail-closed ✅ | ✅ | ❌ (logged) | Correct today | Keep; but distinguish "0.0" from "missing" (P1-10) |
| 6 | OI suddenly unavailable | `delta_oi = 0` ⇒ I2 says "new longs", I9 says "not fragile" | ❌ | ✅ | Score **increases** when data disappears | Missing ⇒ score 0 and a soft degrader |
| 7 | Incomplete candle | REST marks all candles `is_closed=True` | ❌ | ✅ | Look-ahead; premature entry | Interval-aware closed-bar test |
| 8 | Venues diverge sharply | S1 premium z fires (by design) but G09 uses a fake z; no USDT/INR feed | ❌ | ⚠️ | Fades a genuine rail breakdown | Real premium z + hard stress veto |
| 9 | Restart during open trade | `sync_from_db` resets `initial_sl` to BE and `entry_price` to midpoint | ❌ | ✅ | R destroyed; stop reference lost; possible re-alert storm | Immutable `initial_sl`/`entry_price` columns |
| 10 | TG reports a trade the tracker didn't record | Both write independently; TG can insert a row the tracker never registered | ❌ | ✅ | `/positions` shows an untracked position | Single writer |
| 11 | Stop execution fails (human) | Tracker emits an alert (to nobody, P1-02) and marks `SL_HIT` in DB | ❌ | ✅ | **DB says closed, exchange position still open** | Require a fill ack; reconcile against exchange; alert on unconfirmed exit |
| 12 | Market gaps through stop | `evaluate_step` records `r_multiple = -1.0` regardless of `eval_px` | ❌ | ✅ | Realized −3R recorded as −1R; risk model corrupted | Compute R from the actual exit price |
| 13 | Conflicting strategy signals | `opposite_position_exists` never set; G20 soft anyway | ❌ | ✅ | Simultaneous long and short on the same instrument | Hard G20 + net-exposure ledger |
| 14 | Two services process the same event | By design (dual subjects) | ❌ | ✅ | 4× amplification | Single subject, single consumer group |
| 15 | Runtime config ≠ intended | `.env` names mismatch; `/size` inert; `news_guard_enabled: false` shipped | ❌ | ✅ | Operator believes risk is 0.5% and news guard is on; neither is true | Echo effective config in `/status`; fail-closed on unsafe flags |

**Summary: 13 of 15 scenarios fail silently.** The system's most dangerous property is not any single bug — it is that **almost every failure path is swallowed at DEBUG level and the operator-facing status is synthesized rather than measured.**

---

## PHASE 15 — PRIORITIZED REMEDIATION ROADMAP

### P0 — Must fix before ANY operation (including paper)

| # | Module | Limitation | Proposed change | Acceptance criteria | Tests |
|---|---|---|---|---|---|
| R1 | `deploy/`, `install.sh` | No NATS server, no ccxt, no code deploy, no ordering | Add `edge-nats.service` (TLS+NKey, loopback, JS file store 64 MB); pin deps in `pyproject.toml`/`requirements.txt`; add code-deploy + `.env` steps; `Requires=/After=nats-tunnel` on B | Clean-VM install → all 9 services `active`, all heartbeats visible | Install smoke test in CI on a container |
| R2 | `bus/nats_client.py` | Fail-open connect | Remove in-memory fallback outside `env=="test"`; exit(1) on connect failure; add `bus_connected` to `Heartbeat` | Stop nats-server → every service exits within 10 s | Chaos test |
| R3 | `ingest/main.py`, `features/main.py`, `strategist/main.py` | Duplicate bar path | Publish bars on **one** subject; single subscription; add `last_open_ts` idempotency | Exactly one ring push and one candidate per closed bar | Unit + integration |
| R4 | `ingest/coindcx.py` | REST re-emission + open-bar marking | Emit only new, fully-closed bars; interval-derived `close_ts` | Fixture replay produces zero duplicates and zero forming bars | Unit |
| R5 | `schemas.py` + all `_norm_sym` | Symbol collisions | Instrument registry with canonical IDs, contract type, quote/settle, tick/step, funding interval | Every configured pair on both venues maps correctly; funding resolves for CoinDCX | Parametrized unit |
| R6 | `ingest/binance.py`, new `DepthEvent` | No book, no depth publisher | Maintain L2 with snapshot+`pu` continuity; publish spread & 0.5% depth notional at ≥1 Hz | `veto._latest_depth_mult` populated within 5 s; G11 evaluable | Integration |
| R7 | `tracker/`, `tg/bot.py` | Phantom ACTIVE, dual writers | Add `PENDING`; ACTIVE only on validated FILL ack; TTL expiry; tracker sole writer of `signals.state` | No position without a fill; expired signals → STALE | Lifecycle integration |
| R8 | `tracker/main.py` | `ack.px`, bytes publish, ignored FILL/TP | Use `ack.price`; handle FILL/TP1/TP2; publish `OrderFill` struct; raise log levels | Manual SL closes DB state; restart does not resurrect | Unit + restart test |
| R9 | new `risk/pnl_ledger.py` | No P&L, no breakers | Realized P&L from signed fills + fees + funding; daily/weekly/monthly aggregates persisted; feed `ctx.loss_limit_breached` and `RiskManager` | −3% day ⇒ hard veto; survives restart | Injection test |
| R10 | `strategist/main.py` | Post-sizing boost | Apply multipliers to risk **before** notional; re-clamp; recompute `risk_pct` from final notional | `notional·d_sl/equity ≤ 0.02` ∀ boost grid; `risk_pct` matches | Property test |
| R11 | `veto/gates.py`, `tg`, `tracker` | `size_multiplier` ignored | Emit `approved_notional`/`approved_risk_pct`; consumers use only those | T3 card notional = 0.5× candidate | Snapshot test |
| R12 | `tg/bot.py` | `/pause`, `/liquidate` inert | Publish `Kill`, persist, require 3-way ack before confirming | All services halt ≤5 s; state survives restart | Integration |
| R13 | `tg/bot.py`, `eval_curator.py` | Wrong currency/venue labels; hardcoded FX | Render from instrument metadata; remove 88/90 constants; remove "(Calibrated Isotonic)" | USDT perp card contains `USDT`, no `₹`, no "spot", no "Calibrated" | Snapshot test |
| R14 | `config/edge.yaml` | News guard off | Default true; forbid false outside backtest | Config validation raises | Unit |
| R15 | `tg/bot.py` | Group auth bypass; Markdown loss | Authorize on `user_id` only; HTML escaping + plain-text fallback | Non-admin in admin chat rejected; adversarial reason string delivered | Unit |

### P1 — Must fix before meaningful paper trading

R16 JetStream durable pull consumers + explicit subject list + `max_age` (P1-01, P1-06) · R17 subscribe TG to tracker events (P1-02) · R18 start or remove A0; fix `/status` synthesis (P1-03, P1-49, P1-50) · R19 current-RSS metric + wired per-service memory breaker (P1-07, P1-47) · R20 SQLite connection factory with PRAGMAs + single-writer discipline (P1-40, P1-39) · R21 Parquet persistence wired (P1-42) · R22 features keyed by (venue, sym, tf) with expiry (P1-14, P1-15) · R23 real ATR into edges (P1-24) · R24 stale-bar and gap enforcement + clock skew probe (P1-13) · R25 funding interval registry + signed carry (P1-12, P1-26) · R26 OI notional from mark price; ΔOI window validation (P1-11, P1-23) · R27 watchdog killswitch subscription + persistence + latch reset (P1-48) · R28 TTL enforcement + `/confirm` + `/size` propagation (P1-52, P1-54) · R29 restore hard semantics for dead-zone/opposite-position/ADL (P1-30) · R30 populate S1–S6 and the four dead gates (P1-28, P1-29) · R31 `GateContext` defaults → `None` (P1-32) · R32 process-level integration harness (P1-63).

### P2 — Required before serious quantitative validation

R33 real robust z-scores for funding/basis/premium (P1-25) · R34 return-based realized volatility for I8 and the regime vol state (P1-17, P2-13) · R35 dimensionally correct CI with real ΔOI notional (P2-12) · R36 real aggressor-side CVD and L1 microprice, or **delete I7 and renormalize** (P0-17) · R37 real lead-lag estimation or delete I10 (P2-14) · R38 real funding-countdown seasonality with pooled shrinkage or delete I11 (P2-15) · R39 measured ELR (P2-16) · R40 remove all hardcoded `conf_raw`/`SubScores`/notionals; compute or omit (P2-26) · R41 S2/S3 short branches; S3 compression filters; S2 true FVG + retest; S1 premium-based exits and warm-up guard (P1-18…P1-22) · R42 event-driven backtester with funding, tiered MM, partials, gaps, latency (P0-16) · R43 calibration pipeline + label store + drift monitor (P0-12) · R44 correct Indian tax model: surcharge parameter, TDS as receivable, instrument-specific regime, CA sign-off (Phase 12) · R45 CoinDCX L2 data collection for impact calibration (Phase 11).

### P3 — Research / optimization

R46 incremental O(1) indicators (P1-16) · R47 wire the GC/pooling doctrine or delete it (P2-03) · R48 retention/VACUUM/backup timers (P1-43) · R49 T1 news sources + real macro calendar + measured lexer precision (P1-44…P1-46) · R50 orthogonality measurement and a correlation-adjusted exposure ledger · R51 unified agent numbering across docs/orchestrator/watchdog · R52 Merkle-style veto hash over the full gate vector (P2-18).

**Explicitly NOT recommended:** adding more indicators, more agents, ONNX sentiment, or ML in the hot path. The system's problem is **missing independent information and broken plumbing**, not insufficient feature count. Deleting I7/I10/I11 and renormalizing to 11 honest edges is strictly better than keeping 14 with 3 fabricated ones.

---

## TESTING & ACCEPTANCE CRITERIA (summary gate list)

**Gate A — Plumbing (before paper):** clean-VM install succeeds; nats-server active with TLS+NKey; 9/9 heartbeats; zero duplicate bar pushes; exactly one candidate per closed bar per strategy; depth populated; kill round-trip ≤5 s and persisted; chaos test (stop NATS) causes loud failure, not silent fallback.

**Gate B — Capital safety (before paper):** property test `notional·d_sl ≤ 0.02·equity` over the full boost grid; T3 notional halved; no ACTIVE without a fill; −3% injected day ⇒ hard veto; restart preserves `initial_sl`, `entry_price`, kill state and P&L aggregates; 4-process SQLite soak with zero `SQLITE_BUSY` and zero lost rows.

**Gate C — Data integrity (before validation):** 30 days of Parquet with zero gaps unmarked; float32 timestamps replaced by int64; no forming bar ever emitted; symbol registry resolves 100% of configured instruments; funding intervals verified per symbol.

**Gate D — Statistical (before live):** ≥150 OOS trades across ≥8 purged walk-forward folds with ≥30 in the worst regime bucket; mean post-tax R > 0 with a bootstrap 95% CI lower bound > 0; DSR ≥ 1.5 with all grids logged; PBO < 0.20; ECE ≤ 0.05 with a monotone reliability curve on an untouched test fold; EV ≥ +0.10R at 3× *futures* costs; 10k block-bootstrap P(DD>25%) < 5%; parameter plateau ±20%.

**Gate E — Execution (before live):** ≥3 months of CoinDCX L2 data; measured spread and depth distributions; slippage model calibrated to ≥60 simulated fills; realized vs modelled slippage within 1.5×; verified resting reduce-only brackets on the exchange for every entry.

**Gate F — Operational (before live):** ≥6 months paper, ≥99.5% uptime, signal→Telegram p95 <3 s, human ack rate ≥80% within TTL, zero silent veto failures, written CA sign-off on the tax model, written sign-off that no rule was relaxed after seeing results.

**Current status: Gate A fails. Gates B–F are not assessable because Gate A fails.**

---

## PHASE 16 — FINAL VERDICT

### 16.1 Explicit answers

1. **Is the architecture technically sound?**
 *Partially.* Process decomposition, msgspec contracts, the manual-execution axiom, the ring-buffer concept and the Telegram shutdown path are genuinely well-designed. But the architecture as *deployed* is not sound: no message broker is installed, the transport fails open, half the "agents" are dead code, and every event is processed 2–4×. **Sound blueprint, unsound construction.**

2. **Are the four strategies mathematically defensible?**
 *The hypotheses are defensible; the implementations are not.* S2 and S3 cannot fire at all under the current wiring. S3 omits its defining compression premise. S1 fabricates its statistical baseline during warm-up. S4's long branch uses inverted geometry. None has a documented kill criterion implemented in code.

3. **Are the 14 quant edges genuinely useful?**
 *At most 2 of 14 (I2 partially, I6 partially) carry real information today.* ~0.48 of the weight is structurally always-on; I7 is fabricated; I3 is numerically dead; I9/I10/I11/I12/I13/I14 are effectively constants.

4. **Is the scoring system statistically meaningful?**
 **No.** It is a degenerate boolean vote count with no calibration, no independence adjustment, and no outcome data. It is not a probability and must not be used as one.

5. **Is the risk engine mathematically correct?**
 *The Kelly and notional formulas are correct; the engine is not.* The 2% ceiling is breachable, the tier multiplier is ignored, and every drawdown breaker is unfed. **The risk engine does not constrain risk.**

6. **Is the backtesting framework trustworthy?**
 **No.** It is a P&L accounting function over pre-labelled trades, compounding 100% of equity per trade, with no bar replay, no funding, no partials, and a mis-annualized non-deflated Sharpe.

7. **Is execution realistically modeled?**
 **No.** Spot cost assumptions applied to futures; hardcoded spread; fabricated ADV; no depth; no partial fills; no funding accrual; no verified resting stops.

8. **Is the system safe for live trading?**
 **Emphatically no.** It is also not yet safe for *paper* trading, because paper results would be computed on corrupted indicators and phantom positions.

9. **Five most dangerous defects**

| Rank | ID | Why |
|---|---|---|
| 1 | **P0-09** | Loss-limit circuit breakers never receive data — unlimited drawdown with a documented safety net that does not exist |
| 2 | **P0-10 + P0-11** | Actual risk exceeds declared risk by 1.2–2.18×, and tier downsizing is ignored — the operator cannot see true exposure |
| 3 | **P0-08 + P1-04 + P1-35** | Phantom/zombie positions with corrupted stops and R — the human is told to manage trades that don't exist, or isn't told about trades that do |
| 4 | **P0-05 + P0-06 + P1-60** | Fail-open transport with no broker installed — the entire fail-closed doctrine is void after any reboot |
| 5 | **P0-18** | USDT futures rendered as INR spot with hardcoded FX — an ~88× manual sizing error on the first execution |

*(Honourable mentions: P0-02/P0-03/P0-04 for total inertness and data corruption; P0-15 for the inert emergency stop; P0-12/P0-13 for the calibration/probability fallacy.)*

10. **Ten highest-value improvements**
 1. R1+R2 — install the broker, make transport fail-closed (everything else is untestable until this exists).
 2. R3+R4 — single, idempotent, closed-bar ingestion (unblocks S2/S3 and makes all indicators honest).
 3. R5 — canonical instrument registry (unblocks funding/OI/basis and correct currency rendering).
 4. R6 — real L2 book and depth/spread publication (the only path to a tradeable signal and to capacity measurement).
 5. R9 — realized-P&L ledger driving the drawdown breakers.
 6. R10+R11 — risk computed once, before sizing, and binding on every consumer.
 7. R7+R8 — PENDING→FILL→ACTIVE lifecycle with a single writer.
 8. R12+R15 — a killswitch that actually kills, and authorization that actually authorizes.
 9. R21+R42+R43 — persist data, build a real backtester, build a real calibration pipeline (in that order).
 10. R36+R33+R34 — delete or repair the fabricated edges; replace fake z-scores and fake volatility with measured ones. **Fewer honest features beat more fabricated ones.**

### 16.2 Scores (0–10, not inflated)

| Dimension | Score | Justification |
|---|---|---|
| **Architecture** | **4.5** | Good decomposition and contracts; but dead agents, no broker, duplicated buses, three conflicting agent numbering schemes |
| **Code Quality** | **4.0** | Consistent style, msgspec discipline, good Telegram shutdown; pervasive silent excepts, `ack.px`, bytes/Struct confusion, dead branches, fabricated constants |
| **Data Integrity** | **1.0** | Duplicate bars, re-emitted REST candles, forming bars marked closed, no book, symbol collisions, float32 timestamps, no persistence |
| **Strategy Quality** | **2.0** | Plausible hypotheses; 2 of 4 structurally dead; missing defining filters; long-only asymmetry; hardcoded confidences |
| **Quantitative Validity** | **1.0** | Fake z-scores, fabricated order flow, unit-broken CI, price-dispersion "volatility", tautological edges |
| **Statistical Validation** | **0.0** | No backtester, no calibration, no OOS, no PBO/DSR, no data collected |
| **Execution Realism** | **1.0** | Wrong instrument's cost model, hardcoded spread/FX, no depth, no partials, no funding accrual, no verified stops |
| **Risk Management** | **2.0** | Correct formulas, non-binding engine; ceiling breachable; breakers unfed; no portfolio limits |
| **Fault Tolerance** | **2.0** | Watchdog and heartbeat concept exist; fail-open transport, ineffective memory ceiling, unpersisted kill state, 13/15 adversarial scenarios fail silently |
| **Production Readiness** | **0.0** | Cannot start; cannot signal; cannot protect capital |

**Composite: 1.75 / 10.**

### 16.3 Closing statement

This repository contains a **thoughtful, well-written specification** (the Blueprint is genuinely good — its axioms A1–A8 are the right axioms) and an **implementation that has diverged from it in almost every safety-critical particular**. The most concerning pattern is not any individual bug: it is that the code repeatedly **synthesizes the appearance of a measurement** — a hardcoded `conf_raw` presented as a sub-score, `conf_cal = conf_raw` presented as isotonic calibration, a fabricated order flow presented as CVD, a synthesized `10/10` presented as fleet health, `News clearance: PASS` when the guard is disabled, and `Risk: 1.00%` on a position risking 2.18%.

A trading system may be wrong about the market and survive. It may not be wrong about **its own state** and survive. Every one of the P0 findings is a case of the system being wrong about its own state while reporting confidence.

**Recommendation: halt all live and paper operation. Complete Gate A and Gate B remediation (R1–R15) before resuming even paper trading. Do not consider live capital until Gates C–F are independently evidenced. Obtain written Indian tax and regulatory advice specific to the actual traded instrument before any EV or Kelly calculation is trusted.**

---

## APPENDIX — CHECKS NOT PERFORMED, AND WHY

| Check | Why not performed |
|---|---|
| ZIP extraction | Only a text export was supplied |
| Test execution / coverage measurement | No execution environment; **no test result is claimed** |
| Runtime RSS / CPU / latency profiling | No execution |
| Live Binance/CoinDCX endpoint & schema verification | No network; marked **[VERIFY]** |
| ccxt symbol/format verification | ccxt is not pinned anywhere in the repo |
| Historical backtest, win rate, Sharpe, DD, ECE | No data collected by the system and no valid engine |
| CoinDCX depth/spread/impact measurement | Never observed by the system |
| Current Indian tax law (AY 2026-27) | Cannot verify; requires a licensed CA |
| Three redacted code lines | Destroyed by the export's secret scrubber |
| Line-number anchors | Export contains no line numbers; function/quote anchors used instead |

**No performance metric, test outcome, or profitability claim in this report was measured or invented. Every finding is a static-analysis deduction with quoted source evidence, and every deduction that depends on an unverified external fact is explicitly marked.**

---

**END OF MASTER REPORT — Block 1 and Second-Stage Audit complete.**
*Findings register preserved (18 P0 / 63 P1 / 33 P2 / ~14 P3) for follow-up verification, patch review, or re-audit after remediation.*