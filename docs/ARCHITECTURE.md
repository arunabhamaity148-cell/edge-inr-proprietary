# Architecture

এই পাতায় দুই VPS কীভাবে কাজ করে, সেটা ধাপে ধাপে লেখা। নতুন হলে আগে glossary দেখ: [README.md](README.md)।

## দুই নোড

| Host | ভূমিকা | Process |
|---|---|---|
| `amd-micro-1` | Core | `edge-nats`, `edge-ingest`, `edge-features`, `edge-strategist` |
| `amd-micro-2` | Gate ও Risk | `nats-tunnel`, `edge-news`, `edge-veto`, `edge-tracker`, `edge-tg`, `edge-watchdog` |

NATS শুধু VPS-A-এর `127.0.0.1:4222`-এ শোনে। VPS-B `nats-tunnel` দিয়ে সেই port নিজের localhost-এ আনে।

## Data path

VPS-A:

1. `edge-ingest` Binance WebSocket আর CoinDCX public REST/WS থেকে bar, tick, depth, funding, OI, mark নেয়।
2. `edge-features` closed bar থেকে ATR, RVOL, RSI, EMA, regime বানায়। ২১টা bar না হলে `is_ready=false`।
3. `edge-strategist` S1, S3, S5, S6 চালায় 1m/15m/1h bar-এ। S7 চালু থাকলে closed Binance 5m bar-এ চলে। Swing paper flag চালু, তাই 1h bar থেকে 6h আর 1d বানায়। Candidate `edge.signal.candidate` আর `v2.signal`-এ যায়।

VPS-B:

1. `edge-news` তিনটা RSS পড়ে `edge.news.event` পাঠায়, আর `news_events`-এ লেখে।
2. `edge-veto` candidate নেয়, live ১৭টা hard gate চালায়, `edge.veto.decision` পাঠায়।
3. `edge-tg` পাস করা card পাঠায়। `FIRE_T2` Telegram-এ যায় না, কারণ `send_t2_to_telegram: false`।
4. `edge-tracker` cleared signal সঙ্গে সঙ্গে `PENDING`-এ রাখে। Zone touch হলে card mid-price-এ `ACTIVE` করে। ACK লাগে না।
5. `edge-watchdog` heartbeat দেখে।

## NATS আর JetStream

Core subject আর JetStream দুটোই আছে। Store path `/var/lib/edge/jetstream`, `deploy/nats.conf`-এ।

- `EDGE` stream ২৪ ঘণ্টা রাখে।
- `EDGE_CMD` ৭ দিন রাখে।
- Killswitch `deliver_policy="last"` দিয়ে restart-এর পর ফিরে আসতে পারে।
- SQLite-এ killswitch clear থাকলে `stale_halt_superseded()` পুরনো halt ফেলে দেয়, যদি SQLite `updated_at` halt-এর সময়ের সমান বা পরে হয়।

JetStream subscribe ফেললে `edge/bus/nats_client.py` core subscribe-এ নামে আর log করে: `Falling back to core subscribe; durability is degraded.` Core subscribe নতুন message শোনে, কিন্তু restart-এর পর পুরনো killswitch replay করে না। তাই store permission ভাঙলে শুধু NATS error না, halt protectionও দুর্বল হয়।

Store বানাতে না পারলে NATS `err_code=10012` বা `10104` আর `error creating store for consumer` দিতে পারে। Owner-এর live host-এ `edge-nats` `edge` user-এ চলে, আর `/var/lib/edge/jetstream` সেই user-এর হওয়া উচিত। `chown`-এর আগে `systemctl show -p User edge-nats` চালা।

## SQLite

একটাই writer ধরে চলতে হয়:

| Writer | কী লেখে |
|---|---|
| `edge-tracker` | `signals`, `pnl_ledger`, `tracker_alerts` |
| `edge-veto` | `veto_log`, `kill_funnel`, `veto_budget.db` |
| `edge-tg` | `signal_execution_audit`, killswitch config |
| `edge-news` | `news_events` |

