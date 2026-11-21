# Dual-VPS Production Deployment & Operations Guide
## EDGE/INR Proprietary Quantitative Trading System (Ubuntu 22.04 LTS AMD/ARM)

This guide provides copy-paste, deterministic SSH runbooks for provisioning, configuring, and verifying the two 1 GB RAM VPS nodes that host the EDGE/INR trading system:
- **VPS-A (Market Data & Alpha Engine)**: Hosts NATS 2.10 JetStream message bus, `edge-ingest`, `edge-features`, and `edge-strategist`.
- **VPS-B (Risk, Execution & Observability)**: Connects to VPS-A via encrypted AutoSSH tunnel (`127.0.0.1:4222`), hosts `edge-news`, `edge-veto`, `edge-tracker`, `edge-tg`, and `edge-watchdog`.

---

## 1. Pre-Deployment Topology & Resource Map

| Node | Memory Budget | Active Services | Inbound Ports Allowed | Outbound Allowed |
| :--- | :--- | :--- | :--- | :--- |
| **VPS-A** | 1024 MB RAM (AMD64) | `edge-nats`<br>`edge-ingest`<br>`edge-features`<br>`edge-strategist` | Port 22 (SSH from admin & VPS-B)<br>Loopback 4222/8222 | Public HTTPS/WSS (CoinDCX, Binance)<br>NTP (UDP 123) |
| **VPS-B** | 1024 MB RAM (AMD64) | `nats-tunnel`<br>`edge-news`<br>`edge-veto`<br>`edge-tracker`<br>`edge-tg`<br>`edge-watchdog` | Port 22 (SSH from admin only)<br>Loopback 4222 (tunnel) | VPS-A:22 (SSH tunnel)<br>Telegram Bot API (HTTPS)<br>News APIs (HTTPS)<br>NTP (UDP 123) |

> [!IMPORTANT]
> **Port 4222 is NEVER exposed on public interfaces.**
> NATS on VPS-A binds exclusively to `127.0.0.1:4222`. VPS-B accesses NATS via an authenticated, encrypted SSH tunnel with host key verification pinned via `autossh`.

---

## 2. VPS-A Provisioning Runbook (Step-by-Step)

Log in to VPS-A as `root`:
```bash
ssh root@<VPS_A_PUBLIC_IP>
```

### Step 2.1: Clone Repository & Run Installer
```bash
# Update base system and clone repository
apt-get update -y && apt-get install -y git curl

# Clone repository to temporary staging or /root
git clone -b fix/audit-remediation-full https://github.com/arun-proprietary/edge-inr-proprietary.git /root/edge-repo

# Run automated installer for VPS-A role
cd /root/edge-repo
sudo bash install.sh --role vps-a
```

### Step 2.2: Generate NATS NKeys (Optional Zero-Trust Auth)
If enabling NKey authentication on NATS:
```bash
# Generate NKey seed and user public key
curl -L https://github.com/nats-io/nk/releases/download/v0.4.0/nk-v0.4.0-linux-amd64.tar.gz | tar -xz -C /tmp
install -m 0755 /tmp/nk /usr/local/bin/nk

# Generate user keypair
mkdir -p /etc/edge/nkeys
chmod 700 /etc/edge/nkeys
/usr/local/bin/nk gen user > /etc/edge/nkeys/user.nk
chmod 600 /etc/edge/nkeys/user.nk

# Extract public key (starts with U...)
NKEY_PUB=$(/usr/local/bin/nk pub < /etc/edge/nkeys/user.nk)
echo "Generated NKey Public Key: $NKEY_PUB"
```

### Step 2.3: Configure `/etc/edge/nats.conf`
Ensure `/etc/edge/nats.conf` contains the hardened loopback and memory constraints:
```conf
listen: 127.0.0.1:4222
http: 127.0.0.1:8222

jetstream {
  store_dir: /var/lib/edge/jetstream
  max_mem_store: 64MB
  max_file_store: 64MB
}
```

Start and verify NATS:
```bash
systemctl daemon-reload
systemctl enable --now edge-nats
systemctl status edge-nats --no-pager

# Verify NATS is listening on loopback
ss -tulpn | grep 4222
curl -s http://127.0.0.1:8222/varz | head -n 15
```

