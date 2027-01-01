# Strategies and edges

Live scanner চারটে: S1, S3, S5, S6। S7 experiment হিসেবে চালু। S8, S9, S10 flag `false`। S2 আর S4 আর নেই। `edge/strategies/s2_sweep.py` আর `edge/strategies/s4_positioning.py` মুছে দেওয়া হয়েছে। YAML থেকে S2 sniper key আর `ab_s4_enabled`, `ab_s4_symmetric_funding_z` সরানো হয়েছে। পুরনো live `edge.yaml`-এ S2 key থাকলে config সেগুলো ignore করে WARNING লেখে, service crash-loop করে না।

S2 সরানোর কারণ: ২০২২–২০২৬-এর honest backtest, ১০টা Binance pair, ৫৯৮৪টা trade। গড় `−0.218R`। খরচের আগে `−0.060R`। 95% CI `[−0.245, −0.191]`। প্রতি বছর আর প্রতি pair-এ negative। দিনে ৩টা signal-এর budget-এ অন্য strategy-কে চাপা দিচ্ছিল। তাই owner পুরোপুরি সরাতে বলেছে।

একই offline পদ্ধতিতে, 3/day budget আর G01/G14 সহ S2: ২৮০৫ trade, total `−564R`। এটা historical। Scanner আগেই সরানো।

পুরনো DB row, যেমন `#S2-SHORT-BCHUSDT-...`, মুছিস না। `edge-tracker` সেগুলো close পর্যন্ত track করে। `/positions` আর `/pnl` সেগুলো দেখায়, history-তেও গোনে। নতুন S2 candidate আর আসে না।

S4 সরানোর কারণ: positioning scanner live path-এ আর চালানো হয় না, আর পুরনো unused parameter রেখে লাভ ছিল না। Soft degrader নাম `S4` এখনও `gates.py`-তে আছে। সেটা calibration drift, scanner S4 না। Soft degrader নাম `S2`ও আছে। সেটা fragility, scanner S2 না।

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

## Backtest summary

এগুলো offline backtest। Binance Futures data, `2022-01` থেকে `2026-11`, ১০টা pair, round-trip খরচ `0.22%`, production scanner code আর threshold, tuning না, একই bar-এ SL আগে, avg net R-এর 95% bootstrap CI। CoinDCX fill না। লাভের গ্যারান্টি না।

- S3-COIL: ১৭৪ trade, WR `43.7%`, net avg `−0.078R` (খরচের আগে `+0.072R`), total `−13.57R`, PF `0.88`, CI `[−0.265, +0.115]` → INCONCLUSIVE।
- S5-VWAP: ৫২ trade, WR `48.1%`, net avg `−0.113R` (gross `+0.036R`), total `−5.89R`, PF `0.80`, CI `[−0.394, +0.171]` → INCONCLUSIVE।
- S6-ORB: ৫১ trade, WR `45.1%`, net avg `−0.027R` (gross `+0.098R`), total `−1.39R`, PF `0.95`, CI `[−0.311, +0.264]` → INCONCLUSIVE।
- S8: ৩২ trade, net `+0.158R`, CI `[−0.127, +0.450]` → INCONCLUSIVE। লাভের ৮৮% ২০২২-এ। Flag `false`।
- S10: ৫৭১ trade, net `−0.080R`, PF `0.87` → NO-GO। Flag `false`।
- E3 carry-unwind short, rejected, বানানো হয়নি: ৪৪ trade, net `−0.225R` (gross `−0.209R`), CI `[−0.508, +0.077]`, ২০২৫–২৬-এ ০ trade।
- E5 BTC-dominance alt lag, rejected, বানানো হয়নি: ৫৩ trade, net `+0.223R`, CI `[−0.218, +0.655]`। Alt, BTC hold-কে হারায় ৫৩টার মধ্যে ১৬টা window-এ। ২০২৫–২৬ OOS `+0.032R`।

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

