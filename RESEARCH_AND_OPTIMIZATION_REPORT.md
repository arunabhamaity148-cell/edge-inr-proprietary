# RESEARCH_AND_OPTIMIZATION_REPORT.md
# Project: "SNIPER v2" — Spot-to-Futures Redesign of the 9-Agent Crypto Bot
# Owner: Lead Quant Researcher | Classification: INTERNAL — RESEARCH ONLY | Version 0.9 (Draft for Antigravity hand-off)

---

## 0. EXECUTIVE SUMMARY

**Verdict up front:** the 9-agent topology is sound and should NOT be restructured. The failure mode you are currently exposed to is not architectural — it is **reference-asset mismatch**. You are deriving signals from *CoinDCX Spot BTC/INR* and executing on *CoinDCX USDT-M Futures*. That single fact injects INR-fiat premium noise, quote-currency FX drift, basis drift, and absent funding/OI/liquidation state into every decision. Fix that before any alpha work.

**The 10 findings that matter:**

| # | Finding | Severity |
|---|---|---|
| F1 | Signal source is Spot/INR; execution venue is Perp/USDT. No funding, no OI, no mark price, no liq state. Signals are not tradeable as-is. | CRITICAL |
| F2 | "3–4 signals/day" is being specified as an *input*. It must be an *output* of a widened funnel with unchanged gate strictness. | HIGH |
| F3 | Risk is currently defined in % of equity per trade, which is correct, but it is not coupled to liquidation geometry, funding carry, or ADV participation. | HIGH |
| F4 | JetStream is being used (probably) for the tick bus. Persisting ticks is a RAM and disk burn with zero alpha value. Ticks → core NATS (at-most-once). JS only for durable events. | HIGH |
| F5 | `gc.collect()` in hot loops is a symptom-level fix. The fix is *pooled, `__slots__`-bound, cycle-free objects* so gen0 collection becomes ~µs. | MED |
| F6 | Polars is the biggest controllable RSS item on a 1GB box. Streaming/lazy + float32 + int-coded enums buys you ~40–60MB. | MED |
| F7 | A8 Trade Tracker has no concept of side, isolated margin, partial fills, reduce-only, or funding accrual. Must be v2, not patched. | HIGH |
| F8 | A5 Cost Modeler must become the *EV gatekeeper* (fees + funding + slippage + ADL), not a reporting agent. | HIGH |
| F9 | No stated statistical validation standard. At 3–4 signals/day you will *overfit faster* — you need purged CV + deflated Sharpe + PBO as a release gate. | HIGH |
| F10 | RAM target (<300MB/node) is achievable with a 280MB hard cap and a degraded-mode ladder, but only if you instrument RSS per agent from day 0. | MED |

**The one-line thesis of this report:** *more signals and less risk are compatible only if (a) you widen the candidate funnel (instruments × directions × sessions × orthogonal families) instead of loosening gates, (b) you size from a volatility target and a correlation-adjusted risk ledger rather than from conviction alone, and (c) every trade clears a funding/carry/liquidity-adjusted EV hurdle.*

> Note on numbers below: all fee tiers, maintenance-margin %, funding interval, ADL rules, and INR venue liquidity figures are **placeholders to be calibrated** against CoinDCX's current spec. Treat formulas as the contract, constants as variables.

---

## 1. MEMORY & RAM PROFILING (ARCHITECTURE AUDIT)

### 1.1 Design principle: RAM holds sufficient statistics, never history

Everything older than the last K bars lives on disk (aiosqlite / Parquet). RAM holds:
- rolling *sufficient statistics* (Welford mean/M2, EWMA, min/max deques, sum/sumsq) — O(1) memory per series;
- a fixed ring of the last K raw bars for the features that genuinely need lags (K ≤ 500);
- the in-flight position ledger (≤ a handful of rows);
- NATS/socket buffers.

Rule: **if a structure grows with time, it is a bug.** No `list.append` in a hot loop. No unbounded dict keyed by timestamp. No per-tick log lines.

### 1.2 Target RSS budget (per node, 1GB VPS, hard cgroup cap 400MB, soft alarm 280MB)

| Component | Target RSS (MB) |
|---|---|
| CPython 3.10 + stdlib + asyncio | 14 |
| polars (lazy, streaming, single-threaded) | 24 |
| nats-py client + JS consumer state | 9 |
| aiosqlite + WAL page cache (`cache_size=-2000`) | 6 |
| msgspec decoder + object pools | 8 |
| A0 Orchestrator (policy, risk ledger) | 8 |
| A1 Feed Steward (rings, seq map, staleness) | 26 |
| A2 Alpha Researcher (feature store f32 + registry) | 58 |
| A4 Risk & Veto (26 gates, no history) | 11 |
| A5 Cost Modeler (fee/funding/slippage tables) | 6 |
| A6 News (windowed headline buffer) | 14 |
| A7 Watchdog (metrics, RSS sampler) | 6 |
| A8 Trade Tracker State Machine | 9 |
| A9 Telegram Bridge (rate-limited outbound) | 7 |
| Allocator fragmentation + arena headroom | 55 |
| **Peak total** | **~261 MB (≤ 280 soft / 300 hard)** |

