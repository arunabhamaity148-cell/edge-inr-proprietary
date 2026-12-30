# Vetos and news

Veto মানে risk filter। Scanner candidate বানালেও veto কাটলে card হয় না। নতুন হলে আগে বুঝে নে: data না থাকলে অনেক gate fail-closed, মানে trade বন্ধ।

Threshold-এর বেশিরভাগ `config/edge.yaml`-এ। কিছু এখনও code-এ। এই PR কোনো পুরনো risk threshold ঢিলে করেনি, নতুন thresholdও যোগ করেনি।

## Live registry: ১৭টা hard gate

`edge/veto/gates.py`-এর `ACTIVE_HARD_GATES`:

`G01`, `G03`, `G04`, `G05`, `G07`, `G08`, `G09`, `G10`, `G11`, `G12`, `G13`, `G14`, `G15`, `G17`, `G18`, `G19`, `G20`

`G02` আগেই সরানো হয়েছিল, কারণ `funding_flipped_recently` কোনো producer দিত না। `G06` সরানো হয়েছে, কারণ cascade intensity ingest সবসময় `0.0` দিত। `G16` সরানো হয়েছে, কারণ ADL top-band flag কোনো feed সেট করত না। বাকি নম্বর আগের মতোই আছে। `G07` এখনও `G07`। `/status` live registry থেকে গোনে। এখন ১৭।

নিচের টেবিল কোডের আসল আচরণ। File-এর ওপরের পুরনো comment কিছু জায়গায় পুরনো সংখ্যা বলে। Live মান YAML আর `evaluate()` থেকে নেওয়া।

| Gate | কাজ | Live threshold | Data না থাকলে |
|---|---|---|---|
| G01 | Funding crowding | `|funding_z| > 3.0` হলে hard, `2.0` থেকে `3.0` হলে size `0.60x`। Annualized funding `0.15` পেরোলে penalty, `0.45` পেরোলে hard। | Futures-এ funding না থাকলে fail-closed |
| G03 | EV hurdle | Futures hurdle T1 `12`, T2/T3 `15`, gold `6.5` bps। EV `<= 0` হলে hard। | EV না থাকলে fail-closed |
| G04 | OI collapse | 15m OI drop `> 12%` বা 1h drop `> 20%` হলে hard। 4%–12% হলে soft। BTC 4h drawdown `>= 10%` হলেও hard। | OI z না থাকলে fail-closed |
| G05 | OI spike | `oi_spike_z > 4.5` হলে hard। `rvol_pctl > 0.95` বা মাঝারি spike হলে size `0.75x`। | OI z না থাকলে fail-closed |
| G07 | Liquidation geometry | `liq_dist < 6` হলে hard। `6` থেকে `8` হলে soft। | Futures-এ distance না থাকলে fail-closed |
| G08 | Leverage, margin, position cap | `L_eff > 3.5` হলে hard। Margin `> 35%` হলে hard। Concurrent position `>= 5` হলে hard। Budget controller fail হলেও এই নামে hard veto বসে। | Leverage না থাকলে fail-closed |
| G09 | Basis dislocation | `|z| > 3.5` হলে hard। `2.5` পেরোলে soft। | না থাকলে `0.0` ধরে, fail-open |
| G10 | Mark-index dislocation | `> 50` bps হলে বাড়তে থাকে। `35` থেকে `50` হলে `0.20` penalty। | না থাকলে `0.0` ধরে, fail-open |
| G11 | Spread আর depth | Spread `>= 35` bps হলে hard। Depth `< 6 * 0.3` হলে hard। | Spread বা depth না থাকলে fail-closed |
| G12 | ADV participation | Ratio `> 2%` হলে hard। `1%` থেকে `2%` হলে `0.30` penalty। | Ratio না থাকলে fail-closed |
| G13 | Fee বনাম edge | Friction `>=` gross edge হলে penalty। | না থাকলে friction `8.0`, edge `25.0` ধরে |
| G14 | Session | Weekend UTC-তে S3 hard veto। IST `02:30–06:30` dead zone-এ size `0.65x`। | Soft, hard না |
| G15 | News | Intensity `> 0.70` হলে hard। `0.20` থেকে হলে size কাটে। Macro calendar শুধু `ab_macro_calendar_enforce: true` হলে চলে। এখন `false`। | News guard চালু থাকলে adverse news আটকায় |
| G17 | Cluster cap | Cluster risk `> 3.5%` হলে hard। Signed cap আলাদা `risk_caps.py`-তে। | Risk না থাকলে `0.0` ধরে |
| G18 | Loss limit আর killswitch | YAML: daily `-3%`, weekly `-6%`, monthly `-10%`। Killswitch চালু থাকলে hard। | Flag এলে hard |
| G19 | Stale feed আর heartbeat | Feed `> 60s` হলে কাটে। Clock skew `> 1.5s` হলে কাটে। Dead heartbeat হলে hard। | Feed age বা skew না থাকলে fail-closed |
| G20 | Opposite position | একই instrument-এ উল্টো position থাকলে hard। | Flag এলে hard |

