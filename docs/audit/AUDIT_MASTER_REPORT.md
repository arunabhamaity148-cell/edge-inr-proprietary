# AUDIT MASTER REPORT — EDGE | INR Quant

Audit date: 2026-12-30  
Branch: `cursor/institutional-audit-remediation-6a61`  
Runtime used for verification: Python 3.12.3, dependencies from `requirements.txt`  
Production VPS access: **NOT VERIFIED** (no SSH to the live Oracle nodes)

This audit inspected the repository as it exists on `main` at `ad0b89a`, then applied Stage-1 fixes on the branch above. Documentation was treated as a claim, not as evidence.

This report now lives in `docs/audit/`. Operational docs in `README.md` and `docs/` were later rewritten to match the code. Historical findings below describe the docs as they stood during the audit.

## Follow-up S4 finding

With `ab_s4_enabled: true`, S4 candidates could reach Telegram as `FIRE_T1` signals. The YAML comment said shadow-only, but the strategist published whenever the flag was true. Shadow-only is now enforced in code. The flag was not changed.

`delta_oi_4h_pct` and `sweep_failure` did not affect S4 emission. The strategist now supplies the computed 4h OI delta for shadow logging. No undocumented 4h hard gate was added.

## 1. Architecture assessment

The implemented topology matches the dual-VPS design in broad outline:

- VPS-A: `edge-nats`, `edge-ingest`, `edge-features`, `edge-strategist`
- VPS-B: `nats-tunnel`, `edge-news`, `edge-veto`, `edge-tracker`, `edge-tg`, `edge-watchdog`
- Market data: Binance USDT-M WebSocket
- Execution: manual Telegram journal; no exchange order placement code was found
- Bus: NATS JetStream on `127.0.0.1:4222`, AutoSSH forward from VPS-B

Signal lifecycle actually implemented:

`Binance WS → ingest → NATS v2.bar/tick/mark/depth/funding/oi/liq → features → strategist S1–S6 → candidate → veto G01–G20 → tracker PENDING → Telegram card (T2 suppressed when `send_t2_to_telegram=false`) → manual /fill → tracker ACTIVE → TP/SL/close → pnl_ledger`

Loss / duplication / delay points confirmed in code:

| Point | Failure mode | Status |
|---|---|---|
| Core NATS ticks/depth/features | Drop on disconnect; not durable | Remaining |
| JetStream subscribe fallback to core | Durability can silently degrade | Remaining |
| Dual JS + core subscribe with 0.5s payload dedup | Identical payloads inside 0.5s can be dropped | Remaining |
| Ingest publish errors | Logged and dropped | Remaining |
| Heartbeat `status="OK"` while feed stale | Silent healthy appearance | Fixed for ingest |
| Min-SL gate reading nonexistent Candidate fields | Tight stops could FIRE | Fixed |
| `/fill` success reply after DB failure | Journal lie | Fixed |
| Duplicate fill overwrite of entry | Risk math corruption | Fixed |
| CoinDCX ingest limited to 4 of 15 pairs | Execution price often unverified | Config expanded to 15 |
| CoinDCX qty steps copied from Binance | Unexecutable size | Fixed for ADA/UNI/AAVE/AVAX |

## 2. Documentation versus code

Confirmed mismatches:

- README/BLUEPRINT claim `LiveExecutionEngine.execute_order` raises `NotImplementedError`. No such class exists. The safety property still holds because no order-placement call was found, but the cited control is fictional.
- Docs say tracker `MemoryMax` 160M. `deploy/edge-tracker.service` sets 320M.
- Docs say hurdle floors BTC/XAU 65 bps. `config/edge.yaml` has BTC 60 and XAU 25.
- Docs say `min_combined_multiplier` 0.25. Config and code use 0.35.
- Docs describe S1 as CoinDCX vs Binance basis. Recheck: strategist passes both CoinDCX mid and Binance mid into the OU log-basis scanner.
- Docs describe S6 as London/NY DST opening range. Code uses fixed UTC sessions ASIA 00:00, LONDON 07:00, NY 13:30.
- `config.py` CoinDCX default pairs are INR spot symbols; YAML now lists 15 USDT futures pairs.
- `pyproject.toml` previously pinned numpy `<2`; `requirements.txt` pins numpy `>=2`. Aligned to `>=2,<3`.

## 3. Confirmed defects and fix status

See `BUG_REGISTER.md`. Stage-1 P0/P1 items that were confirmed and fixed are listed there with regression tests.

Not fixed in this pass, and still material:

- No demonstrated out-of-sample edge for S1–S6. No live trade sample was available.
- Backtester is a trade-list scorer, not a candle replay of the live scanners.
- NATS has no authentication in `deploy/nats.conf`.
- Watchdog and `/status` still cannot see live VPS RSS from this environment.
- Several bare `except Exception` handlers remain outside the Stage-1 set.
- Ruff reports 164 findings. `verify.py` AST gate passed in this environment; ruff was not on PATH for that script.

## 4. Quantitative assessment

No historical candle archive is in the repository. Strategy profitability is **NOT VERIFIED**. Recommendation: do not treat S1–S6 as proven edge. Keep size small, keep T2 Telegram suppression, and do not loosen gates to raise signal count.

S4 `delta_oi_4h_pct` and `sweep_failure` are unused parameters. Strategist always passes `delta_oi_4h_pct=0.0`. Live S4 uses 15m/45m OI deltas from the microstructure snapshot instead. That is a documentation mismatch, not by itself a crash.

## 5. Security

No live Telegram token or exchange trading key was found in the repository. `.env` is gitignored. NATS listens on loopback only. Telegram admin checks fail closed when `admin_chat_ids` is empty. Residual risks: unauthenticated NATS on the tunneled loopback, install script previously aborted before systemd install, and docs that overstate execution isolation.

The system cannot place exchange orders from the inspected code. Manual execution remains required.

## 6. Production readiness verdict

**NOT PRODUCTION-READY for live capital.**

Reasons:

- Strategy edge is unverified.
- Live VPS memory, disk, tunnel, and feed health were not observed.
- CoinDCX live divergence versus Binance was not measured on the running bots.
- Several distributed-systems failure modes remain.
- Test suite now passes locally (390 passed), which is not production proof.

Paper / SIGNAL_ONLY observation can continue only with the operator treating every card as unverified until CoinDCX price, size step, and skip conditions are checked by hand.

## 7. Next steps

1. Deploy the branch only after a paper soak, and measure RSS on both 1 GB nodes.
2. Confirm CoinDCX ticks arrive for all 15 pairs after the ingest-list expansion.
3. Keep S4 live only if shadow outcomes justify it; `ab_s4_enabled` is currently true in YAML.
4. Build a candle-replay backtest of the actual scanners with CoinDCX fees from the 2026-12-30 public snapshot.
5. Add NATS auth on the tunnel path.
6. Do not enable automatic execution.