নতুন signal card, `ENTRY TRIGGERED`, TP, SL, time-stop, expiry, আর swing trailing-SL-এর হুবহু লেখা [README.md](../README.md)-এ আছে। সেগুলো real formatter চালিয়ে বানানো। দাম EXAMPLE, real signal না।

CoinDCX price না থাকলে card-এ এই লাইন যোগ হয়:

```text
⚠️ <b>SKIP THIS TRADE</b> · CoinDCX price missing or unverified
```

Zone touch হলে SQLite `PENDING` থেকে `ACTIVE` হয়, আর Telegram-এ `ENTRY TRIGGERED` paper alert যায়। এটা paper mark, exchange order না।

## Swing package, paper চালু

এগুলো paper only। Real CoinDCX fill ৩০টার আগে real money দিস না। Owner paper চালু করতে বলেছে।

চালু: `e1_donchian_6h_enabled`, `e2_ctrend_1d_enabled`, `v1_venue_basis_shadow`, `v2_swing_min_sl_floor`, `v4_weekend_gate_enabled`, `v7_funding_carry_gate`, `x4_order_type_hint_enabled`।

বন্ধ রাখা: `e1_use_x2_partial_be`, `v1_venue_basis_enforce`, `v5_swing_max_open_enabled`। Enforce আর V5 চালু করলে এখনকার gap-এ swing signal আটকে যেতে পারে।

`edges_swing_2027`, `vetoes_swing_2027`, `execution_card_2027`। Production YAML-এ এই section না থাকলে সব flag `false` ধরা হয়।

- `e1_donchian_6h_enabled`: 6h close, 06/12/18 UTC। 00 UTC বাদ, কারণ IST dead zone। Long: close ২০ দিনের high-এর ওপরে, SMA200_6h-এর ওপরে, BTC SMA50d-এর ওপরে। Short: ৩০ দিনের low-এর নিচে, BTC SMA50d-এর নিচে, funding `>= -1bp`। SL `clip(2.5*ATR14_6h, 3%, 8%)`। Exit: 6h close-এ 3 ATR trail, SL অন্তত `0.25R` ভালো হলে তবেই Telegram। ৪০% max hold-এ r `< 0.5` আর mfe `< 1` হলে SL `-0.50R`। Max hold long ৩৩৬ ঘণ্টা, short ২৪০ ঘণ্টা।
- `e1_use_x2_partial_be`: ঐচ্ছিক। ৪০% TP1 `+2.0R`, আর 4h close `>= +1.25R` হলে SL `+0.15R`।
- `e2_ctrend_1d_enabled`: রোজ 08:00 UTC, 13:30 IST। CTREND দিয়ে rank। Rank 1-2 long, যদি CTREND `> 0.50` আর BTC SMA50d-এর ওপরে। শুধু long। SL `clip(2.2*ATR14_1d, 4%, 9%)`। ৪০% TP1 `+2R`, trail `2.5*ATR`, top 5 থেকে নামলে exit, max hold ১৪ দিন, অথবা BTC পরপর ২টা daily close SMA50d-এর নিচে।
- `v1_venue_basis_shadow`: সব strategy-তে CoinDCX basis log করে। Card আটকায় না।
- `v1_venue_basis_enforce`: adverse basis `> 10 bps` হলে আটকায়। Data পুরনো হলে skip লেখে।
- `v2_swing_min_sl_floor`: শুধু E1/E2। SL `2.75%`-এর নিচে হলে আটকায়। S1/S3/S5/S6/S7-এ লাগে না।
- `v4_weekend_gate_enabled`: E1/E2 নতুন entry শুক্রবার 21:00 UTC থেকে রবিবার 20:00 UTC বন্ধ।
- `v5_swing_max_open_enabled`: E1 সর্বোচ্চ ৩টা open, E2 সর্বোচ্চ ২টা।
- `v7_funding_carry_gate`: settlement-এর ১৫ মিনিট আগে থেকে ১০ মিনিট পরে, `|funding| > 0.0002` হলে আটকায়। Adverse annualised funding `> 30%` হলেও আটকায়।
- `x4_order_type_hint_enabled`: card-এ ±10 bps limit আর post-only TP1 লাইন। Order পাঠায় না।