Soft degrader আলাদা: CHAOTIC vol, high FRAG, quadrant instability, calibration drift `> 10%`, consecutive-loss derate, low-liquidity probation। এগুলো hard gate registry-তে নেই।

Sniper floor: `fire_t1_min_score: 85`। Confidence floor: fire `0.78`, half `0.70`, watchlist `0.65`। Budget: দিনে সর্বোচ্চ ৩, symbol cooldown ৯০ মিনিট, global ৩০ মিনিট।

Budget প্রথম signal-এও চলে। File `/var/lib/edge/veto_budget.db`। লিখতে না পারলে ERROR log, তারপর memory-তে চলে। Restart-এর আগে `systemctl show -p User edge-veto` দেখে সেই user-কে `/var/lib/edge` দাও। Owner-এর live VPS-B-তে সেই user `ubuntu`।

`shadow_outcomes.db` আর নেই। Shadow path PR #4-এ সরানো হয়েছে। Code-এ সেই file খোঁজে না।

## News

RSS:

- `https://www.coindesk.com/arc/outboundfeeds/rss/`
- `https://cointelegraph.com/rss`
- `https://decrypt.co/feed`

সাধারণ RSS item `tier="T2"` নিয়ে ঢোকে। Lexer headline-কে `structural_adverse`, `structural_favorable`, `directional`, বা `noise` বলে। Adverse বা খুব নেগেটিভ polarity হলে intensity tracker সেটা ধরে, তারপর সময়ের সাথে কমে।

Feed ৩০০ সেকেন্ড চুপ থাকলে harvester নিজে `tier="T1"`, `impact="structural_adverse"`, `asset="ALL"` পাঠায়। এটা stale T1 veto।

RSS-এর `pubDate` ধরা হয়। ২ ঘণ্টার বেশি পুরনো item restart-এ আবার G15 জ্বালায় না। News persist fail হলে ERROR, ৬০ সেকেন্ডে একবার।

Macro calendar network থেকে আসে না। `config/macro_calendar.yaml` থেকে আসে। সময় US Eastern। Tier A = FOMC, CPI, NFP। Tier B = PCE, PPI। `ab_macro_calendar_enforce` এখনও `false`, তাই calendar phase এখন veto চালায় না। Calendar তবুও load হয়।

## `news_events`

Column: `id, ts, src, domain, tier, impact, action, pol, vel_10m, asset, ttl_min, ttl_s, summary, raw`।

পুরনো DB-তে `action` না থাকলে insert ফেলত। এখন start-এ `PRAGMA table_info` দেখে missing column `ALTER TABLE ADD COLUMN` করে। একই migration বারবার চালানো নিরাপদ।

`/why` `news_events.ttl_min` পড়ে। খালি থাকলে ১৫ মিনিট।

## Tier-1 আর Tier-2 signal

এখানে দুটো আলাদা জিনিস আছে।

1. News tier: RSS item সাধারণত `T2`। Stale-feed emergency `T1`।
2. Signal tier: veto `FIRE_T1` বা `FIRE_T2` দেয়। `FIRE_T1` পুরো size। `FIRE_T2` size `0.65` গুণ, আর `send_t2_to_telegram: false` বলে Telegram-এ যায় না।

Coin tier আলাদা: BTC/ETH = T1, বড় alt = T2, LINK/ADA/UNI/AAVE = T3, XAU = T4_GOLD। এটা fee আর SL floor-এর জন্য।

## Telegram উত্তর, example data

