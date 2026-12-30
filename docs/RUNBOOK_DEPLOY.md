# Deploy runbook

Code `/opt/edge`। Python `/opt/edge/.venv`। Unit file copy করিস না।

Service user আন্দাজ করিস না। প্রতিটা unit-এর জন্য দেখ:

```bash
systemctl show -p User edge-ingest
systemctl show -p User edge-news
systemctl show -p User edge-veto
```

Owner বলেছে amd-micro-1-এ এখন `trader:trader`। amd-micro-2-তে `edge-news` `ubuntu` দিয়ে চলতে দেখা গেছে। `chown` সেই user-এ কর।

`/opt/edge`-এ root-owned file থাকলে সাধারণ user দিয়ে git চলে না। তখন `sudo git`।

## PR #9 মার্জের পর

দুই নোডেই:

```bash
cd /opt/edge
sudo git tag -f pre-pr9
sudo git pull --ff-only origin main
```

### amd-micro-1

আগে user দেখ, তারপর সেই user-এ chown কর। Owner-এর এখনকার user `trader`।

```bash
systemctl show -p User edge-ingest
sudo chown -R trader:trader /opt/edge/data /var/lib/edge/parquet
sudo systemctl restart edge-ingest
sudo systemctl restart edge-features
sudo systemctl restart edge-strategist
journalctl -u edge-ingest -n 80 --no-pager | grep -E "Futures REST|422|B-XAU_USDT|PARQUET"
journalctl -u edge-strategist -n 80 --no-pager | grep -E "S1_SKIP|skip telemetry|Emitted candidate"
```

`edge-ingest` restart না করলে পুরনো process পুরনো `/market_data/candles` আর `/market_data/orderbook` ধরে রাখতে পারে। তখন `B-XAU_USDT` 422ই থাকবে।

### amd-micro-2

News আগে, তারপর veto। Owner-এর এখনকার user `ubuntu`।

```bash
sudo chown -R ubuntu:ubuntu /var/lib/edge
sudo systemctl restart edge-news
sudo systemctl restart edge-veto
sudo systemctl restart edge-tracker
sudo systemctl restart edge-tg
sudo systemctl restart edge-watchdog
journalctl -u edge-news -n 80 --no-pager | grep -E "Schema migration|SQLite persistence path|persistence failed|Event:"
sqlite3 -readonly /var/lib/edge/edge.db "PRAGMA table_info(news_events);"
sqlite3 -readonly /var/lib/edge/edge.db "SELECT COUNT(*) FROM news_events;"
sqlite3 -readonly /var/lib/edge/edge.db "SELECT id, ts, action, ttl_min, summary FROM news_events ORDER BY ts DESC LIMIT 5;"
```

কিছুক্ষণ পর `COUNT(*)` বাড়ছে কিনা আবার দেখ। `action` column না থাকলে migration হয়নি, তখন news restart হয়েছে কিনা দেখ।

## Rollback

```bash
cd /opt/edge
sudo git checkout pre-pr9
```

তারপর ওপরের restart order।

## Pause

`/status` দেখ। খুলতে admin `/resume`। Config table `(k, v, updated_at)`।

## Permission

```bash
ls -l /var/lib/edge /var/lib/edge/edge.db /var/lib/edge/veto_budget.db /var/lib/edge/parquet
namei -l /var/lib/edge/veto_budget.db
systemctl show -p User edge-ingest
systemctl show -p User edge-news
```
