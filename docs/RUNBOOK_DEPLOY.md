# Deploy runbook

Code `/opt/edge`। Python `/opt/edge/.venv`। Unit file copy করিস না।

Service user আন্দাজ করিস না। প্রতিটা unit-এর জন্য দেখ:

```bash
systemctl show -p User edge-ingest
systemctl show -p User edge-news
systemctl show -p User edge-veto
```

Owner বলেছে amd-micro-1-এ এখন `trader:trader`। amd-micro-2-তে `edge-news` `ubuntu` দিয়ে চলতে দেখা গেছে। `chown` সেই user-এ কর।

## PR #10 মার্জের পর

দুই নোডেই:

```bash
cd /opt/edge
sudo git tag -f pre-pr10
sudo git pull --ff-only origin main
```

### amd-micro-1

এই PR-এ VPS-A service বদলায়নি। Pull-ই যথেষ্ট। দরকার হলে পরে দেখ।

### amd-micro-2

News আগে, তারপর veto। Owner-এর এখনকার user `ubuntu`।

```bash
sudo chown -R ubuntu:ubuntu /var/lib/edge
sudo systemctl restart edge-news
sudo systemctl restart edge-veto
sudo systemctl restart edge-tracker
sudo systemctl restart edge-tg
sudo systemctl restart edge-watchdog
```

`edge-tg` start হলে `setMyCommands` নিজে slim menu বসায়। Menu না বদলালে একবার:

```bash
sudo systemctl restart edge-tg
journalctl -u edge-tg -n 40 --no-pager | grep -E "command menu|setMyCommands"
```

তারপর Telegram-এ `/status`, `/positions`, `/pnl` দেখ। পুরনো `/fill` menu-তে থাকবে না, কিন্তু hidden alias হিসেবে চলতে পারে।

## Rollback

```bash
cd /opt/edge
sudo git checkout pre-pr10
```

তারপর tracker, tg, watchdog restart।

## Pause

`/status` দেখ। খুলতে admin `/resume`। `/pause`, `/resume`, `/kill`, `/close` শুধু admin। Config table `(k, v, updated_at)`।

## Permission

```bash
ls -l /var/lib/edge /var/lib/edge/edge.db /var/lib/edge/veto_budget.db /var/lib/edge/parquet
systemctl show -p User edge-tracker
systemctl show -p User edge-tg
```
