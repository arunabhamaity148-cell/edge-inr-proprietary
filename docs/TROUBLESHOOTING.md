# EDGE/INR Troubleshooting & Debugging Guide (Benglish)

Jokhon system-e kono somossya hobe, ghabre jabe na! Ei runbook step-by-step follow korle 2 minute-e problem solve korte parbe.

---

## 1. Quick Cheat Sheet: Service Status & Logs Dekha

### Status Check:
```bash
# Ekti specific service active kina dekhar jonno:
sudo systemctl status edge-ingest
sudo systemctl status edge-veto
sudo systemctl status nats-tunnel

# Shob service ek sathe check kora:
sudo systemctl status edge-*
```

### Live Log Dekha (`journalctl`):
Shob service-er console output Linux system journal-e record hoy:
```bash
# Live stream logs (Ctrl+C mere exit koro):
journalctl -u edge-strategist -f -o cat
journalctl -u edge-veto -f -o cat
journalctl -u edge-tg -f -o cat
journalctl -u nats-tunnel -f -o cat

# Last 100 lines log dekhar jonno:
journalctl -u edge-veto -n 100 --no-pager
```

---

## 2. Common Scenarios & Instant Fixes

### Scenario 1: VPS B NATS Connect Korte Parche Na
- **Symptom:** `edge-veto` ba `edge-tg` log-e dekhache `[NATS] Retrying in 2.0s...` ba connection timeout.
- **Karon:** VPS B theke VPS A-te AutoSSH tunnel bondho hoye geche ba VPS A-r IP change hoyeche.
- **Fix:**
  1. VPS B-te check koro tunnel cholche kina:
     ```bash
     sudo systemctl status nats-tunnel
     journalctl -u nats-tunnel -n 20 --no-pager
     ```
  2. Jodi tunnel failed thake, restart koro:
     ```bash
     sudo systemctl restart nats-tunnel
     ```
  3. Check koro VPS A-te port 22 reachable kina:
     ```bash
     ssh -i /opt/edge/.ssh/id_rsa trader@<VPS_A_IP>
     ```

---

### Scenario 2: Veto Gate `G0_CLOCK_SKEW` Trigger Hoyeche
- **Symptom:** Telegram-e kono signal asche na, `/vetolog` dile dekhache `G0_CLOCK_SKEW_2.10S`.
- **Karon:** VPS-er clock NTP server er sathe out-of-sync hoye geche (> 1.5 seconds skew).
- **Fix:**
  Chrony time server force sync koro:
  ```bash
  sudo chronyc tracking
  sudo chronyc makestep
  ```
  Sync hoye gele 60 second-er moddhe Veto gate abar green hoye jabe.

---

### Scenario 3: `G0_FEED_STALE` Signal Block Korche
- **Symptom:** `/vetolog`-e dekhache `G0_FEED_STALE_75.0S`.
- **Karon:** Binance ba CoinDCX WebSocket connection internet lag-er jonno drop koreche.
- **Fix:**
  VPS A-te giye ingest restart koro:
  ```bash
  sudo systemctl restart edge-ingest
  journalctl -u edge-ingest -f -o cat
  ```
  New ticks receive shuru hole feed stale mask auto clear hoye jabe.

---

### Scenario 4: SQLite Database Permission Error
- **Symptom:** Log-e dekhache `sqlite3.OperationalError: unable to open database file: /var/lib/edge/edge.db`.
- **Karon:** `/var/lib/edge` directory-r ownership `root`-er kache chole geche, `trader` user write korte parche na.
- **Fix:**
  Ownership fix kore dao:
  ```bash
  sudo chown -R trader:trader /var/lib/edge /var/log/edge
  sudo chmod 750 /var/lib/edge /var/log/edge
  sudo systemctl restart edge-veto edge-tg
  ```

---

### Scenario 5: Service OOM Restart (Exit code 42)
- **Symptom:** `systemctl status edge-strategist`-e dekhache `code=exited, status=42`.
- **Karon:** Blueprint §1.4 memory protection! Service-er RAM usage 85% of `MemoryMax` cross koreche. Systemd cleanly restart korieche jate kernel panic na hoy.
- **Fix:** Eta ekta intended safety feature! Kichu korar dorkar nei, systemd nijer theke clean memory state-e service abar start kore diyeche.

---

### Scenario 6: Telegram Bot Reply Korche Na
- **Symptom:** `/status` ba `/help` pathale bot kono uttor dichhe na.
- **Fix:**
  1. Check koro `edge-tg` service active kina:
     ```bash
     sudo systemctl status edge-tg
     journalctl -u edge-tg -n 50 --no-pager
     ```
  2. Jodi log-e dekho `Unauthorized` ba `Token invalid`, check koro `/opt/edge/.env` file-e `TELEGRAM_BOT_TOKEN` thik ache kina.
  3. Restart koro:
     ```bash
     sudo systemctl restart edge-tg
     ```
