# QUANT STRATEGY AUDIT

No historical trade blotter and no candle archive are in this repository. Win rate, expectancy, Sharpe, and profit factor for S1–S6 are **NOT VERIFIED**. Nothing below is a performance claim.

## Shared issues

- Signals are computed on Binance data. Execution is manual on CoinDCX. Those prices are not the same series.
- Cost model uses configured `rt_cost_bps`. Public CoinDCX taker fee on 2026-12-30 was 0.059% (5.9 bps) per side for the crypto USDT perpetuals checked, and 0.0118% for XAU. Config T1 round-trip 11.3 bps is close to two taker legs, but live spread and slippage were not measured.
- Soft-confluence and sniper filters can reject valid-looking textbook setups. That is a frequency control, not evidence of edge.
- `send_t2_to_telegram: false` means many veto-passed T2 signals never reach the operator.
- S4 was enabled in YAML (`ab_s4_enabled: true`) after a prior NameError fix. Enabling a scanner is not validation.

## S1 — 1H Basis

Code fits a recursive OU model on log-basis, requires `|z|>=2.40`, half-life bounds, and capture vs 1.6× round-trip cost. Recheck of `edge/strategist/main.py` shows the live emit path passes CoinDCX mid and Binance mid into `BasisSnapScanner`. S1 is skipped when the CoinDCX price is missing or older than 30 seconds. The earlier sentence that CoinDCX basis was not the live S1 input was wrong.

Edge: **NOT VERIFIED**. Do not increase S1 size.

## S2 — 15M Sweep

Sweep/reclaim plus absorption and delta filters. Look-ahead is limited by closed-bar checks in the inspected scanner, but live false-positive rate is unmeasured. Stop is structural/ATR based. CoinDCX wick behavior can differ from Binance.

Edge: **NOT VERIFIED**.

## S3 — 15M Coil

Compression then breakout, with 1h/4h context. Breakout systems are sensitive to cost and chase. Feasibility v2 flag is off, so legacy 3.0R feasibility remains live.

Edge: **NOT VERIFIED**.

## S4 — Positioning Fade

Documented intent: crowded funding plus soaring 4h open interest, then a failed breakout fade.

What the code actually uses:
- `funding_z`, Schmitt re-arm, internal `detect_sweep_reclaim` or extreme-funding stall
- 15m/45m OI deltas and absorption from the microstructure snapshot
- `delta_oi_4h_pct` was accepted and ignored. Strategist hardcoded `0.0` even though it already stores OI history and computes a 4h delta later in candidate scoring.
- `sweep_failure` was accepted and ignored. Sweep confirmation is computed from the bars, not from this flag.
- `regime` and `regime_1h` are also unused by `evaluate`.

Signal-quality effect: changing `delta_oi_4h_pct` or `sweep_failure` did not change whether S4 emitted. A setup could pass without the documented 4h OI input. No numeric 4h threshold is documented, so this pass records the real 4h delta on the shadow candidate and does not invent a new hard gate.

Live emit path before this change, with `ab_s4_enabled: true`:
1. Strategist appended the S4 candidate.
2. `_process_and_publish_candidate` published `edge.signal.candidate` and `v2.signal`.
3. Veto could return `FIRE_T1`.
4. Tracker registered PENDING.
5. Telegram broadcast `FIRE_T1`. `FIRE_T2` would still be suppressed by `send_t2_to_telegram: false`.

The YAML comment says keep shadow-only, but the flag being true enabled live publication. Shadow-only is now enforced in strategist, Telegram, and tracker without changing the flag.

Edge: **NOT VERIFIED**.

## S5 — VWAP Fade

Requires prior extension `|z|>=2.20` and reclaim `|z|<2.00`, plus sniper wick/CLV/RVOL filters. The old unit fixture closed at 102.1 with z=2.35 and correctly returned no candidate. That is a reclaim rule, not a proven fade edge.

Edge: **NOT VERIFIED**.

## S6 — ORB Retest

UTC session ranges, body-outside filter, KER filter, then anti-chase. A breakout close far from VWAP is rejected (`veto_chase`). Docs describe a limit retest card; current code can skip the setup entirely when chase veto fires. That reduces chase risk and also reduces sample size.

Edge: **NOT VERIFIED**.

## Overlap and regime

S2/S3/S6 are breakout-family and can cluster on the same 15m impulse. Cluster caps exist in veto. Correlation of live signals is **NOT VERIFIED** without a signal log from production.

## Recommendation

Do not disable a strategy solely from this code audit, because disablement without outcome data is also an unverified claim. Do not promote any strategy. Required next evidence: closed-bar replay of the actual scanners, CoinDCX fee/spread, missed-entry model, and a held-out period. Until then, treat all six as research scanners.
