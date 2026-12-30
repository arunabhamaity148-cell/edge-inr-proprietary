# SECURITY AUDIT

Scope: repository contents only. Live VPS firewall, SSH keys, and running process environment were **NOT VERIFIED**.

## Findings

### No exchange trading credentials in repo
Grep of source, config, and deploy files found no exchange API secret and no `create_order` / `place_order` call. Manual Telegram journaling is the only execution path observed.

The README claim that `LiveExecutionEngine.execute_order` raises `NotImplementedError` is false: that class is absent. Absence of order code is the actual control.

### Secrets handling
- `.env` and `*.env` are gitignored.
- `deploy/.env.example` contains placeholders only. The unused root duplicate `.env.example` was removed in the documentation cleanup.
- Telegram token is loaded from environment in `edge/config.py`.
- Production `.env` and databases were not present in this workspace and were not modified.

### Telegram authorization
`TelegramBridge._is_user_authorized` fails closed if `admin_chat_ids` is empty or the user id is missing. Unauthorized commands receive a rejection. This was inspected in code; live bot traffic was not observed.

### NATS exposure
`deploy/nats.conf` listens on `127.0.0.1:4222` and monitoring on `127.0.0.1:8222`. Authorization/TLS blocks are commented out. Security depends on the AutoSSH tunnel and host firewall. Tunnel and firewall state on the live VPS: **NOT VERIFIED**.

### Install path
`pip install -e /opt/edge` failed before this fix because setuptools discovered `edge`, `config`, and `deploy`. With `set -euo pipefail`, `install.sh` would abort before systemd units were installed. Reproduced, then fixed with explicit package discovery. Dry-run editable install succeeded after the fix.

### Injection / deserialization
NATS payloads use `msgspec` structs. SQLite access inspected uses bound parameters. No `pickle` load of untrusted data was found in the service path. A full injection proof across every Telegram command was not exhaustively executed.

### Supply chain
Dependencies are pinned in `requirements.txt`. CVE scan of the resolved environment: **NOT VERIFIED** (no advisory database query was run).

### File permissions
Deploy docs require `chmod 600` on `/opt/edge/.env`. Live permissions: **NOT VERIFIED**.

## Residual risk
Unauthenticated NATS on loopback is acceptable only while the tunnel and host firewall hold. A local process on VPS-A or a broken tunnel bind could publish kill/fill messages. Add NATS credentials before treating the bus as trusted.
