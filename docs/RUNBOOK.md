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

On each node:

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
journalctl -u edge-veto -u edge-tg -n 40 --no-pager
```

`/status` should show 9/9 heartbeats when both nodes are healthy. Exit code 42 in a unit log is `MemoryBreaker`, not an unexplained crash. systemd restarts the unit.

## Emergency

```
/pause
/kill
```

`/kill` latches `config.k = killswitch`. Confirm with `/status`. Use `/resume` only after the cause is cleared.

## SQLite backup

```bash
sudo -u trader sqlite3 /var/lib/edge/edge.db ".backup '/var/lib/edge/edge_backup_$(date +%Y%m%d_%H%M%S).db'"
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
