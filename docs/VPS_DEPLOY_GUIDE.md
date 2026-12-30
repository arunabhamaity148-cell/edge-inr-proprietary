# VPS deploy and rollback

Hosts:

- `amd-micro-1` = VPS-A: `edge-nats`, `edge-ingest`, `edge-features`, `edge-strategist`
- `amd-micro-2` = VPS-B: `nats-tunnel`, `edge-news`, `edge-veto`, `edge-tracker`, `edge-tg`, `edge-watchdog`

Live tree on the current hosts: `/opt/edge`, owned and run as `ubuntu`, with the virtualenv at `/opt/edge/.venv`. Database: `/var/lib/edge/edge.db`. Secrets: `/opt/edge/.env`.

Repo unit files still say `User=trader`. That matches `install.sh`, not every live host. Do not copy `deploy/*.service` over a running host unless the unit `User=` matches that host. A blind copy can stop every service.

Do not merge this hotfix until the owner decides.

## Everyday deploy

Run as `ubuntu` on each node. Tag the live commit first.

### VPS-A (`amd-micro-1`)

```bash
cd /opt/edge
git rev-parse HEAD | tee /opt/edge/pre-deploy.sha
git tag -f pre-deploy-$(date +%Y%m%d-%H%M%S)
git pull --ff-only origin main
.venv/bin/python -c "import edge.ingest.main, edge.features.main, edge.strategist.main; print('imports ok')"
sudo systemctl restart edge-ingest edge-features edge-strategist
systemctl is-active edge-nats edge-ingest edge-features edge-strategist
journalctl -u edge-strategist -n 40 --no-pager
```

### VPS-B (`amd-micro-2`)

```bash
cd /opt/edge
git rev-parse HEAD | tee /opt/edge/pre-deploy.sha
git tag -f pre-deploy-$(date +%Y%m%d-%H%M%S)
git pull --ff-only origin main
.venv/bin/python -c "import edge.news.main, edge.veto.main, edge.tracker.main, edge.tg.main, edge.health.main; print('imports ok')"
sudo systemctl restart edge-news edge-veto edge-tracker edge-tg edge-watchdog
systemctl is-active nats-tunnel edge-news edge-veto edge-tracker edge-tg edge-watchdog
journalctl -u edge-tg -u edge-tracker -n 40 --no-pager
```

Do not copy `.env` or the SQLite database.

## Host gotchas

- Live units run as `ubuntu` through a drop-in `override.conf`. Repo units still say `User=trader`.
- After any user change, run `sudo chown -R ubuntu:ubuntu /var/lib/edge` before restarting `edge-veto` or `edge-watchdog`.
- One-time data ownership: `sudo mkdir -p /var/lib/edge/parquet && sudo chown -R ubuntu:ubuntu /var/lib/edge /opt/edge/data`. Do not copy unit files; keep the `ubuntu` drop-in.
- If `/opt/edge` has root-owned files, run git as `sudo git -C /opt/edge ...`.
- Config table schema is `(k, v, updated_at)`.
- Do not clear a pause with SQL alone. Send `/resume` so the retained JetStream killswitch message is a `RESUME`.

## Memory caps

`MemoryBreaker` reads the running cgroup `memory.max` first. `systemctl set-property` changes the cgroup, but the old breaker ignored that value. After this hotfix, the breaker follows the live cgroup cap.

Apply cap changes with a drop-in. Do not replace the whole unit file.

```bash
sudo systemctl edit edge-tracker
```

```ini
[Service]
MemoryHigh=240M
MemoryMax=320M
```

```bash
sudo systemctl edit edge-tg
```

```ini
[Service]
MemoryHigh=220M
MemoryMax=280M
```

```bash
sudo systemctl daemon-reload
sudo systemctl restart edge-tracker edge-tg
systemctl show edge-tracker -p MemoryMax -p MemoryHigh
systemctl show edge-tg -p MemoryMax -p MemoryHigh
```

Tracker baseline RSS is about 190 MB. Telegram baseline RSS is about 189 MB. Breaker thresholds must stay above that baseline and below `MemoryMax`.

## Crash loop

If `journalctl` shows `[OOM_BREAKER]` and exit 42, then `Start request repeated too quickly`:

```bash
sudo systemctl reset-failed edge-tracker edge-tg
sudo systemctl restart edge-tracker edge-tg
journalctl -u edge-tg -u edge-tracker -n 80 --no-pager
```

`/status` stays silent while `edge-tg` is down, because that process owns Telegram polling. Watchdog logs `[WATCHDOG_VPS_B_GAP]` when tracker or Telegram heartbeats stop. Watchdog does not kill the node for those two processes.

## Rollback

```bash
TAG=pre-deploy-YYYYMMDD-HHMMSS
cd /opt/edge
git fetch origin --tags
git checkout "$TAG"
.venv/bin/python -c "import edge.tracker.main, edge.tg.main; print('imports ok')"
```

VPS-A:

```bash
sudo systemctl restart edge-ingest edge-features edge-strategist
```

VPS-B:

```bash
sudo systemctl reset-failed edge-tracker edge-tg
sudo systemctl restart edge-news edge-veto edge-tracker edge-tg edge-watchdog
```

If the SHA was saved instead of a tag:

```bash
git checkout "$(cat /opt/edge/pre-deploy.sha)"
```

Return to `main` only after the rollback is confirmed:

```bash
git checkout main
```

## Fresh install note

`install.sh` still creates a `trader` user and copies repo units. Use that path only on a new host that will actually run as `trader`. Existing `ubuntu` hosts should keep their current units and apply memory changes with drop-ins.