নিচের লেখা live handler চালিয়ে বানানো। RAM-এর সংখ্যা এই generation environment-এর, live VPS-এর না। Gate count আর heartbeat format কোডের।

`/status`:

```text
🖥️ <b>STATUS</b>
• VPS A (Core): RAM 180MB / 1000MB | Ticks: 12.5/s
• VPS B (Gate): RAM 178MB / 1000MB | Heartbeats: ALL OK (9/9)
• NATS Tunnel: Connected (Latency: 2.0ms)
• Veto Engine: ACTIVE (17 Hard Gates Armed)
• Killswitch: DB=0 local_pause=0 source=none
• Status: 🟢 OPERATIONAL
```

`/positions`:

```text
📊 <b>PAPER POSITIONS</b> (1)
Signal/paper performance at card prices, not live fills.

• 🟢 <b>#EX-BTC-001</b> | <b>BTC/USDT</b> LONG (<code>S1-BASIS</code>)
  State: <code>ACTIVE</code> | Size: <code>1.0%</code> | R: <code>+0.00R</code>
  Entry: <code>65,000.00 - 65,100.00</code> | SL: <code>64,200.00</code> | TP1: <code>66,375.00</code> | TP2: <code>67,650.00</code>
```

`/pnl`:

```text
📈 <b>PAPER PnL</b>
Signal/paper performance at card prices, not your real fills.
Closed <code>0</code> · W <code>0</code> · L <code>0</code>
Win rate <code>0.0%</code> · R <code>+0.00</code>
Paper PnL <code>$+0.00</code> · today <code>$+0.00</code>
Approx fee/slippage haircut is not a live fill cost.
```

`/why`, খালি journal, live config-এর ১৫টা pair:

```text
🔍 SIGNAL DIAGNOSIS
• BTC/USDT: NO SIGNAL. Reason: Scanning — no qualifying setup triggered recently.
• ETH/USDT: NO SIGNAL. Reason: Scanning — no qualifying setup triggered recently.
• SOL/USDT: NO SIGNAL. Reason: Scanning — no qualifying setup triggered recently.
• XRP/USDT: NO SIGNAL. Reason: Scanning — no qualifying setup triggered recently.
• DOGE/USDT: NO SIGNAL. Reason: Scanning — no qualifying setup triggered recently.
• LINK/USDT: NO SIGNAL. Reason: Scanning — no qualifying setup triggered recently.
• ADA/USDT: NO SIGNAL. Reason: Scanning — no qualifying setup triggered recently.
• XAU/USDT: NO SIGNAL. Reason: Scanning — no qualifying setup triggered recently.
• BNB/USDT: NO SIGNAL. Reason: Scanning — no qualifying setup triggered recently.
• UNI/USDT: NO SIGNAL. Reason: Scanning — no qualifying setup triggered recently.
• AAVE/USDT: NO SIGNAL. Reason: Scanning — no qualifying setup triggered recently.
• LTC/USDT: NO SIGNAL. Reason: Scanning — no qualifying setup triggered recently.
• BCH/USDT: NO SIGNAL. Reason: Scanning — no qualifying setup triggered recently.
• AVAX/USDT: NO SIGNAL. Reason: Scanning — no qualifying setup triggered recently.
• NEAR/USDT: NO SIGNAL. Reason: Scanning — no qualifying setup triggered recently.
```

`/pause`:

```text
⏸ <b>System Paused</b>: Signal emissions frozen. SL/TPs tracked.
```

`/resume`:

```text
▶️ <b>System Resumed</b>: Signal scanners re-enabled.
```

`/kill`:

```text
🚨 <b>EMERGENCY LIQUIDATION INSTRUCTION</b>
1. Manual Execution: Close all open CoinDCX orders and positions immediately.
2. Kill-switch activated system-wide.
3. System frozen until /resume.
```

Menu-তে ৮টা command: `/status`, `/positions`, `/pnl`, `/why`, `/pause`, `/resume`, `/kill`, `/close`। পুরনো `/fill`, `/confirm` menu-তে নেই, কিন্তু hidden alias হিসেবে চলতে পারে। Paper track-এর জন্য সেগুলো লাগে না।

Pause খুলতে admin `/resume` পাঠায়। Card আসার আগে `/why` দেখ।
