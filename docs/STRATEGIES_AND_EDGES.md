# Strategies and edges

Live scanner পাঁচটা: S1, S2, S3, S5, S6। S4 আর নেই। `edge/strategies/s4_positioning.py` মুছে দেওয়া হয়েছে। YAML থেকে `ab_s4_enabled` আর `ab_s4_symmetric_funding_z`ও সরানো হয়েছে। পুরনো JetStream payload এলে Telegram আর tracker এখনও S4 ফেলে দেয়, যাতে পুরনো message card না বানায়।

S4 সরানোর কারণ: positioning scanner live path-এ আর চালানো হয় না, আর পুরনো unused parameter রেখে লাভ ছিল না। Soft degrader নাম `S4` এখনও `gates.py`-তে আছে। সেটা calibration drift, scanner S4 না।

Hawkes, MLOFI, volume-profile এই repo-তে নেই। ওগুলোকে live edge বলে ধরিস না।

নিচের সংখ্যা `5988ae7` কোড আর `config/edge.yaml` থেকে। নতুন threshold এই PR-এ যোগ হয়নি।

## S1 Basis Snap

1m log-basis-এর ওপর recursive OU fit। Half-life ১২০ মিনিট। Candidate তখনই, যখন:

- `beta < 0`
- `120 <= t_half_s <= 1800`
- `|z_b| >= 2.40`

`z_b < 0` হলে LONG, না হলে SHORT। CoinDCX mid না থাকলে, Binance mid না থাকলে, mid ৩০ সেকেন্ডের বেশি পুরনো হলে, বা `USDTINR` না থাকলে skip। Cooldown `5400` সেকেন্ড।

Skip `kill_funnel`-এ ওঠে:

- `S1_SKIP_MISSING_COINDCX_MID`
- `S1_SKIP_MISSING_BINANCE_MID`
- `S1_SKIP_COOLDOWN_5400S`
- `S1_SKIP_COINDCX_STALE_30S`
- `S1_SKIP_MISSING_USDTINR`

## S2 Sweep Fail

15m sweep + reclaim। 1H `ADX_1h < 34`। ADX না পেলে বা সংখ্যা না হলে fail-closed, candidate হয় না।

Sniper চালু থাকলে YAML থেকে:

- `clv_min: 0.60`
- `wick_ratio_min: 0.45`
- `s2_rvol_tod_min: 1.35`
- `s2_a_t_sniper_min: 0.35`
- `s2_sweep_min_atr: 0.15`
- `s2_sweep_max_atr: 0.90`

Penetration ওই ATR সীমার মধ্যে হতে হবে, আর close আবার range-এর ভিতরে ফিরতে হবে।

## S3 Coil Release

কমপক্ষে ৪টা 15m bar-এ BBW/KCW ratio `< 1.0`। তারপর close-কে BB আর ১২-bar coil edge-এর বাইরে `0.15 * ATR15` যেতে হবে।

- RVOL কমপক্ষে `1.50`
- দিকের delta কমপক্ষে `0.15`
- body ratio কমপক্ষে `0.55`
- উল্টো wick সর্বোচ্চ `0.25`
- OI valid থাকলে 15m OI কমলে skip
- Sniper চালু থাকলে `s3_ker_10_15m_min: 0.36`

Weekend UTC-তে G14 S3 hard veto দেয়।

Skip উদাহরণ: `S3_SKIP_NO_COIL`, `S3_SKIP_NO_BREAKOUT`, `S3_SKIP_RVOL`, `S3_SKIP_DELTA`, `S3_SKIP_B0_COST`।

## S5 VWAP Reclaim

UTC `00:00–03:00` বন্ধ। Session-এ ১২টার বেশি bar আর ৯টা VWAP history লাগে।

Rotational হতে হবে: `ER_16 <= 0.35` আর VWAP drift `<= 0.45 * ATR15`।

Trigger: আগের `|z| >= 2.20`, এখন `|z| < 2.00`।

