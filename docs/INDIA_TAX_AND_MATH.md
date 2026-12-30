# India tax and math

এই পাতার অনেক সংখ্যা repo-র ভিতরের assumption। Live CoinDCX বা Delta India statement থেকে এই মুহূর্তে মিলিয়ে দেখা হয়নি। সেগুলো `UNVERIFIED_LIVE`। Tax-এর কথা CA না দেখা পর্যন্ত fact ধরিস না।

নতুন হলে আগে এটা বুঝে নে: Telegram-এর R তোর পকেটের লাভ না।

## Paper R আর real fill

Tracker card mid-price-এ paper trade খোলে, যদি live price entry zone ছোঁয়। `/pnl` আর `/positions` সেই paper হিসাব দেখায়।

তোর real fill আলাদা হতে পারে, কারণ:

- তুই card দেখে order দিতে দেরি করতে পারিস
- CoinDCX বা Delta-র spread আলাদা
- Slippage হতে পারে
- তোর fill price card mid নাও হতে পারে
- Fee invoice আলাদা হতে পারে

তাই paper `+1.5R` দেখলেই exchange-এ `+1.5R` হয়েছে ভাবিস না।

## Futures EV

```text
EV_net = p * win_bps - (1-p) * loss_bps - fees - slippage - carry
```

এই EV-তে spot TDS আর ৩০% VDA tax ঢোকে না। Kelly sizing-এ `tax_drag_rate: 0.312` লাগে। মানে ৩০% + ৪% cess। এটা conservative model, live tax ruling না।

## Fee আর GST

Code futures taker `5.0` bps per leg ধরে। `edge/execution/cost_model.py`-এ `futures_taker_fee_bps: float = 5.0`।

Live CoinDCX instrument data-তে BTC taker প্রায় `5.9` bps দেখা গেছে বলে owner জানিয়েছে। এই PR সেই 5.9-কে নতুন constant বানায়নি, কারণ live quote এখান থেকে আবার verify করা হয়নি। দুটোই `UNVERIFIED_LIVE`।

Fee-র ওপর ১৮% GST `UNVERIFIED_LIVE`। Code সেটা live quote হিসেবে যোগ করে না। Invoice-এ GST কীভাবে বসে, সেটা CA আর exchange statement দেখে জানতে হবে।

Binance fee আর CoinDCX fee এক ধরে নিস না।

Round-trip মানে ঢোকা আর বেরোনো, দুই leg। Code-এর 5.0 bps ধরলে round-trip fee `10.0` bps, GST ছাড়া।

## Spread আর slippage

Card mid আর তোর fill-এর ফারাকই spread/slippage-এর বড় অংশ। Paper tracker সেই ফারাক মাপে না। Alert-এ `Approx fee/slippage haircut` লেখা থাকে, কিন্তু সেটা live fill cost না।

B0 gate: `RT_cost_bps / SL_bps > 0.20` হলে candidate কাটা পড়ে। এই ratio এই PR-এ ঢিলে হয়নি।

## FX

`default_usdt_inr: 90.0` পুরনো fallback। Live `USDTINR` প্রায় ৯৭ দেখা গেছে। ৯০-কে current rate ধরিস না। `UNVERIFIED_LIVE`।

INR হিসাব করতে হলে live `USDTINR` দেখ। Fallback ৯০ দিয়ে বড় সিদ্ধান্ত নিস না।

## ৩০% VDA আর ১% TDS

Public source-এ ঝগড়া আছে: CoinDCX futures বা Delta Exchange India-র INR-settled futures-এ ৩০% VDA tax আর ১% TDS লাগে কিনা। YAML-এ `tds_rate: 0.01` আছে, আর সেটাও `UNVERIFIED_LIVE`। Futures-এ এই দুটো লাগে কিনা, সেটা DISPUTED। CA না দেখা পর্যন্ত এটাকে fact ধরিস না।

## Tick

Repo-তে pair-wise tick আছে। Live exchange tick এই PR-এ নতুন করে সব pair-এর জন্য verify হয়নি। `UNVERIFIED_LIVE`।

## কাজ করা উদাহরণ

নিচের সংখ্যা EXAMPLE। Live trade না। Card mid `100.00`, SL `98.00`, তাই 1R = `2.00`। TP1 `103.00`, মানে `+1.5R`। Notional EXAMPLE `10,000` INR।

| ধাপ | হিসাব | EXAMPLE ফল |
|---|---|---|
| Paper TP1 | `(103 - 100) / 2` | `+1.5R` |
| Code fee, এক leg | `10000 * 5.0 / 10000` | `5` INR |
| Code fee, round trip | দুই leg | `10` INR |
| GST ১৮% যদি invoice-এ বসে | `10 * 0.18` | `1.8` INR, `UNVERIFIED_LIVE` |
| Live fee যদি 5.9 bps হয় | `10000 * 5.9 / 10000` এক leg | `5.9` INR, `UNVERIFIED_LIVE` |
| Fallback FX ৯০ | `10000 / 90` | প্রায় `111.11` USDT, পুরনো fallback |
| Live FX প্রায় ৯৭ | `10000 / 97` | প্রায় `103.09` USDT, `UNVERIFIED_LIVE` |

Paper TP1-এ gross প্রায় `1.5 *` risk। Real fill-এ entry `100.20` হলে একই TP1 আর `+1.5R` থাকে না। তাই card-এর R আর statement-এর লাভ আলাদা করে লিখে রাখ।

৩০% tax যদি কোনো দিন futures-এ প্রযোজ্য হয়, সেটা এই paper R থেকে আলাদা হিসাব। এখন সেটা DISPUTED।

## CA note

Trade করার আগে CA-কে জিজ্ঞেস কর:

1. CoinDCX USDT-M futures-এ ৩০% VDA tax লাগে কিনা
2. ১% TDS লাগে কিনা
3. Fee-র ওপর ১৮% GST কীভাবে invoice হয়
4. Delta Exchange India-তে একই জিনিস আলাদা কিনা
5. Live taker fee 5.0 না 5.9, কোনটা statement-এ আছে

উত্তর না পাওয়া পর্যন্ত sizing-এ tax drag রাখা আছে, আর futures EV-তে সেটা মেশানো হয়নি। CA-র উত্তর না পেলে নিজে থেকে নতুন tax rate বসাস না।
