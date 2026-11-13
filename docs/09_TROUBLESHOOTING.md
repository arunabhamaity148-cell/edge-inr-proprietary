# 09_TROUBLESHOOTING.md — Operations Runbook & Failure Triage (Benglish)

Ei document-e amra bujhbo VPS-e bot cholakale jodi kono problem hoy, kivabe ekjon professional DevOps engineer-er moto instant problem detect ar fix korbe.

---

## 1. Quick Emergency Diagnostic Checklist (Prothom 60 Second)

Jodi Telegram-e kono alert ashe ba mone hoy bot responsive na, prothome SSH diye VPS-e dhukhe ei 3-ti command chalao:

### Step 1: Check Services Status
```bash
# VPS A:
sudo systemctl status edge-ingest edge-features edge-strategist

# VPS B:
sudo systemctl status nats-tunnel edge-gate edge-tracker edge-telegram
```
- Shob service **`active (running)`** (Green) thaka chai.
- Jodi kono service `failed` (Red) ba `inactive` thake, niche tar fix dewa ache.

### Step 2: Check RAM Usage
```bash
free -h
# Output example:
#               total        used        free      shared  buff/cache   available
# Mem:          960Mi       210Mi       520Mi       1.0Mi       230Mi       750Mi
```
- Used RAM jodi **< 300MB** hoy, shob normal ache.
- Jodi Used RAM > 800MB hoy, swap memory fill hoye gele OOM freeze hote pare.

### Step 3: Check NATS Connection (AutoSSH)
```bash
# VPS B theke run koro:
nc -zv 127.0.0.1 4222
# Result must say: Connection to 127.0.0.1 4222 port [tcp/*] succeeded!
```

---

## 2. Common Scenarios & Instant Solutions (Troubleshooting Matrix)

### Scenario A: VPS B-te "NATS Tunnel Disconnected"
- **Lokhon:** VPS B-r logs-e `nats: no servers available for connection` error dekhasche.
- **Karon:** Oracle Cloud internal network reset hoye AutoSSH tunnel drop hoyeche.
- **Fix:**
  ```bash
  # VPS B-te AutoSSH restart koro:
  sudo systemctl restart nats-tunnel
  
  # Status verify koro:
  sudo systemctl status nats-tunnel
  ```

---

### Scenario B: Memory Alert (RAM > 250MB Soft Warning)
- **Lokhon:** Telegram-e alert esheche: `⚠️ MEMORY WARNING: RSS 256MB > 250MB soft limit`.
- **Karon:** Binance WS theke abnormal tick burst ba high volatility period-e buffer temporary barche.
- **Fix:**
  1. SNIPER v2 er `MemoryManager` automatic background-e `gc.collect(0)` chalay buffer release korbe.
  2. Tumi chaile manual GC flush korte paro service restart na korei:
     `kill -USR1 <pid>` (triggers emergency GC collect).
  3. Kono karone jodi RAM 280MB chharie jaay, clean restart koro:
     ```bash
     sudo systemctl restart edge-ingest edge-features
     ```

---

### Scenario C: "Data Stale (> 3.0s)" ba Feed Disconnect
- **Lokhon:** Strategist logs-e `G15_STALE_FEED: Binance tick age 4.2s > 3.0s` dekhiye trade veto korche.
- **Karon:** Binance WebSocket connection silent freeze hoye geche ba internet packet loss hocche.
- **Fix:**
  1. A1 Feed Steward-er built-in auto-reconnect 10 second wait kore WS re-establish korbe.
  2. Jodi 1 minute-eo fix na hoy:
     ```bash
     # VPS A-te Ingestion restart koro:
     sudo systemctl restart edge-ingest
     ```

---

