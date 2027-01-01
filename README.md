# EDGE | INR Quant

এটা `SIGNAL_ONLY` প্ল্যাটফর্ম। Binance USDT-M Futures থেকে data আসে, private Telegram-এ signal card আসে, তুই CoinDCX Futures বা Delta Exchange India-তে **হাতে** order দিস। এই কোড কোনো exchange trading API call করে না, order পাঠায় না, auto-execution নেই।

এই README owner-এর মূল নথি। বিস্তারিত command [docs/RUNBOOK_DEPLOY.md](docs/RUNBOOK_DEPLOY.md)-এ। Strategy-র নিয়ম [docs/STRATEGIES_AND_EDGES.md](docs/STRATEGIES_AND_EDGES.md)-এ।

সিস্টেমটা production-ready না। Paper signal দেখে real money দিস না, যতক্ষণ নিচের go-live শর্ত পূরণ না হয়। লাভের প্রতিশ্রুতি নেই।

## ১. সিস্টেম কী, কোথায় চলে

পথটা এমন:

`Binance Futures data` → scanner → veto → private Telegram → তুই CoinDCX / Delta India-তে হাতে order।

দুটো 1 GB VPS:

| Host | কাজ | Services |
|---|---|---|
| `amd-micro-1` (VPS-A, Core) | data, feature, scanner | `edge-nats`, `edge-ingest`, `edge-features`, `edge-strategist` |
| `amd-micro-2` (VPS-B, Gate) | news, veto, paper track, Telegram | `nats-tunnel`, `edge-news`, `edge-veto`, `edge-tracker`, `edge-tg`, `edge-watchdog` |

NATS শুধু `127.0.0.1:4222`-এ শোনে। VPS-B `nats-tunnel` দিয়ে সেখানে পৌঁছায়। Live code `/opt/edge`, Python `/opt/edge/.venv`। Unit file copy করিস না।

### Owner-এর live user আর path

নিচের টেবিল owner-এর live host থেকে, [docs/RUNBOOK_DEPLOY.md](docs/RUNBOOK_DEPLOY.md)-এর ownership table-এর মতো। Repo-র `deploy/*.service`-এ VPS-B unit এখনও `User=trader` লেখা। Live host-এ `ubuntu` দেখা গেছে। `chown`-এর আগে সবসময় চালা:

```bash
systemctl show -p User <unit>
```

| Host | Unit | Live user | Path |
|---|---|---|---|
| `amd-micro-1` | `edge-nats` | `edge` | `/var/lib/edge/jetstream` |
| `amd-micro-1` | `edge-ingest`, `edge-features`, `edge-strategist` | `trader` | `/opt/edge/data`, `/var/lib/edge/parquet` |
| `amd-micro-1` | `edge-strategist` | `trader` | `/var/lib/edge/edge.db`, `edge.db-wal`, `edge.db-shm` |
| `amd-micro-2` | `edge-news`, `edge-veto`, `edge-tracker`, `edge-tg`, `edge-watchdog` | `ubuntu` | `/var/lib/edge` |
| `amd-micro-2` | `nats-tunnel` | `trader` | AutoSSH tunnel to VPS-A NATS |

amd-micro-1-এ `edge-strategist` (`trader`) `/var/lib/edge/edge.db` লেখে। WAL mode-এ directory-তেও write লাগে। যে fix কাজ করেছে: `/var/lib/edge` → `ubuntu:trader`, mode `775`; `edge.db` → `trader`; `jetstream` → `edge:edge`; parquet → `trader:trader`। amd-micro-1-এ `chown -R` দিয়ে পুরো `/var/lib/edge` বদলাস না।

## ২. A–Z file map

নিচের তালিকা এই repo-র আসল tree থেকে। `__pycache__`, `.venv`, `.pytest_cache` বাদ।

### Root

| Path | কাজ |
|---|---|
| `README.md` | এই মূল নথি |
| `install.sh` | VPS role অনুযায়ী provision |
| `pyproject.toml` | package, pytest, ruff |
| `requirements.txt` | runtime dependency |
| `requirements-dev.txt` | test dependency |
| `.gitignore` | কোন file git-এ যাবে না |
| `.gitattributes` | git attribute |
| `config/` | live YAML |
| `data/` | local SQLite। `data/*.db` gitignore |
| `deploy/` | systemd unit, NATS, sysctl। Live-এ copy করিস না |
| `docs/` | operator docs |
| `edge/` | পুরো Python package |
| `tests/` | pytest |
| `.agents/` | local agent tooling। `.gitignore`-এ আছে, bot runtime না |

`.agents/`-এর ভিতরে `agents/`, `hooks/`, `rules/`, `scripts/`, `skills/audit/`, `skills/scaffold/`। এগুলো bot চালায় না।

### `config/`

