# Deploy runbook

Code `/opt/edge`। Python `/opt/edge/.venv`। Unit file copy করিস না। Live host-এ drop-in থাকতে পারে, তাই repo file দেখে user আন্দাজ করিস না।

## সবসময় আগে user দেখ

`chown` করার আগে প্রতিটা unit-এর জন্য চালা:

```bash
systemctl show -p User edge-nats
systemctl show -p User edge-ingest
systemctl show -p User edge-features
systemctl show -p User edge-strategist
systemctl show -p User edge-news
systemctl show -p User edge-veto
systemctl show -p User edge-tracker
systemctl show -p User edge-tg
systemctl show -p User edge-watchdog
```

Owner-এর live host থেকে এই টেবিল:

| Host | Unit | Live user | Path |
|---|---|---|---|
| `amd-micro-1` | `edge-nats` | `edge` | `/var/lib/edge/jetstream` |
| `amd-micro-1` | `edge-ingest`, `edge-features`, `edge-strategist` | `trader` | `/opt/edge/data`, `/var/lib/edge/parquet` |
| `amd-micro-2` | `edge-news`, `edge-veto`, `edge-tracker`, `edge-tg`, `edge-watchdog` | `ubuntu` | `/var/lib/edge` |

Repo-র `deploy/*.service`-এ VPS-B unit এখনও `User=trader` লেখা। Live host-এ `ubuntu` দেখা গেছে। `systemctl show -p User` যা বলে, সেটাই সত্যি।

## JetStream store safeguard

NATS JetStream consumer state রাখে `/var/lib/edge/jetstream`-এ। Directory root-owned বা ভুল user-এর হলে NATS `err_code=10012` বা `10104` আর `error creating store for consumer` দিতে পারে।

তখন কোড core subscribe-এ নামতে পারে। Core subscribe restart-এর পর পুরনো killswitch message ফিরিয়ে আনে না। JetStream `deliver_policy="last"` সেই replay দেয়। তাই store ঠিক না থাকলে halt protection দুর্বল হয়।

### Checklist

1. VPS-A-তে user দেখ:

```bash
systemctl show -p User edge-nats
ls -ld /var/lib/edge/jetstream
```

2. User `edge` হলে, আর directory অন্য কারো হলে:

```bash
sudo chown -R edge:edge /var/lib/edge/jetstream
sudo chmod 750 /var/lib/edge/jetstream
```

3. Restart ক্রম মানিস। আগে NATS, তারপর strategist, তারপর VPS-B consumer।

amd-micro-1:

```bash
sudo systemctl restart edge-nats
sudo systemctl restart edge-strategist
```

amd-micro-2:

```bash
sudo systemctl restart edge-veto
sudo systemctl restart edge-tracker
sudo systemctl restart edge-tg
```

4. Log দেখ:

```bash
journalctl -u edge-nats -n 80 --no-pager
journalctl -u edge-veto -n 80 --no-pager | grep -E "10012|10104|creating store|core subscribe"
```

`error creating store for consumer` আর না থাকলে, আর `Falling back to core subscribe` না উঠলে, store ঠিক আছে।

## PR #12 মার্জের পর

এই PR-এ S7–S10 যোগ হয়েছে, কিন্তু চারটে flag default `false`। Flag বন্ধ থাকলে live candidate, gate, আর card বদলায় না।

দুই নোডেই:

```bash
cd /opt/edge && sudo git tag -f pre-pr12 && sudo git pull --ff-only origin main
```

amd-micro-1-এ `edge-ingest`, `edge-features`, `edge-strategist` restart শুধু তখনই কর, যদি সেই service যে file চালায় সেটা বদলে থাকে। Flag বন্ধ রাখলে নতুন poller চালু হয় না।

### amd-micro-1

Pull-ই যথেষ্ট। কোনো service file বদলায়নি। দরকার হলে পরে `systemctl status` দেখ।

### amd-micro-2

একই pull। Runtime file বদলায়নি বলে restart লাগবে না। Menu বা card পুরনো দেখালে তখনই `edge-tg` restart কর।

তারপর Telegram-এ `/status`, `/positions`, `/pnl` দেখ।

## Rollback

```bash
cd /opt/edge
sudo git checkout pre-pr12
```

এই PR runtime বদলায়নি। Rollback-এর পরও service restart শুধু তখনই কর, যদি কোনো চালু file আগের commit-এ ফিরে যায়।

## Pause

`/status` দেখ। খুলতে admin `/resume`। `/pause`, `/resume`, `/kill`, `/close` শুধু admin। Config table `(k, v, updated_at)`। শুধু SQLite-এ `v='0'` লিখলেই হবে না, কারণ JetStream-এ পুরনো halt থাকতে পারে।

## Permission দেখার checklist

```bash
ls -ld /var/lib/edge /var/lib/edge/jetstream /var/lib/edge/parquet /opt/edge/data
ls -l /var/lib/edge/edge.db /var/lib/edge/veto_budget.db
systemctl show -p User edge-nats
systemctl show -p User edge-ingest
systemctl show -p User edge-veto
systemctl show -p User edge-tracker
systemctl show -p User edge-tg
```

VPS-A parquet বা data লিখতে না পারলে আগে `systemctl show -p User edge-ingest` দেখ, তারপর সেই user-কে `/opt/edge/data` আর `/var/lib/edge/parquet` দাও। Owner-এর live host-এ সেই user `trader`।

VPS-B SQLite লিখতে না পারলে আগে `systemctl show -p User edge-veto` দেখ, তারপর সেই user-কে `/var/lib/edge` দাও। Owner-এর live host-এ সেই user `ubuntu`। JetStream directory আলাদা: সেটা `edge-nats`-এর user-এর।

## নতুন মানুষের জন্য ছোট ক্রম

1. দুই মেশিনে `hostname` দেখ। `amd-micro-1` না `amd-micro-2`।
2. `systemctl show -p User` দিয়ে user লিখে রাখ।
3. `git pull` কর।
4. Runtime file না বদলালে restart করিস না।
5. Telegram-এ `/status` দেখ।
6. কিছু ভাঙলে `pre-pr12` tag-এ ফিরে যা।
