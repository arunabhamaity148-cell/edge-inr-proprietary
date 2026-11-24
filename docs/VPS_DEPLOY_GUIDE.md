# EDGE | INR Quant — Dual-VPS Deployment & Maintenance Guide

> **Ubuntu 22.04/24.04 LTS (1 GB RAM) Setup, AutoSSH Tunnel, Safe Deploy & Rollback**  
> *Author: Arun — The Crypto Researcher*  
> *Target Nodes: `amd-micro-1` (VPS-A Core) & `amd-micro-2` (VPS-B Gate)*  
> *Language: Beginner-Friendly Benglish*

---

## 1. Golden Rule: Git Repo vs `/opt/edge` Live Directory

Beginner-ra ekhane shobcheye beshi bhul kore! Server-e **duto alada folder** thake:
1. **Git Repo (`/root/edge-repo` or `~/edge-inr-proprietary`):**  
   Sudhu GitHub theke `git pull` korar ebong test check korar jayga. Systemd services kokhono ekhan theke run hoy na.
2. **Live Production Folder (`/opt/edge`):**  
   Protiti `edge-*.service` unit file-e `WorkingDirectory=/opt/edge` ebong `User=trader` lekha thake. Live database `/var/lib/edge/edge.db`-te thake ebong secrets `/opt/edge/.env`-e thake.  
   **Tai protiti `git pull`-er por code `/opt/edge`-te copy (`cp -a` / `rsync`) + `chown trader:trader` korte hobe!**

---

## 2. Node Topology & Firewall Boundary

| Node | Hostname Idea | Hosted Services | Open Firewall Ports | Outbound Connections |
| :--- | :--- | :--- | :--- | :--- |
| **VPS-A** | `amd-micro-1` | `edge-nats`, `edge-ingest`, `edge-features`, `edge-strategist` | Port `22` SSH (Admin + VPS-B IP)<br>Loopback `127.0.0.1:4222` | Binance WSS/HTTPS, CoinDCX HTTPS, Chrony NTP (UDP `123`) |
| **VPS-B** | `amd-micro-2` | `nats-tunnel`, `edge-news`, `edge-veto`, `edge-tracker`, `edge-tg`, `edge-watchdog` | Port `22` SSH (Admin IP only)<br>Loopback `127.0.0.1:4222` | `VPS-A:22` (AutoSSH), Telegram Bot API, News RSS, NTP (UDP `123`) |

---

## 3. Fresh VPS Provisioning (`install.sh`)

Duto server-e root hoye login korun ebong `install.sh` run korun (`install.sh` automatically `chrony` NTP `<1.5s` skew, `zram`, `sysctl`, NATS binary `v2.10.22`, Python `.venv`, ebong systemd units install kore).

### Step 3.1: VPS-A (`amd-micro-1`) Setup
```bash
apt-get update -y && apt-get install -y git curl ufw rsync
git clone -b main https://github.com/arunabhamaity148-cell/edge-inr-proprietary.git /root/edge-repo
cd /root/edge-repo
sudo bash install.sh --role vps-a
```
`/opt/edge/.env` verify korun on VPS-A:
```bash
cat << 'EOF' > /opt/edge/.env
EDGE_ENV=paper
EDGE_NODE_ID=VPS-A
EDGE_CONFIG_PATH=/opt/edge/config/edge.yaml
NATS_URL=nats://127.0.0.1:4222
EDGE_EQUITY_INR=500000.0
EDGE_MAX_RISK_PCT=0.02
EDGE_DB_PATH=/var/lib/edge/edge.db
EOF
sudo chmod 600 /opt/edge/.env && sudo chown trader:trader /opt/edge/.env
```
*(Live money trading start korle `EDGE_ENV=production` ebong `config/edge.yaml`-e `env` review korun, kintu 35-day/150-trade validation complete na howa porjonto `paper` mode-ei rakhun!)*

Start VPS-A services:
```bash
sudo systemctl daemon-reload
sudo systemctl enable --now edge-nats edge-ingest edge-features edge-strategist
sudo systemctl status edge-nats edge-ingest edge-features edge-strategist --no-pager
```

