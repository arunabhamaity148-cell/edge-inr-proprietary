# SILENT FAILURE AUDIT

## Confirmed and fixed

1. **Min-SL gate never saw Candidate entry prices.** Tight stops could pass. Fixed.
2. **Ingest heartbeat always `OK`.** A stale Binance feed could still look healthy if the process stayed up. Heartbeat status is now `DEGRADED` when lag exceeds the stale timeout.
3. **Watchdog ignored feed lag.** It now kills on Binance heartbeat `DEGRADED` or lag > 90s.
4. **NATS ping returned 0.0 on failure.** Now returns -1.0.
5. **`/fill` reported success after DB failure.** Now fails closed.
6. **MFE record hook swallowed exceptions.** Now logs.
7. **SQLite connections not closed.** Now closed.

## Confirmed and still open

- Features and strategist heartbeats now report `DEGRADED` when event lag exceeds 120s. Veto, Telegram, tracker, and news still report `OK` because quiet periods are normal for those services.
- `BinanceFeed.is_stale` now uses the last processed market-event time.
- JetStream subscribe failure still falls back to core, because an existing regression requires that dual bind, but the failure is now logged at CRITICAL.
- Telegram send retries exist, but a final delivery failure path must still be checked against production logs. Live Telegram delivery: **NOT VERIFIED**.
- Tracker restore depends on SQLite. Restart recovery was unit-tested in existing tests, not on the live DB.
- CoinDCX price missing from a card is now labeled unverified. Before this change, cards did not make that limitation explicit.

## Fail-closed behavior observed in tests

Missing spread/depth produces hard veto text in `/why`. News guard defaults enabled outside test env. Killswitch read failure on TG startup pauses the bridge.

## Not verified

Production journals, actual stale-feed incidents, and whether watchdog kill reaches veto across the tunnel.
