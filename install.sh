#!/usr/bin/env bash
# EDGE/INR 1GB RAM AMD/ARM Ubuntu 22.04/24.04 LTS VPS Provisioning Script
# Blueprint §5: Dual 1 GB VPS Topology (VPS-A Market Data & Alpha, VPS-B Risk & Execution)

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROLE=""

while [[ $# -gt 0 ]]; do
  case $1 in
    --role)
      ROLE="$2"
      shift 2
      ;;
    *)
      echo "Unknown option: $1"
      echo "Usage: sudo $0 --role [vps-a|vps-b]"
      exit 1
      ;;
  esac
done

if [ -z "$ROLE" ]; then
  echo "Error: --role argument required. Use '--role vps-a' or '--role vps-b'."
  exit 1
fi

ROLE="$(echo "$ROLE" | tr '[:upper:]' '[:lower:]')"
if [ "$ROLE" != "vps-a" ] && [ "$ROLE" != "vps-b" ]; then
  echo "Error: Invalid role '$ROLE'. Must be 'vps-a' or 'vps-b'."
  exit 1
fi

echo "=========================================================="
echo " Starting EDGE/INR VPS Installation (Role: ${ROLE^^})"
echo "=========================================================="

if [ "$EUID" -ne 0 ]; then
  echo "Error: Please run as root or with sudo."
  exit 1
fi

# 1. Update OS and install dependencies
echo "[1/6] Installing OS packages, Chrony, and networking tools..."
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
if [ -f "$REPO_ROOT/deploy/sysctl-edge.conf" ]; then
  cp "$REPO_ROOT/deploy/sysctl-edge.conf" /etc/sysctl.d/99-edge.conf
  sysctl --system
fi

# 3.1 NATS Server Installation (VPS-A only, architecture-aware)
if [ "$ROLE" = "vps-a" ]; then
  ARCH="$(uname -m)"
  if [ "$ARCH" = "x86_64" ]; then
    NATS_ARCH="amd64"
  elif [ "$ARCH" = "aarch64" ] || [ "$ARCH" = "arm64" ]; then
    NATS_ARCH="arm64"
  else
    NATS_ARCH="amd64"
  fi
  echo "Installing NATS server v2.10.22 (${NATS_ARCH})..."
  NATS_VERSION="2.10.22"
  curl -fsSL "https://github.com/nats-io/nats-server/releases/download/v${NATS_VERSION}/nats-server-v${NATS_VERSION}-linux-${NATS_ARCH}.tar.gz" -o /tmp/nats.tar.gz
  tar -xzf /tmp/nats.tar.gz -C /tmp
  install -m 0755 "/tmp/nats-server-v${NATS_VERSION}-linux-${NATS_ARCH}/nats-server" /usr/local/bin/nats-server
fi

# 4. Users, Directories, and Permissions
echo "[4/6] Creating service users and runtime directories..."
id -u edge &>/dev/null || useradd -r -s /bin/bash -d /opt/edge edge
id -u trader &>/dev/null || useradd -r -s /bin/bash -d /opt/edge trader
usermod -aG edge trader 2>/dev/null || true
usermod -aG trader edge 2>/dev/null || true
mkdir -p /opt/edge /var/lib/edge /var/log/edge /opt/edge/data/parquet /opt/edge/.ssh /etc/edge
chown -R trader:trader /opt/edge /var/lib/edge /var/log/edge
chmod 750 /var/lib/edge /var/log/edge
chmod 700 /opt/edge/.ssh

# NATS JetStream directory setup (VPS-A)
if [ "$ROLE" = "vps-a" ]; then
  mkdir -p /var/lib/edge/jetstream
  chown -R edge:edge /var/lib/edge/jetstream
  chmod 750 /var/lib/edge/jetstream
  install -m 0644 "$REPO_ROOT/deploy/nats.conf" /etc/edge/nats.conf
fi

# 4.1 Repository Deployment
echo "Deploying repository files to /opt/edge..."
mkdir -p /opt/edge
rsync -av --delete \
  --exclude='.git' \
  --exclude='venv' \
  --exclude='.venv' \
  --exclude='__pycache__' \
  --exclude='.env' \
  --exclude='.ssh/' \
  --exclude='data/' \
  --exclude='*.pyc' \
  --exclude='edge.db*' \
  "$REPO_ROOT/" /opt/edge/
chown -R trader:trader /opt/edge

# .env template setup
if [ ! -f /opt/edge/.env ]; then
  install -m 0600 "$REPO_ROOT/deploy/.env.example" /opt/edge/.env
  sed -i "s/EDGE_NODE_ID=.*/EDGE_NODE_ID=${ROLE^^}/" /opt/edge/.env
  echo "Notice: /opt/edge/.env created from template with chmod 600. Update secrets before starting."
fi

# 5. Python Virtual Environment & Dependencies
echo "[5/6] Setting up Python virtual environment & installing dependencies..."
python3 -m venv /opt/edge/venv
ln -sfn /opt/edge/venv /opt/edge/.venv
/opt/edge/venv/bin/pip install --upgrade pip
/opt/edge/venv/bin/pip install -r /opt/edge/requirements.txt
/opt/edge/venv/bin/pip install -r /opt/edge/requirements-dev.txt

# Editable install
/opt/edge/venv/bin/pip install -e /opt/edge

# Smoke test imports
echo "Running import smoke test..."
/opt/edge/venv/bin/python -c "
import edge
import msgspec
import ccxt
import aiosqlite
import structlog
import nats
print('All core dependencies imported successfully.')
"

# Aggressive cache cleanup
find /opt/edge -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
find /opt/edge -type f -name '*.pyc' -delete

# 6. Install systemd units
echo "[6/6] Installing systemd services for role: ${ROLE^^}..."
cp "$REPO_ROOT/deploy/"*.service /etc/systemd/system/
systemctl daemon-reload

if [ "$ROLE" = "vps-a" ]; then
  systemctl enable edge-nats.service
  systemctl enable edge-ingest.service
  systemctl enable edge-features.service
  systemctl enable edge-strategist.service
  echo "Enabled VPS-A services: edge-nats, edge-ingest, edge-features, edge-strategist."
elif [ "$ROLE" = "vps-b" ]; then
  systemctl enable nats-tunnel.service
  systemctl enable edge-news.service
  systemctl enable edge-veto.service
  systemctl enable edge-tracker.service
  systemctl enable edge-tg.service
  systemctl enable edge-watchdog.service
  echo "Enabled VPS-B services: nats-tunnel, edge-news, edge-veto, edge-tracker, edge-tg, edge-watchdog."
fi

echo "=========================================================="
echo " EDGE/INR Setup Completed for ${ROLE^^}!"
echo " Next Steps:"
echo " 1. Populate /opt/edge/.env with production credentials."
if [ "$ROLE" = "vps-a" ]; then
  echo " 2. Start services: sudo systemctl start edge-nats edge-ingest edge-features edge-strategist"
else
  echo " 2. Ensure /opt/edge/.ssh/id_rsa exists and VPS-A host key is in /opt/edge/.ssh/known_hosts"
  echo " 3. Start services: sudo systemctl start nats-tunnel edge-news edge-veto edge-tracker edge-tg edge-watchdog"
fi
echo "=========================================================="
