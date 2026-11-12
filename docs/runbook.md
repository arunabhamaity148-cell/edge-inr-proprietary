# EDGE/INR Operational Runbook

Single Source of Truth (SSOT) operational procedures for running EDGE/INR across 2× 1GB Oracle ARM VPS instances.

---

## 1. Multi-Host Process Architecture

| Host | Node ID | Services | Memory Budget | Purpose |
|---|---|---|---|---|
| **VPS-A** | `edge-core` | `nats-server`, `edge-ingest`, `edge-features`, `edge-strategist` | 815 MB / 1024 MB | Heavy tick processing, ring buffers, Parquet archiving, scanner loops. |
| **VPS-B** | `gate` | `edge-news`, `edge-veto`, `edge-tg`, `edge-watchdog`, SQLite DB | 480 MB / 1024 MB | News ingestion, sentiment lexer, G0-G6 veto stack, Telegram bridge, and audit ledger. |

---

## 2. Startup Sequence

1. **Start VPS-A NATS & Core Services**:
   ```bash
   sudo systemctl start nats-edge
   sudo systemctl start edge-ingest
   sudo systemctl start edge-features
   sudo systemctl start edge-strategist
   ```

2. **Start VPS-B Gate Services**:
   ```bash
   sudo systemctl start edge-news
   sudo systemctl start edge-veto
   sudo systemctl start edge-tg
   sudo systemctl start edge-watchdog
   ```

3. **Verify Health**:
   Send `/status` in Telegram. Confirm all feeds, clock skew, and heartbeat statuses return green.

---

## 3. Incident Response & Emergency Procedures

### 3.1 Feed Stall (>60s) or Sequence Gap Break
- **Symptom**: Binance or CoinDCX WebSocket drops or skips update sequence IDs (`pu != last_u`).
- **Automated Reaction**: Feeds mark bars as `stale=True`. Gate G0 automatically triggers hard veto.
- **Manual Action**:
  ```bash
  sudo systemctl restart edge-ingest
  ```
  Watchdog resumes normal clearance once feed freshness is restored (<60s).

### 3.2 Clock Skew (>1.5s)
- **Symptom**: G0 halts trading with `G0_CLOCK_SKEW`.
- **Resolution**:
  ```bash
  sudo chronyc tracking
  sudo chronyc makestep
  ```

### 3.3 Memory Breaker & Process Restart Loop
- **Symptom**: Service hits >85% of `MemoryMax` (e.g. 272 MB on strategist), cleanly exits with code 42.
- **System Behavior**: Systemd restarts the process automatically. Watchdog tracks restart rate. If >3 restarts within 10 minutes, watchdog activates global kill-switch.

### 3.4 Telegram Bot Unreachable
- **Non-Negotiable Rule (Blueprint §8)**: *No signal emitted in the last 10 minutes = NO TRADE, EVER.*
- If Telegram API is down, trading halts fail-closed.

### 3.5 Manual Emergency Kill-Switch
- Send `/liquidate` or `/pause` in Telegram.
- Both commands write `Kill(state=True)` to JetStream subject `edge.cmd.killswitch`.
- All candidate emission and signal firing immediately freeze.

---

## 4. Maintenance Cadence
- **Daily**: 5-minute `/status` check on feeds, RSS, and pending limiters.
- **Weekly**: `/vetolog` audit and slippage analysis against simulated execution.
- **Monthly**: Isotonic calibration refit and veto anti-overfit review (investigate rules blocking >= 5 signals with hypothetical net win >= 1.5R).
