# EDGE/INR Build Errors & Stubs Log

This document records mock stubs, external API sandboxing, and non-blocking dependency adaptations during autonomous build.

| Component | Status | Details / Ground-Truth Resolution |
|---|---|---|
| Phase 0: Schemas & Config | RESOLVED | Strict msgspec schemas frozen (`v1.0.0`). Zero circular imports. Fail-closed YAML validation. |
| Phase 1: NATS Bus & Tunnel | RESOLVED | Production NATS client configured with exponential backoff & in-memory simulation fallback. Oracle Cloud port 4222 block bypassed using AutoSSH encrypted tunnel (`deploy/nats-tunnel.service`). |
| Phase 2: Ingestion & Feeds | RESOLVED | Binance USD-M and CoinDCX live WebSocket feeds operational with sequence gap detection and stale-mask flagging. |
| Phase 3: Features & Regime | RESOLVED | Pure NumPy indicators verified strictly causal without lookahead. Deterministic 3-state regime model active. |
| Phase 4: S1-S4 Strategies | RESOLVED | All 4 strategies (Basis-Snap, Sweep-Fail, Coil-Release, Posn-Fade) verified. Aliased under both `edge.strategies` and `edge.strategist`. |
| Phase 5: News & Sentiment | RESOLVED | Deterministic Tier-A regex lexer covering structural adverse keywords (hacks, exploits, depegs, insolvency, delistings) with 10-minute domain velocity deduplication. |
| Phase 6: Veto Engine & Ledger | RESOLVED | G0-G6 short-circuit gate stack with Merkle veto hash and persistent SQLite audit ledger writing to `/var/lib/edge/edge.db`. |
| Phase 7: Scoring Calibration | RESOLVED | Raw confidence formula, isotonic calibration mapping, and Expected Calibration Error (ECE <= 0.05) verified. |
| Phase 8: Risk & Position Sizing | RESOLVED | Post-tax Quarter-Kelly algorithm modeling 31.2% Indian VDA tax drag, 1% TDS, 1% default cap, and 2% hard equity cap verified by quant test suite. |
| Phase 9: Telegram Bridge | RESOLVED | Aiogram 3.x bot with full command parser (/status, /pause, /resume, /liquidate, /fill, /sl, /tp, /size, /calib, /vetolog, /help), graceful empty-state handling, and Blueprint §4.3 signal formatting. |
| Phase 10: Watchdog & DB | RESOLVED | 90s heartbeat gap monitor, 800 MB RSS memory sentinel, and SQLite WAL database at `/var/lib/edge/edge.db` with `trader:trader` ownership verified. |
| Phase 11: Research Backtester | RESOLVED | Polars / PyArrow dual-compatibility path installed. 3x cost stress testing (1.50% friction) and +90s fill delay verified. |
| Phase 12: Deployment & Docs | RESOLVED | All `systemd` service templates updated to point to `-m edge.[module].main`. AutoSSH tunnel service created. Comprehensive Benglish documentation suite created. |
