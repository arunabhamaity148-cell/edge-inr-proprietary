# BUG REGISTER

Verification runtime: Python 3.12.3.  
Baseline before fixes: collection aborted under `filterwarnings=error` with 27 errors; with warnings not treated as errors, **19 failed, 364 passed**.  
After fixes: **390 passed, 0 failed** with `-W error`.

Severity: P0 data/signal/security/risk; P1 loss/wrong calc/broken state; P2 reliability; P3 docs.

## Fixed

| ID | Sev | File / function | Defect | Fix | Test |
|---|---|---|---|---|---|
| B-001 | P0 | `edge/veto/gates.py` min-SL gate | Gate read `candidate.entry` / `entry_price`. `Candidate` has `entry_lo`/`entry_hi`. A 10 bp BTC stop evaluated as FIRE_T1. | Use entry-zone midpoint. | `tests/test_audit_stage1_regressions.py::test_min_sl_gate_uses_candidate_entry_zone` |
| B-002 | P0 | `edge/tg/bot.py` `/fill` and button fill | DB write failure was logged, then the user was told the fill was recorded. | Fail closed; reply that the journal write failed. | Existing fill tests plus manual-fill validation path |
| B-003 | P0 | `edge/tracker/tracker.py` `confirm_fill` | Second fill on an ACTIVE trade overwrote `entry_price`. | Reject duplicate fill; keep original entry. | `test_duplicate_fill_does_not_overwrite_active_entry` |
| B-004 | P0 | `edge/tg/bot.py` fill validation | Fill accepted for missing/non-PENDING/expired signals; `_resolve_sig_info` defaulted to LONG BTC. | Require PENDING, TTL, SL side, 10% typo band, known direction/pair. | `test_task2_telegram_db_persistence_and_callback_auth` |
| B-005 | P1 | `edge/bus/nats_client.py` and service mains | `uvloop.install()` DeprecationWarning + `filterwarnings=error` aborted collection (27 errors). | `setup_event_loop()` sets `uvloop.EventLoopPolicy()`. | Full suite collects and passes under `-W error` |
| B-006 | P1 | `install.sh` / `pyproject.toml` | `pip install -e` failed: multiple top-level packages `edge`, `config`, `deploy`. Reproduced. | `[tool.setuptools.packages.find] include=["edge*"]`. Dry-run install succeeded. | Manual `pip install --dry-run -e` |
| B-007 | P1 | sqlite helpers in gates, shadow, mfe_mae | `with sqlite3.connect()` does not close. Confirmed connection remains usable after the `with` block. | `sqlite_connection()` always closes. | `test_sqlite_connection_closes_file_descriptor` |
| B-008 | P1 | `edge/ingest/main.py` heartbeats | Status always `OK` even when last Binance/CoinDCX event was older than stale timeout. | Status `DEGRADED` when lag exceeds stale timeout. | Code inspection + suite |
| B-009 | P1 | `edge/health/watchdog.py` | Watchdog ignored ingest lag/status and only watched heartbeat arrival. | Binance heartbeat `DEGRADED` or lag > 90s triggers kill. | Suite; live soak NOT VERIFIED |
| B-010 | P1 | `edge/bus/nats_client.py` `ping` | Failed ping returned `0.0` ms, which looks healthy. | Return `-1.0` and log warning. | Suite |
| B-011 | P1 | `edge/common/instruments.py` | CoinDCX qty steps for ADA/UNI/AAVE/AVAX did not match public instrument API on 2026-12-30. | Registry updated to live `quantity_increment`. | `test_coindcx_ada_quantity_step_matches_live_spec` |
| B-012 | P1 | `config/edge.yaml` CoinDCX pairs | Only 4 of 15 universe pairs were ingested, while all 15 `B-*_USDT` instruments were present on the public active-instruments list. | YAML pair list expanded to 15. RAM impact on the 1 GB node is NOT VERIFIED. | Config review |
| B-013 | P2 | `edge/strategist/main.py` MFE hook | Bare `except Exception: pass` hid MFE write failures. | Log warning. | Suite |
| B-014 | P2 | numpy pins | `pyproject.toml` numpy `<2` contradicted `requirements.txt` `>=2`. | Aligned to `>=2,<3`. | Import/test run used numpy 2.x |

