# EDGE | INR Quant — Dual-VPS Deployment & Server Operations Guide
> **Ubuntu 22.04 LTS (1 GB RAM Nodes) Server Setup, AutoSSH Tunnel & Deployment Runbook**  
> *Author: Arun — The Crypto Researcher*  
> *Target Deployment: VPS-A (Core Data & Strategy) & VPS-B (Risk, Execution & Telegram)*  
> *Language: Benglish (Romanized Bengali) with Standard Technical English Terms*

---

## 1. Pre-Deployment Concept & Directory Separation

Ekjon beginner operator-er jonno server-e shobcheye important concept holo: **Git Repository ebong Live Production Directory kokhono eki jinish noy.**

### ক. Git Repo ডিরেক্টরি (`~/edge-inr-proprietary`)
- Eta holo developer/git working directory.
- GitHub theke `git pull` ba `git push` sudhu ekhane kora hoy.
- Ekhane test suite run kora hoy.
- Kintu systemd services kokhono ei directory theke python code execute kore na.

### খ. Live Production ডিরেক্টরি (`/opt/edge`)
- Eta holo live production environment.
- Ekhane shob systemd services run kore.
- Ei folder-er ownership strictly `trader:trader` user-er thake.
- Ekhane production `.env` file ebong live SQLite database (`/opt/edge/data/edge.db` ba `/var/lib/edge/edge.db`) thake.
- Git repo theke `rsync` kore code ekhane copy korte hoy.

---

## 2. Server Resource & Port Topology

| Node Identity | RAM Budget | Hosted Systemd Services | Inbound Ports | Outbound Access |
| :--- | :--- | :--- | :--- | :--- |
| **VPS-A** (Core Alpha) | 1024 MB RAM | `edge-nats`<br>`edge-ingest`<br>`edge-features`<br>`edge-strategist` | Port 22 (SSH Admin & VPS-B)<br>Loopback 4222 / 8222 | Public HTTPS/WSS (Binance, CoinDCX)<br>NTP (UDP 123) |
| **VPS-B** (Risk & Gate)| 1024 MB RAM | `nats-tunnel`<br>`edge-news`<br>`edge-veto`<br>`edge-tracker`<br>`edge-tg`<br>`edge-watchdog` | Port 22 (SSH Admin only)<br>Loopback 4222 (Forwarded) | VPS-A:22 (SSH Tunnel)<br>Telegram Bot API (HTTPS)<br>News RSS (HTTPS)<br>NTP (UDP 123) |

> [!IMPORTANT]
> **Port 4222 kokhono public internet-e open thakbe na.** NATS sudhumatro VPS-A-er local loopback `127.0.0.1:4222`-e bind kore. VPS-B AutoSSH-er maddhome encrypted SSH port-forwarding kore NATS connect kore.

---

## 3. VPS-A Provisioning Runbook (Step-by-Step)

SSH diye VPS-A-te root hishabe login korun:
```bash
ssh root@<VPS_A_PUBLIC_IP>
```

### Step 3.1: Repository Clone & Automated Install
```bash
# System packages update
apt-get update -y && apt-get install -y git curl ufw rsync

# Git repo clone
git clone -b main https://github.com/arunabhamaity148-cell/edge-inr-proprietary.git /root/edge-repo

# Automated installer run kora (VPS-A role)
cd /root/edge-repo
sudo bash install.sh --role vps-a
```

### Step 3.2: Configure `/etc/edge/nats.conf`
NATS config file verify korun:
```conf
listen: 127.0.0.1:4222
http: 127.0.0.1:8222

jetstream {
  store_dir: /var/lib/edge/jetstream
  max_mem_store: 64MB
  max_file_store: 64MB
}
```
NATS service start ও verify korun:
```bash
systemctl daemon-reload
systemctl enable --now edge-nats
systemctl status edge-nats --no-pager
ss -tulpn | grep 4222
```

### Step 3.3: Production Environment File (`/opt/edge/.env`) on VPS-A
```bash
cat << 'EOF' > /opt/edge/.env
EDGE_ENV=production
EDGE_NODE_ID=VPS-A
EDGE_CONFIG_PATH=/opt/edge/config/edge.yaml
NATS_URL=nats://127.0.0.1:4222
EDGE_EQUITY_INR=500000.0
EDGE_MAX_RISK_PCT=0.02
EDGE_DB_PATH=/var/lib/edge/edge.db
EOF

chmod 600 /opt/edge/.env
chown trader:trader /opt/edge/.env
```

### Step 3.4: VPS-B Tunnel-er Jonno SSH Access Setup
```bash
mkdir -p /opt/edge/.ssh
chmod 700 /opt/edge/.ssh
touch /opt/edge/.ssh/authorized_keys
chmod 600 /opt/edge/.ssh/authorized_keys
chown -R trader:trader /opt/edge/.ssh
```

### Step 3.5: VPS-A Services Start
```bash
sudo systemctl enable edge-ingest edge-features edge-strategist
sudo systemctl start edge-ingest edge-features edge-strategist
sudo systemctl status edge-ingest edge-features edge-strategist --no-pager
```

---

## 4. VPS-B Provisioning Runbook (Step-by-Step)

