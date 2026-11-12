# EDGE/INR Build Log

## Phase 0: Contract Freeze
- Status: COMPLETE
- Verified: `edge/bus/schemas.py`, `edge/bus/subjects.py`, `edge/config.py`, `config/edge.yaml`.
- All schemas, subjects, and config validation logic frozen and passing py_compile.


## Phase 1: Plumbing & Observability
- Status: COMPLETE
- Verified: `edge/bus/nats_client.py`, `edge/common/errors.py`, `edge/common/logger.py`.
- Features: Async NATS with exponential backoff & in-memory simulation fallback, fail-closed decorator with NO_SIGNAL return, JSON logger and cross-platform RSS memory sampler (<85% MemoryMax).

## Phase 2: Ingestion & Ring Buffer Storage
- Status: COMPLETE
- Verified: `edge/store/ring.py`, `edge/store/parquet_writer.py`, `edge/ingest/binance.py`, `edge/ingest/coindcx.py`.
- Features: O(1) circular ring buffer (`Ring`) with float32 storage, daily partition Parquet writer (`data/parquet/{venue}/{symbol}/{yyyy}/{mmdd}.parquet`), Binance multi-stream WS with sequence gap detection and stale-mask flagging, CoinDCX WS stream with REST candle fallback and mock simulation.

## Phase 3: Features & Regime Classification
- Status: COMPLETE
- Verified: `edge/features/indicators.py`, `edge/features/regime.py`.
- Features: Closed-bar indicators (EMA, ATR, RVOL, RSI, MACD, BB Bandwidth, VWAP) using pure NumPy (zero pandas), robust median/MAD winsorized z-score calculation, and deterministic 3-state regime classifier (`RegimeClassifier` -> `TREND_UP`/`TREND_DOWN`/`CHOP`, `VOL_LOW`/`VOL_MED`/`VOL_HIGH`).

## Phase 4: Proprietary Strategies (S1-S4)
- Status: COMPLETE
- Verified: `edge/strategies/s1_basis.py`, `s2_sweep.py`, `s3_coil.py`, `s4_positioning.py`.
- Features: Exact Blueprint §2 Entry/SL/TP/invalidation algorithms:
  - S1 (BASIS-SNAP): Cross-venue INR basis reversion (premium_z <= -2.0 Long, >= +2.0 Short) with 1.5x ATR stops and TP1/TP2.
  - S2 (SWEEP-FAIL): Liquidity pool sweeps with displacement & FVG 50% retest entries, 1.8% SL cap.
  - S3 (COIL-RELEASE): Volatility contraction releases outside 20-bar coil range with RVOL > 1.8.
  - S4 (POSN-FADE): Extreme leverage crowding unwinds (|funding_z| >= 2.0, OI rising >= 5%).
- All strategy scanners output strictly validated `Candidate` msgspec structs with feature vectors and sub-scores.

## Phase 5: News Harvester & Sentiment Lexer
- Status: COMPLETE
- Verified: `edge/news/lexer.py`, `edge/news/harvester.py`.
- Features: Deterministic regex sentiment engine (`NewsLexer`) covering structural adverse terms (hacks, exploits, depegs, bankruptcies, delistings, lawsuits), asset extraction (BTC, ETH, USDT, USDC, BNB, GLOBAL), rolling 10-minute domain velocity tracker, and async RSS poller emitting `NewsEvent` structs with deduplication.

## Phase 6: Veto Engine & Ledger
- Status: COMPLETE
- Verified: `edge/veto/gates.py`, `edge/veto/ledger.py`.
- Features: Full G0-G6 ordered short-circuit gate stack (G0 Hard Kill, G1 Market State, G2 Venue/Rail, G3 Positioning, G4 News, G5 Portfolio Limits, G6 Operational SLAs), Merkle `veto_hash` generation, composite score ladder calculation (0.85 FIRE_FULL, 0.80 FIRE_HALF, 0.75 WATCHLIST, <0.75 VETO), and SQLite audit ledger writing to `veto_log`.

## Phase 7 & 8: Scoring Calibration & Position Sizing
- Status: COMPLETE
- Verified: `edge/scoring/calibration.py`, `edge/risk/sizing.py`.
- Features:
  - Phase 7: $C_{\text{raw}}$ linear combination, monotonic isotonic probability calibration $C_{\text{cal}}$, penalty ladder ($C_{\text{final}} = C_{\text{cal}} \times \prod(1 - p_i)$), and Expected Calibration Error (ECE) metric calculator.
  - Phase 8: After-tax quarter-Kelly position sizer ($b_{\text{net}} = b \times (1 - 0.312)$, $0.25 \times f^*$, 1% default, 2% hard equity cap), 5% ADV volume cap, 10% 1h depth cap, and automatic loss limit breakers (-3% daily, -6% weekly, -10% monthly, 8 consecutive losses).

