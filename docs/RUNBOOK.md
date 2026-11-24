# EDGE | INR Quant — Operator Runbook & Procedures
> **Manual Execution Runbook, 19 Telegram Commands & Emergency Troubleshooting**  
> *Author: Arun — The Crypto Researcher*  
> *Target Execution: CoinDCX Futures / Delta Exchange India & Telegram Interface*  
> *Language: Benglish (Romanized Bengali) with Standard Technical English Terms*

---

## 1. Operator Commandments (Tredarer Mul Niyomavali)

1. **Axiom A1 Discipline (Shobshomoy Manual Execution):**  
   System kono din exchange-e automatic order pathabe na. Telegram-e jokhon signal card ashbe, card-ti bhalo kore pore (Entry Zone, Stop-Loss, TP1, TP2) CoinDCX ba Delta Exchange India-te manual limit/market order place korun.
2. **TTL Invariant (Signal Time-To-Live):**  
   Protiti signal card-e ekta specific TTL thake (typically 300 theke 900 seconds). Jodi signal ashar por 5 theke 15 minute par hoye jay ebong apni order na den, tobe Tracker seta `STALE` mark kore dey. Kokhono stale ba expired signal-e trade korben na.
3. **Emergency Stop is Inviolable:**  
   Exchange-e kono unusual spike, connectivity problem, ba market crash dekhle kono dvidha chara Telegram-e `/pause` ba `/kill` command pathiye system standby korun.

---

## 2. Complete 19 Telegram Command Reference

Shob command-e strict admin authentication thake (`TELEGRAM_ADMIN_CHAT_IDS`). Unauthorized user-der command reject hoy.

### ক. Read-Only & Diagnostics Commands

| Command | Usage & Example | Action & Behavior |
| :--- | :--- | :--- |
| **`/status`** | `/status` | Fleet health report: 9-ti systemd process-er live status, RSS memory, VPS-A ও VPS-B connection ebong killswitch state show kore. |
| **`/why`** | `/why` | 7-ti traded symbols (`BTC`, `ETH`, `SOL`, `XRP`, `DOGE`, `LINK`, `ADA`)-er prottitar latest reject/veto reason ebong relative age (`5m ago`, `2h ago`) show kore. |
| **`/positions`** | `/positions` | Currently open active positions, tader entry price, current mark price, trailing SL, ebong unrealized P&L show kore. |
| **`/pnl`** | `/pnl` | Realized P&L ledger summary: total trades, win rate, daily/weekly/monthly stats, ebong Indian 30% VDA tax & 1% TDS details. |
| **`/vetolog`** | `/vetolog` | Recent veto hoye jawa candidate signal-er list, timestamp, pair ebong veto gate code report kore. |
| **`/calib`** | `/calib` | PAVA isotonic calibration diagnostics (Brier score, sample count, calibration curve) display kore. |
| **`/help`** | `/help` | Registered shob command-er categorised list ebong brief guide dekhay. |
| **`/start`** | `/start` | Bot initialization ebong operator verification message pathay. |

### খ. Trade & Risk Control Commands

| Command | Usage & Example | Action & Behavior |
| :--- | :--- | :--- |
| **`/fill`** | `/fill sig_101 68500 0.05` | Exchange-e manual fill confirm hole Tracker-e entry price ebong executed quantity record kore position `ACTIVE` kore. |
| **`/tp`** | `/tp sig_101 71000` | Open active position-er Take-Profit target update kore. |
| **`/sl`** | `/sl sig_101 67200` | Stop-loss price adjust kore (trailing SL policy apply kore). |
| **`/close`** | `/close sig_101 70200` | Exchange-e trade manually exit korar por exit price record kore PnL ledger update kore. |
| **`/skip`** | `/skip sig_101` | Kono proposed candidate signal-e trade na nite chaile seta officially skip mark kore. |
| **`/cancel`** | `/cancel sig_101` | Kono pending ba expired signal cancel kore. |
| **`/confirm`** | `/confirm sig_101` | Exchange-e order dewar aage signal validation acknowledgment provide kore. |
| **`/size`** | `/size 0.01` | Risk multiplier ba equity risk percentage override kore (e.g. 1% risk). |
| **`/pause`** | `/pause` | System-e temporary pause flag activate kore—notun signal generate kora bondho hoy. |
| **`/resume`** | `/resume` | Pause state theke punoray normal signal evaluation shuru kore. |
| **`/kill`** | `/kill` | **Emergency Master Killswitch**—sathe sathe database-e fail-closed state latch kore puro system halt kore. |

