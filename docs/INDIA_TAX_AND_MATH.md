# India tax and math

এই পাতার অনেক সংখ্যা repo-র ভিতরের assumption। Live CoinDCX বা Delta India statement থেকে এই মুহূর্তে মিলিয়ে দেখা হয়নি। সেগুলো `UNVERIFIED_LIVE`।

## আলাদা রাখা জিনিস

Futures EV:
`EV_net = p * win_bps - (1-p) * loss_bps - fees - slippage - carry`

এই EV-তে spot TDS আর 30% VDA tax ঢোকে না।
Kelly sizing-এ `tax_drag_rate: 0.312` লাগে। মানে 30% + 4% cess। এটা conservative model, live tax ruling না।

1% TDS আর 18% GST on fees-ও `UNVERIFIED_LIVE`।
Public source-এ ঝগড়া আছে: CoinDCX futures বা Delta Exchange India-র INR-settled futures-এ 30% tax আর TDS লাগে কিনা। CA না দেখা পর্যন্ত এটাকে fact ধরিস না।

## Fee

Code futures taker `5.0` bps per leg ধরে। Live CoinDCX instrument data-তে BTC taker প্রায় `5.9` bps দেখা গেছে বলে owner জানিয়েছে। এই PR সেই 5.9-কে নতুন constant বানায়নি, কারণ live quote এখান থেকে আবার verify করা হয়নি। দুটোই `UNVERIFIED_LIVE`।
Binance fee আর CoinDCX fee এক ধরে নিস না।

## FX

`default_usdt_inr: 90.0` পুরনো fallback। Live `USDTINR` প্রায় 97 দেখা গেছে। 90-কে current rate ধরিস না। `UNVERIFIED_LIVE`।

## B0

`RT_cost_bps / SL_bps > 0.20` হলে candidate কাটা পড়ে। এই ratio এই PR-এ ঢিলে হয়নি।

## Tick

Repo-তে pair-wise tick আছে। Live exchange tick এই PR-এ নতুন করে সব pair-এর জন্য verify হয়নি। `UNVERIFIED_LIVE`।

## CA note

Trade করার আগে CA-কে জিজ্ঞেস কর:
1. CoinDCX USDT-M futures-এ 30% VDA tax লাগে কিনা
2. 1% TDS লাগে কিনা
3. Fee-র ওপর 18% GST কীভাবে invoice হয়
4. Delta Exchange India-তে একই জিনিস আলাদা কিনা

উত্তর না পাওয়া পর্যন্ত sizing-এ tax drag রাখা আছে, আর futures EV-তে সেটা মেশানো হয়নি। CA-র উত্তর না পেলে নিজে থেকে নতুন tax rate বসাস না।