### 1.3 NATS / JetStream holding policy (the biggest silent RAM consumer)

1. **Split the bus by durability.** Tick/quote/feature streams → *core NATS pub-sub, at-most-once, no JS*. Durable *events only* (SIGNAL_EMITTED, VETO_DECISION, ORDER_INTENT, TRADE_UPDATE, RISK_LEDGER_ENTRY) → JetStream.
2. **Stream caps:** `Storage: File` (never Memory), `MaxBytes ≈ 128MB/node`, `MaxAge = 24h`, `Discard: Old`, `DuplicatesWindow = 30s`, `MaxMsgs` bounded. Compact consumers; delete streams older than 7 days.
3. **Pull consumers, not push.** Pull with `batch = 1..8`, `expires = 500ms–1s`, `ack_wait` ≥ 3× worst-case compute, `max_ack_pending` small (1–4). Prefetch is the #1 cause of "the bot ate 700MB."
4. **Ack-then-drop.** Ack immediately after the deterministic work completes; never retain the `Msg` object, its `headers`, or its `data` beyond the decode. No `Msg` in any ring buffer or queue.
5. **Publish-side backpressure.** Bound the outgoing queue; if `flush()` exceeds budget, drop ticks (counter++) — never buffer. Never `js.publish` per tick (that is a disk + RAM write per message).
6. **No NATS KV / Object Store** on a 1GB box. State belongs in aiosqlite.
7. **Subject hygiene:** no `*` wildcards on the tick bus (fan-out duplicates frames); use explicit `v2.tick.<venue>.<symbol>`; version every subject.
8. Server-side: `max_mem_store` capped, `--max_payload` small, no lazy binding.

### 1.4 Allocation policy: "msgspec zero-copy" done honestly

True zero-copy is not available on JSON decode. Get the 80% win with copy-minimization:
- Decode with **msgpack + `msgspec.msgpack.Decoder(type)` into `Struct(array_like=True, frozen=True, rename=...)`** — direct-to-struct decode avoids the intermediate dict and every per-field string lookup (~5–10× fewer allocations than `json.loads` → dict → dataclass).
- Keep string keys out of the wire. Field positions, not names. Enumerate enums as ints.
- Bulk numeric arrays travel as a single `bin` blob; land them via `memoryview` + `array('d')`/`array('f')` `frombytes`, or hand polars an Arrow buffer (`zero_copy_only=True`). One copy, then frozen.
- `frozen=True` + `__slots__` + no `__dict__` on every message/hot object.
- Never `.to_pandas()`. Never build `str` per tick (log ints/counters only).
- Reuse `bytearray` receive buffers; avoid `bytes + bytes` concatenation (O(n²) churn).

### 1.5 Pooling & bounded structures

- **Free-list pools** for: feature row records, veto-context envelopes, signal envelopes. Fixed capacity; on overflow → oldest dropped + counter. Pool warm at startup (pre-allocate 512) so the hot path never calls the allocator.
- `collections.deque(maxlen=K)` for last-K bars (O(1), bounded).
- Rolling stats via Welford / EWMA / deque-of-sums — not via re-slicing a list.
- Pre-allocate the risk ledger as a fixed sqlite table with a bounded in-memory mirror of the last 24h only.

### 1.6 Polars / aiosqlite discipline

- `POLARS_MAX_THREADS=1` (each worker costs an 8MB+ stack), `streaming=True`, `sink_*` for output, no `.collect()` of full history, no `group_by` over unbounded frames.
- Feature store = **float32**, category codes as **int8/int16**, timestamps as **int64 epoch_ms**. ~2× RAM cut vs float64/str.
- Persist history as Parquet (columnar, compressed) with a rolling retention; RAM only touches the active window.
- sqlite: `journal_mode=WAL`, `synchronous=NORMAL`, `cache_size=-2000` (2MB), `page_size=4096`, `temp_store=FILE`, `mmap_size=0`. Batch writes (200–500 rows/txn) via `executemany`. `VACUUM`/`PRAGMA wal_checkpoint(TRUNCATE)` in a maintenance window only. Never hold a cursor across an await without a bounded buffer.

### 1.7 Exact GC policy for A1, A4, A8

Do **not** call `gc.collect()` inside a per-message/per-bar path — a full gen2 collect on a fragmented heap is a 10–100ms pause that wrecks a sniper. The correct policy is *freeze at boot, disable in the loop, collect at quiescent points, trigger on allocation pressure.*

Global startup (once, after imports + warm-up):

    PYTHONMALLOC=malloc  MALLOC_ARENA_MAX=2  PYTHONDONTWRITEBYTECODE=1
    gc.freeze()                 # pin import-time objects out of collection
    gc.set_threshold(1000, 12, 12)
    gc.disable()                # collection becomes explicit + scheduled only