| Path | কাজ |
|---|---|
| `config/edge.yaml` | সব flag, risk, budget, pair list |
| `config/macro_calendar.yaml` | CPI / FOMC / NFP calendar |

### `deploy/`

| Path | কাজ |
|---|---|
| `deploy/edge-nats.service` | VPS-A NATS unit template |
| `deploy/edge-ingest.service` | ingest unit template |
| `deploy/edge-features.service` | features unit template |
| `deploy/edge-strategist.service` | strategist unit template |
| `deploy/nats-tunnel.service` | VPS-B tunnel unit template |
| `deploy/edge-news.service` | news unit template |
| `deploy/edge-veto.service` | veto unit template |
| `deploy/edge-tracker.service` | tracker unit template |
| `deploy/edge-tg.service` | Telegram unit template |
| `deploy/edge-watchdog.service` | watchdog unit template |
| `deploy/nats.conf` | NATS listen আর JetStream |
| `deploy/sysctl-edge.conf` | kernel tuning |
| `deploy/.env.example` | env নমুনার খালি template |

### `docs/`

| Path | কাজ |
|---|---|
| `docs/README.md` | শুরুর মানচিত্র |
| `docs/ARCHITECTURE.md` | NATS, SQLite WAL, heartbeat |
| `docs/STRATEGIES_AND_EDGES.md` | scanner নিয়ম, skip, swing |
| `docs/VETOS_AND_NEWS.md` | ১৭টা hard gate, news |
| `docs/RUNBOOK_DEPLOY.md` | deploy, ownership, rollback |
| `docs/INDIA_TAX_AND_MATH.md` | fee, FX, tax, `UNVERIFIED_LIVE` |

### `edge/`

| Path | কাজ |
|---|---|
| `edge/__init__.py` | package marker |
| `edge/config.py` | YAML load, fail-closed validation, পুরনো S2 key ignore |

#### `edge/ingest/`

| Path | কাজ |
|---|---|
| `edge/ingest/main.py` | ingest process |
| `edge/ingest/__main__.py` | `python -m edge.ingest` |
| `edge/ingest/__init__.py` | package marker |
| `edge/ingest/binance.py` | Binance Futures websocket, kline, mark, funding, liquidation |
| `edge/ingest/coindcx.py` | CoinDCX public mid, candle, book |
| `edge/ingest/india_public.py` | ভারতের public INR/funding source |
| `edge/ingest/backfill.py` | শুরুতে historical bar ভরা |

#### `edge/features/`

| Path | কাজ |
|---|---|
| `edge/features/main.py` | closed bar থেকে feature |
| `edge/features/__main__.py` | `python -m edge.features` |
| `edge/features/__init__.py` | package marker |
| `edge/features/indicators.py` | ATR, RVOL, RSI, EMA, pandas ছাড়া |
| `edge/features/regime.py` | TREND / CHOP regime |
| `edge/features/funding_z.py` | funding z-score |
| `edge/features/sniper_edges.py` | sniper filter helper |

#### `edge/strategist/`

| Path | কাজ |
|---|---|
| `edge/strategist/main.py` | scanner চালায়, candidate পাঠায়, skip telemetry লেখে |
| `edge/strategist/warmstart.py` | restart-এর পর taker, funding, OI, S7 bucket, Binance basis গরম করে |
| `edge/strategist/swing_runtime.py` | 1h bar থেকে 6h/1d বানিয়ে E1/E2 চালায় |
| `edge/strategist/__main__.py` | `python -m edge.strategist` |
| `edge/strategist/__init__.py` | package marker |

#### `edge/strategies/`

| Path | কাজ |
|---|---|
| `edge/strategies/s1_basis.py` | S1 basis snap |
| `edge/strategies/s3_coil.py` | S3 coil release |
| `edge/strategies/s5_vwap.py` | S5 VWAP reclaim |
| `edge/strategies/s6_orb.py` | S6 opening range |
| `edge/strategies/s7_cascade.py` | S7 liquidation cascade, unproven |
| `edge/strategies/s8_funding_oi.py` | S8 funding/OI, flag বন্ধ |
| `edge/strategies/s9_inr_flow.py` | S9 INR flow filter, flag বন্ধ |
| `edge/strategies/s10_macro_session.py` | S10 macro session, flag বন্ধ |
| `edge/strategies/swing_math.py` | E1/E2 আর V2/V4/V7-এর pure math |
| `edge/strategies/confluence.py` | confluence score |
| `edge/strategies/alpha_kernel.py` | chase / CTS helper |
| `edge/strategies/candidate_util.py` | candidate বানানোর common helper |
| `edge/strategies/skip.py` | skip callback helper |
| `edge/strategies/__init__.py` | package marker |

S2 আর S4-এর scanner file আর নেই।

