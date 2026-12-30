# Vetos and news

## G01–G20

Threshold-এর বেশিরভাগ `config/edge.yaml`-এ। কিছু এখনও code-এ। এই PR কোনো পুরনো risk threshold ঢিলে করেনি, নতুন thresholdও যোগ করেনি।
G06 আর G16 উঠে গেছে। Cascade intensity ingest সবসময় 0.0 দিত, ADL flag কোনো feed সেট করত না। বাকি gate-এর নম্বর আগের মতোই আছে। G07 এখনও G07। `/status` এখন live registry থেকে গোনে, hardcode 20 না। এখন 17টা hard gate।

মনে রাখার মতো:
- G03 EV hurdle
- G11 spread/depth missing হলে fail-closed
- G15 news
- G18 killswitch / loss limit
- G19 stale feed আর dead heartbeat, `P6:news` সহ
- Sniper floor: setup/align/regime/rail, `fire_t1_min_score: 85`
- Budget: দিনে সর্বোচ্চ 3, symbol cooldown 90 মিনিট, global 30 মিনিট

Budget প্রথম signal-এও চলে, খালি history হলেও। `veto_budget.db` লিখতে না পারলে ERROR log, তারপর memory-তে চলে। Restart-এর আগে `systemctl show -p User edge-veto` দেখে সেই user-কে `/var/lib/edge` chown কর। amd-micro-2-তে owner এখন `ubuntu` দেখেছে।

## News

RSS:
- `https://www.coindesk.com/arc/outboundfeeds/rss/`
- `https://cointelegraph.com/rss`
- `https://decrypt.co/feed`

Macro calendar network থেকে আসে না, `config/macro_calendar.yaml` থেকে আসে। `ab_macro_calendar_enforce` এখনও `false`।

খালি `investigation` শব্দ আর T1 না। আসল hack/exploit T1 থাকে।
RSS item-এর `pubDate` ধরা হয়। ২ ঘণ্টার বেশি পুরনো item restart-এ আবার T1 হয় না।
Feed ৩০০ সেকেন্ড চুপ থাকলে stale T1 veto।
News persist fail হলে এখন ERROR, ৬০ সেকেন্ডে একবার। পুরনো `news_events` table-এ `action` না থাকলে insert ফেলত। এখন start-এ missing column যোগ হয়, তারপর row লেখা যায়।

`/why` `news_events.ttl_min` পড়ে। খালি থাকলে 15 মিনিট, পুরনো hardcoded 20 না। Card আসার আগে `/why` দেখ।

## Alert

`FIRE_T2` Telegram-এ যায় না যতক্ষণ `send_t2_to_telegram` false।
Pause খুলতে admin `/resume` পাঠায়। শুধু SQLite-এ `v='0'` লিখলেই হবে না, কারণ JetStream-এ পুরনো halt থাকতে পারে। Clear করার পর সেই halt আর latch করে না, যদি SQLite `updated_at` halt-এর সময়ের সমান বা পরে হয়।
