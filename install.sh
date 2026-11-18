#!/usr/bin/env bash
# EDGE/INR 1GB VPS Provisioning & Deployment Script
# Blueprint §5: Ubuntu 24.04 LTS on Oracle ARM VPS
# Reconciled with live production hotfixes (AutoSSH tunnel, /var/lib/edge, trader permissions)

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo "=========================================================="
echo " Starting EDGE/INR VPS Installation (Ubuntu 24.04 ARM)"
echo "=========================================================="

if [ "$EUID" -ne 0 ]; then
  echo "Error: Please run as root or with sudo."
  exit 1
fi

# 1. Update OS and install dependencies (including autossh for VPS-B NATS tunnel)
echo "[1/6] Installing OS packages, Chrony, and AutoSSH..."
apt-get update -y
apt-get install -y --no-install-recommends \
    python3-minimal python3-venv python3-pip \
    chrony zram-tools curl git ca-certificates \
    build-essential libsqlite3-dev sqlite3 autossh netcat-openbsd rsync

# 2. Chrony clock synchronization (Blueprint §1.5, §5.3: skew <1.5s)
echo "[2/6] Configuring chrony NTP servers for <1.5s clock skew..."
systemctl enable --now chrony
chronyc tracking || true

# 3. Kernel & Memory Tuning (Blueprint §5.3)
echo "[3/6] Applying kernel memory parameters..."
cp deploy/sysctl-edge.conf /etc/sysctl.d/99-edge.conf
sysctl --system

# 3.1 Install NATS Server ARM64 (P0-06)
echo "Installing NATS server v2.10.22 (ARM64)..."
NATS_VERSION="2.10.22"
curl -fsSL "https://github.com/nats-io/nats-server/releases/download/v${NATS_VERSION}/nats-server-v${NATS_VERSION}-linux-arm64.tar.gz" -o /tmp/nats.tar.gz
tar -xzf /tmp/nats.tar.gz -C /tmp
install -m 0755 "/tmp/nats-server-v${NATS_VERSION}-linux-arm64/nats-server" /usr/local/bin/nats-server

# 4. User, Directories, and Permissions
echo "[4/6] Creating service users and runtime directories (/var/lib/edge, /var/log/edge)..."
id -u edge &>/dev/null || useradd -r -s /bin/bash -d /opt/edge edge
id -u trader &>/dev/null || useradd -r -s /bin/bash -d /opt/edge trader
mkdir -p /opt/edge /var/lib/edge /var/log/edge /opt/edge/data/parquet /opt/edge/.ssh /etc/edge
chown -R trader:trader /opt/edge /var/lib/edge /var/log/edge
chmod 750 /var/lib/edge /var/log/edge
chmod 700 /opt/edge/.ssh

# NATS JetStream directory setup (P0-06)
mkdir -p /var/lib/edge/jetstream
chown -R edge:edge /var/lib/edge/jetstream
install -m 0644 deploy/nats.conf /etc/edge/nats.conf

# 4.1 Repository Deployment (P1-62)
echo "Deploying repository files to /opt/edge..."
# Idempotent repo copy
if [ ! -d /opt/edge ]; then
  mkdir -p /opt/edge
fi
rsync -av --delete \
  --exclude='.git' \
  --exclude='venv' \
  --exclude='__pycache__' \
  --exclude='.env' \
  --exclude='*.pyc' \
  --exclude='edge.db*' \
  "$REPO_ROOT/" /opt/edge/
chown -R edge:edge /opt/edge

# .env — only create if absent
if [ ! -f /opt/edge/.env ]; then
  install -m 0600 deploy/.env.example /opt/edge/.env
  echo "WARN: .env created from example — populate secrets before starting services"
fi

# 5. Python Virtual Environment & Production Packages
echo "[5/6] Setting up Python virtual environment & verified dependencies..."
python3 -m venv /opt/edge/venv
ln -sfn /opt/edge/venv /opt/edge/.venv
/opt/edge/venv/bin/pip install --upgrade pip
/opt/edge/venv/bin/pip install -r /opt/edge/requirements.txt
/opt/edge/venv/bin/pip install -r /opt/edge/requirements-dev.txt

# Editable install
/opt/edge/venv/bin/pip install -e /opt/edge

# Aggressive __pycache__ purge (per Ghost PYC bug)
find /opt/edge -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
find /opt/edge -type f -name '*.pyc' -delete

# 6. Install systemd units
echo "[6/6] Installing systemd services to /etc/systemd/system/..."
cp deploy/*.service /etc/systemd/system/
install -m 0644 deploy/edge-nats.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable edge-nats.service

echo "=========================================================="
echo " EDGE/INR VPS Setup Completed Successfully!"
echo " Next Steps:"
echo " 1. Ensure /opt/edge/.env exists with tokens and secrets (DO NOT COMMIT)."
echo " 2. Node Roles:"
echo "    VPS-A (Core): sudo systemctl enable --now edge-ingest edge-features edge-strategist"
echo "    VPS-B (Gate): sudo systemctl enable --now nats-tunnel edge-news edge-veto edge-tg edge-watchdog"
echo "=========================================================="
