# VPS RESOURCE AUDIT

Owner-reported live `/status` after the previous deploy:
- VPS-A RAM 194/1000 MB, ticks 18/s
- VPS-B RAM 479/1000 MB, heartbeats 9/9, NATS tunnel 1.0 ms

Those figures are operator telemetry, not independently sampled by this audit. Per-process RSS was not provided.

## Configured budgets from unit files

VPS-A:

| Unit | MemoryMax |
|---|---:|
| edge-nats | 64M |
| edge-ingest | 200M |
| edge-features | 160M |
| edge-strategist | 220M |
| Sum of caps | 644M |

VPS-B:

| Unit | MemoryMax |
|---|---:|
| nats-tunnel | 32M |
| edge-news | 110M |
| edge-veto | 125M |
| edge-tracker | 320M |
| edge-tg | 250M |
| edge-watchdog | 90M |
| Sum of caps | 927M |

Docs claim tracker 160M. The unit file says 320M. On a 1 GB node, VPS-B caps already sum above 900M before OS, journal, and page cache. That is a real OOM risk even if each process usually sits below its cap. Measured headroom: **NOT VERIFIED**.

## Code-level resource issues

- SQLite `with connect()` leak in veto budget persistence, shadow outcomes, and MFE/MAE. Fixed to close connections.
- Ingest writes parquet off the event loop; flush failures are logged.
- `MemoryBreaker` exits 42; systemd `Restart=always`.
- NATS JetStream file store cap is 256 MB on disk, not RAM.
- Expanding CoinDCX ingest from 4 to 15 pairs increases socket and parse load. Whether VPS-A stays inside 200M: **NOT VERIFIED**.

## systemd

Units use `Restart=always`, `RestartSec=5`, `NoNewPrivileges`, `ProtectSystem=strict`. VPS-B units wait for `127.0.0.1:4222`. Tunnel unit has start limits. Log rotation relies on journald defaults; a dedicated logrotate policy was not in `deploy/`. DB backup automation was documented in the deploy guide and not present as a systemd timer in `deploy/`. Live backup success: **NOT VERIFIED**.

## 24/7 verdict

Reported VPS-B RSS 479 MB leaves about 521 MB against a 1000 MB node. The MemoryMax sum of 927 MB is still a cap risk if processes grow toward their limits. No systemd cap was changed, because per-process peaks were not measured. Do not add Redis, extra Python workers, or model inference.