Path: `/var/lib/edge/edge.db`। Budget আলাদা file: `/var/lib/edge/veto_budget.db`। Config table `(k, v, updated_at)`। WAL চালু। `cache_size: -8000` মানে ৮ MB page cache cap।

`shadow_outcomes.db` আর নেই। Shadow path PR #4-এ সরানো হয়েছে। Code-এ সেই file আর খোঁজে না।

## `news_events` migration

Column: `id, ts, src, domain, tier, impact, action, pol, vel_10m, asset, ttl_min, ttl_s, summary, raw`।

পুরনো DB-তে `CREATE TABLE IF NOT EXISTS` নতুন column যোগ করে না। Service start-এ `PRAGMA table_info` দেখে যে column নেই, সেটা `ALTER TABLE ADD COLUMN` করে। একই migration বারবার চালালেও নিরাপদ। `/why` `ttl_min` পড়ে। খালি থাকলে ১৫ ধরে।

## Heartbeat আর fail-closed

৯টা canonical process:

- `P1:ingest.binance`
- `P2:ingest.coindcx`
- `P3:features`
- `P4:strategist`
- `P6:news`
- `P7:veto`
- `P8:tg.bridge`
- `P9:watchdog`
- `A8:tracker`

`/status`-এ `ALL OK (9/9)` মানে এই ৯টাই ৯০ সেকেন্ডের মধ্যে heartbeat দিয়েছে।

Veto G19-এ `P6:news` critical। News process মরলে trade বন্ধ হওয়া উচিত। Missing spread, depth, funding, mark, OI হলে veto fail-closed।

## Paper auto-track

Cleared signal এলে tracker `PENDING` রাখে। Live price zone ছুঁলে `confirm_fill` card mid-price-এ `ACTIVE` করে। এই transition-এ আলাদা Telegram `PAPER UPDATE` পাঠায় না। `/positions`-এ state বদলায়। TTL শেষে zone না ছুঁলে `STALE` alert যায়। In-memory tracked set সর্বোচ্চ ১৬টা signal।

একই bar-এ SL আর TP দুটোই ছুঁলে SL আগে। Restart-এর পর একই `sig_id:STATE` alert আবার যায় না, কারণ `tracker_alerts` table আছে।

## Parquet

Ingest `/var/lib/edge/parquet`-এ লেখে। `EDGE_PARQUET_DIR` দিয়ে বদলানো যায়। Directory লেখা না গেলে একটা WARNING, ingest চলতে থাকে। Owner-এর live VPS-A-তে ingest `trader`। `chown`-এর আগে `systemctl show -p User edge-ingest` দেখ।

## RAM

দুটো VPS-ই ১ GB। Unit cap:

| Unit | MemoryHigh | MemoryMax |
|---|---|---|
| `edge-ingest` | 180M | 200M |
| `edge-features` | 140M | 160M |
| `edge-strategist` | 190M | 220M |
| `edge-news` | 90M | 110M |
| `edge-veto` | 105M | 125M |
| `edge-tracker` | 240M | 320M |
| `edge-tg` | 220M | 280M |
| `edge-watchdog` | 75M | 90M |
| `edge-nats` | — | 64M |

নতুন skip counter in-memory, পরে `kill_funnel`-এ flush হয়। RSS দেখতে `ps` চালা, তারপর cap-এর সাথে মিলিয়ে দেখ।

## Owner table

| Host | Unit | Owner-এর live user | Path |
|---|---|---|---|
| `amd-micro-1` | `edge-nats` | `edge` | `/var/lib/edge/jetstream` |
| `amd-micro-1` | `edge-ingest`, `edge-features`, `edge-strategist` | `trader` | `/opt/edge/data`, `/var/lib/edge/parquet` |
| `amd-micro-2` | `edge-news`, `edge-veto`, `edge-tracker`, `edge-tg`, `edge-watchdog` | `ubuntu` | `/var/lib/edge` |

Repo unit file-এ VPS-B এখনও `User=trader` লেখা। Live host drop-in থাকতে পারে। তাই সবসময় `systemctl show -p User <unit>` চালা, তারপর chown কর।
