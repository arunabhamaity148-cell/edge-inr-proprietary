#!/usr/bin/env bash
# EDGE/INR 1GB VPS Provisioning & Deployment Script
# Blueprint §5: Ubuntu 24.04 LTS on Oracle ARM VPS
# Reconciled with live production hotfixes (AutoSSH tunnel, /var/lib/edge, trader permissions)

set -euo pipefail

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
    build-essential libsqlite3-dev sqlite3 autossh

# 2. Chrony clock synchronization (Blueprint §1.5, §5.3: skew <1.5s)
echo "[2/6] Configuring chrony NTP servers for <1.5s clock skew..."
systemctl enable --now chrony
chronyc tracking || true

# 3. Kernel & Memory Tuning (Blueprint §5.3)
echo "[3/6] Applying kernel memory parameters..."
cp deploy/sysctl-edge.conf /etc/sysctl.d/99-edge.conf
sysctl --system

# 4. User, Directories, and Permissions
echo "[4/6] Creating 'trader' service user and runtime directories (/var/lib/edge, /var/log/edge)..."
id -u trader &>/dev/null || useradd -r -s /bin/bash -d /opt/edge trader
mkdir -p /opt/edge /var/lib/edge /var/log/edge /opt/edge/data/parquet /opt/edge/.ssh
chown -R trader:trader /opt/edge /var/lib/edge /var/log/edge
chmod 750 /var/lib/edge /var/log/edge
chmod 700 /opt/edge/.ssh

# 5. Python Virtual Environment & Production Packages
echo "[5/6] Setting up Python virtual environment & verified dependencies..."
python3 -m venv /opt/edge/.venv
/opt/edge/.venv/bin/pip install --upgrade pip
/opt/edge/.venv/bin/pip install --no-cache-dir \
    numpy polars pyarrow msgspec pyyaml aiosqlite structlog aiogram websockets aiohttp nats-py uvloop

# 6. Install systemd units
echo "[6/6] Installing systemd services to /etc/systemd/system/..."
cp deploy/*.service /etc/systemd/system/
systemctl daemon-reload

echo "=========================================================="
echo " EDGE/INR VPS Setup Completed Successfully!"
echo " Next Steps:"
echo " 1. Ensure /opt/edge/.env exists with tokens and secrets (DO NOT COMMIT)."
echo " 2. Node Roles:"
echo "    VPS-A (Core): sudo systemctl enable --now edge-ingest edge-features edge-strategist"
echo "    VPS-B (Gate): sudo systemctl enable --now nats-tunnel edge-news edge-veto edge-tg edge-watchdog"
echo "=========================================================="