## Phase 9: Telegram Bridge
- Status: COMPLETE
- Verified: `edge/tg/bot.py`.
- Features: Aiogram 3.x async bot handler, exact Blueprint §4.3 Markdown + Machine JSON signal template formatting, operator command handling (/status, /pause, /resume, /liquidate, /vetolog, /fill, /cancel), and broadcast pipeline respecting manual execution Axiom A1.

## Phase 10: Watchdog & Database Engine
- Status: COMPLETE
- Verified: `edge/store/db.py`, `edge/health/watchdog.py`.
- Features: Asynchronous aiosqlite journal with WAL mode, mmap 128 MB, negative cache -8000, and complete Blueprint §1.7 schema (signals, fills, veto_log, news_events, metrics, calib, config). Independent Watchdog (P9) monitoring 90s process heartbeat gaps, 800 MB RSS ceiling circuit-breaker, and emergency kill-switch broadcasting.

## Phase 11: Research & Stress Backtesting Engine
- Status: COMPLETE
- Verified: `edge/research/backtester.py`.
- Features: Event-driven and Polars-compatible backtester implementing Blueprint §6.2: +90s (+/-60s) human execution delay simulation, 3x cost stress testing (1.50% round trip + square-root slippage), exact Indian VDA tax regime (1% TDS cash freeze + 30% tax + 4% cess with zero loss offset), and validation against Blueprint §6.3 acceptance gates (trades >= 150, deflated Sharpe >= 1.5, max DD < 20%, mean post-tax R > 0).

## Phase 12: Deployment Units & Operational Documentation
- Status: COMPLETE
- Verified: `deploy/`, `install.sh`, `docs/runbook.md`, `docs/data-dictionary.md`.
- Features: 7 systemd unit files with cgroup memory isolation (`MemoryMax` budgets: ingest 130M, features 220M, strategist 320M, news 110M, veto 90M, tg 90M, watchdog 40M), kernel memory sysctl configuration, Ubuntu 24.04 automated setup script (`install.sh`), comprehensive operational runbook with incident response procedures, and full schema data dictionary.

## Cross-Platform Compatibility: Windows / Linux uvloop Handling
- Status: VERIFIED & COMPLETE
- Implementation: Centralized `edge/common/loop.py` (`setup_event_loop()`) and safe conditional try-except import blocks across all asynchronous service entry points (`nats_client.py`, `ingest/main.py`, `features/main.py`, `strategies/main.py`, `news/main.py`, `veto/main.py`, `tg/main.py`, `health/main.py`).
- Behavior: Automatically utilizes high-speed `uvloop` on Linux/macOS production VPS instances, falling back gracefully to standard `asyncio` on Windows local development machines with zero runtime errors.

## Post-Deployment Live Node Audit & Full Reconciliation
- Status: COMPLETE & VERIFIED
- Reconciled Live VPS manual hotfixes into repository:
  - Database path permanently set to `/var/lib/edge/edge.db` with safe directory fallback for test environments.
  - All `deploy/*.service` files corrected to use `-m edge.[module].main`.
  - Added `deploy/nats-tunnel.service` for AutoSSH port 4222 forwarding across Oracle Cloud VPS nodes.
  - Updated `install.sh` to install `autossh`, `nats-py`, `aiogram`, and ensure `/var/lib/edge` and `/var/log/edge` with `trader:trader` ownership.
  - Updated `config/edge.yaml` with `/var/lib/edge/edge.db` and `telegram.enabled: true`.
- Zero-Bug Loop Hardening:
  - Wrapped all service main loops (`edge/veto/main.py`, `edge/strategist/main.py`, `edge/news/main.py`, `edge/features/main.py`, `edge/ingest/main.py`, `edge/health/main.py`, `edge/tg/main.py`) in robust `try/except` blocks logging with `exc_info=True` and `await asyncio.sleep(3)` to eliminate crash loops.
- Lead Quant Math Verification (`tests/test_math.py`):
  - Lookahead checks passed for EMA, RSI, and ATR.
  - Robust MAD formula verified ($1.4826 \times \text{MAD}$).
  - Quarter-Kelly sizing verified with 31.2% tax drag and strict 1% default / 2% hard caps.
  - Zero division safety confirmed for zero MAD, zero std, zero volume, and flat price series.
- Telegram Command Parser Overhaul (`edge/tg/bot.py`):
  - Fixed `/calib` empty state with clear warning when insufficient trade data exists.
  - Fixed argument parsing for `/size`, `/sl`, `/tp`, `/fill`, and `/cancel` with helpful instructional messages.
  - Added comprehensive `/help` command guide.
  - Supported `/veto log` and `/vetolog`.
- Comprehensive Benglish Documentation Suite:
  - Created `README.md`, `docs/ARCHITECTURE.md`, `docs/AGENTS_GUIDE.md`, `docs/TROUBLESHOOTING.md`, `docs/TRADING_LOGIC.md`.
