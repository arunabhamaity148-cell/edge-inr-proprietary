# Deploy runbook

User `ubuntu`। Code `/opt/edge`। Python `/opt/edge/.venv`। Unit file copy করিস না। Drop-in `override.conf`-এ `User=ubuntu` থাকে।

`/opt/edge`-এ root-owned file থাকলে `ubuntu` দিয়ে git চলে না। তখন `sudo git`।

## PR #8 মার্জের পর

দুই নোডেই:

```bash
cd /opt/edge
sudo git tag -f pre-pr8
sudo git pull --ff-only origin main
sudo mkdir -p /var/lib/edge/parquet
sudo chown -R ubuntu:ubuntu /var/lib/edge /opt/edge/data
```

`chown` veto/watchdog restart-এর আগে। না হলে `attempt to write a readonly database`।

### amd-micro-1

```bash
sudo systemctl restart edge-nats
sudo systemctl restart edge-ingest
sudo systemctl restart edge-features
sudo systemctl restart edge-strategist
journalctl -u edge-ingest -n 80 --no-pager | grep -E "Parquet base dir|PARQUET|422|B-XAU_USDT"
journalctl -u edge-strategist -n 80 --no-pager | grep -E "S1_SKIP|Emitted candidate"
```

### amd-micro-2

News আগে, তারপর veto।

```bash
sudo systemctl restart nats-tunnel
sudo systemctl restart edge-news
sudo systemctl restart edge-veto
sudo systemctl restart edge-tracker
sudo systemctl restart edge-tg
sudo systemctl restart edge-watchdog
journalctl -u edge-news -n 80 --no-pager | grep -E "SQLite persistence path|persistence failed|Event:"
sqlite3 -readonly /var/lib/edge/edge.db "SELECT COUNT(*) FROM news_events;"
sqlite3 -readonly /var/lib/edge/edge.db "SELECT id, ts, ttl_min, summary FROM news_events ORDER BY ts DESC LIMIT 5;"
sqlite3 -readonly /var/lib/edge/edge.db "SELECT k, v, updated_at FROM config WHERE k = 'killswitch';"
```

## Rollback

```bash
cd /opt/edge
sudo git checkout pre-pr8
```

তারপর ওপরের restart order।

## Pause

`/status` দেখ। খুলতে admin `/resume`। Config table `(k, v, updated_at)`।

## Permission

```bash
ls -l /var/lib/edge /var/lib/edge/edge.db /var/lib/edge/veto_budget.db /var/lib/edge/parquet
namei -l /var/lib/edge/veto_budget.db
```