Sniper চালু থাকলে YAML:

- `s5_a_t_sniper_min: 0.35`
- `s5_rvol_tod_min: 1.25`
- `s5_dr_min: 0.15`
- `s5_htf_ker_1h_block: 0.35`
- `s5_htf_adx_1h_block: 25.0`

Skip উদাহরণ: `S5_SKIP_UTC_OPEN_WINDOW`, `S5_SKIP_NOT_ROTATIONAL`, `S5_SKIP_NO_RECLAIM`।

## S6 ORB

Session UTC:

| Session | Open | `k_min` | `s_cap` |
|---|---|---|---|
| ASIA | 00:00 | 0.90 | 1.20 |
| LONDON | 07:00 | 1.10 | 1.35 |
| NY | 13:30 | 1.25 | 1.45 |

প্রথম ৩০ মিনিটে opening range। তারপর ৩ ঘণ্টা breakout window। Range width `k_min * ATR` থেকে `2.30 * ATR`-এর মধ্যে হতে হবে।

- সাধারণ RVOL কমপক্ষে `1.50`
- range/chop হলে RVOL কমপক্ষে `2.00`
- Sniper চালু থাকলে `s6_ker_10_15m_min: 0.38` আর `s6_body_outside_orb_min: 0.65`

Skip উদাহরণ: `S6_SKIP_OR_WIDTH`, `S6_SKIP_RVOL`, `S6_SKIP_NO_BREAKOUT`, `S6_SKIP_B0_COST`।

## Skip counter কীভাবে `kill_funnel`-এ যায়

S3, S5, S6 candidate বানানোর আগে `note_skip()` ডাকে। Strategist সেই reason `KillFunnelTracker`-এ গোনে। S1 skip সরাসরি strategist গোনে। Strategist count `edge.telemetry.kill_funnel`-এ পাঠায়। Veto সেটা `kill_funnel` table-এ flush করে। `/funnel` hidden alias সেই table পড়ে।

এতে বোঝা যায় market চুপ, নাকি data আটকে আছে। Threshold বদলায়নি।

## Paper track আর live fill

Card যাওয়ার পর tracker নিজে দেখে। Price entry zone ছুঁলে paper trade card mid-price-এ `ACTIVE` হয়। Zone না ছুঁলে TTL শেষে `STALE`। একই bar-এ SL আর TP দুটোই ছুঁলে SL আগে।

এটা তোর exchange fill না। Spread, slippage, আর তোর নিজের দেরি paper হিসাবে নেই। Card-এ `SKIP THIS TRADE` থাকলে CoinDCX price মিলেনি।

## Feature warmup

`edge-features` ২টা bar-এর পরও event পাঠায়, কিন্তু ২১টা bar না হলে `is_ready=false`। RSI তখনও 50, RVOL তখনও 1.0 হতে পারে। Strategist unready feature দিয়ে ATR নেয় না। Test env ছাড়া ATR না পেলে candidate reject।

## CoinDCX XAU

`B-XAU_USDT` পুরনো `/market_data/candles` আর `/market_data/orderbook`-এ ৪২২ দিত। Live GET-এ futures endpoint ২০০ দিয়েছে:

- `https://public.coindcx.com/market_data/v3/orderbook/B-XAU_USDT-futures/50`
- `https://public.coindcx.com/market_data/candlesticks?pair=B-XAU_USDT&from=...&to=...&resolution=1&pcode=f`

Repo-তে `B-*` pair আর পুরনো path-এ যায় না। কোনো pair non-200 দিলে সেই symbol backoff-এ যায়, ঘণ্টায় একটা WARNING ওঠে, নকল book/candle বানানো হয় না। CoinDCX XAU mid না থাকলে বা ৩০ সেকেন্ডের বেশি পুরনো হলে XAU candidate fail-closed। `B-XAUT_USDT` আলাদা instrument, সেটা substitute না।

## Telegram card, example data

