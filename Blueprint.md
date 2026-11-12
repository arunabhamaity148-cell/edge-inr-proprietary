# EDGE/INR — Proprietary Manual-Signal System
## blueprint.md — Single Source of Truth (SSOT)

| Field | Value |
|---|---|
| Doc ID | EDGE-INR-BP-001 |
| Version | 1.0.0 (baseline for build) |
| Author | Ling 3.2 Flash — System Architect |
| Target Runtime | 2026 · Python 3.12+ · Ubuntu 24.04 · 2× Oracle ARM VPS · 1 GB RAM each |
| Venues | Binance (Spot + USDS-M Perps, data/reference) · CoinDCX (INR, execution) |
| Execution | 100% MANUAL via Telegram. **The system never holds keys and never places orders.** |
| Status | HYPOTHESIS LEDGER. Every number in this file is a *prior*, not a fact. §6 exists to falsify it. |

---

## 0. Design Axioms (read before writing a single line of code)

These axioms are the reason every later decision looks the way it does. If you violate one, the build is wrong.

1. **A1 — Manual execution sets the horizon.** A human needs 60–180 s to see, read, and fill. Therefore *any alpha with a decay half-life under ~5 minutes is worthless to this system.* Sub-second cross-exchange arb, queue position, and book imbalance are **data inputs, not strategies**. Every strategy below operates on 1H–24H horizons. This is the single most important constraint and the reason most "bot" ideas are excluded up front.
2. **A2 — Cost floor first, edge second.** CoinDCX spot round trip ≈ taker 0.20%×2 + spread ~0.10% ≈ **0.50%** if INR stays parked on-venue; ≈ **0.90%+** if you on-ramp/off-ramp every trade. Plus 1% TDS per leg (cash-drag, recoverable) and 30% + 4% cess on *gross* gains with **no loss offset** (India VDA regime — verify current law with a CA; do not code tax assumptions without confirmation). Consequence: **minimum expected move ≈ 1.5–2.0%**. That kills scalping by arithmetic, not by opinion. It also forces *low frequency* (3–8 signals/week), which is a feature, not a limitation.
3. **A3 — Fail closed.** Every subsystem's failure mode is "no signal", never "signal anyway". Veto service down → global veto. Feed stale > 60 s → global veto. Telegram ack pipeline degraded → global veto.
4. **A4 — Calibration before thresholds.** "Confidence > 0.85" is meaningless until the score is *calibrated* against OOS outcomes (§3.6). Until the reliability diagram exists, **no live signal may fire**, no matter how good the strategies look.
5. **A5 — No ML in the hot path.** 1 GB RAM, ARM, one human. Deterministic rules + robust stats only in production. ML lives offline in research notebooks on a different machine.
6. **A6 — Every parameter is versioned, logged, and frozen during evaluation.** No hand-tuning after seeing OOS. `[TUNE]` tags in this doc mark parameters the backtest must re-estimate.
7. **A7 — Asymmetry of news.** News may only *veto*, never *trigger*. Positive headlines are not an entry reason.
8. **A8 — Honest limits.** I cannot observe 2026 market microstructure, CoinDCX's current INR-pair availability, or current Indian regulatory posture. I am designing a *falsifiable machine*, not claiming a profitable one. Sections marked `[VERIFY]` must be confirmed against live data in Week 1.

---

## 1. System Architecture & Data Flow

### 1.1 Process map (multi-process, single-purpose, cgroup-limited)

| # | Process | Host | RAM budget | Restart | Purpose |
|---|---|---|---|---|---|
| P0 | `nats-server` | A | 45 MB | always | Control plane + small JetStream (commands, acks) |
| P1 | `ingest.binance` | A | 130 MB | always | Binance WS: klines 1m/5m/15m/1h/4h, depth20, mark price, funding, forceOrder, liquidations |
| P2 | `ingest.coindcx` | A | 120 MB | always | CoinDCX WS tickers/trade stream + REST candles + order book snapshots |
| P3 | `features` | A | 220 MB | always | Tick→bar normalize, robust z-scores, premium/basis, writes Parquet + feature vector |
| P4 | `strategist` | A | 300 MB | always | S1–S4 scanners, regime model, confidence sub-scores → `edge.signal.candidate` |
| P5 | `news.harvester` | B | 110 MB | always | RSS/API polling, dedupe, domain-normalize, persist raw |
| P6 | `sentiment` | B | 150 MB (incl. ONNX ~60 MB) | always | Lexer + quantized ONNX classifier → `edge.news.event` |
| P7 | `veto` | B | 90 MB | always | G0–G6 gate stack, final confidence, publishes `edge.veto.decision` |
| P8 | `tg.bridge` | B | 90 MB | always | Telegram bot: signals, commands, acks, /status |
| P9 | `watchdog` | B | 40 MB | always | Heartbeats, RSS/DB health, kill-switch state, OOM sentinel, page-human |
| — | `research/*` | A (manual) | unbounded-ish, cap 600 MB | on demand | Backtester, calibration, CPCV. **Never runs as a service.** |

**Per-box totals:** A ≈ 815 MB + OS 200 MB ≈ 1.0 GB → tight, enforced by `MemoryMax`. B ≈ 480 MB + OS 200 MB → comfortable. This asymmetry is *why* the split is where it is.

### 1.2 Data flow
[VPS A — "EDGE CORE"] [VPS B — "GATE"]
Binance WS ─┐
CoinDCX WS ─┼─> P3 features ─> Parquet/SQLite ─> P4 strategist
| (ring buffers, float32) |
| | candidate (64-float vector + meta, ~2 KB)
| v
| NATS (TLS, NKeys) <-------------------+
| edge.signal.candidate --------------->| P7 veto
| edge.veto.decision <---------------| ├─ G0..G6 gates
| edge.news.event <---------------| ├─ P6 sentiment <-- P5 harvester
| edge.cmd.killswitch <---------------| | RSS/API/lexer/ONNX
| edge.health.beat <---------------| v
| | P8 tg.bridge ──> YOU (Telegram)
└── P9 watchdog (independent path) <----------+ P9 watchdog ──> SMS/email
journal.db (SQLite) on B; parquet archive on A; rsync nightly


