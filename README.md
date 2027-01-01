# EDGE | INR Quant

এটা signal-only প্ল্যাটফর্ম। Binance USDT-M থেকে data আসে, Telegram-এ card আসে, তুই CoinDCX Futures বা Delta Exchange India-তে হাতে order দিস। এই কোড কোনো exchange trading API call করে না, orderও পাঠায় না।

নতুন হলে আগে [docs/README.md](docs/README.md) পড়। Deploy করতে [docs/RUNBOOK_DEPLOY.md](docs/RUNBOOK_DEPLOY.md) খোল।

## দুইটা VPS

| Host | কাজ | Services |
|---|---|---|
| `amd-micro-1` (VPS-A) | data আর scanner | `edge-nats`, `edge-ingest`, `edge-features`, `edge-strategist` |
| `amd-micro-2` (VPS-B) | risk, journal, alert | `nats-tunnel`, `edge-news`, `edge-veto`, `edge-tracker`, `edge-tg`, `edge-watchdog` |

NATS শুধু `127.0.0.1:4222`-এ শোনে। VPS-B AutoSSH tunnel দিয়ে সেখানে পৌঁছায়। Live code `/opt/edge`-এ, Python `/opt/edge/.venv`। Unit file copy করিস না।

## Owner-এর এখনকার user আর path

নিচের টেবিল owner-এর live host থেকে। Repo-র unit file-এ VPS-B এখনও `User=trader` লেখা আছে। তাই `chown`-এর আগে সবসময় চালা:

```bash
systemctl show -p User <unit>
```

| Host | Unit | Owner-এর live user | Path যেটা সেই user-এর হওয়া উচিত |
|---|---|---|---|
| `amd-micro-1` | `edge-nats` | `edge` | `/var/lib/edge/jetstream` |
| `amd-micro-1` | `edge-ingest`, `edge-features`, `edge-strategist` | `trader` | `/opt/edge/data`, `/var/lib/edge/parquet` |
| `amd-micro-1` | `edge-strategist` | `trader` | `/var/lib/edge/edge.db` আর WAL `-wal`/`-shm` |
| `amd-micro-2` | `edge-news`, `edge-veto`, `edge-tracker`, `edge-tg`, `edge-watchdog` | `ubuntu` | `/var/lib/edge` |

amd-micro-1-এ `edge-strategist` (`User=trader`) `/var/lib/edge/edge.db`-এ লেখে। WAL mode-এ directory-তেও লেখার অধিকার লাগে, না হলে `-wal` আর `-shm` বানানো যায় না। যে fix কাজ করেছে: `/var/lib/edge` থাকবে `ubuntu:trader`, mode `775`; `edge.db` থাকবে `trader`-এর; `jetstream` থাকবে `edge:edge`; parquet থাকবে `trader:trader`। amd-micro-1-এ `chown -R` দিয়ে পুরো `/var/lib/edge` বদলাস না। JetStream-কে `edge` থাকতেই হবে।

`/var/lib/edge/jetstream` যদি `edge` না হয়, NATS consumer store বানাতে পারে না। তখন `err_code=10012` বা `10104` আর `error creating store for consumer` দেখা যায়। JetStream subscribe ফেললে কোড core subscribe-এ নামে। Core subscribe restart-এর পর পুরনো killswitch message ফিরিয়ে আনে না। তাই JetStream store ঠিক রাখা জরুরি।

ঠিক করার ধাপ:

1. `systemctl show -p User edge-nats` চালিয়ে user দেখ।
2. সেই user-কে `/var/lib/edge/jetstream` দাও।
3. Restart ক্রম: আগে `edge-nats`, তারপর VPS-A-তে `edge-strategist`, তারপর VPS-B-তে `edge-veto`, `edge-tracker`, `edge-tg`।

বিস্তারিত command [docs/RUNBOOK_DEPLOY.md](docs/RUNBOOK_DEPLOY.md)-এ আছে।

## আজকের আসল নিয়ম

- ১৫টা pair, `config/edge.yaml`-এ।
- Live scanner: S1, S3, S5, S6। S7 experiment চালু। S2 আর S4 পুরোপুরি উঠে গেছে। Swing E1/E2 paper-এ চালু। Real money না।
- `send_t2_to_telegram: false`। `FIRE_T2` journal হয়, Telegram-এ যায় না।
- অন্য `ab_*` flag `false` আছে।
- Signal card এলে tracker নিজে paper-track করে। ACK বা `/fill` লাগে না।
- Price card-এর entry zone ছুঁলে তবেই paper trade `ACTIVE` হয়, আর entry card mid-price-এ। TTL শেষে zone না ছুঁলে `STALE`।
- `/pnl` আর `/positions` paper performance দেখায়, তোর real fill না।
- `/status` live registry থেকে hard gate গোনে। এখন ১৭টা।

## Docs

| File | কী আছে |
|---|---|
| [docs/README.md](docs/README.md) | শুরুর মানচিত্র, glossary |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | NATS, SQLite WAL, heartbeat, JetStream |
| [docs/STRATEGIES_AND_EDGES.md](docs/STRATEGIES_AND_EDGES.md) | S1/S3/S5/S6/S7, skip counter, paper track |
| [docs/VETOS_AND_NEWS.md](docs/VETOS_AND_NEWS.md) | ১৭টা gate, RSS, macro calendar, budget |
| [docs/RUNBOOK_DEPLOY.md](docs/RUNBOOK_DEPLOY.md) | deploy, ownership, JetStream, rollback |
| [docs/INDIA_TAX_AND_MATH.md](docs/INDIA_TAX_AND_MATH.md) | fee, FX, tax, CA note |

যা live exchange থেকে এই মুহূর্তে মিলিয়ে দেখা হয়নি, সেটা `UNVERIFIED_LIVE`। বাংলা লেখা ঠিকমতো দেখাবে কিনা, সেটা তোর GitHub বা Telegram-এর font-এর ওপর নির্ভর করে।
