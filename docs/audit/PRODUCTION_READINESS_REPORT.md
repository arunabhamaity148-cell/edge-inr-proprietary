# PRODUCTION READINESS REPORT

## Verdict

**NOT READY for live-capital reliance.**

Owner-reported post-deploy `/status`: VPS-A 194/1000 MB, VPS-B 479/1000 MB, 9/9 heartbeats, NATS 1.0 ms. That is a health snapshot, not proof of strategy edge.

SIGNAL_ONLY paper observation may continue only if the operator independently checks CoinDCX price, quantity step, and skip conditions on every card.

## Gates

| Gate | Result |
|---|---|
| Full pytest after fixes | PASS — 390 passed, `-W error` |
| Baseline pytest before fixes | FAIL — 27 collection errors; then 19 failed / 364 passed |
| Live VPS health | NOT VERIFIED |
| Strategy edge / OOS | NOT VERIFIED |
| CoinDCX vs Binance live divergence | NOT VERIFIED |
| No automatic order placement | PASS on repository inspection |
| Secrets not committed | PASS on repository inspection |
| 1 GB RAM headroom | NOT VERIFIED; VPS-B MemoryMax sum is 927M |
| Backup/restore drill | NOT VERIFIED |
| NATS auth | FAIL — not configured |

## Why this is not a pass

A green unit suite does not show that the two 1 GB nodes stay up, that CoinDCX is liquid at the Binance signal price, or that any strategy has positive expectancy after fees. Those gates were not observable from this environment.

## Minimum conditions before any live size increase

1. Paper soak with the remediated branch, RSS recorded on both nodes.
2. CoinDCX ticks present for the traded pairs, with divergence logged.
3. At least one held-out replay of the actual scanners with the fee snapshot in `COINDCX_EXECUTION_AUDIT.md`.
4. Confirmed journal integrity: one fill, one active trade, no duplicate overwrite.
5. NATS credentials on the tunnel path.

Until those pass, keep risk at the current small paper size and do not loosen veto floors.
