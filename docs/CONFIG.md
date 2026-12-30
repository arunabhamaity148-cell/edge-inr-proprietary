# Configuration

Source of truth for live values: `config/edge.yaml`. A/B flag values are unchanged. `db.cache_size` is now `-8000`, matching the value connections already applied.

Environment overrides live in `/opt/edge/.env`. The install template is `deploy/.env.example`.

## Identity and storage

| Key | Live value | Effect |
|---|---|---|
| `env` | `paper` | Paper mode. Keep this until the runbook checklist is met. |
| `execution_mode` | `paper` | Manual journal only. |
| `db.path` | `/var/lib/edge/edge.db` | SQLite file. |
| `db.cache_size` | `-8000` | Source of truth. Every SQLite connection applies this PRAGMA. |
| `resources.memory_max_mb` | `320` | Tracker MemoryBreaker fallback when no cgroup or env cap is present. |
| `nats.url` | `nats://127.0.0.1:4222` | Loopback only. |

## Universe

`binance.symbols` lists 15 USDT-M pairs: BTC, ETH, SOL, XRP, DOGE, LINK, ADA, XAU, BNB, UNI, AAVE, LTC, BCH, AVAX, NEAR.

`coindcx.pairs` lists the matching 15 `B-*_USDT` futures ids.

`binance.stale_timeout_s` and `coindcx.stale_timeout_s` are `60.0`.

## Risk

| Key | Live value | Effect |
|---|---|---|
| `risk.equity_inr` | `500000.0` | Paper equity. |
| `risk.default_risk_pct` | `0.005` | 0.50% base risk. |
| `risk.max_risk_pct` | `0.02` | Hard cap. |
| `risk.daily_loss_limit_pct` | `0.03` | Daily halt. |
| `risk.weekly_loss_limit_pct` | `0.06` | Weekly halt. |
| `risk.monthly_loss_limit_pct` | `0.10` | Monthly halt. |
| `risk.max_concurrent_positions` | `5` | Open-position cap. |
| `risk.k_15m` / `k_1h` | `1.8` / `1.2` | Hybrid ATR hurdle multipliers. |
| `risk.hurdle_tier_floors_bps` | BTC 60, ETH 60, XAU 25, BNB/SOL-family 75, LINK/ADA/UNI/AAVE 85 | Expected-move floors used by the cost model. |

## Veto

| Key | Live value | Effect |
|---|---|---|
| `veto.news_guard_enabled` | `true` | News can veto. |
| `veto.min_confidence_fire` | `0.78` | T1 score floor before sniper override. |
| `veto.min_confidence_half_size` | `0.70` | T2 floor. |
| `veto.min_confidence_watchlist` | `0.65` | Watchlist floor. |
| `veto.min_combined_multiplier` | `0.35` | Hard veto if combined size falls below this. |
| `veto.feed_stale_max_s` | `60.0` | G19 feed age. |
| `veto.heartbeat_timeout_s` | `90.0` | G19 heartbeat age. |
| `veto.max_spread_bps` | `35.0` | G11 hard spread. |
| `veto.dead_zone_start_ist` / `end` | `02:30` / `06:30` | IST dead zone used by veto and `/why`. |
| `veto.max_cluster_positions` | `2` | G17 cluster cap. |
| `veto.max_net_btc_beta_mult` | `2.5` | G17 beta cap. |

## Telegram

| Key | Live value | Effect |
|---|---|---|
| `telegram.post_close_delay_sec` | `15` | Intraday card delay. |
| Token / chat ids | empty in YAML | Loaded from `.env`. |

## Sniper and A/B flags

| Key | Live value | Effect |
|---|---|---|
| `sniper_v13.enabled` | `true` | Sniper floors and fire threshold apply. |
| `sniper_v13.fire_t1_min_score` | `85.0` | With sniper on, T1 needs score `>= 0.85`. |
| `sniper_v13.send_t2_to_telegram` | `false` | `FIRE_T2` stays in SQLite and is not sent. |
| `sniper_v13.ab_basis_eps_v2` | `false` | Live basis z keeps eps 2.5. |
| `sniper_v13.ab_s3_s6_feasibility_v2` | `false` | S3/S6 keep the legacy 3.0R feasibility check. |
| `sniper_v13.ab_funding_z_unify` | `false` | Canonical funding-z path stays off. |
| `sniper_v13.ab_macro_calendar_enforce` | `false` | Macro phase is computed and not enforced. |
| `sniper_v13.ab_s4_enabled` | `true` | Ignored. S4 is disabled in code and cannot emit. |
| `sniper_v13.ab_s4_symmetric_funding_z` | `false` | Unused while S4 is disabled. |
| `sniper_v13.max_daily_signals` | `3` | Daily signal budget. |
| `sniper_v13.min_liq_buffer_ratio` | `2.30` | Extra sniper liquidation-buffer check. |

Do not flip these flags as part of a code deploy. Flag changes are a separate owner decision.
