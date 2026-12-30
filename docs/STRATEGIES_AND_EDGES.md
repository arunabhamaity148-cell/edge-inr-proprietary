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

## S5 VWAP Reclaim

`|z|` 2.20 থেকে 2.00-এর নিচে ফেরা। UTC 00:00–03:00 বন্ধ।

## S6 ORB

Asia 00:00, London 07:00, NY 13:30 UTC। XAU-তে S3/S6 Asia deadzone আর weekend veto আছে।

## Feature warmup

`edge-features` ২টা bar-এর পরও event পাঠায়, কিন্তু ২১টা bar না হলে `is_ready=false`। RSI তখনও 50, RVOL তখনও 1.0 হতে পারে। Strategist unready feature দিয়ে ATR নেয় না। Test env ছাড়া ATR না পেলে candidate reject।

## CoinDCX XAU

`B-XAU_USDT` পুরনো `/market_data/candles` আর `/market_data/orderbook`-এ 422 দেয়। এখন futures endpoint:
- `https://public.coindcx.com/market_data/v3/orderbook/B-XAU_USDT-futures/50`
- `https://public.coindcx.com/market_data/candlesticks?pair=B-XAU_USDT&from=...&to=...&resolution=1&pcode=f`

Book বা candle না এলে veto spread/depth না পেয়ে fail-closed। নকল XAU data বানানো হয় না।
`B-XAUT_USDT` আলাদা instrument, সেটা substitute না।