### Scenario C1: CoinDCX WebSocket HTTP 503 & Automatic 15-Minute REST Fallback
- **Lokhon:** CoinDCX WebSocket server-side HTTP 503 error dicche.
- **Auto-Mitigation Mechanism:**
  1. **Exponential Backoff:** WS failure hole bot 5s, 10s, 20s... exponential backoff kore connection attempt slow kore dey.
  2. **15-Minute REST-Only Mode:** Jodi WS ektana 3-bar fail kore, bot automatic **15 minute-er jonno WebSocket connection bondho kore strictly REST API polling mode-e switch kore** (`_rest_only_until`).
  3. **Disk Space Saving:** Repeated 503 errors `WARNING` theke `DEBUG` log level-e transfer kora hoyeche, fole VPS disk journalctl fill hoy na.
  4. Manual kono intervention lagbe na; bot 15 minute por automatic WS punoray probe korbe.

---

### Scenario D: SQLite Database "database is locked"
- **Lokhon:** Trade Tracker ba Gate engine-e `sqlite3.OperationalError: database is locked`.
- **Karon:** Multiple process ekoi sathe `/var/lib/edge/edge.db`-te write korar cheshta korche.
- **Fix:**
  1. Amader database already `WAL` (Write-Ahead Logging) mode-e chole (`PRAGMA journal_mode=WAL;`), jate concurrent read-write crash na kore.
  2. Kono dangling process check korte:
     ```bash
     sudo lsof /var/lib/edge/edge.db
     ```
  3. Proyojon hole Gate service restart koro:
     ```bash
     sudo systemctl restart edge-gate
     ```

---

### Scenario E: Telegram Bot Not Responding
- **Lokhon:** `/status` ba `/positions` type korle bot kono reply dicche na.
- **Karon:** Telegram polling loop crash koreche ba Telegram API timeout hoyeche.
- **Fix:**
  ```bash
  # Logs check koro:
  journalctl -u edge-telegram -n 50 --no-pager
  
  # Restart koro:
  sudo systemctl restart edge-telegram
  ```
- **Graceful SIGTERM Handling:** Systemd `SIGTERM` ba `SIGINT` pathale Telegram Bridge instant polling cancel kore 3-second-er moddhe clean shutdown hoy. 90-second timeout ba SIGKILL crash completely eliminated!

---

## 3. Systemd Master Control Commands (Quick Copy-Paste)

### VPS A (Core Node):
```bash
# Restart All Core:
sudo systemctl restart edge-ingest edge-features edge-strategist

# Stop All Core:
sudo systemctl stop edge-ingest edge-features edge-strategist

# View Ingestion Logs in real-time:
journalctl -u edge-ingest -f

# View Feature Engine Logs in real-time:
journalctl -u edge-features -f

# View Strategist Logs in real-time:
journalctl -u edge-strategist -f
```

### VPS B (Gate Node):
```bash
# Restart All Gate:
sudo systemctl restart nats-tunnel edge-gate edge-tracker edge-telegram

# Stop All Gate:
sudo systemctl stop nats-tunnel edge-gate edge-tracker edge-telegram

# View Veto Gate Logs in real-time:
journalctl -u edge-gate -f

# View Tracker Logs in real-time:
journalctl -u edge-tracker -f

# View Telegram Logs in real-time:
journalctl -u edge-telegram -f
```

---

## 4. Disaster Recovery & Zero-Loss Guarantee

Jodi kono karone VPS poora crash kore ba reboot hoy:
1. **Ubuntu Systemd Auto-Start:** Shob service `Restart=always` ebong `WantedBy=multi-user.target` diye configure kora. VPS reboot houar sathe sathe 15 second-er moddhe shob service automatically up hoye jabe!
2. **Trade Recovery:** Open trades `/var/lib/edge/edge.db`-te SQLite disk storage-e safe thake. Reboot houar por `edge-tracker` database theke open positions read kore punoray Binance WebSocket-er sathe match kore tracking resume korbe.
3. **No Phantom Orders:** Exchange-e Stop Loss order already boshe thake, tai server 10 minute bondho thakleo market adverse move korle exchange SL execute kore capital safe rakhbe!

---
*End of Documentation. For full overview, refer back to [README.md](file:///c:/Users/Arun/OneDrive/Desktop/edge-inr-proprietary/README.md).*
