# EDGE | INR Quant

Signal-only crypto futures research and alert platform. Binance USDT-M WebSocket data feeds the scanners. Telegram cards are for manual CoinDCX execution. The services do not place exchange orders.

This repository has no `LiveExecutionEngine` class. The safety property is the absence of order-placement code (`create_order` / `place_order` are not present).

## Nodes

| Host | Role | Services |
|---|---|---|
| `amd-micro-1` (VPS-A) | Data and scanners | `edge-nats`, `edge-ingest`, `edge-features`, `edge-strategist` |
| `amd-micro-2` (VPS-B) | Risk, journal, alerts | `nats-tunnel`, `edge-news`, `edge-veto`, `edge-tracker`, `edge-tg`, `edge-watchdog` |

NATS listens on `127.0.0.1:4222` only. VPS-B reaches it through the AutoSSH loopback tunnel.

Live code runs from `/opt/edge` as user `trader`. The git checkout is separate (`/root/edge-repo`). SQLite is `/var/lib/edge/edge.db`. Secrets are `/opt/edge/.env`.

## Current live behaviour

- Universe: 15 Binance USDT-M pairs listed in `config/edge.yaml`, with matching CoinDCX `B-*_USDT` ingest pairs.
- Strategies: S1, S2, S3, S5, S6 can produce live candidates. S4 is disabled in code. `ab_s4_enabled` stays `true` in YAML and is ignored.
- `send_t2_to_telegram: false`: `FIRE_T2` is journaled and not sent to Telegram.
- Other `ab_*` flags are `false`. See [docs/CONFIG.md](docs/CONFIG.md).
- Cards wait `post_close_delay_sec: 15` for intraday signals, then check that SL is still intact.
- Missing or divergent CoinDCX price prints `SKIP THIS TRADE`.

## Documentation

| Doc | Contents |
|---|---|
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | Dual-VPS map, memory caps, NATS, SQLite |
| [docs/CONFIG.md](docs/CONFIG.md) | Config flags and what each one does |
| [docs/STRATEGY_AND_GATES.md](docs/STRATEGY_AND_GATES.md) | S1–S6 and G01–G20 as implemented |
| [docs/RUNBOOK.md](docs/RUNBOOK.md) | Telegram commands, health checks, killswitch |
| [docs/VPS_DEPLOY_GUIDE.md](docs/VPS_DEPLOY_GUIDE.md) | Install, deploy, rollback by git tag |
| [docs/BLUEPRINT.md](docs/BLUEPRINT.md) | Axioms, sizing, pipeline |
| [docs/DATA_DICTIONARY.md](docs/DATA_DICTIONARY.md) | SQLite tables and NATS structs |
| [docs/audit/](docs/audit/) | Institutional audit reports |

## Everyday deploy

Copy-paste commands, including rollback, are in [docs/VPS_DEPLOY_GUIDE.md](docs/VPS_DEPLOY_GUIDE.md). Do not restart from the git checkout. Sync into `/opt/edge` first.