## Confirmed, not fixed in this pass

| ID | Sev | Item | Evidence | Why not changed |
|---|---|---|---|---|
| B-020 | P1 | JetStream subscribe falls back to core NATS | `nats_client.py` warning path | Changing delivery semantics needs a dedicated replay test with a real NATS server. NOT VERIFIED here. |
| B-021 | P1 | Dual JS+core subscribe 0.5s identical-payload drop | `nats_client.py` dedup window | Same |
| B-022 | P1 | `MCPCCXTClient` hardcoded cache prices | `ccxt_client.py` | Mock fallback is off by default and returns stale zeros; tracker skips non-positive prices. Residual risk if mock flag is enabled. |
| B-023 | P2 | NATS unauthenticated | `deploy/nats.conf` | Loopback + SSH tunnel reduces exposure; auth still recommended. |
| B-024 | P2 | Remaining bare excepts | grep of `edge/` | Not all are silent; several log. Left unless a wrong signal path was proven. |
| B-025 | P3 | Docs claim `LiveExecutionEngine` | README/BLUEPRINT | Fixed in the documentation cleanup: README and BLUEPRINT now state that the class is absent and that no order-placement call exists. |
| B-026 | P1 | S4 unused `delta_oi_4h_pct` / `sweep_failure`; live publish when flag true | `s4_positioning.py`, `strategist/main.py` | Fixed in follow-up: real 4h delta is passed and logged; S4 publication, Telegram, and tracker registration are blocked in code. Flag left true. |
| B-027 | P1 | Strategy edge unproven | no trade sample, no candle archive | Cannot disable solely from code reading; see quant report. |

## Baseline test failures — code vs test

All 19 baseline failures were stale tests relative to current intended config/code, except where noted. Gates were **not** loosened.

| Test | Verdict | Evidence |
|---|---|---|
| `test_gate_b_t3_halving_and_curator_card` | Test stale | Live veto: `VETO_SUBSCORE_FLOOR_RAIL_76.0_LT_80`. Rail floor 80 is in config. |
| `test_soft_degrader_s5_consecutive_losses_derate` | Test stale | Live veto: `SOFT_DEGRADER_FLOOR_0.325_LT_0.35`. Floor 0.35 is current config. |
| `test_soft_veto_firing_with_minor_spread_penalty` and tiers | Test stale | Score 0.696 → WATCHLIST under T2 floor 0.70. |
| `test_xau_tier_ev_hurdle_and_rt_cost` | Test stale / wall clock | Failed at 06:20 UTC with `VETO_XAU_ASIA_DEADZONE`. Test now pins `now_s`. |
| `/why` tests | Test stale | Output uses `/USDT` and `Scanning — no qualifying setup...`. |
| `/fill` HTML test | Test stale + fixture state | Reply uses `<code>`. Fixture was ACTIVE; fill now requires PENDING. |
| basis eps tests | Test stale | YAML `ab_basis_eps_v2: false`; live z uses eps 2.5. Shadow log showed eps 0.5 would be 4.0. |
| funding maxlen | Test stale | Code stores 1440 samples; comment says legacy z still uses last 500. |
| `FIRE_T1` funnel test | Test stale | conf 0.80 → FIRE_T2; T2 suppressed. |
| frozen dataclass / slots mocks | Test stale | Config is frozen; `EWMABetaTracker.update` is read-only on the instance. |
| memory fallback | Test incomplete | `/proc/self/status` still succeeded after patching `get_rss_kb`. |
| S5 test | Test stale | Close 102.1 left z=2.35; reclaim requires \|z\|<2.00. |
| S6 test | Test stale | VWAP 100.0 caused `veto_chase=True`. |

## Test results

- Before, `-W error`: 27 collection errors, 0 executed.
- Before, warnings not errors: 19 failed, 364 passed.
- After, `-W error`: 390 passed, 0 failed.
- Coverage after: 73% of `edge/` statements (`pytest-cov`).
- Uncovered critical paths include service `main()` loops, live Binance/CoinDCX sockets, and real NATS reconnect. Those remain NOT VERIFIED.