#### `edge/veto/`

| Path | কাজ |
|---|---|
| `edge/veto/main.py` | veto process, budget, kill funnel flush |
| `edge/veto/gates.py` | hard gate আর soft degrader |
| `edge/veto/ledger.py` | veto decision SQLite |
| `edge/veto/risk_caps.py` | cluster, beta, gross risk cap |
| `edge/veto/__main__.py` | `python -m edge.veto` |
| `edge/veto/__init__.py` | package marker |

#### `edge/tracker/`

| Path | কাজ |
|---|---|
| `edge/tracker/main.py` | tracker process |
| `edge/tracker/tracker.py` | PENDING → ACTIVE, TP/SL, swing SL manage |
| `edge/tracker/state_machine.py` | এক bar-এ SL আগে, তারপর TP |
| `edge/tracker/__init__.py` | package marker |

#### `edge/tg/`

| Path | কাজ |
|---|---|
| `edge/tg/main.py` | Telegram process, tracker event শোনে |
| `edge/tg/bot.py` | command, paper alert formatter |
| `edge/tg/eval_curator.py` | নতুন signal card |
| `edge/tg/menu.py` | slim command menu |
| `edge/tg/__main__.py` | `python -m edge.tg` |
| `edge/tg/__init__.py` | package marker |

#### বাকি `edge/` folder

| Path | কাজ |
|---|---|
| `edge/bus/nats_client.py` | NATS connect, publish, subscribe |
| `edge/bus/schemas.py` | msgspec contract, `TrackerEvent` সহ |
| `edge/bus/subjects.py` | NATS subject নাম |
| `edge/bus/__init__.py` | package marker |
| `edge/common/logger.py` | JSON log, memory breaker hook |
| `edge/common/memory.py` | RSS পড়া |
| `edge/common/loop.py` | event loop setup |
| `edge/common/instruments.py` | pair registry |
| `edge/common/health_status.py` | health text |
| `edge/common/errors.py` | common error |
| `edge/common/__init__.py` | package marker |
| `edge/execution/cost_model.py` | round-trip cost, B0 |
| `edge/execution/coindcx_feasibility.py` | CoinDCX price মিলিয়ে `SKIP THIS TRADE` |
| `edge/execution/__init__.py` | package marker |
| `edge/news/main.py` | news process |
| `edge/news/harvester.py` | RSS / announcement টেনে আনা |
| `edge/news/lexer.py` | headline sentiment |
| `edge/news/macro_calendar.py` | macro window |
| `edge/news/__main__.py` | `python -m edge.news` |
| `edge/news/__init__.py` | package marker |
| `edge/health/main.py` | watchdog process |
| `edge/health/watchdog.py` | heartbeat, missing process |
| `edge/health/__main__.py` | `python -m edge.health` |
| `edge/health/__init__.py` | package marker |
| `edge/risk/sizing.py` | risk % থেকে size |
| `edge/risk/pnl_ledger.py` | paper PnL ledger |
| `edge/risk/__init__.py` | package marker |
| `edge/scoring/calibration.py` | confidence calibration |
| `edge/scoring/__init__.py` | package marker |
| `edge/store/db.py` | SQLite schema, kill funnel, alert dedup |
| `edge/store/sqlite_util.py` | connection helper |
| `edge/store/parquet_writer.py` | daily parquet |
| `edge/store/ring.py` | bounded bar ring |
| `edge/store/mfe_mae.py` | MFE / MAE |
| `edge/store/__init__.py` | package marker |
| `edge/research/backtester.py` | offline backtest helper |
| `edge/research/edges_backtest.py` | S7–S10 offline harness |
| `edge/research/__init__.py` | package marker |
| `edge/mcp/ccxt_client.py` | public CCXT client। Trading API call করে না |
| `edge/mcp/__init__.py` | package marker |

#### `tests/`