### Step 3.2: VPS-B (`amd-micro-2`) Setup & AutoSSH Key Pinning
```bash
apt-get update -y && apt-get install -y git curl autossh ufw rsync
git clone -b main https://github.com/arunabhamaity148-cell/edge-inr-proprietary.git /root/edge-repo
cd /root/edge-repo
sudo bash install.sh --role vps-b

# Tunnel-er jonno ed25519 SSH key generate & host key pin
sudo -u trader ssh-keygen -t ed25519 -f /opt/edge/.ssh/id_rsa -N "" -C "trader@vps-b"
cat /opt/edge/.ssh/id_rsa.pub   # Ei public key VPS-A /opt/edge/.ssh/authorized_keys-e paste korun
sudo -u trader ssh-keyscan -H <VPS_A_PUBLIC_IP> > /opt/edge/.ssh/known_hosts
sudo chmod 644 /opt/edge/.ssh/known_hosts && sudo chown trader:trader /opt/edge/.ssh/known_hosts
```
Configure `/opt/edge/.env` on VPS-B (Telegram token & admin ID boshan):
```bash
cat << 'EOF' > /opt/edge/.env
EDGE_ENV=paper
EDGE_NODE_ID=VPS-B
EDGE_CONFIG_PATH=/opt/edge/config/edge.yaml
NATS_URL=nats://127.0.0.1:4222
VPS_A_IP=<VPS_A_PUBLIC_IP>

TELEGRAM_ENABLED=true
TELEGRAM_BOT_TOKEN=YOUR_BOT_TOKEN
TELEGRAM_CHAT_ID=-100YOUR_CHANNEL_ID
TELEGRAM_ADMIN_CHAT_IDS=YOUR_NUMERIC_USER_ID

EDGE_EQUITY_INR=500000.0
EDGE_MAX_RISK_PCT=0.02
EDGE_DB_PATH=/var/lib/edge/edge.db
EOF
sudo chmod 600 /opt/edge/.env && sudo chown trader:trader /opt/edge/.env
```
Verify NATS tunnel & start VPS-B services:
```bash
sudo systemctl daemon-reload
sudo systemctl enable --now nats-tunnel
nc -zv 127.0.0.1 4222   # "succeeded" dekhate hobe!
sudo systemctl enable --now edge-news edge-veto edge-tracker edge-tg edge-watchdog
```

---

## 4. Safe Everyday Deploy Workflow (Copy-Paste Commands)

GitHub-e notun commit push howar por **duto VPS-ei** ei exact step-gulo chalaben (SQLite DB `/var/lib/edge/edge.db` ar `.env` untouched thake):

### On VPS-A (`amd-micro-1`)
```bash
cd /root/edge-repo && git pull --ff-only origin main
sudo cp -a /root/edge-repo/config /root/edge-repo/edge /root/edge-repo/deploy /opt/edge/
sudo chown -R trader:trader /opt/edge
sudo systemctl restart edge-ingest edge-features edge-strategist
journalctl -u edge-strategist -n 40 --no-pager
```

### On VPS-B (`amd-micro-2`)
```bash
cd /root/edge-repo && git pull --ff-only origin main
sudo cp -a /root/edge-repo/config /root/edge-repo/edge /root/edge-repo/deploy /opt/edge/
sudo chown -R trader:trader /opt/edge
sudo systemctl restart edge-news edge-veto edge-tracker edge-tg edge-watchdog
journalctl -u edge-veto -n 40 --no-pager
```
*(Systemd `.service` file modify hole `sudo cp /opt/edge/deploy/edge-*.service /etc/systemd/system/ && sudo systemctl daemon-reload` chaliye restart korun.)*

---

## 5. SQLite Hot Backup, Health Check & One-Command Rollback

### Safe Online Backup (Zero Service Downtime)
```bash
sudo -u trader sqlite3 /var/lib/edge/edge.db ".backup '/var/lib/edge/edge_backup_$(date +%Y%m%d_%H%M%S).db'"
ls -lh /var/lib/edge/edge.db*
```

### Quick 1GB RAM & Chrony Sanity Check
```bash
free -m && chronyc tracking | grep -E "System time|Last offset"
```

### Emergency Rollback to Any Commit (e.g. `c8083c9`)
```bash
TARGET_COMMIT="c8083c9"
cd /root/edge-repo && git fetch origin && git checkout "$TARGET_COMMIT"
sudo cp -a /root/edge-repo/config /root/edge-repo/edge /root/edge-repo/deploy /opt/edge/
sudo chown -R trader:trader /opt/edge
if systemctl list-unit-files | grep -q edge-nats.service; then
  sudo systemctl restart edge-ingest edge-features edge-strategist
else
  sudo systemctl restart edge-news edge-veto edge-tracker edge-tg edge-watchdog
fi
```

---
*VPS Deploy Guide Version: Phase 2 Production Baseline.*