6h আর 1d bar strategist নিজে 1h bar জোড়া দিয়ে বানায়। নতুন websocket নেই।

Backtest, `backtest_summary.json`:
- E2, V5 ছাড়া: net `+0.144R`, PF `1.34`, CI `[+0.009, +0.291]`, 2025–26 শুধু `+0.041R`
- E1 with X1: net `+0.134R`, PF `1.23`, CI `[-0.035, +0.332]`

CI-এর নিচের দিক E1-এ শূন্যের নিচে। এটা edge প্রমাণ করে না।

চালু করতে YAML-এ শুধু দরকারি flag `true` কর, তারপর amd-micro-1-এ `edge-strategist` restart কর। Tracker বা card বদলালে amd-micro-2-এ `edge-tracker` আর `edge-tg` restart কর। Unit file copy করিস না। Flag চালু করা owner-এর সিদ্ধান্ত।

## S7 চালু, বাকি তিনটে বন্ধ

S7 এখন experiment হিসেবে চালু। Backtest হয়নি, কারণ ফ্রি historical liquidation data নেই। তাই এটা unproven। Card, `/positions`, আর paper update-এ `🧪 UNPROVEN · no backtest` দেখাবে।

S7 শুধু Binance-এর closed 5m bar-এ চলে। PR #14-এর পর থেকে এই পথ বন্ধ ছিল: `_process_bar` 5m bar-কে `_evaluate_scanners`-এ পাঠাত না, আর S7 ব্লক 5m চাইত। তাই journal-এ S7 skipও ওঠেনি। এখন 5m bar আলাদা পথে S7 চালায়। S1, S3, S5, S6-এর 1m/15m/1h cadence বদলায়নি। Candidate এলে পুরনো veto, budget, B0, confluence, calibration দিয়েই যায়।

```yaml
edges_2027:
  s7_cascade_enabled: true
  s8_funding_oi_enabled: false
  s9_inr_flow_enabled: false
  s10_macro_session_enabled: false
```

S7 বন্ধ করতে `s7_cascade_enabled: false` কর, তারপর amd-micro-1-এ `edge-ingest` আর `edge-strategist` restart কর। Unit file copy করিস না।

চালু করতে একটা flag `true` কর, তারপর শুধু যে service সেই file পড়ে সেটা restart কর। Unit file copy করিস না। Flag চালু হলেও candidate পুরনো G01–G20, budget, B0, confluence, calibration দিয়েই যায়। কোনো gate ঢিলে হয় না। নিচের সব threshold `UNCALIBRATED`।

Data না থাকলে, পুরনো হলে, বা error হলে scanner কিছু পাঠায় না, rate-limited WARNING লেখে, আর `kill_funnel`-এ skip গোনে। নকল data বানায় না।

### S7-CASCADE

Flag: `s7_cascade_enabled`।

- 5m bar drop `<= -2.5 * ATR_5m`, অথবা 5m return `>= 3.0 sigma`
- ওই burst-এর liquidation notional গত ১০ ঘণ্টার সর্বোচ্চ
- ১৫–৩০ মিনিটে OI drop `<= -2.5%`
- পরের ১–২টা 5m বারে নতুন low ভাঙেনি, liquidation পিকের ২০%-এর নিচে, taker sell ratio `0.45–0.55`
- SL ফ্লাশ wick-এর বাইরে `0.5 * ATR_15m`
- TP1 `+1.5R`, TP2 `+2.5R`, TTL ২৫ মিনিট, time-stop ৪ ঘণ্টা

Skip উদাহরণ: `S7_SKIP_LIQ_HISTORY`, `S7_SKIP_MISSING_OI`, `S7_SKIP_NOT_TOP_BURST`, `S7_SKIP_NO_EXHAUSTION`।