| Agent | Trigger point | Call | Guard / budget |
|---|---|---|---|
| **A1 Feed Steward** | After every **500 decoded messages** OR when `RSS − baseline > 8MB` OR on the 1s idle tick — whichever first | `gc.collect(0)` only | Assert pause < 1ms p99 (measure via `gc.callbacks`); if violated, the leak is in pools → fix pooling, do not increase collection |
| **A1** | Nightly maintenance window | `gc.collect(2)` + `gc.freeze()` again | Only when no positions open |
| **A4 Risk & Veto** | After each *decision batch* is durably acked (3–4/day, so effectively free) | `gc.collect(0)` | Veto contexts come from the pool; expect ~0 objects collected. If `len(gc.get_objects())` grows >5% per day → reference leak, investigate |
| **A4** | After a REJECT of a full pipeline run | `gc.collect(0)` | Never `gc.collect()` inside gate evaluation |
| **A8 Trade Tracker** | On each **terminal transition** (FILLED / CLOSED / CANCELLED / REVERTED) | `gc.collect(0)` | Order/trade objects released here; this is where cyclic refs (order→fill→position→order) actually die |
| **A8** | Hourly, only if `RSS − last_collect > 5MB` | `gc.collect(1)` | Never gen2 in-process |
| All | Hard RSS guard | `gc.collect(2)` + drop feature cache + publish `MEM_PRESSURE` | At 280MB soft / 320MB degraded / 360MB supervisor restart |

Anti-leak rules: no lambdas/closures capturing frames in hot paths; never raise exceptions per tick (tracebacks retain frames); no `asyncio` Task without a bounded lifetime; `del` + pool-return on every early-exit branch; watch `asyncio.Queue` growth.

### 1.8 Measurement, alerting, degraded mode

- A7 samples `/proc/self/status` (`VmRSS`, `VmHWM`) + `gc.get_count()` + `len(gc.get_objects())` + msg/s + decision latency p50/p99 every 2s into a rolling 60-point ring.
- Release gate: 24h soak with `tracemalloc` diff per 10k messages — **growth must be < 1MB/10k msgs**. Anything more is a leak, not a tuning issue.
- Degraded ladder: 250MB → drop I-tier (cross-venue) features; 280MB → drop microstructure features, keep S1–S4 core; 320MB → flat + no new entries; 360MB → supervisor restart with position reconciliation from sqlite (this is why A8 must be the durable source of truth).

---

## 2. THE "MORE SIGNALS + LESS RISK" PARADOX (DYNAMIC MATH FOR FUTURES)

### 2.1 Reframe the objective

"Do not target 3–4 signals/day. Target **3–4 tradeable, hurdle-clearing, capacity-checked opportunities/day**, and let the count fall out." If the market offers 1, you take 1. A sniper's edge is *selectivity under a hard EV floor*, not throughput. Throughput is a *capacity* problem (universe × sessions × families), not a *filter* problem.

**Capacity math (how 5/week becomes 3.5/day without touching gate strictness):**

    candidates/day = instruments × sessions × directions × families × base_rate
    - Instruments: 1 → 8–12 perps (BTC, ETH, SOL, XRP, DOGE, LINK, ADA, + INR-premium pairs)   ×8–12
    - Sessions: 1 → 2 (Asia liquidity window, EU/US overlap)                                  ×2
    - Families: S1–S4 continuation-only → + funding-carry mean-reversion + sweep/absorption   ×1.6–2.0
    - TF: H1/H4 confirmation → M15/M30 entry triggers on the same thesis                        ×2–3
    Net funnel: ~×50–×140 candidates. Keep pass rate at the *same* 10–15% → 3–5/day. ✔

### 2.2 Why "more trades" can *lower* risk

- Per-trade risk ↓ while trade count ↑ ⇒ **idiosyncratic variance per unit of expected return falls**. t-stat of edge ≈ E[R]/σ_R × √N_eff. Going from 5 trades/month to ~70/month makes your edge measurable in weeks instead of years — that *is* risk reduction.
- But N is not additive under correlation:

        N_eff = N / (1 + (N − 1)·ρ̄)

  At ρ̄ = 0.4, ten same-driver signals are worth ~2.6 independent bets. **Therefore the constraint is on correlation-adjusted concurrent exposure, not on trade count.** Decorrelation levers: different drivers (funding vs microstructure vs basis), different venues, both directions, non-overlapping holding windows.

- Daily equity vol: σ_d ≈ r × σ_R × √(N·(1+(N−1)ρ̄)/N_eff-style aggregation). Worked example: r = 0.5%, σ_R = 1.5R, N = 3.5, ρ̄ = 0.25 ⇒ σ_d ≈ 0.5% × 1.5 × √(3.5 × 1.625) ≈ **1.79%/day** — too hot. Solve for target σ_d = 0.75% ⇒ **r ≈ 0.21%**. Conclusion: at 3–4 signals/day, 1% full-size tiers are *mathematically incompatible* with "even lower risk." Sizing must be volatility-targeted, with conviction as a *multiplier inside a hard cap*.