| Path | কাজ |
|---|---|
| `tests/conftest.py` | shared fixture |
| `tests/test_pr18_swing_paper.py` | paper swing flag |
| `tests/test_pr18_messages_and_telemetry.py` | card R, footer, skip telemetry |
| `tests/test_pr17_swing_edges.py` | swing math আর default-off flag |
| `tests/test_pr16_s7_5m_path.py` | S7 5m path |
| `tests/test_pr15_s2_purge.py` | S2 purge, পুরনো row |
| `tests/test_pr14_s7_experiment.py` | S7 unproven marker |
| `tests/test_pr13_positions_mfe.py` | `/positions` R |
| `tests/test_pr12_edges_2027.py` | S7–S10 flag |
| `tests/test_pr10_autotrack_slim_tg.py` | auto paper track |
| `tests/test_pr9_migration_gates_xau.py` | migration, XAU |
| `tests/test_pr8_final_brief.py` | docs আর S4 purge |
| `tests/test_pr8_news_parquet_xau.py` | news, parquet, XAU |
| `tests/test_phase2d_tg.py` | Telegram card আর alert |
| `tests/test_tg_commands_audit.py` | Telegram command |
| `tests/test_gate_a_pipeline.py` | pipeline A |
| `tests/test_gate_b_pipeline.py` | pipeline B |
| `tests/test_gate_c_pipeline.py` | pipeline C |
| `tests/test_gate_d_pipeline.py` | pipeline D |
| `tests/test_tracker_math.py` | tracker R math |
| `tests/test_math.py` | indicator math |
| `tests/test_zero_shadow_production.py` | shadow path সরানো |
| `tests/test_killswitch_stale_halt.py` | killswitch replay |
| `tests/test_memory_breaker_resolution.py` | memory breaker |
| `tests/test_s4_shadow_and_stage2.py` | পুরনো S4 / stage-2 regression |
| `tests/test_s4_symmetric_funding_z.py` | পুরনো S4 funding z regression |
| `tests/test_macro_basis_shadow_outcomes.py` | পুরনো shadow outcome regression |
| `tests/test_m7_news_budget_failclosed.py` | news আর budget fail-closed |
| `tests/test_nats_stream_and_logging.py` | NATS stream |
| `tests/test_mtf_warmup_and_why.py` | warmup আর `/why` |
| `tests/test_ab_news_guard_and_why.py` | news guard |
| `tests/test_budget_persistence_and_t2.py` | budget persist, T2 |
| `tests/test_sniper_v2.py` | sniper |
| `tests/test_feasibility_v2_and_funding_unify.py` | feasibility flag |
| `tests/test_tick_pipeline_and_hardening.py` | tick pipeline |
| `tests/test_sprint_p0_fixes.py` | P0 fix |
| `tests/test_final_p0_hardening.py` | P0 hardening |
| `tests/test_prod_p0_p1_fixes.py` | production P0/P1 |
| `tests/test_remediation_p0_p1.py` | remediation |
| `tests/test_reaudit_regression.py` | reaudit |
| `tests/test_audit_remediation.py` | audit remediation |
| `tests/test_audit_hardening_remediation.py` | audit hardening |
| `tests/test_audit_stage1_regressions.py` | stage-1 regression |
| `tests/test_claude_audit_remediation.py` | audit follow-up |
| `tests/test_p0_batch1_audit.py` | P0 batch 1 |
| `tests/test_p0_batch2_audit.py` | P0 batch 2 |
| `tests/test_p0_batch3_audit.py` | P0 batch 3 |
| `tests/test_phase1_scaling.py` | phase 1 |
| `tests/test_phase2_scaling.py` | phase 2 scaling |
| `tests/test_phase2a_pipeline.py` | phase 2a |
| `tests/test_phase2b_pipeline.py` | phase 2b |
| `tests/test_phase2c_quant.py` | phase 2c |
| `tests/test_v11_quant_calibration.py` | calibration |
| `tests/test_v112_must_fix_batch1.py` | v1.12 fix |
| `tests/test_v120_high_value_polish_batch2.py` | v1.20 polish |
| `tests/test_v130_sniper_mode.py` | sniper mode |

## ৩. Strategy status