নিচের লেখা live formatter চালিয়ে বানানো। দাম আর id উদাহরণ। আসল card-এর সংখ্যা আলাদা হবে।

Signal card, ACK/FILL নেই:

```text
📡 <b>SIGNAL · AUTO-TRACK</b>
🟢 LONG · <b>BTC/USDT</b> · <code>🎯 S1-BASIS</code>
#EX-BTC-001
Entry <code>65,000.00</code>–<code>65,100.00</code> · mid <code>65,050.00</code>
SL <code>64,200.00</code> · TP1 <code>66,375.00</code> · TP2 <code>67,650.00</code> · TP3 <code>—</code>
RR <code>1.6</code> · Conf <code>0.86</code> · ↔️ RANGE · TTL <code>900s</code>
Paper track at card prices. Not your live fill.
Manual CoinDCX / Delta India only. No auto-order.
```

CoinDCX price না থাকলে শেষের আগে এই লাইন যোগ হয়:

```text
⚠️ <b>SKIP THIS TRADE</b> · CoinDCX price missing or unverified
```

Zone touch হলে SQLite `PENDING` থেকে `ACTIVE` হয়। কোড এই ধাপে আলাদা Telegram alert পাঠায় না। `/positions` দেখ।

TP1:

```text
📌 <b>PAPER UPDATE</b> · #EX-BTC-001
<code>BTC/USDT</code> · 🟢 LONG
🎯 <b>TP1 HIT (+1.5R)!</b> · <code>+2.04%</code>
Px <code>66,375.00</code> · entry <code>65,050.00</code> · SL <code>65,050.00</code>
Paper PnL at card prices. Approx fee/slippage haircut. Not a live fill.
```

TP2:

```text
📌 <b>PAPER UPDATE</b> · #EX-BTC-001
<code>BTC/USDT</code> · 🟢 LONG
🚀 <b>TP2 HIT (+3.0R)!</b> · <code>+4.00%</code>
• <b>Execution:</b> Book remaining <b>50%</b> — Position 100% closed.
• <b>Current Price:</b> <code>67,650.00</code>
• <b>Outcome:</b> Full target captured. Trade completely closed in green.
Paper PnL at card prices. Approx fee/slippage haircut. Not a live fill.
```

TP3 / closed:

```text
📌 <b>PAPER UPDATE</b> · #EX-BTC-001
<code>BTC/USDT</code> · 🟢 LONG
✅ <b>TRADE CLOSED (+4.2R)!</b> · <code>+6.07%</code>
• <b>Exit Price:</b> <code>69,000.00</code>
• <b>Summary:</b> TP3 HIT (+4.2R). Paper trade closed at card prices.
Paper PnL at card prices. Approx fee/slippage haircut. Not a live fill.
```

SL:

```text
📌 <b>PAPER UPDATE</b> · #EX-BTC-001
<code>BTC/USDT</code> · 🟢 LONG
🛑 <b>STOP LOSS HIT (-1.0R)!</b> · <code>-1.31%</code>
• <b>Execution:</b> Position closed on risk stop.
• <b>Exit Price:</b> <code>64,200.00</code>
• <b>Risk Control:</b> Strict risk cap preserved. Account protected.
• <b>Next Step:</b> Wait for next validated edge setup.
Paper PnL at card prices. Approx fee/slippage haircut. Not a live fill.
```

TTL শেষ:

```text
📌 <b>PAPER UPDATE</b> · #EX-BTC-001
<code>BTC/USDT</code> · 🟢 LONG
⏱️ <b>SIGNAL EXPIRED (0.0R)</b>
• <b>Status:</b> Entry limit zone not filled within TTL window.
• <b>Action:</b> Signal expired / cancelled. No capital deployed.
Paper PnL at card prices. Approx fee/slippage haircut. Not a live fill.
```

হাতে `/close EX-BTC-001` দিলে bot এই উত্তর দেয়:

```text
🚨 <b>Emergency Close Executed</b> for <code>#EX-BTC-001</code>. Position marked CLOSED.
```
