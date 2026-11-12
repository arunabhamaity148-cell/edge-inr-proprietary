Here is the complete 13-Phase Build Roadmap for the EDGE/INR Trading Bot:

[ BUILD PHASES - CODING & ARCHITECTURE ]

P0 - Contract Freeze:
- msgspec schemas (Bar, Tick, Candidate, VetoDecision, NewsEvent, Heartbeat, Kill) frozen + version field.
- NATS subject map finalized.
- config.py validation logic established. 
- GOAL: Prevent circular imports and lock the data structures for the multi-agent system.

P1 - Plumbing & Observability:
- edge/bus/ (connect, reconnect/backoff, subject subscribe, Dead Letter Queue).
- edge/common/errors.py (fail_closed() decorator to convert exceptions into vetoes).
- structlog JSON logging + RSS sampler.
- GOAL: Establish inter-process communication and fail-safe error handling.

P2 - Ingestion:
- Binance WS (kline/depth/mark/funding/forceOrder).
- CoinDCX WS/REST fallback.
- Sequence-gap detection, depth checksum, stale-mask (interpolation forbidden).
- Parquet shard writer.
- GOAL: Reliable, real-time data feeds from both exchanges with integrity checks.

P3 - Features + Regime:
- EMA/ADX/ATR/RSI/MACD (numpy-only, closed-bar only, shift-enforced).
- Robust median/MAD z-scores, premium/basis + FX offset, RVOL, volume profile.
- 3-state regime model (TREND_UP/DOWN, CHOP, VOL states).
- GOAL: Clean, lookahead-free mathematical features for the strategies.

P4 - Strategies S1–S4:
- s1_basis (INR premium reversion).
- s2_sweep_fail (Liquidity grab + displacement).
- s3_coil_release (Volatility contraction expansion).
- s4_posn_fade (Funding/OI crowding fade).
- Entry/SL/TP/time-stop/invalidation logic strictly enforced.
- GOAL: Generate trade candidates with orthogonality (pairwise Spearman < 0.35).

P5 - News + Sentiment:
- news_registry.yaml poller (T1/T2/T3 sources, freshness SLA).
- Deterministic lexer (keyword matching).
- ONNX int8 head (lazy-loaded ML model for sentiment).
- Event schema + TTL + velocity/dedupe.
- GOAL: Ingest and analyze news to provide to the Veto Engine.

P6 - Veto Engine (CRITICAL PHASE):
- G0–G6 ordered short-circuit gates.
- Veto ledger (audit trail).
- Technical vetoes (spread, funding, OI, depth, session, premium).
- Macro blackout windows.
- GOAL: The ultimate fail-safe. If any gate fails, output is NO_SIGNAL. Protects capital at all costs.

P7 - Scoring + Calibration:
- C_raw → isotonic calibration → penalty ladder → C_final.
- Strict 0.85 confidence gate (half-size for 0.80-0.85).
- ECE (Expected Calibration Error) monitor.
- GOAL: Ensure the confidence score accurately reflects real-world win probability.

P8 - Risk + Sizing:
- After-tax quarter-Kelly shrink.
- Strict 1–2% equity cap per trade.
- ADV/depth notional cap, cluster cap.
- Limits ladder (daily -3%, weekly -6%, monthly -10%).
- GOAL: Capital preservation and mathematically safe position sizing.

P9 - Telegram Bridge:
- Signal template (Markdown + Machine JSON).
- Ack protocol (/fill, /sl, /tp, /cancel).
- Commands (/status, /pause, /resume, /liquidate, /equity, /veto log).
- GOAL: Interface for the human to receive signals and manage the bot safely.

P10 - Watchdog + Memmon:
- Heartbeat monitor (90s silence triggers global kill).
- RSS memory breaker (kill process if RAM hits 800MB/880MB).
- Per-process restart logic.
- GOAL: Ensure zero silent failures. The system monitors itself.

P11 - Backtester + WFA:
- Vectorized numpy/polars engine (Backtrader excluded due to RAM).
- 3x cost stress testing, human fill delay simulation, TDS+tax model.
- CPCV (Combinatorially Purged Cross-Validation), Deflated Sharpe, PBO.
- GOAL: Prove the strategies have an edge without overfitting before risking real money.

P12 - Deploy + Hardening + Docs:
- systemd units with MemoryMax limits.
- Preflight clock check, install.sh.
- Runbook, data dictionary, source-registry checklist.
- GOAL: Production deployment on the 2x Oracle VPS with strict OS-level limits.

[ OPERATIONAL PHASE - TESTING ]

P13 - Paper Trading (6 Months Minimum):
- Bot sends signals to a private Telegram channel (no real money).
- Weekly veto/slippage audit; monthly calibration refit.
- GO-LIVE GATE: >= 150 signals, precision >= 55%, ECE <= 0.05, uptime >= 99.5%.
- Only after passing all gates, move to live trading with tiered sizing (0.25% -> 1% -> 2%).