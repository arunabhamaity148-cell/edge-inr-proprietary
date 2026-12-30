# Architecture

## Data path

VPS-A:
`edge-ingest` Binance WS আর CoinDCX REST/WS থেকে bar, tick, depth, funding, OI, mark নেয়।
`edge-features` closed bar থেকে ATR, RVOL, RSI, EMA, 4h regime বানায়।
`edge-strategist` S1/S2/S3/S5/S6 চালায়, তারপর candidate `edge.signal.candidate` আর `v2.signal`-এ পাঠায়।

VPS-B:
`edge-news` তিনটা RSS পড়ে `edge.news.event` পাঠায় আর `news_events`-এ লেখে।
`edge-veto` candidate নেয়, G01–G20 চালায়, `edge.veto.decision` আর `v2.veto` পাঠায়। G06 আর G16 আর নেই, নম্বর ফাঁকা রাখা হয়েছে।
`edge-tg` card পাঠায়। `edge-tracker` cleared signal সঙ্গে সঙ্গে PENDING-এ রাখে, তারপর zone touch হলে card price-এ ACTIVE করে। ACK লাগে না। `edge-watchdog` heartbeat দেখে।

## NATS

Core subject আর JetStream দুটোই আছে।
`EDGE` stream 24 ঘণ্টা রাখে।
`EDGE_CMD` ৭ দিন রাখে। Killswitch message `deliver_policy="last"` দিয়ে restart-এ ফিরে আসতে পারে। SQLite-এ killswitch clear থাকলে `stale_halt_superseded()` পুরনো halt ফেলে দেয়।

## SQLite

একটাই writer ধরে চলতে হয়:
- `edge-tracker` → `signals`, `pnl_ledger`
- `edge-veto` → `veto_log`, `kill_funnel`, `veto_budget.db`
- `edge-tg` → `signal_execution_audit`
- `edge-news` → `news_events`

Path: `/var/lib/edge/edge.db`। Budget আলাদা file: `/var/lib/edge/veto_budget.db`।
Config table: `(k, v, updated_at)`।

`news_events` column: `id, ts, src, domain, tier, impact, action, pol, vel_10m, asset, ttl_min, ttl_s, summary, raw`।
পুরনো DB-তে `CREATE TABLE IF NOT EXISTS` নতুন column যোগ করে না। Service start-এ `PRAGMA table_info` দেখে যে column নেই, সেটা `ALTER TABLE ADD COLUMN` করে। `action`, `ttl_min`, `vel_10m`, `raw` সহ writer যে column লেখে, সব মিলিয়ে নেয়। একই migration বারবার চালালেও নিরাপদ। কী যোগ হলো, সেটা একবার INFO-তে ওঠে।
`/why` এখন `ttl_min` পড়ে। পুরনো row-এ `ttl_min` খালি থাকলে 15 ধরে, আর 20 ধরে না।

## Heartbeat আর fail-closed

৯টা canonical process: `P1:ingest.binance`, `P2:ingest.coindcx`, `P3:features`, `P4:strategist`, `P6:news`, `P7:veto`, `P8:tg.bridge`, `P9:watchdog`, `A8:tracker`।

Veto G19-এ `P6:news` critical। News process মরলে trade বন্ধ হওয়া উচিত।
Watchdog kill list-এ news নেই; news মরলে veto G19 আটকায়। ১২০ সেকেন্ডের DEGRADED check আগের মতোই আছে।

Missing spread, depth, funding, mark হলে veto fail-closed।

## Parquet

Ingest এখন `/var/lib/edge/parquet`-এ লেখে। `EDGE_PARQUET_DIR` দিয়ে বদলানো যায়। Directory লেখা না গেলে একটা WARNING, ingest চলতে থাকে।
Owner amd-micro-1-এ `chown -R trader:trader /opt/edge/data /var/lib/edge/parquet` চালিয়ে PermissionError সরিয়েছে। অন্য মেশিনে আগে `systemctl show -p User edge-ingest` দেখ, তারপর সেই user-কে chown কর।

## RAM

দুটো VPS-ই 1 GB। Tracker আর Telegram-এর RSS প্রায় 190 MB দেখা গেছে। Cap: tracker 240M/320M, tg 220M/280M, veto 105M/125M। নতুন counter in-memory, `kill_funnel`-এ flush হয়। RSS দেখতে `ps` চালা, তারপর cap-এর সাথে মিলিয়ে দেখ।
