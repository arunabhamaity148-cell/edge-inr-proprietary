# VPS deploy and rollback

Hosts:

- `amd-micro-1` = VPS-A: `edge-nats`, `edge-ingest`, `edge-features`, `edge-strategist`
- `amd-micro-2` = VPS-B: `nats-tunnel`, `edge-news`, `edge-veto`, `edge-tracker`, `edge-tg`, `edge-watchdog`

Git checkout: `/root/edge-repo`. Live tree: `/opt/edge`. Database: `/var/lib/edge/edge.db`. Secrets: `/opt/edge/.env`.

This cleanup PR must not be merged until the owner decides. Deploy from the branch only if the owner asks. The commands below assume `main` after a later merge, or a named branch/tag.

## Fresh install

VPS-A:

```bash
apt-get update -y && apt-get install -y git curl ufw rsync
git clone -b main https://github.com/arunabhamaity148-cell/edge-inr-proprietary.git /root/edge-repo
cd /root/edge-repo
sudo bash install.sh --role vps-a
```

VPS-B:

```bash
apt-get update -y && apt-get install -y git curl autossh ufw rsync
git clone -b main https://github.com/arunabhamaity148-cell/edge-inr-proprietary.git /root/edge-repo
cd /root/edge-repo
sudo bash install.sh --role vps-b
```

`install.sh` copies `deploy/.env.example` to `/opt/edge/.env` only when that file is missing. Edit secrets, then:

```bash
sudo chmod 600 /opt/edge/.env
sudo chown trader:trader /opt/edge/.env
```

Start VPS-A:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now edge-nats edge-ingest edge-features edge-strategist
```

Start VPS-B after the tunnel key is in place:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now nats-tunnel
nc -zv 127.0.0.1 4222
sudo systemctl enable --now edge-news edge-veto edge-tracker edge-tg edge-watchdog
```

## Everyday deploy

Tag the current live commit before copying new code.

VPS-A (`amd-micro-1`):

```bash
cd /root/edge-repo
git fetch origin
git rev-parse HEAD | sudo tee /root/edge-pre-deploy.sha
git tag -f pre-deploy-$(date +%Y%m%d-%H%M%S)
git pull --ff-only origin main
sudo rsync -a --delete \
  --exclude='.git' --exclude='.env' --exclude='.ssh/' --exclude='data/' \
  --exclude='venv' --exclude='.venv' --exclude='__pycache__' \
  /root/edge-repo/ /opt/edge/
sudo chown -R trader:trader /opt/edge
sudo systemctl restart edge-ingest edge-features edge-strategist
systemctl is-active edge-nats edge-ingest edge-features edge-strategist
journalctl -u edge-strategist -n 40 --no-pager
```

VPS-B (`amd-micro-2`):

```bash
cd /root/edge-repo
git fetch origin
git rev-parse HEAD | sudo tee /root/edge-pre-deploy.sha
git tag -f pre-deploy-$(date +%Y%m%d-%H%M%S)
git pull --ff-only origin main
sudo rsync -a --delete \
  --exclude='.git' --exclude='.env' --exclude='.ssh/' --exclude='data/' \
  --exclude='venv' --exclude='.venv' --exclude='__pycache__' \
  /root/edge-repo/ /opt/edge/
sudo chown -R trader:trader /opt/edge
sudo systemctl restart edge-news edge-veto edge-tracker edge-tg edge-watchdog
systemctl is-active nats-tunnel edge-news edge-veto edge-tracker edge-tg edge-watchdog
journalctl -u edge-veto -n 40 --no-pager
```

If a unit file changed, copy the units and reload before restart. This production pass changes `edge-tracker.service` and `edge-tg.service` on VPS-B:

```bash
sudo cp /opt/edge/deploy/*.service /etc/systemd/system/
sudo systemctl daemon-reload
```

Do not copy `.env` or `/var/lib/edge/edge.db` from the repo.

## Rollback by git tag

Use the tag created immediately before the deploy. Existing repo tags include `v1.2.0` and `v1.3.1`. The owner also used `pre-grok-audit` on the previous deploy.

VPS-A:

```bash
TAG=pre-deploy-YYYYMMDD-HHMMSS
cd /root/edge-repo
git fetch origin --tags
git checkout "$TAG"
sudo rsync -a --delete \
  --exclude='.git' --exclude='.env' --exclude='.ssh/' --exclude='data/' \
  --exclude='venv' --exclude='.venv' --exclude='__pycache__' \
  /root/edge-repo/ /opt/edge/
sudo chown -R trader:trader /opt/edge
sudo systemctl restart edge-ingest edge-features edge-strategist
```

VPS-B:

```bash
TAG=pre-deploy-YYYYMMDD-HHMMSS
cd /root/edge-repo
git fetch origin --tags
git checkout "$TAG"
sudo rsync -a --delete \
  --exclude='.git' --exclude='.env' --exclude='.ssh/' --exclude='data/' \
  --exclude='venv' --exclude='.venv' --exclude='__pycache__' \
  /root/edge-repo/ /opt/edge/
sudo chown -R trader:trader /opt/edge
sudo systemctl restart edge-news edge-veto edge-tracker edge-tg edge-watchdog
```

If the SHA was saved instead of a tag:

```bash
git checkout "$(cat /root/edge-pre-deploy.sha)"
```

Then repeat the rsync and restart for that node. Return to `main` only after the rollback is confirmed:

```bash
git checkout main
```