### 2.3 Confidence score C (the only thing tiers listen to)

        C = Σ w_i · z_norm(component_i)  clipped to [0,1], Σw = 1
        components:
          m  = model/strategy score (per-strategy, shrunk)
          g  = regime fit (vol regime + trend regime match)
          e  = funding/carry-adjusted EV vs hurdle (Section 2.6)
          l  = liquidity & depth score (spread, depth, ADV participation headroom)
          v  = veto margin = min distance to any hard gate threshold
          t  = time-decay / recency of the trigger bar
        Shrinkage: per-strategy posterior Beta(α+win, β+loss) blended to prior with weight n/(n+k), k≈30.
        Anti-overfit: C must be monotone in out-of-sample hit rate (binned calibration test), else recalibrate.

### 2.4 Dynamic risk tiers

| Tier | C range | Base risk r (% equity) | Notes |
|---|---|---|---|
| T1 Sniper | C ≥ 0.78 | 0.60% | Requires all of: regime fit, veto margin ≥ 20% of threshold, EV ≥ 1.5× hurdle |
| T2 | 0.68–0.78 | 0.35% | Default |
| T3 | 0.58–0.68 | 0.20% | Probationary; auto if σ_d budget nearly spent |
| < 0.58 | — | **NO TRADE** | Log only (builds the calibration dataset) |

**Governors — final size is the MIN of all of:**

        r_final = min( tier_risk,
                       vol_target_risk,        # from σ_d budget, Section 2.7
                       budget_remaining,       # daily/weekly risk ledger
                       adv_risk_cap,           # notional ≤ 0.5–1% of 20d ADV
                       liq_geometry_cap,       # Section 2.5
                       margin_cap,             # isolated wallet limit
                       loss_streak_derate )    # ×0.5 after 3 consecutive R<0

**Correlation cluster rule:** signals sharing a driver (same coin, same regime, Δt < 6h, same sign) are ONE bet. Aggregate cluster risk ≤ 1.0% equity. Two BTC longs 20 minutes apart are not diversification.

**Anti-martingale + equity curve:** r_t = r_base × (E_t / E_0)^γ, γ = 0.5, hard floor 0.5×, hard cap 1.25×. After a −3% week: −25% risk and mandatory review.

### 2.5 Leverage math — "1×-equivalent risk while using exchange margin"

The key identity: **risk is set by notional × stop distance. Exchange leverage is only a margin-posting choice.**

        notional  N  =  (r × Equity) / d_sl                where d_sl = |entry − stop| / entry
        effective leverage  L_eff  =  N / Equity  =  r / d_sl
        ⇒ to behave like "1× risk-equivalent", set  r ≈ d_sl  (so L_eff ≈ 1)

Worked example (Equity = 100, d_sl = 1.2%, tier r = 0.6%):

        N = 0.006 × 100 / 0.012 = 50   ⇒ L_eff = 0.5×     (sub-1×: this is a sniper, not a casino)
        margin posted at L_exch = 10× → 5.0 (5% of equity), isolated, never cross.

**Liquidation geometry (isolated margin, long; verify CoinDCX MM tier):**

        adverse move to liquidation  ≈  1 / L_exch  −  mm
        require:  (1 / L_exch − mm)  ≥  k · d_sl ,   k ∈ [6, 10]
        ⇒  L_exch  ≤  1 / (k·d_sl + mm)

        Example: d_sl = 1.2%, mm = 0.4%, k = 8  ⇒  L_exch ≤ 1/(0.096+0.004) = 10×  ✔
        If SL is tight (d_sl = 0.4%), k = 8 ⇒ L_exch ≤ 1/(0.032+0.004) ≈ 27× — but cap L_eff separately (below).

**Hard caps (defence in depth):** L_eff ≤ 3.0 (T1 may reach 3.0, else ≤ 1.5); margin utilization ≤ 25% of isolated wallet; SL and TP **must be resting on the exchange** (reduce-only brackets) so a VPS death cannot convert a 0.6% loss into a liquidation. Also cap: funding bleed over max expected hold ≤ 0.3× expected edge; ADL queue indicator not in top band.

### 2.6 The EV hurdle (this is what keeps "more signals" from becoming "more losses")

        EV_net = p·E[win_R]·R_mul − (1−p)·E[loss_R]·R_mul − [ 2·fee_taker + slippage_bps
                 + carry_bps ]  where
        carry_bps = notional × (FR_8h / 8) × (E[hold_hours]) / notional  → in bps of notional
        REQUIRE: EV_net ≥ h_min (start 1.5 bps of notional)  AND  EV_net / σ_trade ≥ threshold
        ALSO: annualized funding carry over expected hold must not exceed 30% of gross edge.

Every signal that fails the hurdle is *logged, not traded* — this is how you get "more signals" with "less risk": the funnel widens, the EV floor never moves.

### 2.7 Portfolio risk ledger (A0 owns it, A4 enforces it)

