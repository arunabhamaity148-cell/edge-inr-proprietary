# EDGE | INR Quant

এটা signal-only প্ল্যাটফর্ম। Binance USDT-M থেকে data আসে, Telegram-এ card আসে, তুই CoinDCX Futures-এ হাতে order দিস। Exchange-এ auto order যায় না। Delta Exchange India-তেও এই কোড কোনো trading API call করে না।

## দুইটা VPS

| Host | কাজ | Services |
|---|---|---|
| `amd-micro-1` (VPS-A) | data আর scanner | `edge-nats`, `edge-ingest`, `edge-features`, `edge-strategist` |
| `amd-micro-2` (VPS-B) | risk, journal, alert | `nats-tunnel`, `edge-news`, `edge-veto`, `edge-tracker`, `edge-tg`, `edge-watchdog` |

NATS শুধু `127.0.0.1:4222`-এ শোনে। VPS-B AutoSSH tunnel দিয়ে সেখানে পৌঁছায়।

Live code চলে `/opt/edge`-এ, venv `/opt/edge/.venv`। Unit file copy করিস না। Service কোন user-এ চলে, সেটা আন্দাজ করিস না। `systemctl show -p User edge-ingest` আর অন্য unit-এর একই command চালা। Owner বলেছে amd-micro-1-এ এখন `trader:trader`। amd-micro-2-তে news `ubuntu` দিয়ে চলতে দেখা গেছে। File-এর owner সেই service user-এর সাথে মিলতে হবে।

## আজকের আসল নিয়ম

- ১৫টা pair, `config/edge.yaml`-এ।
- Live scanner: S1, S2, S3, S5, S6। S4 পুরোপুরি উঠে গেছে।
- `send_t2_to_telegram: false`। `FIRE_T2` journal হয়, Telegram-এ যায় না।
- অন্য `ab_*` flag `false` আছে। এই PR সেগুলোর value বদলায়নি।
- Card আসার পর `post_close_delay_sec: 15` অপেক্ষা, তারপর SL intact কিনা দেখে।
- CoinDCX price না পেলে card-এ `SKIP THIS TRADE`।
- Signal card এলে tracker নিজে paper-track করে। ACK বা `/fill` লাগে না। Price card-এর entry zone ছুঁলে তবেই entered ধরা হয়, আর সেটা card price-এ। TTL শেষ হলে fill হয়নি।
- `/pnl` আর `/positions` paper performance দেখায়, তোর real fill না।

## Docs

| File | কী আছে |
|---|---|
| [ARCHITECTURE.md](ARCHITECTURE.md) | NATS, SQLite WAL, `veto_budget.db`, `news_events`, heartbeat |
| [STRATEGIES_AND_EDGES.md](STRATEGIES_AND_EDGES.md) | S1/S2/S3/S5/S6, warmup, skip counter |
| [VETOS_AND_NEWS.md](VETOS_AND_NEWS.md) | G01–G20, budget, RSS, `/why` |
| [RUNBOOK_DEPLOY.md](RUNBOOK_DEPLOY.md) | deploy, rollback, permission |
| [INDIA_TAX_AND_MATH.md](INDIA_TAX_AND_MATH.md) | EV, B0, Kelly, tax, CA note |

যা live exchange থেকে এই মুহূর্তে মিলিয়ে দেখা হয়নি, সেটা `UNVERIFIED_LIVE`। নতুন কোনো threshold এই PR-এ যোগ হয়নি।