| ID | নাম | Timeframe | Status | Flag | Backtest |
|---|---|---|---|---|---|
| S1 | Basis Snap | 1m basis | LIVE paper signal | আলাদা off flag নেই, scanner চালু | Live CoinDCX mid লাগে, তাই পুরনো candle দিয়ে honest backtest হয় না |
| S2 | Sweep | 15m | REMOVED PR #15 | scanner file নেই | uncapped: ৫৯৮৪ trade, net `−0.218R`, CI `[−0.245, −0.191]`। 3/day + G01/G14: ২৮০৫ trade, `−564R` |
| S3 | Coil Release | 15m | LIVE paper signal | আলাদা off flag নেই | ১৭৪ trade, WR `43.7%`, net `−0.078R`, PF `0.88`, CI `[−0.265, +0.115]` → INCONCLUSIVE |
| S4 | Positioning | — | REMOVED | `edge/strategies/s4_positioning.py` নেই | scanner সরানো। Soft degrader নাম `S4` আলাদা জিনিস |
| S5 | VWAP Reclaim | 15m | LIVE paper signal | আলাদা off flag নেই | ৫২ trade, WR `48.1%`, net `−0.113R`, PF `0.80`, CI `[−0.394, +0.171]` → INCONCLUSIVE |
| S6 | ORB | 15m session | LIVE paper signal | আলাদা off flag নেই | ৫১ trade, WR `45.1%`, net `−0.027R`, PF `0.95`, CI `[−0.311, +0.264]` → INCONCLUSIVE |
| S7 | Cascade | 5m | UNPROVEN experiment, চালু | `edges_2027.s7_cascade_enabled: true` | ফ্রি historical liquidation নেই, backtest হয়নি |
| S8 | Funding OI | settlement window | OFF | `s8_funding_oi_enabled: false` | ৩২ trade, net `+0.158R`, CI `[−0.127, +0.450]` → INCONCLUSIVE। লাভের ৮৮% ২০২২-এ |
| S9 | INR Flow | poll | OFF | `s9_inr_flow_enabled: false` | signal বানায় না, filter |
| S10 | Macro Session | event | OFF | `s10_macro_session_enabled: false` | ৫৭১ trade, net `−0.080R`, PF `0.87` → NO-GO |
| E1 | Donchian 6h | 6h, 1h থেকে জোড়া | PAPER swing, চালু | `e1_donchian_6h_enabled: true` | X1: net `+0.134R`, PF `1.23`, CI `[-0.035, +0.332]`। CI শূন্যের নিচে নামায় edge প্রমাণ হয় না |
| E2 | CTREND 1d | 1d, 08:00 UTC | PAPER swing, চালু | `e2_ctrend_1d_enabled: true` | V5 ছাড়া: net `+0.144R`, PF `1.34`, CI `[+0.009, +0.291]`, 2025–26 শুধু `+0.041R` |
| E3 | Carry-unwind short | — | rejected, বানানো হয়নি | repo-তে file নেই | ৪৪ trade, net `−0.225R`, CI `[−0.508, +0.077]`, ২০২৫–২৬-এ ০ trade |
| E5 | BTC-dominance alt lag | — | rejected, বানানো হয়নি | repo-তে file নেই | ৫৩ trade, net `+0.223R`, CI `[−0.218, +0.655]`। ৫৩টার মধ্যে ১৬টায় alt BTC hold-কে হারায় |

### Backtest summary

নিচের সংখ্যা offline backtest। Binance Futures data, `2022-01` থেকে `2026-11`, ১০টা pair, round-trip খরচ `0.22%`, production scanner code আর threshold, কোনো tuning না, একই bar-এ SL আগে, avg net R-এর 95% bootstrap CI। এগুলো CoinDCX fill না। লাভের গ্যারান্টি না।

- S3-COIL: ১৭৪ trade, WR `43.7%`, net avg `−0.078R` (খরচের আগে `+0.072R`), total `−13.57R`, PF `0.88`, CI `[−0.265, +0.115]` → INCONCLUSIVE।
- S5-VWAP: ৫২ trade, WR `48.1%`, net avg `−0.113R` (gross `+0.036R`), total `−5.89R`, PF `0.80`, CI `[−0.394, +0.171]` → INCONCLUSIVE।
- S6-ORB: ৫১ trade, WR `45.1%`, net avg `−0.027R` (gross `+0.098R`), total `−1.39R`, PF `0.95`, CI `[−0.311, +0.264]` → INCONCLUSIVE।
- S2, 3/day budget আর G01/G14 সহ: ২৮০৫ trade, total `−564R`। এটা historical, scanner আগেই সরানো। আগের uncapped হিসাব আলাদা: ৫৯৮৪ trade, net `−0.218R`।
- S10: ৫৭১ trade, net `−0.080R`, PF `0.87` → NO-GO।
- S8: ৩২ trade, net `+0.158R`, CI `[−0.127, +0.450]` → INCONCLUSIVE। লাভের ৮৮% শুধু ২০২২-এ।
- E3 carry-unwind short, rejected: ৪৪ trade, net `−0.225R` (gross `−0.209R`), CI `[−0.508, +0.077]`, ২০২৫–২৬-এ ০ trade।
- E5 BTC-dominance alt lag, rejected: ৫৩ trade, net `+0.223R`, CI `[−0.218, +0.655]`। Alt শুধু BTC ধরে রাখার চেয়ে ভালো ছিল ৫৩টার মধ্যে ১৬টা window-এ। ২০২৫–২৬ OOS `+0.032R`।

CI-এর নিচের দিক শূন্যের ওপরে না উঠলে strategy live-এ যায় না।

## ৪. `config/edge.yaml` flag

Production-এ এই মানই আছে। কোনো gate, budget, বা risk এই ধাপে বদলায়নি।

### `edges_2027`

| Flag | এখন | কেন |
|---|---|---|
| `s7_cascade_enabled` | `true` | unproven experiment। Card-এ `🧪 UNPROVEN · no backtest` |
| `s8_funding_oi_enabled` | `false` | India funding path যাচাই হয়নি |
| `s9_inr_flow_enabled` | `false` | directional ব্যবহার UNPROVEN |
| `s10_macro_session_enabled` | `false` | calendar edge যাচাই হয়নি |

### `edges_swing_2027`