| Constraint | Value |
|---|---|
| σ_daily target | 0.60–0.90% equity |
| Daily loss halt | −1.5% equity (flat, no new entries 24h) |
| Weekly halt | −4% (reduce to T3-only for 5 sessions) |
| Monthly kill | −8% (re-qualify on paper) |
| Max concurrent positions | 2 (≤ 3 only if ρ̄ < 0.1 and different families) |
| Net directional exposure | ≤ 1.0% equity in R-equivalent terms |
| Per-instrument exposure | ≤ 60% of risk budget |
| Consecutive-loss cooldown | 3 losers → 0.5× size + skip next 2 signals |
| Session gap | no new entries in the last 15 min before venue maintenance / funding-settlement stress window |

### 2.8 Statistical release gate (non-negotiable at 3–4 trades/day)

- Purged + embargoed combinatorial CV (embargo ≥ holding horizon), not random split.
- Report: **Deflated Sharpe**, **PBO** (reject if > 0.4), expected max DD from 10k path simulations, and the *minimum track record length* to distinguish edge from noise at 95%: N ≥ (z/IR_per_trade)². With ~70 trades/month you can qualify a strategy in ~6–10 weeks instead of ~2 years. **This is the hidden benefit of the sniper-density goal: faster falsification.**
- Every idea in Section 3 ships with a pre-registered hypothesis + falsification criterion *before* backtest.

---

## 3. THE ULTIMATE SNIPER ENHANCEMENTS (14 FUTURES-SPECIFIC EDGES)

Notation: FR = funding rate per interval; FR_ann = FR × (intervals/day) × 365; OI = open interest (notional, USD-margined); ΔOI = OI_t − OI_{t−n}; z(x) = rolling z-score (21d or 21d-equivalent bars); ADV = 20d avg daily notional volume; CVD = cumulative volume delta; ATR = EWMA true range; ELR = OI_notional / ADV (estimated leverage ratio).

**I1. Funding Z-Score Extreme + Price Stall (carry-weighted fade)**
Hypothesis: funding at |z| > 2.5 marks a crowded one-way book; if price fails to extend (no new high/low in k bars), the crowded side pays to stay and unwinds.
Math: entry bias = −sign(z_FR) when |z_FR| > 2.5 AND |Δprice over k bars| < 0.3×ATR AND |CVD| < threshold (no aggressive continuation). Size ×(1 + 0.25·min(|z_FR|−2.5, 2)). Require EV_net after *negative* carry (you are paid if correct on the fade direction). Veto interplay: if FR flips sign within expected hold, re-underwrite.

**I2. OI/Price Quadrant State Machine**
Classify each bar into: (ΔP>0, ΔOI>0) new longs → continuation, but exhaustion risk accrues; (ΔP>0, ΔOI<0) short covering → weak, fade; (ΔP<0, ΔOI>0) fresh shorts → continuation short; (ΔP<0, ΔOI<0) long liquidation → exhaustion, mean-revert long.
Math: use signed OI delta normalized by ADV: oi_z = z(ΔOI/ADV). Trigger requires quadrant persistence ≥ 2 bars AND quadrant ≠ previous-3-bar quadrant (regime change, not continuation noise). Confidence multiplier from quadrant stability.

**I3. Liquidation Cascade Detection → Air-Pocket Refill**
Proxy cascade intensity (if venue lacks a liq stream): CI = (|ΔOI_neg|/ADV) × (wick/body ratio) × (RV_5/RV_50). Cascade ⇒ CI > 3 and wick > 2×ATR with body < 0.3×range.
Trade: **no entry during cascade** (hard veto, 3-bar cooldown), then fade the overshoot when price reclaims the pre-cascade VWAP anchor and CVD sign flips back. Target = pre-cascade mean; stop = beyond cascade wick + 0.5×ATR. This is the highest-EV, most futures-specific edge on the list.