### Step 2.4: Configure `/opt/edge/.env`
```bash
cat << 'EOF' > /opt/edge/.env
# EDGE/INR Production Configuration - VPS-A
EDGE_ENV=production
EDGE_NODE_ID=VPS-A
EDGE_CONFIG_PATH=/opt/edge/config/edge.yaml

# NATS Message Bus (Local loopback)
NATS_URL=nats://127.0.0.1:4222

# Risk & Capital Settings (Source of Truth for Strategist sizing)
EDGE_EQUITY_INR=500000.0
EDGE_MAX_RISK_PCT=0.02

# Database & Storage
EDGE_DB_PATH=/var/lib/edge/edge.db
EOF

chmod 600 /opt/edge/.env
chown trader:trader /opt/edge/.env
```

### Step 2.5: Authorize VPS-B SSH Access for Tunnel
On VPS-A, allow the `trader` user to accept SSH connections from VPS-B strictly for port forwarding:
```bash
# Ensure /opt/edge/.ssh exists for user trader
mkdir -p /opt/edge/.ssh
chmod 700 /opt/edge/.ssh
touch /opt/edge/.ssh/authorized_keys
chmod 600 /opt/edge/.ssh/authorized_keys
chown -R trader:trader /opt/edge/.ssh

# Append VPS-B's public key once generated (see Step 3.2):
# echo "no-pty,permitopen=\"127.0.0.1:4222\" ssh-ed25519 AAAAC3NzaC1lZDI1NTE5... trader@vps-b" >> /opt/edge/.ssh/authorized_keys
```

### Step 2.6: Start VPS-A Application Services
```bash
# Start ingest, features, and strategist
systemctl start edge-ingest edge-features edge-strategist

# Verify service statuses
systemctl status edge-ingest edge-features edge-strategist --no-pager

# Check memory consumption against 1GB budget (must remain under 200MB RSS each)
ps aux | grep -E 'python.*edge' | awk '{print $2, $6/1024 " MB", $11, $12}'
```

---

## 3. VPS-B Provisioning Runbook (Step-by-Step)

Log in to VPS-B as `root`:
```bash
ssh root@<VPS_B_PUBLIC_IP>
```

### Step 3.1: Clone Repository & Run Installer
```bash
apt-get update -y && apt-get install -y git curl

# Clone repository
git clone -b fix/audit-remediation-full https://github.com/arun-proprietary/edge-inr-proprietary.git /root/edge-repo

# Run automated installer for VPS-B role
cd /root/edge-repo
sudo bash install.sh --role vps-b
```

### Step 3.2: Set Up SSH Keypair & Pin VPS-A Host Key
```bash
# Generate dedicated ed25519 keypair for the trader user
sudo -u trader ssh-keygen -t ed25519 -f /opt/edge/.ssh/id_rsa -N "" -C "trader@vps-b"

# Display public key to copy to VPS-A /opt/edge/.ssh/authorized_keys
cat /opt/edge/.ssh/id_rsa.pub

# Pin VPS-A host key strictly using ssh-keyscan (prevents MITM)
sudo -u trader ssh-keyscan -H <VPS_A_PUBLIC_IP> > /opt/edge/.ssh/known_hosts
chmod 644 /opt/edge/.ssh/known_hosts
chown trader:trader /opt/edge/.ssh/known_hosts
```

*(Return to VPS-A and paste the public key into `/opt/edge/.ssh/authorized_keys` as shown in Step 2.5).*

### Step 3.3: Configure `/opt/edge/.env` on VPS-B
```bash
cat << 'EOF' > /opt/edge/.env
# EDGE/INR Production Configuration - VPS-B
EDGE_ENV=production
EDGE_NODE_ID=VPS-B
EDGE_CONFIG_PATH=/opt/edge/config/edge.yaml

# NATS Loopback Tunnel (Forwarded from VPS-A:4222)
NATS_URL=nats://127.0.0.1:4222

# VPS-A IP for AutoSSH Tunnel
VPS_A_IP=<VPS_A_PUBLIC_IP>

# Telegram Bot Credentials
TELEGRAM_ENABLED=true
TELEGRAM_BOT_TOKEN=1234567890:ABCdefGHIjklMNOpqrSTUvwxYZ
TELEGRAM_CHAT_ID=-1001234567890
TELEGRAM_ADMIN_CHAT_IDS=123456789

# Capital & Risk
EDGE_EQUITY_INR=500000.0
EDGE_MAX_RISK_PCT=0.02

# Unified SQLite Database Path
EDGE_DB_PATH=/var/lib/edge/edge.db
EOF

chmod 600 /opt/edge/.env
chown trader:trader /opt/edge/.env
```

