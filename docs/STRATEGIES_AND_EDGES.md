# Strategies and edges

Live scanner পাঁচটা: S1, S2, S3, S5, S6। S4 আর নেই। `edge/strategies/s4_positioning.py` মুছে দেওয়া হয়েছে। YAML থেকে `ab_s4_enabled` আর `ab_s4_symmetric_funding_z`ও সরানো হয়েছে। পুরনো JetStream payload এলে Telegram আর tracker এখনও S4 ফেলে দেয়, যাতে পুরনো message card না বানায়।

Hawkes, MLOFI, volume-profile এই repo-তে নেই। ওগুলোকে live edge বলে ধরিস না। Scanner চালু আছে কিনা দেখতে `journalctl` কর।

## S1 Basis Snap

1m OU fit। `|z_b| >= 2.40`, half-life 120–1800s। CoinDCX mid না থাকলে বা 30 সেকেন্ডের বেশি পুরনো হলে skip। Cooldown 5400 সেকেন্ড।
Skip এখন `kill_funnel`-এ ওঠে:
- `S1_SKIP_MISSING_COINDCX_MID`
- `S1_SKIP_MISSING_BINANCE_MID`
- `S1_SKIP_COOLDOWN_5400S`
- `S1_SKIP_COINDCX_STALE_30S`
- `S1_SKIP_MISSING_USDTINR`

এতে বোঝা যায় market চুপ, নাকি data আটকে আছে।

## S2 Sweep Fail

15m sweep + reclaim। ADX_1h `< 34`। Sniper চালু থাকলে CLV, wick, RVOL, penetration লাগে।

## S3 Coil Release

কমপক্ষে 4 bar coil, তারপর breakout। Weekend-এ S3 hard veto।
Skip এখন `kill_funnel`-এ ওঠে, যেমন `S3_SKIP_NO_COIL`, `S3_SKIP_NO_BREAKOUT`, `S3_SKIP_RVOL`, `S3_SKIP_DELTA`, `S3_SKIP_B0_COST`। Threshold বদলায়নি।

## S5 VWAP Reclaim

`|z|` 2.20 থেকে 2.00-এর নিচে ফেরা। UTC 00:00–03:00 বন্ধ।
Skip counter: `S5_SKIP_UTC_OPEN_WINDOW`, `S5_SKIP_NOT_ROTATIONAL`, `S5_SKIP_NO_RECLAIM`, আর sniper/B0 reject।

## S6 ORB

Asia 00:00, London 07:00, NY 13:30 UTC। XAU-তে S3/S6 Asia deadzone আর weekend veto আছে।
Skip counter: `S6_SKIP_OR_WIDTH`, `S6_SKIP_RVOL`, `S6_SKIP_NO_BREAKOUT`, `S6_SKIP_B0_COST`।
Strategist প্রতিবার flush-এর আগে একটা ছোট skip log দেয়।

## Paper auto-track

Card যাওয়ার পর tracker নিজে দেখে। Entry zone-এ price না গেলে TTL শেষে STALE। একই bar-এ SL আর TP দুটোই ছুঁলে SL আগে। এটা তোর exchange fill না।

## Feature warmup

`edge-features` ২টা bar-এর পরও event পাঠায়, কিন্তু ২১টা bar না হলে `is_ready=false`। RSI তখনও 50, RVOL তখনও 1.0 হতে পারে। Strategist unready feature দিয়ে ATR নেয় না। Test env ছাড়া ATR না পেলে candidate reject।

## CoinDCX XAU

`B-XAU_USDT` পুরনো `/market_data/candles` আর `/market_data/orderbook`-এ এখনও 422 দেয়। Live GET-এ futures endpoint 200 দিয়েছে:
- `https://public.coindcx.com/market_data/v3/orderbook/B-XAU_USDT-futures/50`
- `https://public.coindcx.com/market_data/candlesticks?pair=B-XAU_USDT&from=...&to=...&resolution=1&pcode=f`

Repo-তে `B-*` pair আর পুরনো path-এ যায় না। PR #8-এর পরও 422 দেখলে আগে `edge-ingest` restart হয়েছে কিনা দেখ। পুরনো process পুরনো URL-এই থাকবে।
কোনো pair এখনও non-200 দিলে সেই symbol backoff-এ যায়, ঘণ্টায় একটা WARNING ওঠে, নকল book/candle বানানো হয় না। CoinDCX XAU mid না থাকলে বা ৩০ সেকেন্ডের বেশি পুরনো হলে XAU candidate fail-closed।
`B-XAUT_USDT` আলাদা instrument, সেটা substitute না।
