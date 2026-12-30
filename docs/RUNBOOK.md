# Runbook

Manual execution only. Read the card, check CoinDCX, then journal the fill.

## Taking a card

1. Wait for the Telegram card. Intraday signals wait `15` seconds after close. If SL is breached in that window, the card is aborted and `signal_execution_audit` records `INVALIDATED_DELAY`.
2. Skip the trade if the card says `SKIP THIS TRADE`, CoinDCX price is `UNVERIFIED`, divergence is above 25 bps, price is beyond max chase, or size cannot meet the CoinDCX step and minimum notional.
3. Place a post-only limit inside the printed zone. Do not chase.
4. Record the fill with the ACK/FILL button or `/fill <sig_id> <price>`.
5. Manage exits with `/tp`, `/sl`, and `/close`. Tracker also alerts TP/SL from live ticks.

S4 is disabled and never produces a card. `FIRE_T2` is journaled and not sent while `send_t2_to_telegram` is false. Exit journaling uses `/close`, `/sl`, and `/tp`.

## Telegram commands

Admin ids come from `TELEGRAM_ADMIN_CHAT_IDS`. Empty admin list fails closed.

| Command | Purpose |
|---|---|
| `/status` | Heartbeats (9 canonical processes), RAM, NATS, killswitch |
| `/why` or `/diagnose` | Last reject reason per pair |
| `/positions` | Active trades |
| `/pnl` | Realized PnL |
| `/vetolog` or `/veto` | Recent vetoes |
| `/calib` | Calibration buckets |
| `/funnel` | Kill-funnel counters |
| `/fill` | Record manual fill |
| `/tp` `/sl` `/close` | Record exits |
| `/confirm` `/skip` `/cancel` | Journal acknowledgements |
| `/size` | Risk override within hard caps |
| `/pause` `/resume` | Pause new cards |
| `/kill` or `/liquidate` | Latch killswitch in SQLite `config` |
| `/help` `/start` | Command list |

## Health checks

Run as `ubuntu` from `/opt/edge`.

```bash
free -m
chronyc tracking | grep -E "System time|Last offset"
systemctl --no-pager --failed
```

VPS-A:

```bash
systemctl is-active edge-nats edge-ingest edge-features edge-strategist
journalctl -u edge-ingest -u edge-strategist -n 40 --no-pager
```

VPS-B:

```bash
nc -zv 127.0.0.1 4222
systemctl is-active nats-tunnel edge-news edge-veto edge-tracker edge-tg edge-watchdog
journalctl -u edge-veto -u edge-tg -u edge-tracker -n 40 --no-pager
```

`/status` should show 9/9 heartbeats when both nodes are healthy. `/status` is answered only by `edge-tg`. If that unit is crash-looping or stopped by `Start request repeated too quickly`, Telegram stays silent. That is a dead poller, not a NATS or SQLite lock by itself.

Exit code 42 is `MemoryBreaker`. The breaker threshold must stay above the normal RSS of about 190 MB for tracker and Telegram. Check the startup line `MemoryBreaker limit ... source=...`.

## Deploy and rollback

Use [VPS_DEPLOY_GUIDE.md](VPS_DEPLOY_GUIDE.md). Live hosts run from `/opt/edge` as `ubuntu`. Do not `cp` `deploy/*.service` over those units. Apply memory-cap changes with `systemctl edit` drop-ins.

If a unit has stopped after repeated exit 42:

```bash
sudo systemctl reset-failed edge-tracker edge-tg
sudo systemctl restart edge-tracker edge-tg
```

## Emergency

```
/pause
/kill
```

`/kill` latches `config.k = killswitch`. Confirm with `/status`. Use `/resume` only after the cause is cleared.

## PAUSED / Emissions Frozen

`/status` prints `Veto Engine: PAUSED (Emissions Frozen)` when either:

- Telegram `bridge.paused` is true, or
- `SELECT v FROM config WHERE k = 'killswitch'` is `1`, `true`, `True`, `ON`, or `kill`

The config table schema is `(k, v, updated_at)`.

Supported unpause:

1. Confirm the cause is gone.
2. Send `/resume` from an admin id in `TELEGRAM_ADMIN_CHAT_IDS`.
3. Confirm `/status` shows `ACTIVE (20 Hard Gates Armed)` and `Killswitch: DB=0 local_pause=0`.

Do not rely on a manual SQLite edit alone. Killswitch commands are retained on JetStream `EDGE_CMD` for 7 days. A service restart replays the last `edge.cmd.killswitch` message. `/resume` publishes `RESUME`, which becomes that last message.

```bash
sudo sqlite3 /var/lib/edge/edge.db "SELECT k, v, updated_at FROM config WHERE k = 'killswitch';"
journalctl -u edge-tg -u edge-veto -u edge-watchdog -n 80 --no-pager | grep -E "Killswitch|PAUSED|RESUME|readonly|stale killswitch"
```

## Host gotchas

- After switching a unit from `trader` to `ubuntu` with a drop-in `override.conf`, run `sudo chown -R ubuntu:ubuntu /var/lib/edge` before restarting `edge-veto` or `edge-watchdog`. Otherwise SQLite returns `attempt to write a readonly database`.
- One-time parquet/data ownership: `sudo mkdir -p /var/lib/edge/parquet && sudo chown -R ubuntu:ubuntu /var/lib/edge /opt/edge/data`. Ingest writes parquet under `/var/lib/edge/parquet` (override with `EDGE_PARQUET_DIR`). Root-owned `/opt/edge/data` leftovers from earlier root runs cause `PermissionError`.
- If `/opt/edge` contains root-owned files, `git pull` as `ubuntu` fails. Use `sudo git` in `/opt/edge`.
- Switch `User=` with a systemd drop-in. Do not copy `deploy/*.service` over a live `ubuntu` host.

## VPS-B RAM check

```bash
systemctl show edge-tg edge-tracker edge-veto edge-news edge-watchdog nats-tunnel -p Id -p MemoryCurrent -p MemoryMax -p MemoryHigh
ps -o pid,rss,cmd -C python,autossh,nats-server
ls -la /var/lib/edge/edge.db /var/lib/edge/edge.db-wal /var/lib/edge/edge.db-shm
sudo sqlite3 /var/lib/edge/edge.db "PRAGMA wal_checkpoint(PASSIVE);"
```

## SQLite backup

```bash
sqlite3 /var/lib/edge/edge.db ".backup '/var/lib/edge/edge_backup_$(date +%Y%m%d_%H%M%S).db'"
```

## Paper to live

Do not set `env` to production until all of these are true:

1. At least 35 days and 150 completed paper trades.
2. Cohort results reviewed from `signals` / `pnl_ledger`.
3. Median implementation shortfall from `signal_execution_audit` is acceptable to the owner.
4. Kill-funnel has no unexplained fail-closed spikes.
5. No weekly -6% or monthly -10% halt during the sample.
6. Both nodes stayed inside RAM, with no OOM kills.

Strategy edge is still unverified. See `docs/audit/QUANT_STRATEGY_AUDIT.md`.