---

## 3. Daily Trade Execution Workflow (Step-by-Step)

1. **Step 1: Signal Arrival in Telegram**  
   Telegram channel-e ekta structured card ashbe:
   - Pair: `BTC/USDT`
   - Direction: `LONG`
   - Strategy: `S2_SWEEP`
   - Entry Range: `68,200 – 68,500`
   - Initial Stop Loss: `67,200`
   - Take Profit Targets: `TP1: 69,800 (50%)`, `TP2: 71,200 (30%)`
   - Calibrated Win Probability: `64.2%`
   - Signal TTL: `300s`

2. **Step 2: Order Placement on Exchange**  
   CoinDCX ba Delta Exchange app/web-e login korun. Recommended entry range-e limit order ba market order place korun.

3. **Step 3: Record Fill in Telegram**  
   Order execute hole bot-e command din:
   ```text
   /fill sig_20261124_01 68450 0.05
   ```
   System confirm korbe: *Position ACTIVE at 68,450. Trailing SL armed.*

4. **Step 4: Target & Stop Management**  
   - Price TP1 hit korle 50% profit book korun ebong `/sl sig_20261124_01 68450` diye SL break-even-e shift korun.
   - Price TP2 hit korle baki portion close korun ebong Telegram-e `/close sig_20261124_01 71200` pathan.

---

## 4. Emergency Killswitch & Resumption Procedures

### Activation
Jodi market-e sudden crash hoy ba exchange API freeze hoy:
```text
/pause  (Temporary Pause)
/kill   (Emergency Hard Shutdown)
```
**System Response:**
- SQLite `config` table-e `key="killswitch", value="1"` atomically save hoy.
- NATS-e `edge.cmd.killswitch` message publish hoy.
- Strategist sathe sathe candidate generation bondho kore.
- Veto engine fail-closed hoye shob candidate reject kore.
- Watchdog critical red alert log kore.

### Resumption
Situation normal hole ebong exchange sanity verify korar por:
```text
/resume
```
**System Response:**
- SQLite `config`-e `killswitch="0"` hoy.
- Normal state-e system wapas ashbe ebong `/status`-e "FLEET HEALTHY" dekhabe.

---

## 5. SQLite Database Maintenance & WAL Management

Database file location: `/opt/edge/data/edge.db` (ba `/var/lib/edge/edge.db`).

### Automated Daily Maintenance (Cron at 02:00 UTC)
System automated script run kore:
1. **Pruning:** 90 diner purono veto logs ebong telemetry clean kore.
2. **WAL Checkpoint:** `PRAGMA wal_checkpoint(TRUNCATE)` chaliye RAM theke disk-e flush kore.
3. **Integrity Check:** `PRAGMA integrity_check` diye zero corruption ensure kore.
4. **Vacuum:** `VACUUM` diye disk fragmentation clear kore.

### Manual Hot Backup Command
Production service bondho na kore live database backup nite:
```bash
sqlite3 /opt/edge/data/edge.db ".backup '/opt/edge/data/backup_$(date +%Y%m%d_%H%M%S).db'"
```

---

## 6. Service Troubleshooting & Diagnostics

### Systemd Service Status Check
VPS-A-te:
```bash
sudo systemctl status edge-nats edge-ingest edge-features edge-strategist --no-pager
```
VPS-B-te:
```bash
sudo systemctl status nats-tunnel edge-news edge-veto edge-tracker edge-tg edge-watchdog --no-pager
```

### Live Log Streaming
```bash
journalctl -u edge-tg -f -o cat
journalctl -u edge-veto -f -o cat
journalctl -u edge-strategist -f -o cat
```

### Exit Code 42 Investigation (MemoryBreaker Triggered)
Jodi kono service restart hoy ebong logs-e dekha jay `Exit Code 42`:
- Tar mane holo process-ti 180 MB RSS limit (tracker-er khetre 256 MB) reach korechilo.
- `MemoryBreaker` safely graceful flush kore process restart koreche.
- Eta normal ebong expected safety behavior—systemd sathe sathe 2 second-e clean memory niye process restart kore dey.

---
*Runbook version 2.0.0 — Fully Verified for Live Operations.*
