# EDGE/INR Operational Runbook & Emergency Procedures

## 1. Operator Commandments

1. **Axiom A1 Execution Discipline:**
   - The system is `SIGNAL_ONLY`. You (the human operator) execute orders manually on the exchange or broker.
   - When a signal card appears in Telegram, review the entry zone, stop loss, and targets.
   - If acceptable, execute the order on CoinDCX / Binance and click the inline execution button or submit `/confirm <sig_id>`.
2. **TTL Invariant:**
   - Signals have an explicit time-to-live (`ttl_s`, typically 300s to 900s).
   - If a signal exceeds its TTL before execution, the Tracker transitions it to `STALE` and the Veto Engine blocks confirmation. NEVER execute a stale signal.
3. **Emergency Stop is Inviolable:**
   - If market anomalies occur, send `/pause` or `/liquidate` immediately in Telegram.

---

## 2. Telegram Command Reference

Commands are authorized strictly by `user_id` against `TG_ADMIN_CHAT_IDS`. Non-admin users and unauthorized group chats are rejected.

| Command | Arguments | Role | Execution Effect |
|---|---|---|---|
| `/status` | None | Fleet Health & RAM | Returns 9/9 process heartbeats, VPS-A and VPS-B RAM usage, and Killswitch status. Never synthesizes missing telemetry. |
| `/pause` | `[reason]` | Emergency Killswitch | Sets `killswitch = "1"` in SQLite `config` table, publishes `Kill(active=True)` over NATS, halts all scanners and vetoes all candidates. |
| `/resume` | None | Reset Killswitch | Sets `killswitch = "0"` in SQLite, publishes `Kill(active=False)`, clears Watchdog latch, and resumes normal scanning. |
| `/liquidate` | `[reason]` | Liquidate All | Triggers immediate killswitch and emits alerts to close all open positions manually. |
| `/size` | `<multiplier>` | Risk Override | Updates size multiplier (e.g. `/size 0.5` or `/size 1.0`), persists in SQLite, and publishes `RiskOverride` over NATS to Strategist. |
| `/confirm` | `<sig_id> <px>` | Manual Fill Ack | Confirms order execution at `<px>`, transitions Tracker from `PENDING` to `ACTIVE`, and verifies `signal_age < ttl_s`. |
| `/why` | `<sig_id>` | Veto Diagnostics | Displays granular veto breakdown, penalties triggered, and Merkle audit hash for rejected candidates. |
| `/positions` | None | Active Positions | Lists all currently `ACTIVE` positions, current P&L, stop loss, and distance to TP1/TP2. |
| `/pnl` | `[day|week|month]` | P&L Ledger Report | Fetches verified realized P&L, win rate, fees paid, and drawdown metrics from SQLite `pnl_ledger`. |
| `/help` | None | Help Menu | Displays full authorized command menu. |

---

## 3. Emergency Killswitch Mechanics

When `/pause` or `/liquidate` is triggered:
1. **Database Persistence:**
   - SQLite `config` table receives `key="killswitch", value="1"`.
   - Any restarted service immediately reads this persistent flag on startup and initializes in a fail-closed paused state.
2. **NATS Bus Broadcast:**
   - Message published to `edge.cmd.killswitch` with payload `Kill(active=True, actor="admin", reason=...)`.
   - Strategist stops generating candidates.
   - Veto Engine unconditionally emits `VETO` decisions with reason `G18_LOSS_LIMIT_OR_KILLSWITCH_ACTIVE`.
   - Watchdog latches into critical alert state and re-alerts every 60 seconds until resolved.
3. **Resumption (`/resume`):**
   - SQLite `config` updated to `value="0"`.
   - `Kill(active=False)` broadcasted.
   - Watchdog clears its latch and returns fleet status to `HEALTHY`.

---

## 4. SQLite Database Maintenance & Backup

The production database is located at `/opt/edge/data/edge.db` (fallback `data/edge.db`).

### Connection Settings
All database connections apply strict production PRAGMAs:
```sql
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA busy_timeout = 5000;
PRAGMA foreign_keys = ON;
```

### Automated Maintenance Routine (`edge.store.db.run_maintenance`)
A cron job executes maintenance daily at 02:00 UTC:
1. **Retention Pruning:** Prunes veto logs and telemetry entries older than 90 days.
2. **WAL Checkpoint:** Executes `PRAGMA wal_checkpoint(TRUNCATE)` to flush WAL logs to disk.
3. **Integrity Check:** Runs `PRAGMA integrity_check` to ensure zero database corruption.
4. **Vacuum:** Executes `VACUUM` to reclaim disk space and defragment b-trees.

### Manual Backup Command
To take an atomic hot backup of the live SQLite database without stopping services:
```bash
sqlite3 /opt/edge/data/edge.db ".backup /opt/edge/data/backup_$(date +%Y%m%d_%H%M%S).db"
```

---

## 5. Troubleshooting & Service Diagnostics

### Checking Systemd Services
On VPS-A:
```bash
sudo systemctl status edge-nats edge-ingest edge-features edge-strategist
```
On VPS-B:
```bash
sudo systemctl status nats-tunnel edge-news edge-veto edge-tracker edge-tg edge-watchdog
```

### Viewing Real-Time Logs
```bash
journalctl -u edge-strategist -f -o cat
journalctl -u edge-veto -f -o cat
journalctl -u edge-tg -f -o cat
```

### Investigating Memory Breaches (Exit Code 42)
If a service exits with exit code `42`:
- `MemoryBreaker` detected RSS exceeding 85% of its allocated `MemoryMax`.
- Check `/var/log/syslog` or systemd journal for:
  `[MEMORY_BREAKER] 🛑 Memory breach! RSS=... exceeds kill threshold ...`
- The systemd unit will automatically restart the process with a clean memory state.
