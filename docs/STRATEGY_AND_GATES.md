# Strategies and gates

Values below are the live `config/edge.yaml` settings and the code that reads them.

## Universe

15 pairs: BTC, ETH, SOL, XRP, DOGE, LINK, ADA, XAU, BNB, UNI, AAVE, LTC, BCH, AVAX, NEAR. Cluster and BTC-beta caps live in `edge/veto/risk_caps.py` and `veto.max_*` keys.

## Strategies

| Id | Trigger | What the live path does |
|---|---|---|
| S1 | 1m OU update, 1h fallback | CoinDCX mid versus Binance mid. Skips if CoinDCX price is missing or older than 30s. |
| S2 | 15m close | Sweep / reclaim with sniper wick, CLV, and RVOL filters. |
| S3 | 15m close | Compression then breakout. Feasibility v2 flag is off, so the legacy 3.0R check remains. |
| S4 | 15m close | Disabled in code. The strategist does not evaluate S4. Tracker and Telegram drop any S4 payload. YAML `ab_s4_enabled` stays `true` and is ignored. |
| S5 | 15m close | VWAP extension then reclaim, with ADX / KER regime blocks. |
| S6 | 15m close | Opening range on fixed UTC sessions: ASIA 00:00, LONDON 07:00, NY 13:30. Not London/NY daylight-saving clocks. |

Hybrid expected-move hurdle:

`max(k_tf * ATR / price, tier_floor)`.

Live floors (bps): BTC 60, ETH 60, XAU 25, BNB/SOL/XRP/DOGE/LTC/BCH/AVAX/NEAR 75, LINK/ADA/UNI/AAVE 85.

## Confidence

With sniper mode on:

- T1 requires `fire_t1_min_score` 85 (`0.85`) and the subscore floors in YAML.
- T2 is `0.70` to below the T1 cut. `send_t2_to_telegram: false` keeps T2 off Telegram.
- Watchlist is `0.65` to `0.70` and is not alerted.
- Combined size below `min_combined_multiplier` `0.35` is a hard veto.

## Gates G01–G20

Implementation is `edge/veto/gates.py`. Header comments in that file still describe older thresholds; the live checks follow config and the later code comments.

| Gate | Live rule |
|---|---|
| G01 | Directional funding crowding. With-crowd `|z| > 3` hard; `2–3` soft scale. |
| G02 | Funding-flip score penalty. |
| G03 | EV hurdle. Missing EV fails closed. |
| G04 | OI collapse hard/soft split, plus BTC 4h drawdown `>= 10%` hard veto. |
| G05 | OI spike / RVOL scaler. |
| G06 | Liquidation cascade intensity. |
| G07 | Liquidation distance versus stop. `< 6x` hard; `6–8x` penalty. Sniper also checks `min_liq_buffer_ratio` 2.30. |
| G08 | Effective leverage, margin utilization, open-position cap, weekly signal quota, budget controller. |
| G09 | Basis / fiat premium dislocation. |
| G10 | Mark-index dislocation. |
| G11 | Spread `>= 35` bps or depth below the configured multiple. |
| G12 | ADV participation. |
| G13 | Friction versus gross edge. |
| G14 | Weekend UTC hard-vetoes S3. Weekday dead zone 02:30–06:30 IST applies a 0.65x size scale when spread and depth already passed. |
| G15 | News guard and macro blackout. Macro enforce flag is off, so calendar phase does not change the decision. |
| G16 | ADL top-band veto. |
| G17 | Cluster, C2 same-direction, same-direction crypto, and net BTC-beta caps. |
| G18 | Killswitch or PnL ledger halt. Ledger limits are daily -3%, weekly -6%, monthly -10%. |
| G19 | Feed stale `> 60s`, clock skew, missing heartbeat. |
| G20 | Opposite position on the same pair. |