**I4. Basis & Annualized Premium (perp − index) Mean Reversion + Regime Tilt**
basis_bps = (mark − index)/index × 1e4; basis_ann = basis_bps × 365/holding_days.
Use as (a) a *fade* trigger at |z(basis)| > 2.5 with carry-adjusted EV, and (b) a *directional tilt*: persistently positive basis = long-biased regime (don't short strong uptrends on funding alone), negative/inverted = stress regime (reduce size 50%).
Critical for you: on INR venues the "basis" embeds the fiat premium — decompose before fading (see I5).

**I5. INR Fiat-Premium / Cross-Venue Premium Divergence**
premium_INR = (CoinDCX spot BTC/INR ÷ (Binance BTC/USDT × USDINR)) − 1. This is a *liquidity-gateway* variable, not alpha by itself — but its z-score predicts CoinDCX perp dislocation and venue-specific sweeps.
Math: z(premium_INR, 30d). If z > 2 → local retail bid exhaustion → downgrade long confidence by one tier, upgrade short-side setups with I1/I3. Also a hard veto when |premium| moves > 3σ intra-bar (deposit/payout friction → untradeable pricing).

**I6. Liquidity Sweep / Stop-Hunt Bar Pattern (microstructure, not retail)**
sweep = pierce(prior swing by ≤ 0.35×ATR) AND close back inside range AND volume > 2× ADV-bar AND volume-delta sign opposite to the pierce direction (absorption).
Score: S = 0.4·(pierce_depth/ATR) + 0.3·(absorption_ratio) + 0.3·(reclaim_speed in bars⁻¹). Enter on close of reclaim bar; stop beyond sweep wick; TP1 at 1R, TP2 at 2.2R. Requires trade-side classification (tick rule / Lee–Ready) to build CVD — see I7 dependency.

**I7. Order-Flow Imbalance: CVD, Taker Ratio, Microprice**
If L2 depth is unavailable on CoinDCX (verify!), substitute: taker_buy_ratio = buy-volume/total (per interval), and CVD built from tick-rule classification.
Signals: OB_z = z(taker_buy_ratio − 0.5); divergence flag = price makes new extreme while |CVD| fails to (sign mismatch) → exhaustion, feeds I3/I6 confirmation. Microprice variant if depth exists: micro = (bid×ask_qty + ask×bid_qty)/(bid_qty+ask_qty); trade when (micro − mark)/spread > k over n ticks.
RAM cost: O(1) incremental counters only.

**I8. Volatility Regime Machine + Vol-Targeted Sizing**
EWMA-RV (λ=0.94 on 15m returns) + RV_5/RV_50 ratio. States: COMPRESSED / TRENDING / CHAOTIC.
- COMPRESSED (RV_5/RV_50 < 0.5, bandwidth squeeze) → arm breakout entries, size ×1.0.
- TRENDING → continuation only, size ×1.0.
- CHAOTIC (RV > 3× baseline) → stops too wide to size meaningfully: size ×0.5 or veto.
Sizing: notional ∝ target_vol / RV (this *is* your volatility target governor from §2.4). Stop distance = c × ATR with c from vol-of-vol so stops sit outside noise (target stop-hit rate ≤ 38%).

**I9. Estimated Leverage Ratio & Fragility Index**
ELR = OI_notional / ADV_20d; FRAG = z(ELR) × z(ΔOI) × z(FR_ann). High FRAG ⇒ thinner cushion to a cascade ⇒ wider required stops, smaller size, and a *bias toward* I3-style post-cascade trades rather than continuation.
Use as a continuous position-size scalar: size ×= 1/(1 + 0.35·max(0, FRAG − 1.5)).

**I10. Cross-Venue Lead–Lag (Binance leader, CoinDCX follower)**
Compute cross-correlation of 1s returns at lags τ ∈ [−5s, +5s] over rolling 1d; if Binance leads by τ* with stable sign, CoinDCX entries take confirmation only when the leader's move agrees within τ* + tolerance. Also emits the *divergence* signal (leader up, follower flat) as a mean-reversion candidate. Requires timestamp quantization to 1s buckets and a sync-offset estimator. RAM: fixed lag vector, O(1).

**I11. Funding-Settlement & Session Seasonality (partial pooling, not curve-fitting)**
Funding timestamps create predictable positioning pressure in the 15–30 min pre-settlement. Model edge by (hour × weekday × venue) with hierarchical shrinkage toward the global mean (shrinkage weight ∝ n/(n+k)). Trade only cells with n ≥ 30 historical observations and posterior edge > hurdle. This is a *multiplier*, never a standalone signal.

**I12. Composite Confidence & Per-Strategy Bayesian Shrinkage (the C in §2.3)**
Per-strategy posterior: Beta(α₀ + wins, β₀ + losses), updated per closed trade; weight w_s ∝ posterior mean × (1 − decay^age). Strategy whose posterior IR < 0 for 30 trades is auto-disabled (not re-tuned) for 100 trades. This is what makes "3–4/day high-probability" *mean something*: C is calibrated, monitored for calibration drift monthly.

**I13. Asymmetric Target Construction + Chandelier Trailing**
TP1 = 1.0R (exit 50%, move SL to entry + ε where ε = round-trip fee + 1 funding interval carry + 0.25×ATR). TP2 = 2.2R or trail with chandelier (3×ATR from highest high since TP1) for the remainder. Hard structural rule: require R:R ≥ 1.8 pre-trade, and require that p (posterior) satisfies p·R − (1−p) > hurdle ⇒ minimum p = (1 + cost_bps/R_bps) / (R_bps + 1). No trade passes on conviction alone if the arithmetic doesn't.

**I14. Carry-Adjusted Directional Tilt + ADL/Queue Awareness**
Net directional prior = sign(−FR_ann) scaled by |z(FR_ann)| (fade the paying side) blended with basis tilt (I4) and regime (I8). Additionally: monitor ADL/queue indicator and opponent-position lights; if in the top band, cap notional at 50% and prefer the direction that *reduces* queue exposure. Also veto into quarterly settlement windows and venue maintenance.

**Prioritization snapshot (full matrix in §4.5):** I1, I2, I3, I4, I9 → Phase 3 (data exists via ccxt: funding, OI, mark/index, candles). I6, I7, I8 → Phase 4 (need trade-side/depth data — decision gate). I5, I10, I11 → Phase 5. I12, I13, I14 → Phase 3–6 (pure logic, no new data).

---

## 4. IMPLEMENTATION ROADMAP

### 4.1 New data contracts (subjects, all msgpack + versioned)

    v2.tick.<venue>.<sym>            core NATS, no JS, drop-on-overflow
    v2.funding.<venue>.<sym>         JS durable, 24h retention
    v2.oi.<venue>.<sym>              JS durable
    v2.mark.<venue>.<sym>            core NATS
    v2.liq.<venue>.<sym>             JS durable (if stream exists; else proxy CI from I3)
    v2.depth.<venue>.<sym>           core NATS, L1 only by default
    v2.feature.<agent>.<name>        core NATS, f32 arrays
    v2.signal, v2.veto, v2.risk.ledger, v2.trade.event   JS durable
Backward compatibility: additive optional fields only; `schema_version` in every payload; A4 ignores unknown fields. **No agent is renamed, removed, or merged.**

### 4.2 Futures Veto Engine v2 (A4: 20 hard gates + 6 soft degraders)

Hard gates (REJECT):

| ID | Gate | Condition (placeholder constants) | Data | Stale timeout |
|---|---|---|---|---|
| G01 | Funding against you | side=long and FR_ann > +X% (or short < −X%) | funding | 300s |
| G02 | Funding flip risk | sign(FR) flipped within expected hold AND |FR| > budget | funding hist | 300s |
| G03 | EV hurdle | EV_net < h_min after fees+slippage+carry | A5 | — |
| G04 | OI collapse | ΔOI_15m < −2σ (liquidity withdrawal) | OI | 120s |
| G05 | OI squeeze extreme | z(ΔOI) > 3 AND price at range extreme AND side = counter-trend | OI | 120s |
| G06 | Cascade in progress | CI > 3 (cooldown 3 bars) | OI+vol+wick | 120s |
| G07 | Liquidation geometry | liq_distance < 8 × d_sl | margin model | — |
| G08 | Effective leverage | L_eff > 3.0 or margin util > 25% | risk ledger | — |
| G09 | Basis dislocation | |z(basis_ann)| > 3 or cross-venue premium z > 3 | mark/index | 300s |
| G10 | Mark–last dislocation | |mark − index| > Y bps | mark/index | 60s |
| G11 | Spread/depth | spread > k×ATR or depth_0.5% < min | L1/L2 | 30s |
| G12 | ADV participation | notional > 1% of ADV_20d | ADV | — |
| G13 | Fee/tier | taker×2 + carry > gross edge | A5 | — |
| G14 | Session/liquidity | venue thin-hours window (calibrate) | clock | — |
| G15 | Event veto | A6: macro event < 30 min, maintenance, regulatory/INR rails headline | A6 | — |
| G16 | ADL/queue | opponent queue in top band and direction adds exposure | venue | 300s |
| G17 | Cluster cap | correlated aggregate risk > 1.0% | A0 ledger | — |
| G18 | Loss limits | daily −1.5% / weekly −4% / monthly −8% | A8 | — |
| G19 | Data staleness | any required feed stale > timeout | A1 heartbeat | per feed |
| G20 | Position-state conflict | existing opposite position in same instrument without hedge policy | A8 | — |

Soft gates (DEGRADE → tier downgrade, size ×0.5, or require C + 0.05):
`S1` vol regime CHAOTIC (I8) · `S2` FRAG high (I9) · `S3` quadrant instability (I2) · `S4` calibration drift of C · `S5` consecutive-loss derate · `S6` low-liquidity instrument probation.

Every REJECT logs: gate_id, measured value, threshold, distance-to-threshold, signal_id → this log *is* the future feature set for gate calibration.

### 4.3 Agent responsibility diff (no architecture change)

| Agent | Additions |
|---|---|
| A0 Orchestrator | Risk ledger, σ_d budget, correlation clusters, signal budget governor, phase flags |
| A1 Feed Steward | Futures feeds (funding, mark, index, OI, depth, liq proxy), staleness heartbeats, quote-currency normalization (INR vs USDT) |
| A2 Alpha Researcher | Feature store v1 (I1–I14), strategy registry S1–S8 as plug-ins, posterior shrinkage (I12) |
| A4 Risk & Veto | Gate table §4.2, soft degraders, margin/liquidation geometry model |
| A5 Cost Model | Fees + funding carry + slippage-by-depth + ADL/borrow → EV_net and h_min |
| A6 News | Event veto calendar, venue maintenance, INR rails / regulatory watch |
| A7 Watchdog | RSS ladder, feed-staleness alarm, GC-pause monitor, degraded-mode actuator |
| A8 Trade Tracker | side, isolated margin, reduce-only brackets, partials, BE+ε, trailing, funding accrual P&L, R-multiples |
| A9 Telegram | Tier + C + r + L_eff + d_sl + EV_net + veto reason on every signal (auditability) |

### 4.4 Phase plan (each phase: entry criteria → exit criteria → rollback)

- **P0 (D0–5) Measure, don't build.** RSS/latency/msg-rate instrumentation; baseline soak 72h; build futures backtest harness with *realistic* funding accrual, mark-price liquidation, tiered MM, taker+maker fees, depth-based slippage, ADL. Exit: per-agent RSS table published; harness reproduces 3 known trades within 5%.
- **P1 (D5–12) Data plane.** Futures feeds via `mcp-ccxt` (funding rate history, mark/index, OI, L1 depth, candles); venue/quote normalization; A1 heartbeat; memory hardening (§1.3–1.6) + GC policy live. Exit: 48h at < 280MB peak, 0 stale-feed incidents, tick loss counter < 0.1%.
- **P2 (D12–20) Risk core.** A5 v2 cost model, A4 v2 gates (all 20 + 6 soft), A8 v2 state machine, A0 risk ledger + governors. **No new alpha yet.** Exit: gate firing rate sane (no veto storm, no silent pass), paper P&L matches exchange statement within fee tolerance.
- **P3 (D20–35) Alpha wave 1: I12, I13, I1, I2, I4, I9.** These need only data you already get. C-score + tiered sizing live in paper mode. Exit: ≥ 150 paper trades, PBO < 0.4, deflated Sharpe > target, calibration monotone.
- **P4 (D35–50) Alpha wave 2: I8, then I6/I7 *only if* data-quality gate passes** (L2 depth or reliable trade-side classification on CoinDCX). Hard dependency; if it fails, ship I8 + I3-proxy and defer. Exit: microstructure features add ≥ 5% OOS EV, else reverted.
- **P5 (D50–65) Alpha wave 3: I3 (liq cascade), I5 (INR premium), I10 (lead–lag), I11 (seasonality), I14 (ADL).** Exit: each idea independently falsifiable; kill-list published.
- **P6 (D65–80) Live graduation.** T3-only (0.20%), 1 position max, 2-week qualification against kill criteria; then T2; T1 only after 200+ closed trades with calibration intact.

### 4.5 Prioritization matrix (impact × effort × data availability)

| Idea | Edge impact | Effort | Data ready? | Ship in |
|---|---|---|---|---|
| I12 C-score / shrink | Very high | Low | Yes | P3 |
| I13 R-multiple targets | High | Low | Yes | P3 |
| I1 Funding z-score | High | Low | Yes | P3 |
| I2 OI quadrants | High | Med | Yes | P3 |
| I9 ELR / FRAG | Med-High | Low | Yes | P3 |
| I4 Basis / premium | High | Med | Yes | P3 |
| I8 Vol regime + vol-target | High | Med | Yes | P4 |
| I3 Liq cascade | Very high | Med-High | Partial (proxy) | P5 |
| I7 Order-flow delta | High | Med | **Gate: verify** | P4 |
| I6 Sweep/absorption | High | Med | Needs I7 | P4 |
| I5 INR premium | Med-High | Low | Yes | P5 |
| I10 Lead–lag | Med | High | Yes | P5 |
| I11 Seasonality | Med | Low | Yes | P5 |
| I14 ADL / carry tilt | Med | Med | Partial | P5 |

### 4.6 Explicit DO-NOT list

- Do NOT loosen any gate to hit 3–4/day. Count is an output.
- Do NOT raise per-trade risk to fund frequency.
- Do NOT use cross-margin; do NOT rely on VPS-side SL only.
- Do NOT backtest without funding, mark-price liquidation, and tiered MM — it will show a fake Sharpe.
- Do NOT add RAM-heavy features before the §1.7 GC/pooling policy is measured.
- Do NOT trade during data staleness, settlement windows, or when the INR premium is 3σ (G09/G19).

### 4.7 Kill criteria (auto, enforced by A0)

Flat + halt on: daily −1.5%, weekly −4%, monthly −8%; 3 consecutive losses → 0.5× size + skip 2; calibration drift of C > 10% → revert to T3; RSS > 320MB sustained 60s → degraded mode; any feed stale > timeout → no new entries; slippage realized > 1.5× modeled for 10 trades → pause and re-fit A5.

---

## APPENDIX A — OPEN QUESTIONS FOR YOU (answers change the math)

1. Exact CoinDCX perp specs: funding interval & cap, MM tiers, ADL indicator availability, liq stream, L2 snapshot rate, min notional.
2. Is there a testnet / paper mode for CoinDCX futures? (Determines P3–P6 timeline.)
3. Current per-agent RSS and msg/s measured numbers (to calibrate §1.2).
4. Executed-trade log with fills + fees + funding paid (to calibrate slippage and realized σ_R).
5. Intended account equity and max tolerable drawdown (converts §2.7 percentages into hard notional caps).

## APPENDIX B — METHOD NOTE

All constants here are placeholders. Every phase has a falsification criterion and a rollback; nothing ships on a backtest alone. This is a research document, not financial advice — leveraged perps can liquidate an account faster than any veto engine can react, which is exactly why §2.5 caps effective leverage and §4.7 forces flat-on-breach.