ঐতিহাসিক `forceOrder` data.binance.vision-এ নেই। তাই S7-এর পুরো নিয়ম ফ্রি archive দিয়ে backtest করা যায় না। দাম পড়া দিয়ে liquidation বানানো হয়নি।

### S8-FUNDING-OI

Flag: `s8_funding_oi_enabled`। চালু হলে ingest Delta India আর CoinDCX funding পড়ে।

- Binance funding `>= +0.05%` মানে crowded long, উল্টো দিকে short
- CoinDCX `efr` বা Delta `funding_rate` একই দিকে `>= 0.04%`
- ৪–৮ ঘণ্টায় OI `>= +4%`, অথচ 1h বার নতুন high বানায়নি
- IST `05:30 / 13:30 / 21:30` settlement-এর T-90m থেকে T+60m
- SL swing-এর বাইরে `0.8 * ATR_1h`
- TP1 `+1.5R`, TP2 `+3.0R`, time-stop ১৬ ঘণ্টা

India funding না থাকলে `S8_SKIP_MISSING_INDIA_FUNDING`।

Offline backtest: ৩২ trade, net `+0.158R`, CI `[−0.127, +0.450]`, INCONCLUSIVE। লাভের ৮৮% ২০২২-এ। Flag বন্ধ।

### S9-INR-FLOW

Flag: `s9_inr_flow_enabled`। এটা signal বানায় না। Directional ব্যবহার UNPROVEN।

প্রতি মিনিটে নয়, poller ৫ মিনিটের কাছাকাছি এই তিনটে ফ্রি সোর্স পড়ে:
- CoinDCX `USDTINR`
- Frankfurter `USD/INR`
- CoinDCX conversion price

`prem_roc_24h >= +1.5%` আর BTC 4h RSI `> 70` হলে long hurdle `+20%`। Conversion বদলালে বা `conv_gap_pct > 8%` হলে strategist WARNING দেয়। Source না থাকলে কিছু publish হয় না।

### S10-MACRO-SESSION

Flag: `s10_macro_session_enabled`।

Mode A শুধু calendar-এর CPI, FOMC, NFP:
- T-15m থেকে T+30m কোনো S10 trade নেই
- T+30m থেকে T+90m: প্রথম ৩০ মিনিটের impulse `>= 1.5 * ATR_1h`, impulse close উপরের বা নিচের ৩৫%-এ, তারপর VWAP বা ৩৮–৫০% retest
- SL release-এর উল্টো প্রান্ত বা `1.0 * ATR_1h`
- TP1 `+1.5R`, TP2 `+3.0R`, time-stop ৬ ঘণ্টা

Mode B: flag চালু থাকলে weekend আর IST `13:30–17:30` চপে S3/S6 candidate আটকায়। Flag বন্ধ থাকলে এই বাধা নেই।

Offline backtest: ৫৭১ trade, net `−0.080R`, PF `0.87`, NO-GO। Flag বন্ধ।

### Backtest

Offline, কোনো service চালায় না:

```bash
python -m edge.research.edges_backtest --symbol BTCUSDT --month 2024-01
```

প্রতি trade-এ `0.22%` round-trip খরচ। CI-তে লম্বা download চলে না।

Go / No-Go, রিপোর্ট থেকে:
- GO: প্রতি strategy-তে `N >= 30–50`, net expectancy `> +0.15R`, bootstrap 95% CI-এর নিচের দিক `> 0`, max drawdown `< 10R`, আর 1 GB VPS-এ কোনো service MemoryHigh-এর ৮০% পেরোয়নি
- NO-GO: এর যেকোনো একটা ফেল করলে strategy বন্ধ রাখ

হাতে `/close EX-BTC-001` দিলে bot এই উত্তর দেয়:

```text
Paper track <code>#EX-BTC-001</code> marked CLOSED. No exchange order was sent.
```