**Design rule — "Feature Vector over the Wire":** we never stream ticks between hosts. Only (a) ~2 KB candidate JSONs, (b) 90-second heartbeats, (c) commands. Cross-host bandwidth and RAM stay near zero; the two boxes can never share an OOM.

### 1.3 Directory structure
/opt/edge/
├── .env # secrets, tokens (0600, systemd EnvironmentFile)
├── pyproject.toml # pinned; uv/pip --no-cache-dir; no pandas, no scipy full
├── edge/
│ ├── init.py
│ ├── config.py # pydantic-free: dataclasses + YAML, <400 LOC
│ ├── bus/ # NATS client wrapper, schemas (msgspec), retry/backoff
│ ├── ingest/
│ │ ├── binance.py # WS reconnect, seq-num gap detect, depth checksum verify
│ │ ├── coindcx.py # WS + REST fallback, INR pair registry
│ │ └── clock.py # chrony drift check, exchange-vs-local skew, UTC enforcement
│ ├── store/
│ │ ├── ring.py # numpy ring buffers (below)
│ │ ├── parquet.py # daily shards, float32, partition by venue/symbol/day
│ │ └── db.py # aiosqlite, WAL, schema migrations (§1.7)
│ ├── features/ # premium, robust-z, EMA stack, RVOL, compression, OI/funding
│ ├── regime/ # 3-state deterministic regime model (trend/chop/vol)
│ ├── strategies/
│ │ ├── s1_basis.py s2_sweep.py s3_coil.py s4_positioning.py
│ │ └── registry.py # each strategy: id, horizon, required features, schema
│ ├── veto/
│ │ ├── gates.py # G0..G6, ordered, short-circuit, reason codes
│ │ ├── rules.py # [TUNE] params live here, versioned
│ │ └── ledger.py # every veto → row in veto_log (audit + anti-overfit, §3.7)
│ ├── news/
│ │ ├── harvester.py # RSS/API pollers, TTL + freshness SLA
│ │ ├── lexer.py # deterministic keyword/regex engine (zero deps)
│ │ ├── model.onnx # int8 MiniLM head, ~25–90 MB, lazy-loaded
│ │ └── registry.yaml # source registry: url, type, tier, ttl, weight, verify-date
│ ├── scoring/ # confidence formula, isotonic calibration map (§3.6)
│ ├── risk/ # Kelly shrink, vol target, ADV cap, limits ladder
│ ├── tg/ # aiogram 3.x bot, inline-button acks, templates
│ ├── health/ # /healthz, heartbeat, watchdog RPC
│ └── research/ # backtest, CPCV, calibration, drift — NOT a service
├── data/
│ ├── parquet/{venue}/{symbol}/{yyyy}/{mmdd}.parquet
│ ├── cold/ # >90d archives (tar.zst, off-box or same disk)
│ └── edge.db # SQLite (signals, journal, veto_log, metrics, config)
├── deploy/
│ ├── edge-ingest.service edge-features.service edge-strategist.service
│ ├── edge-news.service edge-veto.service edge-tg.service edge-watchdog.service
│ └── sysctl-edge.conf
└── docs/ blueprint.md · runbook.md · data-dictionary.md · source-registry.md


### 1.4 Memory doctrine (non-negotiable)

* **No pandas. Ever.** Polars lazy + `scan_parquet`, and `PL_MAX_THREADS=2`. Convert nothing to pandas.
* **float32 for all features; int64 ms timestamps; int32 symbol IDs.** Halves RAM vs float64.
* **Ring buffers, never growing frames.**

