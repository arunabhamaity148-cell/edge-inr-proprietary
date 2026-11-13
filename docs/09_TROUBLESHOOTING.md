# Document 09: Troubleshooting & Operations Runbook (Benglish)

Ei document-e amra bujhbo VPS-e jodi kono service crash kore, internet slow hoy, ba bot uttor na dey, tobe kivabe `journalctl` log dekhe 2 minute-e problem solve korte hoy.

---

## 1. Quick Emergency Triage Flowchart

```
Bot Telegram-e uttor dicche na?
              │
              ├── Step 1: VPS B-te AutoSSH Tunnel check koro
              │   `sudo systemctl status nats-tunnel`
              │   (Failed hole: `sudo systemctl restart nats-tunnel`)
              │
              ├── Step 2: VPS B-te Telegram Bot check koro
              │   `sudo systemctl status edge-tg`
              │   (Log dekho: `journalctl -u edge-tg -n 50 -f`)
              │
              └── Step 3: VPS A-te Ingestion & Core check koro
                  `sudo systemctl status edge-ingest edge-features edge-strategist`
```

---

## 2. Most Useful `systemctl` & `journalctl` Commands

### Live Log Dekhar Commands (`-f` mane live streaming):
```bash
# Telegram bot-er live log:
journalctl -u edge-tg -n 50 -f

# Veto engine-er log:
journalctl -u edge-veto -n 50 -f

# Core ingestion log (VPS A):
journalctl -u edge-ingest -n 50 -f

# AutoSSH NATS tunnel log (VPS B):
journalctl -u nats-tunnel -n 50 -f
```

### Restart Commands:
```bash
# Kono ekta specific service restart kora:
sudo systemctl restart edge-tg

# Shob Gate services ek sathe restart kora (VPS B):
sudo systemctl restart nats-tunnel edge-news edge-veto edge-tg edge-watchdog

# Shob Core services restart kora (VPS A):
sudo systemctl restart edge-ingest edge-features edge-strategist
```

---

## 3. Top 5 Common Problems & Instant Fixes

### Problem 1: `nats-tunnel` Inactive ba Port 4222 Connect Hocche Na
- **Symptoms:** VPS B-r services log-e bolche `NATS connection refused` ba `Cannot connect to nats://127.0.0.1:4222`.
- **Reason:** AutoSSH tunnel drop hoyeche ba VPS A-r NATS server restart hoyeche.
- **Fix:**
  ```bash
  # VPS B-te run koro:
  sudo systemctl restart nats-tunnel
  sudo systemctl status nats-tunnel
  ```

---

### Problem 2: Memory Limit Exceeded / OOM Warning
- **Symptoms:** Telegram-e Watchdog alert esheche: `OOM_WARNING: RSS > 240MB`.
- **Reason:** Fixed memory buffer 85% cross korche.
- **Fix:**
  Watchdog automatically safe garbage collection kore ebong restart kore. Kintu tumi manual restart korte paro:
  ```bash
  sudo systemctl restart edge-ingest edge-features
  ```

---

### Problem 3: Telegram Bot `/status` Dile Uttor Dicche Na
- **Symptoms:** Commands send korle Telegram bot theke kono reply ashe na.
- **Reason:** `edge-tg` service crash koreche ba token invalid.
- **Fix:**
  ```bash
  # Log check koro:
  journalctl -u edge-tg -n 30 --no-pager

  # Jodi bondho thake, restart koro:
  sudo systemctl restart edge-tg
  ```

---

### Problem 4: `G0_FEED_STALE` Veto Alert Ashche
- **Symptoms:** Veto log-e dekhache `G0_FEED_STALE_65.2S`.
- **Reason:** Binance ba CoinDCX WebSocket theke data 60 seconds-er besi deri kore asche (internet drop ba geo-block).
- **Fix:**
  1. VPS A-te giye `edge-ingest` log dekho:
     ```bash
     journalctl -u edge-ingest -n 30 -f
     ```
  2. Exchange connection reconnect hocche kina dekho. Normal case-e 15-30s-e automatic reconnect hoye jaay.

---

### Problem 5: Database Locked Error
- **Symptoms:** Log-e bolche `sqlite3.OperationalError: database is locked`.
- **Reason:** Multiple processes non-WAL mode-e access korar cheshta korche.
- **Fix:**
  Amader database WAL mode-e configure kora ache. Jodi kokhono lock hoy:
  ```bash
  # Check permissions:
  sudo chown -R trader:trader /var/lib/edge
  sudo chmod 755 /var/lib/edge
  sudo chmod 644 /var/lib/edge/edge.db
  ```

---

## 4. Disaster Recovery (Full Reset & Clean Restart)

Jodi kokhono mone hoy je system purapuri hang hoye geche, ei sequence follow koro:

```bash
# --- VPS A (Core) ---
sudo systemctl stop edge-ingest edge-features edge-strategist
sudo systemctl start edge-ingest edge-features edge-strategist
sudo systemctl status edge-ingest edge-features edge-strategist

# --- VPS B (Gate) ---
sudo systemctl stop edge-news edge-veto edge-tg edge-watchdog nats-tunnel
sudo systemctl start nats-tunnel
sleep 3
sudo systemctl start edge-news edge-veto edge-tg edge-watchdog
sudo systemctl status nats-tunnel edge-news edge-veto edge-tg edge-watchdog
```
Ei step follow korle system 100% fresh clean state-e fire ashe!