| Flag | এখন | কেন |
|---|---|---|
| `e1_donchian_6h_enabled` | `true` | owner paper চালু করতে বলেছে |
| `e1_use_x2_partial_be` | `false` | X2 চালু করলে R বদলায়, এখন X1 trail |
| `e2_ctrend_1d_enabled` | `true` | owner paper চালু করতে বলেছে |

### `vetoes_swing_2027`

| Flag | এখন | কেন |
|---|---|---|
| `v1_venue_basis_shadow` | `true` | CoinDCX basis log করে, card আটকায় না |
| `v1_venue_basis_enforce` | `false` | 5 bps depth এখনও নেই। Enforce চালু করলে signal আটকাতে পারে |
| `v2_swing_min_sl_floor` | `true` | শুধু E1/E2। SL `2.75%`-এর নিচে হলে আটকায় |
| `v4_weekend_gate_enabled` | `true` | E1/E2 নতুন entry শুক্র 21:00 UTC থেকে রবি 20:00 UTC বন্ধ |
| `v5_swing_max_open_enabled` | `false` | tracker DB VPS-B-তে। এখন চালু করলে swing আটকাতে পারে |
| `v7_funding_carry_gate` | `true` | settlement-এর কাছে বড় funding থাকলে আটকায়। Funding না থাকলে fail-closed |

### `execution_card_2027`

| Flag | এখন | কেন |
|---|---|---|
| `x4_order_type_hint_enabled` | `true` | card-এ ±10 bps hint। Order পাঠায় না |

### Risk আর budget, বদলায়নি

| Key | মান | কেন |
|---|---|---|
| `risk.default_risk_pct` | `0.005` | প্রতি paper signal-এ ০.৫০% |
| `risk.max_risk_pct` | `0.02` | ২% hard cap |
| `risk.daily_loss_limit_pct` | `0.03` | দিনে −৩% halt |
| `veto.budget_q_min` | `62.0` | Q-floor ৬২ |
| `sniper_v13.max_daily_signals` | `3` | দিনে সর্বোচ্চ ৩টা signal |
| `sniper_v13.send_t2_to_telegram` | `false` | T2 journal হয়, Telegram-এ যায় না |
| `sniper_v13.fire_t1_min_score` | `85.0` | T1 score floor |
| `warmstart_enabled` | `true` | restart-এর পর scanner state গরম করে। Gate, budget, risk বদলায় না |

Hard gate এখন ১৭টা: `G01`, `G03`, `G04`, `G05`, `G07`, `G08`, `G09`, `G10`, `G11`, `G12`, `G13`, `G14`, `G15`, `G17`, `G18`, `G19`, `G20`।

## ৫. Live-এ কবে যাব

তারিখ না, শর্ত। প্রতিটা strategy আলাদা করে:

1. কমপক্ষে ৩০টা logged **real** CoinDCX fill। Paper mark গোনা যাবে না।
2. Real খরচের পর net avg R-এর 95% bootstrap CI-এর নিচের দিক `> 0`।
3. ওই সময়ে kill-switch incident না থাকা।
4. প্রথমে খুব ছোট size।

Calendar সময় শুধু **estimate**, backtest frequency থেকে। এটা প্রতিশ্রুতি না।

| Strategy | Backtest frequency | ৩০ fill-এর আনুমানিক সময় |
|---|---|---|
| E2 | প্রায় ৩–৬ trade/মাস | প্রায় ৫–১০ মাস |
| E1 | প্রায় ১০ trade/মাস | প্রায় ৩ মাস |
| S3 / S5 / S6 | বিরল | মাস ধরেও ৩০ real fill নাও আসতে পারে |
| S1 | live mid লাগে, frequency অজানা | estimate দেওয়া যায় না |
| S7 | unproven, frequency অজানা | estimate দেওয়া যায় না |

৩০ fill এলেই live না। CI শর্ত না মিললে strategy বন্ধ রাখ।

## ৬. Telegram demo

নিচের লেখা real formatter চালিয়ে বানানো: `EvalCurator.curate` আর `format_tracker_alert`। দাম, id, আর reason **EXAMPLE**। এটা real signal না। আসল card-এর সংখ্যা আলাদা হবে।

NEW signal:

```text
📡 <b>NEW SIGNAL · AUTO-TRACK</b>
🟢 LONG · <b>BTC/USDT</b>
<code>🎯 S1-BASIS</code> · 📈 TREND_UP
#EX-BTC-001
Entry <code>65,000.00</code>–<code>65,100.00</code> · mid <code>65,050.00</code>
SL <code>64,200.00</code> · <code>-1.31%</code>
TP1 <code>66,375.00</code> · <code>+1.56R</code> · 70%
TP2 <code>67,650.00</code> · <code>+3.06R</code> · 30%
Score <code>0.86</code> · risk <code>0.50%</code>
<b>WHY IT FIRED</b>
• EXAMPLE S1 OU log-basis long: z_b=-2.55, t_half=480s
• Regime <code>TREND_UP/VOL_MED</code>
• Score setup <code>0.85</code> · align <code>0.88</code> · regime <code>0.82</code> · rail <code>0.90</code>
• Veto <code>FIRE_T1</code> · hard gates cleared
TTL · Valid for 15 min · Max hold 4 h
X4 hint: collared marketable limit within ±10 bps (64,984.95–65,115.05). Do not chase. TP1 as post-only maker.
Paper track at card prices. Not your live fill.
Manual CoinDCX / Delta India only. No auto-order.
───────────────
Arun — Crypto Researcher
Signal only · Not financial advice
```

ENTRY TRIGGERED, PENDING → ACTIVE:

```text
📌 <b>PAPER UPDATE</b> · #EX-BTC-001
<code>BTC/USDT</code> · 🟢 LONG
▶️ <b>ENTRY TRIGGERED</b> · paper PENDING → ACTIVE
Tracked at card price <code>65,050.00</code>
SL <code>64,200.00</code>
This is a paper mark. No exchange order was sent.
Paper PnL at card prices. Approx fee/slippage haircut. Not a live fill.
───────────────
Arun — Crypto Researcher
Signal only · Not financial advice
```

TP1 hit:

```text
📌 <b>PAPER UPDATE</b> · #EX-BTC-001
<code>BTC/USDT</code> · 🟢 LONG
🎯 <b>TP1 HIT (+1.56R)</b> · <code>+2.04%</code>
Px <code>66,375.00</code> · entry <code>65,050.00</code>
Plan: paper SL moved to BE <code>65,050.00</code>. Remainder stays tracked toward TP2.
Time in trade: 1h 0m
Paper PnL at card prices. Approx fee/slippage haircut. Not a live fill.
───────────────
Arun — Crypto Researcher
Signal only · Not financial advice
```

TP2 hit:

```text
📌 <b>PAPER UPDATE</b> · #EX-BTC-001
<code>BTC/USDT</code> · 🟢 LONG
🚀 <b>TP2 HIT (+3.06R)</b> · <code>+4.00%</code>
Px <code>67,650.00</code>
Plan: paper track of the remaining size ends at TP2.
Time in trade: 2h 0m
Paper PnL at card prices. Approx fee/slippage haircut. Not a live fill.
───────────────
Arun — Crypto Researcher
Signal only · Not financial advice
```

SL hit:

```text
📌 <b>PAPER UPDATE</b> · #EX-BTC-001
<code>BTC/USDT</code> · 🟢 LONG
🛑 <b>SL HIT (-1.00R)</b> · <code>-1.31%</code>
Paper mark <code>64,200.00</code> · entry <code>65,050.00</code>
The tracked paper stop was reached. Review the next setup on its own merits.
Time in trade: 30m
Paper PnL at card prices. Approx fee/slippage haircut. Not a live fill.
───────────────
Arun — Crypto Researcher
Signal only · Not financial advice
```

Time-stop:

```text
📌 <b>PAPER UPDATE</b> · #EX-BTC-001
<code>BTC/USDT</code> · 🟢 LONG
⏱️ <b>4H DEAD-TRADE TIME-STOP</b> · <code>+0.11%</code> (+0.08R)
Px <code>65,120.00</code>
EXAMPLE advisory: paper trade stalled under the time-stop band.
Time in trade: 4h 0m
Paper PnL at card prices. Approx fee/slippage haircut. Not a live fill.
───────────────
Arun — Crypto Researcher
Signal only · Not financial advice
```

Expiry, zone না ছুঁলে:

```text
📌 <b>PAPER UPDATE</b> · #EX-BTC-001
<code>BTC/USDT</code> · 🟢 LONG
⏱️ <b>SIGNAL EXPIRED (0.00R)</b>
Price did not trade through the card entry zone before TTL.
Paper signal was not filled. No capital was deployed.
Paper PnL at card prices. Approx fee/slippage haircut. Not a live fill.
───────────────
Arun — Crypto Researcher
Signal only · Not financial advice
```

Swing trailing SL:

```text
📌 <b>PAPER UPDATE</b> · #E1-LONG-BTC-EXAMPLE
<code>BTC/USDT</code> · 🟢 LONG
📐 <b>TRAILING SL UPDATED</b>
Paper SL <code>66,100.00</code> · entry <code>65,050.00</code>
Swing SL updated (X1).
Time in trade: 1d 0h
🧪 PAPER · swing
Paper PnL at card prices. Approx fee/slippage haircut. Not a live fill.
───────────────
Arun — Crypto Researcher
Signal only · Not financial advice
```