```python
# edge/store/ring.py
class Ring:
    __slots__ = ("buf", "n", "i", "full")
    def __init__(self, cols: int, cap: int):
        self.buf = np.empty((cap, cols), dtype=np.float32); self.n=0; self.i=0; self.full=False
    def push(self, row):                 # O(1), zero allocation
        self.buf[self.i] = row; self.i = (self.i + 1) % self.buf.shape[0]
        if self.i == 0: self.full = True
        self.n = min(self.n + 1, self.buf.shape[0])
    def tail(self, k):                   # newest k rows, newest last, no copy of full buf
        n = min(k, self.n); start = (self.i - n) % self.buf.shape[0]
        idx = (start + np.arange(n)) % self.buf.shape[0]
        return self.buf[idx]
Sizing example: 1 y of 1m BTC OHLCV+flags ≈ 525k × 8 × 4 B ≈ 17 MB. Whole feature store fits in RAM; nothing is "too big to hold".
GC policy: gc.disable() in P1–P4 hot loops; explicit gc.collect() at bar boundaries only; gc.freeze() after warm-up (pinned long-lived objects out of gen2 scanning). Object pools for messages (no per-tick dict churn); msgspec decode (3–5× cheaper than pydantic).
Allocator hygiene: MALLOC_ARENA_MAX=2, PYTHONMALLOC=pymalloc, no fork-bombs, ulimit -n 65536.
Hard RSS circuit breaker in every service: sample ru_maxrss every 5 s; >85% of MemoryMax → flush journal, publish edge.health.degraded, sys.exit(42) (systemd restarts clean instead of the kernel OOM-killing mid-write and corrupting SQLite).
Log discipline: structlog-style JSON, INFO in prod, no price arrays in logs, RotatingFileHandler(10 MB × 5) + journald SystemMaxUse=80M.
1.5 Feed contracts
Binance (reference universe, not execution):

WS combined: btcusdt@kline_1m/5m/15m/1h/4h, btcusdt@depth20@100ms, btcusdt@markPrice@1s, !forceOrder@500ms (liquidations), btcusdt@miniTicker.
REST (1 Hz): /fapi/v1/premiumIndex (funding, mark), /fapi/v1/openInterest, /fapi/v1/ticker/bookTicker, /fapi/v1/liquidationOrders fallback, historical funding/OI for backfill.
Integrity: u (last update id) continuity check, depth checksum validate, gap → resync + mark bars stale=true (stale ⇒ veto, never interpolate).
CoinDCX (execution universe):

WS spot market stream for BTC/INR, ETH/INR, USDT/INR, XRP/INR, SOL/INR, ADA/INR [VERIFY: pair availability and endpoint version — CoinDCX has suspended/changed INR rails before].
REST: tickers, 20-depth, candles (1m/1h/1d), 24h turnover, deposit/withdrawal status, announcement feed.
Derived: premium = mid_BTCINR / (mid_BTCUSDT × mid_USDTINR) − 1, robust-z over rolling 720×1h. Treat as a filter, not an arb quote (USDT/INR books are thin; widen thresholds, never trust < |0.3%|).
Clock: chrony on both boxes; local-vs-exchange skew must be < 1.5 s or service halts. All storage UTC ms. IST used only for session logic.

1.6 Inter-process contract (NATS subjects)
Subject	Pub	Sub	Payload	QoS
edge.signal.candidate	P4	P7	candidate JSON (~2 KB)	at-least-once, JS 1 h
edge.veto.decision	P7	P8, P9	decision + sub-scores + veto ids	JS 24 h
edge.news.event	P6	P7	{id, src, tier, impact, pol, vel, ts, ttl}	JS 24 h
edge.health.beat	all	P9	{proc, rss, lag_ms, last_bar_ts}	core, no JetStream
edge.cmd.killswitch	P8/P9	P4, P7	{state, reason, actor, ts}	JS 7 d
edge.journal.ack	P8	P9	fill/cancel/sl/tp human acks	JS 30 d
Backpressure: candidate queue depth > 50 ⇒ strategist throttles to 1 msg/5 s and raises OVERLOAD_VETO. JetStream limits: 1 stream, file storage, 64 MB cap, 24 h max age.

1.7 SQLite schema (journal on VPS-B; hot data only, monthly attach/partition)
sql
PRAGMA journal_mode=WAL; PRAGMA synchronous=NORMAL; PRAGMA cache_size=-8000;
PRAGMA mmap_size=134217728; PRAGMA busy_timeout=5000; PRAGMA autovacuum=INCREMENTAL;

CREATE TABLE signals(
  sig_id TEXT PK, ts_utc INTEGER, venue TEXT, pair TEXT, dir TEXT, strat_id TEXT,
  entry_lo REAL, entry_hi REAL, sl REAL, tp1 REAL, tp2 REAL, tp3 REAL,
  r_multiple REAL, size_pct REAL, conf_raw REAL, conf_cal REAL, conf_final REAL,
  sub_scores TEXT /*JSON: setup,align,regime,rail,news*/, veto_hash TEXT,
  news_clearance_id TEXT, ttl_s INTEGER, state TEXT /*FIRED|ACKED|FILLED|SL|TP|CANCELLED|STALE*/,
  created_at INTEGER);
CREATE TABLE fills(sig_id TEXT, side TEXT, px REAL, qty REAL, fee REAL, slip_bps REAL, ts INTEGER);
CREATE TABLE veto_log(ts INTEGER, rule_id TEXT, severity TEXT, detail TEXT, blocked_sig TEXT);
CREATE TABLE news_events(id TEXT PK, ts INTEGER, src TEXT, domain TEXT, tier TEXT,
  impact TEXT, pol REAL, vel_10m INTEGER, asset TEXT, ttl_min INTEGER, raw TEXT);
CREATE TABLE metrics(ts INTEGER, rss_kb INTEGER, lag_ms INTEGER, feed_state TEXT,
  n_cand INTEGER, n_fired INTEGER, conf_hist TEXT);
CREATE TABLE calib(bin_lo REAL, bin_hi REAL, n INTEGER, hit INTEGER, calibrated_p REAL);
CREATE TABLE config(k TEXT PK, v TEXT, updated_at INTEGER);
Weekly VACUUM; 90-day retention on metrics; Parquet on A is the source of truth for research.

2. Proprietary Strategies (four orthogonal edges, horizon-matched to A1)
Common machinery for all four:

Regime gate (P3/regime): 3-state deterministic — TREND_UP/TREND_DOWN/CHOP from 4H EMA50 vs EMA200 + slope; VOL_LOW/VOL_MED/VOL_HIGH from 20d RVOL percentile. Strategies declare admissible regimes; mismatch ⇒ no scan.
Robust stats only: z = (x − median) / (1.4826 × MAD), winsorized at ±4, EWM halflife 24 h for slow features. Gaussian z-scores are banned on crypto.
No lookahead: features use bar[i-1] closed; entries on confirmed closes; 1-bar delay enforced in backtest; simulated human fill delay +90 s ± 60 s.
Sub-scores logged per signal; every signal carries veto_hash (Merkle-ish hash of gate states) so a fired trade is auditable.
S1 — BASIS-SNAP (INR premium / cross-venue basis reversion)
Hypothesis: BTC/INR deviates from fair value FV = mid_BTCUSDT × mid_USDTINR × (1+κ) because local INR demand and P2P/rail friction move slowly; deviations beyond ~2σ revert within 6–48 h. This is the only edge that is specific to this exact two-venue setup and uncorrelated with pure price action.
Features: premium_z (720×1h, MAD), usdt_inr_prem (USDT/INR vs Binance USDT/USD, stress proxy), CoinDCX 24 h turnover vs 30 d median, 4H trend state.
Entry (LONG): premium_z ≤ −2.0 (CoinDCX discount) AND 4H TREND_UP AND |usdt_inr_prem| < 1.5% AND depth-within-0.5% ≥ 6× target notional AND session ∉ dead-zone. Limit at last − 0.15%, GTC 30 min; if unfilled and price +0.30% away ⇒ cancel, log NO_CHASE.
Entry (SHORT): mirror at premium_z ≥ +2.0 + TREND_DOWN; only if you already hold the asset on-venue (no naked short, no margin).
SL: first of: price adverse > 1.5×ATR(14,1H); or premium_z ≤ −3.2 (thesis broken = basis stress, not noise); or rail-stress flag.
TP: TP1 at premium_z ≥ −0.6 (70% of size) ≈ 1.5R; TP2 at premium_z ≥ +1.0 (rest) ≈ 2.6R.
Time-stop: 36 h ⇒ close at market if flat-to-adverse; if +1R, trail to BE.
Why this setup: it monetizes Indian retail demand cycles and INR-rail friction, which are slow (hours–days), i.e. exactly the decay profile A1 requires; and it gives the manual trader a second, independent exit logic (premium reversion) that does not depend on price guessing.
Falsification test: OOS median hold PnL < 1.2× round-trip cost, or premium_z IC (Spearman vs forward 24 h return) < 0.02 ⇒ strategy killed, params never retuned.
Expected: 2–6 signals/mo, hit 0.58–0.65, b ≈ 1.6. [TUNE] z thresholds.
S2 — SWEEP-FAIL (liquidity grab + displacement, retest entry)
Hypothesis: sweeps of obvious pools (equal highs/lows, prior-day H/L, IST 09:30 open range, Asia range) that fail to close beyond the pool reverse more often than they continue, when absorption is visible (volume up, close back inside).
Features: pool detection (1H/4H), sweep wick length vs ATR(14,15m), body/range ratio, RVOL(20), FVG size, EMA20/50/200 stack on 1H, funding sign + z.
Trigger: wick beyond pool, body/range < 0.40, close back inside pool, RVOL > 1.5; then confirmation = next 15 m displacement candle (body > 1.5×ATR, close beyond sweep candle extreme) leaving FVG ≥ 0.3×ATR.
Entry: limit at 50% of FVG on retest; if no retest in 8 bars and trend intact, market once (documented slippage).
SL: beyond sweep wick + 0.25×ATR, capped at 1.8% adverse. Never widen.
TP: TP1 1.5R (50%), TP2 prior HTF pool / 3.0R (30%), runner 20% under EMA20(1H) trail.
Filters/vetoes: requires HTF alignment with direction; hard-block ±20 min around Tier-1 macro prints; veto if same-direction funding |z| > 2 (crowded); veto if 1H close < EMA200 for longs.
Time-stop: 36 h; if not +0.5R by 24 h ⇒ SL→BE.
Why chosen: the classic 1-minute sweep edge is unreachable manually (A1); the retest variant decays in 1–6 h, which a human can catch, at the cost of a lower hit rate — an acceptable, explicit trade.
Falsification: OOS mean R ≤ 0 after 3× costs, or > 40% of signals invalidated by the funding-crowding veto (⇒ the edge is a crowding artifact).
S3 — COIL-RELEASE (volatility contraction → expansion)
Hypothesis: realized vol clusters; sustained low-vol contraction precedes directional expansion of magnitude proportional to coil height. Entry at a confirmed 1H close makes latency irrelevant — the ideal manual strategy.
Features: BB(20,2) bandwidth percentile(200) < 15; ATR(14)/price percentile(200) < 15; 20-bar range < 1.0×ATR20 (nesting); volume slope < 0 over 20 bars; |funding| < 0.01% (no positioning bias); 4H regime CHOP.
Trigger: 1H close outside coil range with body > 1.2×ATR(14,1H) and RVOL(20) > 1.8; require 15 m close same direction.
Entry: market at 1H close+90 s (simulated), limit only if within 0.25% of trigger price.
SL: coil opposite edge or 1.2×ATR(1H) beyond entry, whichever tighter; skip if resulting R < 1.5.
TP: TP1 = +1.0×coil height (40%), TP2 = +2.0×coil height (30%), TP3 trail EMA20 1H (30%).
Time-stop: 48 h. Veto: release within ±30 min of Tier-1 macro news; RVOL < 1.8 on the close; BTC 4H drawdown > 8% from 20 d high (trend-capitulation regime ⇒ coils fail).
Why chosen: the only one of the four whose entry event is timestamped on a closed bar, so the human is not racing a clock — highest manual-execution fidelity.
Falsification: expansion magnitude distribution has median < 0.8×coil height ⇒ the "measured move" premise is false here.
S4 — POSN-FADE (funding/OI crowding fade + divergence)
Hypothesis: extreme funding + rising OI with flat price = stacked leveraged positioning; forced unwinds produce fast, high-R moves. This is the cheapest positioning data available on the venue set.
Features: funding_8h robust-z(30 d), ΔOI(1h, 4h), OI-vs-price absorption (ΔOI > +3σ & |Δprice| < 0.5×ATR), mark-vs-last deviation, liquidation burst count from !forceOrder, momentum divergence (price HH vs 1H momentum LH).
Entry (fade, SHORT): funding_z ≥ +2.0 AND OI rising AND 4H momentum divergence AND a failed sweep of highs (S2 geometry, same direction). LONG mirror at funding_z ≤ −2.0.
Confluence bonus: if S1 also agrees (e.g. CoinDCX discount for a long), S_setup gets ×1.15 — but S4 alone never fires without an S2-style price failure. This prevents fading a monster trend on funding alone.
SL: beyond sweep wick / 2.0×ATR(1H). TP: TP1 1.5R (50%), TP2 3.0R (30%), runner to funding-z reversion to ±0.5σ.
Time-stop: 24 h (crowded trades unwind fast or not at all).
Frequency: 1–3/month → used as a conviction multiplier and portfolio-diversifier, not a workhorse.
Falsification: funding-z forward-return monotonicity breaks (quantile 5 vs quantile 1 returns not ordered) ⇒ delete.
Orthogonality requirement: pairwise Spearman correlation of entry timestamps < 0.35 across S1–S4; max 2 concurrent positions; max 1 per correlated beta cluster; alts only via S2/S3 and only with BTC regime confirmation.

3. Veto Layer, News Sourcing & Confidence
3.1 Gate order (short-circuit; first hard veto wins; all results logged)
G0 HARD KILL   : kill_switch=ON · feed stale>60s · clock skew>1.5s · DB/journal unwritable
                 · exchange halt/withdrawal freeze · daily/weekly/monthly loss limit hit
G1 MARKET STATE: RVOL_p95>0.95 · BTC 4H DD>10% from 20d high · stablecoin depeg · INR rail stress
G2 VENUE/RAIL  : depth<6×notional @0.5% · spread>0.35% · premium |z|>3.2 (stress) · session=dead-zone
G3 POSITIONING : same-direction funding |z|>2.0 with same-direction entry · OI spike>3σ + adverse move
G4 NEWS        : §3.5 rules
G5 PORTFOLIO   : 2nd correlated position · exchange balance>25% of allocated capital ·
                 weekly signal count exhausted · notional>ADV cap
G6 OPERATIONAL : human ack latency (p50)>TTL/2 over last 10 · sentiment model degraded ·
                 source freshness SLA breach on Tier-1 source
Any G0/G1/G2 failure ⇒ hard veto, no signal emitted. G3–G6 ⇒ score penalty and/or half-size ladder (§3.6).

3.2 Veto parameter seed values [TUNE — re-estimate in Week 1–4]
Rule	Seed	Rationale
funding_abs_z	> 2.5 hard / > 2.0 penalty	crowding; per-asset, 30 d MAD
oi_spike_1h	> 3σ +	Δpx
rvol_pctl	> 95th	regime break, stops get hunted
btc_dd_4h	> 10% from 20 d high	capitulation tape, SLs cascade
spread_bps	> 35 bps	exit liquidity gone
depth_mult	< 6× notional @0.5%	manual fill will move book
premium_z	> 3.2	INR rail stress, basis won't revert
usdt_inr_prem	> 2%	fiat-rail / depeg stress
macro_blackout	±20 min Tier-1 prints	gap risk, no fills at quoted price
dead_zone	23:00–04:00 IST	thinnest INR books
daily_loss	−3% equity	halt day
weekly_loss	−6%	halt week
monthly_loss	−10%	full stop, human review, recalc all [TUNE]
3.3 News source registry (v1 — machine-readable first, humans for confirmation)
Tier	Source	Type	Poll	TTL	Use
T1	Binance Announcements (+ RSS mirror)	official	60 s	5 min	halt/delist/maintenance → hard veto
T1	CoinDCX status page + announcements	official	60 s	5 min	INR rail/withdrawal freeze → hard veto
T1	Tether / Circle attestations + USDT-INR, USDC-INR order books	official/market	5 min	10 min	depeg → flatten
T1	SEC, CFTC, RBI, MoF/PIB (India), CBDT, ED (India), FCA, ESMA/MiCA	official	10 min	60 min	structural adverse
T1	BLS/BEA/ECB/Fed calendar, CME FedWatch, TradingEconomics	macro	1 h	30 min	blackout windows
T2	CryptoPanic API (importance ≥ 2, curated domains)	aggregator	30 s	5 min	velocity + dedupe backbone
T2	CoinDesk /arc/outboundfeeds/rss/, Cointelegraph /rss, The Block, CryptoSlate, U.Today, CoinGape, Finance Magnates, Bitcoin Magazine, Mint/ET (India, INR-rail & policy)	RSS	60 s	15 min	sentiment + impact
T2	Farside (ETF flows), SoSoValue (flows, rebalances)	HTML/API	15 min	60 min	structural flow context
T2	Coinglass / Binance funding+OI API (cross-check, not news)	API	1 min	5 min	positioning truth
T3	Arkham/Lookonchain/EmberCN-class flow monitors, verified exchange/PM accounts	social	5 min	30 min	veto only, 2-source confirmation required, never entry
T3	Human-curated Telegram/Discord channels	social	manual	—	confirmation only
Registry is a versioned YAML: {id, url, type, tier, freshness_sla, weight, categories, last_ok, fail_count}. Stale source ⇒ degrade news score; stale T1 source ⇒ hard veto (G0/G6). Do not scrape P2P counterparty data or authenticated private channels — public order books and official feeds only; respect ToS/robots.txt; re-validate every endpoint and handle quarterly ([VERIFY]), resolving social accounts by numeric ID, not by name (handles get sold/reused).

3.4 Sentiment classifier (two tiers, RAM-safe)
Tier A — deterministic lexer (always on, ~0 deps): ~400 weighted terms + regex for hack|exploit|bridge|drain|depeg|de-peg|halt|freeze|insolven|bankrupt|liquidat|delist|SEC|lawsuit|sanction|OFAC|rug|withdrawal paused|proof of reserve|circulating supply → impact ∈ {structural, directional, noise} + pol ∈ [−1,1] + asset tags.
Tier B — ONNX int8 head (lazy-load, ~25–90 MB, ~120 MB peak): distilled 3-layer transformer trained in-house on labeled crypto headlines (labels: structural_adverse / structural_favorable / directional / unrelated), validated to ≥ 0.90 precision on structural_adverse (recall secondary — we never trade on news, so false negatives are tolerable, false positives are not).
Fusion: impact = max(lexer, model); velocity = unique_domains(asset, 600 s); pol_sm = EWM halflife 30 min.
Drift monitor: weekly 50-headline human audit; precision < 0.85 ⇒ auto-downgrade to lexer-only and cap S_news ≤ 0.95, requiring conf_final ≥ 0.88 (§3.6 ladder).
3.5 News veto rules (exact)
VETO_NEWS_GLOBAL_90m   if structural_adverse(asset ∈ {BTC, ETH, USDT, USDC, BNB, major exchange}) ≥ 0.70
VETO_NEWS_ASSET_45m    if ≥2 independent domains adverse for signal asset within 300 s
VETO_NEWS_UNVERIFIED_60m if single-source + unverified + keywords ∈ {hack, exploit, insolvent, freeze, drain}
VETO_NEWS_DEPEG        if |USDT/USD − 1| > 0.005 or USDT/INR premium > 2%
VETO_NEWS_MACRO_±20m   if Tier-1 macro print within ±20 min of signal
VETO_NEWS_RAIL_180m    if exchange halt / withdrawal freeze / INR rail notice (T1 source)
"Unverified is treated as true" — deliberate asymmetry (A7). Positive news never raises the score above its pre-news ceiling; it may only un-block after an adverse veto expires.

3.6 Composite confidence — formula, calibration, and the 0.85 gate
C_raw = 0.30·S_setup + 0.20·S_align + 0.20·S_regime + 0.15·S_rail + 0.15·S_news
C_cal = isotonic(C_raw)                     # fit on expanding OOS only, refit monthly
C_final = C_cal × Π(1 − penalty_i)          # G3..G6 penalties; G0..G2 ⇒ 0

FIRE iff:  C_final ≥ 0.85
       AND EV_after_tax ≥ +0.25R
       AND n_signals_this_week < 8
       AND all hard gates clear
       AND signal_age < TTL (TTL = 300 s @15m-strategy, 900 s @1H-strategy)

Ladder:   C_final ≥ 0.85 → full size
          0.80–0.85     → half size, requires manual /confirm
          0.75–0.80     → watchlist only (logged, never sent as tradeable)
          < 0.75        → discarded, kept for calibration
Why 0.85 (and why it is provisional until calibrated): with India's after-tax payoff — win nets b·(1 − 0.312) where b ≈ 1.6R ⇒ ≈ 1.10R, loss = 1R, cost c ≈ 0.2R — break-even requires
p ≥ (1 + c) / (1 + b(1−t) + 1) ≈ 0.57.
The 0.85 cut is the score level at which the calibrated OOS conditional win rate must clear ≈ 0.60 with EV ≥ +0.25R after costs and tax drag, giving a 2× margin over the 0.57 break-even. It is a derived operating point, not a magic number — which is why A4 blocks all live firing until the reliability diagram and ECE ≤ 0.05 exist. If calibration shows 0.85 yields < 2 signals/week, move the ladder, never the gate logic: 0.80 + half size.

Sub-score definitions (all logged per signal, all recalibratable):

S_setup — geometry quality (sweep depth, FVG/ATR ratio, compression ratio, |premium_z|).
S_align — HTF EMA stack + slope + position vs 1H VWAP/anchor.
S_regime — regime-model fit (vol state, trend strength, BTC-beta breadth).
S_rail — executability: depth, spread, session, premium, withdrawal status, ack latency history.
S_news — 1 − (structural penalty + velocity penalty + source-freshness penalty).
3.7 Anti-overfit control on the veto layer
Monthly audit: for every veto rule, compute blocked-signals' hypothetical PnL. If a rule blocked ≥ 5 signals that would have been ≥ +1.5R net, flag for review, do not auto-remove (survivorship bias cuts both ways); require 2 independent reviewers and a fresh OOS fold before relaxing. Vetoes are allowed to be wrong more often than entries — their job is tail risk.

4. Risk Management & Telegram Contract
4.1 Sizing (after-tax Kelly, heavily shrunk, cap-bound)
b_net  = b × (1 − 0.312)                 # after-tax payoff multiple (VERIFY rates w/ a CA)
f*     = (p·b_net − q) / b_net           # p, q from CALIBRATED score, not gut
f_used = clamp(0.25 × f*, 0, 0.02)       # quarter-Kelly, hard cap 2% of equity
risk₹  = min(f_used × equity, 0.01 · equity)          # 1% default per trade
notional = risk₹ / |entry − sl| / entry               # distance-based
notional = min(notional, 0.05 · 20d_median_volume, 0.10 · ADV_1h_depth_0.5%)
aggregate_open_risk ≤ 2%   ·   per-beta-cluster ≤ 1%   ·   single venue ≤ 25% of capital
Kelly binds almost never (the 1–2% caps do). Kelly's real job here is as a veto: f* ≤ 0 ⇒ no trade, regardless of confidence. Vol-target: if 20 d RVOL > 3× baseline, halve all sizes.

4.2 Limits ladder & kill switches (Telegram, persisted in SQLite, survive restart)
Command	Effect	Who
/pause	freeze new signal emission; existing SLs/TPs still tracked	human
/resume	re-enable; requires /status green	human
/liquidate	emergency: emit FLAT ALL instructions + rail checklist; set kill=ON	human
/size 0.5	override risk %	human
/status	feeds, lag, RSS, kills, open positions, day/week/month P&L vs limits	human
/fill, /sl, /tp, /cancel <price>	journal acks → R-multiples, slippage stats	human
/veto log	last 20 vetoes + rule ids	human
/calib	current reliability/ECE, last fold stats	human
Automatic (no human needed): daily −3%, weekly −6%, monthly −10%, 8 consecutive losses, avg slippage > 35 bps or adverse-fill rate > 25%, feed stale > 60 s, T1 news source stale > SLA, heartbeat gap > 90 s → all force kill=ON + Telegram page.

4.3 Signal message (Markdown, exact template)
🚨 SIGNAL  #2026-0147  ·  TTL 300s
Pair: BTC/INR (CoinDCX spot)      Strat: S2-SWEEP (v3.1)
Dir: LONG
Entry zone: 5,198,000 – 5,204,000 INR   (limit @ last −0.15%, GTC 30m)
SL: 5,052,000 INR   (−2.80% · 1.5 ATR + wick buffer)
TP1: 5,447,000 INR (+4.80%, 50%)   TP2: 5,662,000 INR (+9.60%, 30%)   TP3: trail EMA20 1H (20%)
Risk: 1.00% equity → notional ₹1,84,000 (ADV cap OK · depth 11.2×)
Confidence: 0.92  [setup .94 · align .90 · regime .88 · rail .86 · news .97] (calibrated)
Veto hash: 7f3a…c1  ·  News clearance: N-8841 (0 structural, 2 noise)
Reason: 15m sweep of equal lows failed + displacement FVG 0.42 ATR; 1H EMA20>50>200;
        funding z +1.1 (not crowded); CoinDCX premium −0.4% (not stressed); no Tier-1 print ±20m.
Invalidation: 1H close < 5,030,000 OR funding_z > +2.5 same dir OR premium_z < −3.2.
Rules: no chase > +0.40% · ack within TTL else void · max 2 open · /pause if in doubt
Machine copy (same message, second block, parse-safe):

json
{"sig_id":"2026-0147","ts":1790000000000,"venue":"coindcx","pair":"BTC/INR","dir":"LONG",
 "strat":"S2-SWEEP","ver":"3.1","entry":[5198000,5204000],"sl":5052000,
 "tp":[5447000,5662000,null],"tp_pct":[0.5,0.3,0.2],"risk_pct":0.01,"notional_inr":184000,
 "conf":{"raw":0.887,"cal":0.901,"final":0.92,"subs":{"setup":.94,"align":.90,"regime":.88,"rail":.86,"news":.97}},
 "veto_hash":"7f3a…c1","news_id":"N-8841","ttl_s":300,"max_hold_h":36,
 "reason":"sweep-fail + FVG + HTF align + funding not crowded + premium calm",
 "inval":["1H close<5030000","funding_z>2.5 same-dir","premium_z<-3.2"],
 "ack":["/fill <px>","/sl <px>","/tp <n> <px>","/cancel"],"expiry":1790000300000}
Ack protocol: /fill, /sl, /tp, /cancel update signals/fills; no ack within TTL ⇒ state STALE (never executed retroactively). Weekly report: hit rate, mean R, EV after tax, calibration ECE, slippage, veto-rule audit (§3.7), drawdown vs limits.

5. Deployment on 1 GB VPS
5.1 Workload split (why)
VPS A "edge-core" — P0 NATS, P1/P2 ingest, P3 features, P4 strategist, Parquet archive, on-demand research. Why here: tick data and compute are RAM-hungry and chatty; keeping them co-located removes cross-host tick traffic entirely.
VPS B "gate" — P5 news, P6 sentiment, P7 veto, P8 Telegram, P9 watchdog, journal DB. Why here: news/sentiment are bursty and model-heavy; isolating them means a headline storm can never OOM the feed path. B holds the only copy of kill_switch truth and the journal.
A→B carries ~2 KB candidates + heartbeats only. If the link dies, B vetoes everything (A3).
5.2 systemd unit (template; one per process, MemoryMax per §1.1)
ini
# /etc/systemd/system/edge-strategist.service
[Unit]
Description=EDGE strategist (S1-S4 scanners)
After=network-online.service nats-edge.service
Wants=network-online.service

[Service]
User=trader
Group=trader
WorkingDirectory=/opt/edge
EnvironmentFile=/opt/edge/.env
Environment=PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 MALLOC_ARENA_MAX=2 PL_MAX_THREADS=2
ExecStartPre=/opt/edge/bin/healthz-preflight.sh
ExecStart=/opt/edge/.venv/bin/python -u -m edge.strategist.main
Restart=always
RestartSec=5
StartLimitIntervalSec=300
StartLimitBurst=5
Nice=10
IOSchedulingClass=best-effort
IOSchedulingPriority=6
MemoryHigh=240M
MemoryMax=320M
MemoryDenyWriteExecute=yes
TasksMax=128
LimitNOFILE=65536
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
ReadWritePaths=/var/lib/edge /var/log/edge
StandardOutput=journal
StandardError=journal
SyslogIdentifier=edge-strategist

[Install]
WantedBy=multi-user.target
bash
sudo systemctl daemon-reload && sudo systemctl enable --now edge-strategist.service
journalctl -u edge-strategist -f -o cat --output-fields=MESSAGE
5.3 Runtime tuning checklist
uvloop installed and asyncio.set_event_loop_policy(uvloop.EventLoopPolicy()) in every async process; aiogram + aiohttp with connection caps (≤8 sockets/host), websockets with max_queue=64 + backpressure drop-oldest.
zram 512 MB + vm.swappiness=10, vm.overcommit_memory=1, vm.dirty_ratio=10, no Docker/agent bloat, no cron storms (all timers inside services), chrony with 3 sources.
Python flags: -X int_max_str_digits=64000, -OO; wheels ARM64-native (polars, pyarrow, onnxruntime); freeze with pip-tools; no transformers/torch on either box.
Parquet: daily shards, zstd, float32, dictionary off for floats; 90 d hot on A, .tar.zst cold after.
SQLite: PRAGMA set in §1.7; WAL checkpoint at 1000 pages; nightly integrity_check + VACUUM monthly; nightly encrypted rsync of /var/lib/edge + Parquet to object storage (retain 90 d).
Health: /healthz per process (feed lag, RSS, last bar ts, kill state); watchdog pages Telegram + SMS/email on: heartbeat gap > 90 s, feed stale > 60 s, MemoryMax hit, DB write failure, veto service restart loop (>3 in 10 min).
6. Testing & Backtesting Protocol (the gate that decides everything)
6.1 Data
Binance: 1m/5m/15m/1h/4h klines + funding + OI + mark + forceOrder, 2019→now. CoinDCX: candles + trades + book snapshots (as far back as API allows) + USDT/INR. Store Parquet; schema in docs/data-dictionary.md; no CSV joins, no manual Excel. Record every gap as a stale mask; gaps ⇒ those windows excluded from stats (never forward-filled).

6.2 Engine rules
Vectorized Polars for screening → event-driven Python for finalists. Mandatory: 3× cost stress test; spread = realized half-spread (not fixed bps); slippage model ∝ √(notional/ADV) + vol; +90 s ± 60 s human fill delay; +2 min and +10 min sensitivity runs; TDS modeled as cash freeze, 30%+cess on gross wins with no loss offset (report pre- and post-tax EV); purge + 5 d embargo around labels; strictly lagged features; symbol/regime-stratified reports.

6.3 Acceptance gates (ALL must pass, on OOS only)
Metric	Gate
Trades	n ≥ 150 across folds, ≥ 30 in worst regime bucket
Mean R (after 3× costs, post-tax)	> 0, 95% CI lower bound > 0
Deflated Sharpe	≥ 1.5
PBO (combinatorially purged CV)	< 0.20
Multiple-testing	deflation applied for every param grid tried (log all grids)
OOS decay vs IS	< 30%
Max DD / duration	< 20% / < 6 weeks
Monte Carlo block-bootstrap (10k)	P(DD > 25%) < 5%
Turnover	≤ 8 signals/week (manual feasibility)
Param sensitivity	plateau, not spike (heatmap; adjacent cells within ±20% mean R)
Calibration	ECE ≤ 0.05, reliability curve monotonic
Cost triple-test	EV stays ≥ +0.10R at 3× costs
6.4 Walk-forward
Expanding window: 180 d train / 60 d test / 30 d stride, embargo 5 d, purge 3 d, ≥ 8 folds; isotonic calibration refit monthly on expanding OOS only; regime must include at least one bear/chop window in every fold set. Retrain cadence: features/re-estimate [TUNE] monthly; never mid-fold.

6.5 Paper trading — 6 months minimum, then staged capital
Gate to live: ≥ 6 months paper, ≥ 150 signals, ≥ 60 simulated fills, all §6.3 gates green, ECE ≤ 0.05, signal→Telegram p95 < 3 s, uptime ≥ 99.5%, zero veto-layer silent failures, human ack rate ≥ 80% within TTL, and a written sign-off that no rule was relaxed after seeing results.
Staged risk: 0.25% → 0.5% → 1.0% → 1.5–2.0%; each tier needs ≥ 30 fills and post-tax EV ≥ 0; any tier failing ⇒ drop back two tiers + root-cause.
Kill-and-research triggers: 8 consecutive losses · DD −10% · 2 consecutive negative months · ECE drift > 0.05 · regime shift (vol percentile +20 pts for 10 d) · any Tier-1 structural news event.
Cadence: daily 5-min /status; weekly veto-audit + slippage audit; monthly calibration refit + source-registry re-validation; quarterly full re-estimation of [TUNE] params and regulatory check (Indian VDA tax/TDS, INR rail rules, exchange terms).
7. Build Order (milestones)
Wk	Deliverable	Exit criterion
1	Data pipeline + clock sync + source registry + [VERIFY] sweep (CoinDCX INR pairs, endpoints, tax)	90 d of clean Parquet; skew < 1.5 s; gap report
2	Features + regime model + SQLite journal + NATS bus	Feature unit tests; no NaN leakage; RSS < 400 MB on A
3	S1–S4 scanners + confidence formula + veto ledger	Candidates appear in DB; every candidate has sub-scores
4	Veto gates G0–G6 + lexer sentiment + Telegram bot (all commands)	Kill-switch round-trip < 5 s; fail-closed verified by pulling the plug
5–6	Backtester + CPCV + cost model + calibration	§6.3 report generated end-to-end, unattended
7–8	ONNX tier-B sentiment + drift monitor + watchdog + runbook	Precision ≥ 0.90 on structural_adverse; 48 h soak with zero restarts
9–32	Paper trading (6 mo min)	§6.5 gates
33+	Staged live capital	Tier ladder, quarterly param re-estimate
8. Runbook highlights
Feed stall → check edge.health.beat, force resync, expect auto-veto (no action needed beyond human confirmation). Telegram down → kill=ON via /liquidate from any channel; if bot unreachable, manual rule: no signal in the last 10 min = no trade, ever. Exchange maintenance window → flatten-before, no new entries, T1 source TTL breach ⇒ G0. RAM pressure → watchdog RSS breaker restarts process; journal flushed first. VPS-B down → A keeps researching, emits nothing.

9. Truths, non-negotiables, and limits
No martingale, no averaging down, no grid, no leverage, no cross-venue hedge with unsettled INR, no trading during maintenance, no LLM/API call in the hot path, no auto-execution (manual by design), no signal without veto_hash + news_clearance_id.
I cannot know 2026's microstructure, regulation, or CoinDCX's product surface. Every threshold here is a prior to be re-estimated, every strategy a hypothesis with a written kill condition. This document's value is that it makes failure small, measured, and reversible — not that it guarantees profit. Crypto can go to zero; INR rails can freeze; exchanges can fail. Never risk capital you cannot lose; cap on-venue balances; keep your own off-exchange custody plan; get Indian tax/regulatory advice from a licensed professional. Nothing here is financial advice.