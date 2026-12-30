# TEST COVERAGE REPORT

Runtime: Python 3.12.3  
Command: `pytest -W error` after remediation  
Result: **390 passed, 0 failed, 0 skipped**

## Before

| Run | Result |
|---|---|
| `pytest -W error` | 27 collection errors. Cause: `uvloop.install()` DeprecationWarning and `filterwarnings=["error"]`. |
| `pytest -W default` | 19 failed, 364 passed. |

Python 3.11 and 3.13 were not available in this environment. The 3.12 collection failure matches the reported 3.13 symptom.

## After

Follow-up suite: **398 passed** under `-W error`. Previous post-audit baseline on merged main: **390 passed**.

## What the new tests cover

- Min-SL gate uses entry zone
- SQLite helper closes connections
- MFE/shadow repeated writes do not accumulate descriptors
- Event-loop setup does not emit the uvloop.install warning
- CoinDCX feasibility marks missing price unverified
- CoinDCX ADA step size
- Duplicate fill does not overwrite entry

## Untested or weakly tested critical paths

- Live Binance and CoinDCX sockets
- Real NATS server restart, JetStream replay, tunnel drop
- Service `main()` entrypoints (`edge/*/main.py` coverage is 0% for several)
- Production SQLite at `/var/lib/edge/edge.db`
- Telegram network failure against the real Bot API
- Memory pressure on a 1 GB host
- Clock skew across VPS-A and VPS-B

Mocked unit tests are not production proof.