SSH diye VPS-B-te root hishabe login korun:
```bash
ssh root@<VPS_B_PUBLIC_IP>
```

### Step 4.1: Repository Clone & Automated Install
```bash
apt-get update -y && apt-get install -y git curl autossh ufw rsync

git clone -b main https://github.com/arunabhamaity148-cell/edge-inr-proprietary.git /root/edge-repo
cd /root/edge-repo
sudo bash install.sh --role vps-b
```

### Step 4.2: SSH Keypair Generate & Pin VPS-A Host Key
```bash
# Trader user-er jonno ed25519 keypair create
sudo -u trader ssh-keygen -t ed25519 -f /opt/edge/.ssh/id_rsa -N "" -C "trader@vps-b"

# Public key display kora (eta copy kore VPS-A-er authorized_keys-e paste korte hobe)
cat /opt/edge/.ssh/id_rsa.pub

# MITM attack prevent korte VPS-A host key strictly scan ও save kora
sudo -u trader ssh-keyscan -H <VPS_A_PUBLIC_IP> > /opt/edge/.ssh/known_hosts
chmod 644 /opt/edge/.ssh/known_hosts
chown trader:trader /opt/edge/.ssh/known_hosts
```
*(Ebar VPS-A-te fire giye `/opt/edge/.ssh/authorized_keys`-e VPS-B-er public key add korun)*

### Step 4.3: Production Environment File (`/opt/edge/.env`) on VPS-B
```bash
cat << 'EOF' > /opt/edge/.env
EDGE_ENV=production
EDGE_NODE_ID=VPS-B
EDGE_CONFIG_PATH=/opt/edge/config/edge.yaml
NATS_URL=nats://127.0.0.1:4222
VPS_A_IP=<VPS_A_PUBLIC_IP>

TELEGRAM_ENABLED=true
TELEGRAM_BOT_TOKEN=YOUR_BOT_TOKEN_FROM_BOTFATHER
TELEGRAM_CHAT_ID=-100YOUR_CHANNEL_ID
TELEGRAM_ADMIN_CHAT_IDS=YOUR_TELEGRAM_USER_ID

EDGE_EQUITY_INR=500000.0
EDGE_MAX_RISK_PCT=0.02
EDGE_DB_PATH=/var/lib/edge/edge.db
EOF

chmod 600 /opt/edge/.env
chown trader:trader /opt/edge/.env
```

### Step 4.4: AutoSSH Tunnel Start ও Port Forwarding Verify
```bash
systemctl daemon-reload
systemctl enable --now nats-tunnel
systemctl status nats-tunnel --no-pager

# VPS-B-er local loopback-e forwarded port verify
nc -zv 127.0.0.1 4222
```

### Step 4.5: VPS-B Services Start
```bash
sudo systemctl enable edge-news edge-veto edge-tracker edge-tg edge-watchdog
sudo systemctl start edge-news edge-veto edge-tracker edge-tg edge-watchdog
sudo systemctl status edge-news edge-veto edge-tracker edge-tg edge-watchdog --no-pager
```

---

## 5. Daily Code Update & Deployment Workflow

Jokhon GitHub-e notun code push hoy, tokhon shob VPS-e nicher step gulo follow kore update korte hobe:

### VPS-A Update Script
```bash
# 1. Git pull latest changes
cd /root/edge-repo
git pull --ff-only origin main

# 2. Sync to live production directory
sudo rsync -av --exclude='.git' --exclude='tests' --exclude='*.pyc' --exclude='__pycache__' /root/edge-repo/ /opt/edge/
sudo chown -R trader:trader /opt/edge

# 3. Clean restart of VPS-A services
sudo systemctl restart edge-ingest edge-features edge-strategist

# 4. Logs check
journalctl -u edge-strategist -f
```

### VPS-B Update Script
```bash
# 1. Git pull latest changes
cd /root/edge-repo
git pull --ff-only origin main

# 2. Sync to live production directory
sudo rsync -av --exclude='.git' --exclude='tests' --exclude='*.pyc' --exclude='__pycache__' /root/edge-repo/ /opt/edge/
sudo chown -R trader:trader /opt/edge

# 3. Clean restart of VPS-B services
sudo systemctl restart nats-tunnel edge-news edge-veto edge-tracker edge-tg edge-watchdog

# 4. Logs check
journalctl -u edge-tg -f
```

---

## 6. One-Block Emergency Rollback

Jodi kono notun commit-e unexpected issue dekha dey, tobe purono stable commit-e instant rollback korte:

```bash
TARGET_COMMIT="bd1e68e" # Jei commit-e ferot jete chan

cd /root/edge-repo
git checkout "$TARGET_COMMIT"

sudo rsync -av --exclude='.git' --exclude='tests' --exclude='*.pyc' --exclude='__pycache__' /root/edge-repo/ /opt/edge/
sudo chown -R trader:trader /opt/edge

if [ -f /etc/systemd/system/edge-nats.service ]; then
  sudo systemctl restart edge-ingest edge-features edge-strategist
else
  sudo systemctl restart edge-news edge-veto edge-tracker edge-tg edge-watchdog
fi
echo "Rollback to $TARGET_COMMIT successfully completed!"
```

---
*Deployment guide version 2.0.0 — Fully Verified for Dual-VPS Production.*
