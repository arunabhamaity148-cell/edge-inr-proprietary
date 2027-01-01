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
| `amd-micro-1` | `edge-strategist` | `trader` | `/var/lib/edge/edge.db`, `edge.db-wal`, `edge.db-shm` |
| `amd-micro-2` | `edge-news`, `edge-veto`, `edge-tracker`, `edge-tg`, `edge-watchdog` | `ubuntu` | `/var/lib/edge` |

Repo-র `deploy/*.service`-এ VPS-B unit এখনও `User=trader` লেখা। Live host-এ `ubuntu` দেখা গেছে। `systemctl show -p User` যা বলে, সেটাই সত্যি।

amd-micro-1-এ `edge-strategist` `trader` user-এ চলে আর `/var/lib/edge/edge.db` লেখে। SQLite WAL হলে directory-তেও write লাগে, কারণ `-wal` আর `-shm` ওই directory-তেই তৈরি হয়। Owner-এর কাজ করা fix:

- `/var/lib/edge` → `ubuntu:trader`, mode `775`
- `edge.db` → `trader`
- `/var/lib/edge/jetstream` → `edge:edge`
- `/var/lib/edge/parquet` → `trader:trader`

amd-micro-1-এ `chown -R` দিয়ে পুরো `/var/lib/edge` বদলাস না। JetStream `edge` user-এর থাকতে হবে।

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

## PR #20 মার্জের পর

Strategist restart-এর পর warm-start চালু। Flag, gate, budget, risk বদলায়নি।

Tag একবারই কর, pull-এর আগে। Pull হয়ে গেলে `sudo git tag -f pre-pr20` আর চালাস না।

amd-micro-1:

```bash
cd /opt/edge && sudo git tag -f pre-pr20 && sudo git pull --ff-only origin main
sudo systemctl restart edge-strategist
journalctl -u edge-strategist --since "10 min ago" --no-pager | grep -E "WARMSTART|S7 state|Bootstrap"
```

`[WARMSTART]` লাইন দেখা উচিত। `/var/lib/edge/state` না থাকলে strategist নিজে বানায়। User `trader`, directory `ubuntu:trader` mode `775`। Unit file copy করিস না।

amd-micro-2 restart লাগে না।

Rollback:

```bash
sudo git checkout pre-pr20
sudo systemctl restart edge-strategist
```

## PR #18 মার্জের পর

Paper swing flag চালু। Enforce, V5, আর E1 X2 বন্ধ। Gate, budget, risk বদলায়নি।

Tag একবারই কর, pull-এর আগে। Pull হয়ে গেলে `sudo git tag -f pre-pr18` আর চালাস না।

amd-micro-1:

```bash
cd /opt/edge && sudo git tag -f pre-pr18 && sudo git pull --ff-only origin main
sudo systemctl restart edge-strategist
journalctl -u edge-strategist --since "20 min ago" --no-pager | grep -E "skip telemetry|swing/edges telemetry|S7_SKIP_|E1_SKIP_|E2_SKIP_|V1_|V4_|V7_|Swing flags are on|Bootstrap|\\[V1\\]"
```

`Swing flags are on` আর bootstrap শেষ হওয়া দেখা উচিত। `skip telemetry` লাইনে `S1_SKIP_` আর `S7_SKIP_` ওঠে। `swing/edges telemetry` লাইনে `E1_SKIP_`, `E2_SKIP_`, `V4_`, `V7_` ওঠে। E1 skip ৬ ঘণ্টার close-এর পর, প্রায় ১ ঘণ্টার মধ্যে। E2 পরের 08:00 UTC-তে। V1 shadow log `[V1]` দিয়ে আসে, card আটকায় না।

তাড়াতাড়ি বন্ধ করতে দুটো edge flag `false` কর, তারপর শুধু `edge-strategist` restart কর।

amd-micro-2:

```bash
cd /opt/edge && sudo git tag -f pre-pr18 && sudo git pull --ff-only origin main
sudo systemctl restart edge-veto
sudo systemctl restart edge-tracker
sudo systemctl restart edge-tg
```

`edge-tg` নতুন card আর paper alert লেখে। `edge-tracker` `ENTRY_TRIGGERED` পাঠায়। `TrackerEvent`-এ `filled_ts` যোগ হয়েছে, আর `edge-veto` সেই event decode করে, তাই তিনটেই restart লাগে।

Rollback:

```bash
sudo git checkout pre-pr18
sudo systemctl restart edge-strategist
sudo systemctl restart edge-veto
sudo systemctl restart edge-tracker
sudo systemctl restart edge-tg
```

Unit file copy করিস না।

## PR #17 মার্জের পর

Swing package যোগ হয়েছে। সব নতুন flag `false`। তাই চালু strategy-র আচরণ বদলায় না। নতুন code load হয়।

Tag একবারই কর, pull-এর আগে। Pull হয়ে গেলে `sudo git tag -f pre-pr17` আর চালাস না।

amd-micro-1:

```bash
cd /opt/edge && sudo git tag -f pre-pr17 && sudo git pull --ff-only origin main
sudo systemctl restart edge-strategist
journalctl -u edge-strategist -n 80 --no-pager | grep -E "Swing flags|S7|Bootstrap"
```

Flag বন্ধ থাকলে `Swing flags are on` দেখা উচিত না। S7 আগের মতো চলবে।

amd-micro-2:

```bash
cd /opt/edge && sudo git tag -f pre-pr17 && sudo git pull --ff-only origin main
sudo systemctl restart edge-tracker
sudo systemctl restart edge-tg
journalctl -u edge-tracker -n 40 --no-pager | grep -E "TRACKER|Swing"
```