### Step 3.4: Start & Verify AutoSSH Tunnel
```bash
systemctl daemon-reload
systemctl enable --now nats-tunnel
systemctl status nats-tunnel --no-pager

# Verify forwarded NATS port is alive on VPS-B
nc -zv 127.0.0.1 4222
```

### Step 3.5: Start VPS-B Services
```bash
# Start all VPS-B services
systemctl start edge-news edge-veto edge-tracker edge-tg edge-watchdog

# Check statuses
systemctl status edge-news edge-veto edge-tracker edge-tg edge-watchdog --no-pager
```

---

## 4. End-to-End Operational Verification (9/9 Services)

### 4.1 Check Distributed Systemd Status
Run on VPS-A:
```bash
systemctl is-active edge-nats edge-ingest edge-features edge-strategist
# Output:
# active
# active
# active
# active
```

Run on VPS-B:
```bash
systemctl is-active nats-tunnel edge-news edge-veto edge-tracker edge-tg edge-watchdog
# Output:
# active
# active
# active
# active
# active
# active
```

### 4.2 Interactive Verification in Telegram
Send the following commands to your configured Telegram bot:

1. `/status`
   - Expected Output: Verified table listing all 9 canonical services with exact uptime and RSS memory. VPS-A memory is reported honestly or marked UNKNOWN if cross-node metrics are pending. No fake 10/10 heartbeats.
2. `/pause`
   - Expected Output: Immediate confirmation of system-wide killswitch activation (`Kill(active=True)` published to `edge.cmd.killswitch`, persisted in SQLite config).
3. `/resume`
   - Expected Output: Confirmation that killswitch is deactivated, latch reset, and system resumes evaluation.
4. `/size 0.01`
   - Expected Output: Confirmation that risk override is set to 1% equity, persisted to SQLite and applied to Strategist.

---

## 5. One-Block Maintenance Commands

### 5.1 One-Block Rolling Update (Zero-Downtime Pipeline)
Copy and paste this block into SSH on **VPS-A**, then on **VPS-B**:

```bash
# --- 1-BLOCK UPDATE SCRIPT ---
set -euo pipefail
echo ">>> Pulling latest code and verifying integrity..."
cd /root/edge-repo
git pull origin fix/audit-remediation-full

# Sync files to /opt/edge
rsync -av --delete \
  --exclude='.git' --exclude='venv' --exclude='.venv' \
  --exclude='__pycache__' --exclude='.env' --exclude='*.pyc' \
  --exclude='edge.db*' /root/edge-repo/ /opt/edge/
chown -R trader:trader /opt/edge

# Run Iron Cage Verification in venv
echo ">>> Running Iron Cage test suite..."
/opt/edge/venv/bin/python /opt/edge/verify.py

# Restart local services cleanly
echo ">>> Restarting services..."
if [ -f /etc/systemd/system/edge-nats.service ]; then
  systemctl restart edge-ingest edge-features edge-strategist
else
  systemctl restart edge-news edge-veto edge-tracker edge-tg edge-watchdog
fi
echo ">>> Update successfully deployed and verified!"
```

### 5.2 One-Block Emergency Rollback
If an unexpected edge case arises, roll back immediately to a known-good commit:

```bash
# --- 1-BLOCK ROLLBACK SCRIPT ---
TARGET_COMMIT="c11b805" # Replace with desired commit hash
cd /root/edge-repo
git checkout "$TARGET_COMMIT"

rsync -av --delete \
  --exclude='.git' --exclude='venv' --exclude='.venv' \
  --exclude='__pycache__' --exclude='.env' --exclude='*.pyc' \
  --exclude='edge.db*' /root/edge-repo/ /opt/edge/
chown -R trader:trader /opt/edge

if [ -f /etc/systemd/system/edge-nats.service ]; then
  systemctl restart edge-ingest edge-features edge-strategist
else
  systemctl restart edge-news edge-veto edge-tracker edge-tg edge-watchdog
fi
echo ">>> Rollback to $TARGET_COMMIT complete."
```

### 5.3 Hot SQLite Backup & VACUUM
Run on VPS-B:
```bash
# Perform online backup without locking writers
sqlite3 /var/lib/edge/edge.db ".backup '/var/lib/edge/edge_backup_$(date +%Y%m%d_%H%M%S).db'"

# Check file integrity and optimize WAL journal
sqlite3 /var/lib/edge/edge.db "PRAGMA integrity_check;"
sqlite3 /var/lib/edge/edge.db "PRAGMA optimize;"
```