TP1-এর `+1.56R` entry mid `65,050.00` আর SL `64,200.00` থেকে: `(66375 - 65050) / 850 = 1.5588`, দুই দশমিকে `+1.56R`।

## ৭. Deploy, command, troubleshooting

### Deploy

Tag একবারই কর, pull-এর আগে। Pull-এর পর `git tag -f` চালাস না।

amd-micro-1:

```bash
cd /opt/edge && sudo git tag -f pre-pr18 && sudo git pull --ff-only origin main
sudo systemctl restart edge-strategist
```

amd-micro-2:

```bash
cd /opt/edge && sudo git tag -f pre-pr18 && sudo git pull --ff-only origin main
sudo systemctl restart edge-veto
sudo systemctl restart edge-tracker
sudo systemctl restart edge-tg
```

`edge-strategist` skip telemetry বদলেছে। `edge-tracker` এখন `ENTRY_TRIGGERED` পাঠায় আর `TrackerEvent`-এ `filled_ts` যোগ হয়েছে। `edge-veto` সেই event decode করে, তাই ওটাও restart লাগে। `edge-tg` নতুন card আর alert লেখে।

Rollback:

```bash
sudo git checkout pre-pr18
sudo systemctl restart edge-strategist
sudo systemctl restart edge-veto
sudo systemctl restart edge-tracker
sudo systemctl restart edge-tg
```

Unit file copy করিস না।

### Telegram command

| Command | কাজ |
|---|---|
| `/status` | health, RAM, heartbeat, hard gate count |
| `/positions` | paper-tracked signal আর live R |
| `/pnl` | paper PnL, card price-এ |
| `/why` | শেষ signal বা veto কেন |
| `/pause` | নতুন signal নরম করে বন্ধ |
| `/resume` | আবার চালু |
| `/kill` | emergency halt |
| `/close` | paper row হাতে CLOSED। Exchange order না |

`/fill`, `/confirm`, `/tp`, `/sl` hidden alias। Auto-track-এ ACK লাগে না।

### কোন log grep করবি

Strategist, amd-micro-1:

```bash
journalctl -u edge-strategist --since "20 min ago" --no-pager | grep -E "skip telemetry|swing/edges telemetry|S7_SKIP_|E1_SKIP_|E2_SKIP_|V1_|V2_|V4_|V7_|Swing flags are on|\\[V1\\]|S7 fail-closed"
```

- `skip telemetry` লাইনে `S1_SKIP_`, `S3_SKIP_`, `S5_SKIP_`, `S6_SKIP_`, `S7_SKIP_` থাকে।
- `swing/edges telemetry` লাইনে `E1_`, `E2_`, `V1_`, `V2_`, `V4_`, `V5_`, `V7_` থাকে।
- V1 shadow আলাদা লাইন: `[V1] ...`। এটা card আটকায় না।
- `S7 fail-closed` একবার এসে থেমে গেলে liquidation stream এসেছে। তারপর `S7_SKIP_` দেখতে `skip telemetry` grep কর।

আগে `log_skip_telemetry` শুধু S3/S5/S6 ছাপত। তাই S7 kill-funnel-এ জমা হলেও journal-এ উঠত না।

Restart-এর পর scanner ঠান্ডা থাকলে:

```bash
journalctl -u edge-strategist --since "10 min ago" --no-pager | grep -E "WARMSTART|S7 state"
```

`[WARMSTART] taker=.. funding=.. oi=.. s7_buckets=.. (gap=..s) basis=..` দেখা উচিত। `s7_buckets=0` আর `S7 state stale` বা `corrupt` থাকলে bucket ঠান্ডা শুরু হয়েছে, service crash করেনি। CoinDCX basis warm হয় না: verified public history endpoint দিয়ে CoinDCX mid backfill করা যায়নি। `warmstart_enabled: false` করলে এই গরম বন্ধ।

Tracker আর Telegram, amd-micro-2:

```bash
journalctl -u edge-tracker --since "20 min ago" --no-pager | grep -E "paper_trade_entered|ENTRY|TP1|SL_HIT|TRAIL"
journalctl -u edge-tg --since "20 min ago" --no-pager | grep -E "Duplicate tracker alert|Telegram"
```

### Ownership

`chown`-এর আগে:

```bash
systemctl show -p User edge-nats
systemctl show -p User edge-strategist
systemctl show -p User edge-tracker
systemctl show -p User edge-tg
```

যে user unit চালায়, path তার হওয়া উচিত। Unit file copy করিস না। amd-micro-1-এ পুরো `/var/lib/edge` একসাথে `chown -R` করিস না।

যা live exchange থেকে এই মুহূর্তে মিলিয়ে দেখা হয়নি, সেটা `UNVERIFIED_LIVE`।