Rollback:

```bash
sudo git checkout pre-pr17
sudo systemctl restart edge-strategist
sudo systemctl restart edge-tracker
sudo systemctl restart edge-tg
```

Unit file copy করিস না।

## PR #16 মার্জের পর

S7 এখন closed Binance 5m bar-এ চলে। আগে flag চালু থাকলেও scanner চলত না। S1, S3, S5, S6-এর cadence বদলায়নি। Gate, budget, Q-floor, `max_daily_signals` বদলায়নি। S8, S9, S10 বন্ধ।

Tag একবারই কর, pull-এর আগে। Pull হয়ে গেলে `sudo git tag -f pre-pr16` আর চালাস না। তাহলে tag নতুন HEAD-এ চলে যায়, rollback পুরনো code-এ ফেরে না। আগে `pre-pr15` এভাবেই সরে গিয়েছিল।

amd-micro-1:

```bash
cd /opt/edge && sudo git tag -f pre-pr16 && sudo git pull --ff-only origin main
sudo systemctl restart edge-strategist
```

প্রায় ১০ মিনিট পর, দুটো 5m bar বন্ধ হওয়ার সময়:

```bash
journalctl -u edge-strategist --since "15 min ago" --no-pager | grep -E "S7|cascade|liq|LIQ_STREAM|fail-closed"
```

`S7 fail-closed` বা `S7_SKIP_LIQ_STREAM_STALE` দেখা উচিত, যদি `forceOrder` ১৫ মিনিট চুপ থাকে। Stream চালু থাকলে অন্য `S7_SKIP_` কারণ উঠতে পারে। কোনো S7 লাইন না থাকলে scanner এখনও চলছে না।

`edge-ingest`, `edge-features`, আর amd-micro-2 এই PR-এ restart লাগে না।

Rollback:

```bash
sudo git checkout pre-pr16
sudo systemctl restart edge-strategist
```

Unit file copy করিস না।

## PR #15 মার্জের পর

S2-SWEEP পুরোপুরি সরানো। S1, S3, S5, S6 চলে। S7 চালু। S8, S9, S10 বন্ধ। Gate, budget, Q-floor, `max_daily_signals` বদলায়নি। পুরনো S2 paper row DB-তে থাকে, tracker close পর্যন্ত চালায়। পুরনো YAML-এর S2 key ignore হয়, WARNING ওঠে।

amd-micro-1:

```bash
cd /opt/edge && sudo git tag -f pre-pr15 && sudo git pull --ff-only origin main
sudo systemctl restart edge-features
sudo systemctl restart edge-strategist
journalctl -u edge-strategist -n 120 --no-pager | grep -E "S2|S3|S5|S6|S7|Ignoring removed S2"
```

নতুন S2 candidate আসা উচিত না। S3, S5, S6, S7 চলতে থাকবে। `edge-ingest` এই PR-এ বদলায়নি।

amd-micro-2:

```bash
cd /opt/edge && sudo git tag -f pre-pr15 && sudo git pull --ff-only origin main
sudo systemctl restart edge-tg
```

`edge-tracker` আর `edge-veto` এই PR-এ unit restart লাগে না, যদি না pull-এর পর পুরনো process পুরনো code ধরে রাখে। Tracker পুরনো S2 row পড়তে পারে, নতুন scanner code লাগে না। `/positions`-এ পুরনো `#S2-...` row দেখা উচিত।

Rollback:

```bash
sudo git checkout pre-pr15
sudo systemctl restart edge-features
sudo systemctl restart edge-strategist
sudo systemctl restart edge-tg
```

Unit file copy করিস না।

## PR #14 মার্জের পর

S7 experiment চালু। S8, S9, S10 বন্ধ। Gate ঢিলে হয়নি।

amd-micro-1:

```bash
cd /opt/edge && sudo git tag -f pre-pr14 && sudo git pull --ff-only origin main
sudo systemctl restart edge-ingest
sleep 5
sudo systemctl restart edge-features
sudo systemctl restart edge-strategist
journalctl -u edge-ingest -n 80 --no-pager | grep -E "forceOrder|WebSocket connected|BINANCE_FEED"
journalctl -u edge-strategist -n 80 --no-pager | grep -E "S7|forceOrder|LIQ_STREAM"
```

amd-micro-2:

```bash
cd /opt/edge && sudo git tag -f pre-pr14 && sudo git pull --ff-only origin main
sudo systemctl restart edge-tg
```

`edge-tracker` এই PR-এ বদলায়নি।

Rollback:

```bash
sudo git checkout pre-pr14
sudo systemctl restart edge-ingest
sleep 5
sudo systemctl restart edge-features
sudo systemctl restart edge-strategist
sudo systemctl restart edge-tg
```

## PR #13 মার্জের পর

এই PR `/positions`-এর live R আর size দেখায়, আর MFE init fail হলে log spam থামায়। Gate বা `edges_2027` flag বদলায়নি।

দুই নোডেই:

```bash
cd /opt/edge && sudo git tag -f pre-pr13 && sudo git pull --ff-only origin main
```

### amd-micro-1

`edge-strategist` বদলেছে। Pull-এর পর:

```bash
sudo systemctl restart edge-strategist
```

### amd-micro-2

একই pull। `edge-tg` বদলেছে, তাই:

```bash
sudo systemctl restart edge-tg
```

`edge-tracker` এই PR-এ বদলায়নি।

তারপর Telegram-এ `/status`, `/positions`, `/pnl` দেখ।

## Rollback

```bash
cd /opt/edge
sudo git checkout pre-pr13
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
6. কিছু ভাঙলে `pre-pr14` tag-এ ফিরে যা।
