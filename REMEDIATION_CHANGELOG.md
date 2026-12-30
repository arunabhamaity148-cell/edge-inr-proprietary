# REMEDIATION CHANGELOG

## Stage 1 — confirmed P0/P1

- Fixed min-SL veto so Candidate entry zone is used.
- Manual fills now require a PENDING, unexpired signal, reject prices beyond SL, reject >10% mid deviation, and refuse to claim success if SQLite write fails.
- Tracker rejects a second fill on an already ACTIVE trade and keeps the original entry.
- Replaced deprecated `uvloop.install()` with event-loop policy setup.
- Fixed editable install package discovery.
- Closed short-lived sqlite3 connections in veto persistence, shadow outcomes, and MFE/MAE.
- Ingest heartbeats report DEGRADED on stale feeds; watchdog fails closed on stale Binance ingest.
- NATS ping failure no longer returns 0 ms.
- Corrected CoinDCX quantity steps for ADA, UNI, AAVE, AVAX from the 2026-12-30 public instrument snapshot.
- Expanded CoinDCX ingest pair list from 4 to 15 after confirming those instruments are listed.
- Added CoinDCX feasibility block to signal cards. Missing CoinDCX price is labeled UNVERIFIED.
- Logged previously silent MFE and shadow-summary failures.
- Aligned numpy requirement with `requirements.txt`.

## Tests

- Updated 19 stale tests to current documented/configured behavior without loosening gates.
- Added `tests/test_audit_stage1_regressions.py`.
- Result: 390 passed under warnings-as-errors.

## Follow-up after live deploy

- S4 remains shadow-only in code even though `ab_s4_enabled` stays true.
- Strategist now passes the computed 4h OI delta into S4 and records it on the shadow candidate.
- Telegram and tracker refuse S4 live handling.
- Features/strategist heartbeats can report DEGRADED.
- Binance feed staleness is measurable.
- CoinDCX cards print SKIP THIS TRADE when feasibility checks fail or price is unverified.
- Tests after this follow-up: 398 passed.

## Not done

- No strategy was disabled or re-optimized.
- No automatic execution was added.
- No production `.env` or database was touched.
- Walk-forward / Monte Carlo research stack was not added; there is no candle archive in-repo to validate it.
- Remaining NATS durability and live VPS measurements stay open.
