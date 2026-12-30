# COINDCX EXECUTION AUDIT

Execution mode remains manual. No order API call was added.

## What was verified on 2026-12-30

Public endpoints:

- `GET https://api.coindcx.com/exchange/v1/derivatives/futures/data/active_instruments?margin_currency_short_name[]=USDT` returned HTTP 200 and 507 instruments.
- All 15 universe ids were present: `B-BTC_USDT` through `B-NEAR_USDT`, including `B-XAU_USDT`.

Instrument snapshots (`price_increment`, `quantity_increment`, fees):

| Pair | Tick | Qty step | Min qty | Min notional | Maker % | Taker % | Funding h |
|---|---:|---:|---:|---:|---:|---:|---:|
| BTC | 0.1 | 0.001 | 0.001 | 60 | 0.0236 | 0.059 | 8 |
| ETH | 0.01 | 0.001 | 0.001 | 24 | 0.0236 | 0.059 | 8 |
| SOL | 0.01 | 0.01 | 0.01 | 6 | 0.0236 | 0.059 | 8 |
| XRP | 0.0001 | 0.1 | 0.1 | 6 | 0.0236 | 0.059 | 8 |
| DOGE | 0.00001 | 1 | 1 | 6 | 0.0236 | 0.059 | 8 |
| LINK | 0.001 | 0.01 | 0.01 | 24 | 0.0236 | 0.059 | 8 |
| ADA | 0.0001 | 1 | 1 | 6 | 0.0236 | 0.059 | 8 |
| XAU | 0.01 | 0.001 | 0.001 | 6 | 0.0118 | 0.0118 | 4 |
| BNB | 0.01 | 0.01 | 0.01 | 6 | 0.0236 | 0.059 | 8 |
| UNI | 0.001 | 1 | 1 | 6 | 0.0236 | 0.059 | 8 |
| AAVE | 0.01 | 0.1 | 0.1 | 6 | 0.0236 | 0.059 | 8 |
| LTC | 0.01 | 0.001 | 0.001 | 24 | 0.0236 | 0.059 | 8 |
| BCH | 0.01 | 0.001 | 0.001 | 24 | 0.0236 | 0.059 | 8 |
| AVAX | 0.001 | 1 | 1 | 6 | 0.0236 | 0.059 | 8 |
| NEAR | 0.001 | 1 | 1 | 6 | 0.0236 | 0.059 | 8 |

Registry mismatches before the fix: ADA step 0.1 vs 1.0, UNI 0.1 vs 1.0, AAVE 0.01 vs 0.1, AVAX 0.1 vs 1.0. Tick sizes matched.

## What was not verified

- Live Binance vs CoinDCX price divergence at signal time: **NOT VERIFIED** on the running VPS.
- CoinDCX order-book depth and realized slippage: **NOT VERIFIED**.
- INR settlement cashflows and USDT/INR conversion at fill time: **NOT VERIFIED**. Cards still use configured FX fallback unless a live tick exists.
- Whether the production ingest process is actually subscribed to the expanded 15-pair list: **NOT VERIFIED**.

## Card layer

`edge/execution/coindcx_feasibility.py` now supplies the Telegram card with:

- CoinDCX instrument mapping
- Binance reference price
- CoinDCX price only when a CoinDCX tick was recorded
- divergence only when that price exists
- entry zone, max chase, SL, targets
- snapshot fees and quantity constraints
- skip reasons, including `COINDCX_PRICE_UNVERIFIED`

If CoinDCX price is missing, the card says so and prints `SKIP THIS TRADE`. It does not substitute a fabricated CoinDCX quote.

## Operator rule

Skip the trade when the card says CoinDCX price is unverified, divergence exceeds 25 bps, price is beyond max chase, or quantity cannot meet the live step and minimum notional.
