# EDGE/INR Architecture & Multi-Node Network Guide (Benglish)

Ei document-e amra bujhbo ki bhabe amader du-to VPS (VPS A: Core ar VPS B: Gate) ek sathe interact kore, NATS bus ki bhabe message pass kore, ar AutoSSH tunnel keno proyojon hoyechilo.

---

## 1. Duto VPS Keno? (Memory Asymmetry & Safety)

Amra 2-to Oracle Cloud ARM VPS use korchi, prottek-tar RAM shudhu **1 GB**!
Crypto-te high-frequency tick data process kora ar news NLP model run kora—duto jodi ekta 1GB VPS-e chaliye dao, tobe Linux OS instantly **OOM (Out Of Memory)** crash kheye bondho hoye jabe.

Tai amra kaaj-ke du-bhaag-e split korechi:

```
[ VPS A — "EDGE CORE" (RAM ~815 MB) ]
├── Ingest Binance (WS tick stream)
├── Ingest CoinDCX (WS tick stream)
├── Features Store (Ring buffer, float32)
├── Strategist (S1 - S4 scanners)
└── NATS Server (Port 4222)
            │
            │  (AutoSSH Encrypted Tunnel over Port 22)
            ▼
[ VPS B — "GATE NODE" (RAM ~480 MB) ]
├── News Harvester & Sentiment Lexer
├── Veto Engine (G0 - G6 Gates)
├── Telegram Bridge Bot (Aiogram 3.x)
├── Watchdog Sentinel (Process monitor)
└── SQLite Journal Database (/var/lib/edge/edge.db)
```

### "Feature Vector over the Wire" Rule:
Amra kokhono VPS A theke VPS B-te lakho lakho raw tick data pathai na!
Shudhu matro jokhon kono strategy trigger hoy, tokhon shudhu ekta **~2 KB Candidate JSON** VPS A theke VPS B-te pathano hoy.
Fole cross-server internet bandwidth near-zero thake ar duto box kokhono ek sathe OOM hoye crash khabe na.

---

## 2. NATS Message Bus & Subject Topology

NATS holo amader system-er central nervous system. Shob process NATS-er madhyome kotha bole:

| NATS Subject | Ke Publish Kore? | Ke Listen Kore? | Payload Ki Thake? |
|---|---|---|---|
| `edge.signal.candidate` | Strategist (P4) | Veto Engine (P7) | ~2 KB Candidate JSON (Entry, SL, TPs, features) |
| `edge.veto.decision` | Veto Engine (P7) | TG Bot (P8), Watchdog (P9) | Passed/Vetoed decision + audit hash |
| `edge.news.event` | Sentiment Engine (P6) | Veto Engine (P7) | Headline polarity, tier, structural impact |
| `edge.health.beat` | Shob Process | Watchdog (P9) | Process RAM usage, latency lag |
| `edge.cmd.killswitch` | Watchdog / TG Bot | Strategist, Veto | Emergency HALT / RESUME command |
| `edge.journal.ack` | TG Bot (Human /fill) | Journal DB | Real trade fill price, SL hit price |

---

## 3. Oracle Cloud Port 4222 Block & AutoSSH Tunnel (CRITICAL FIX)

### Somossya (The Problem):
NATS server cholche VPS A-te port `4222`-e.
Oracle Cloud-er internal security list ar firewall-e external port `4222` ingress block kora thake. Fole VPS B theke direct `nats://<VPS_A_IP>:4222` connect korte chaile connection drop ba timeout hoto.

### Shomadhan (The AutoSSH Solution):
Amra VPS B theke VPS A-te ekta secure background SSH Tunnel baniyechi port forwarding diye!

SSH port `22` shob shomoy open thake. AutoSSH tunnel VPS B-te bosh-e VPS A-te connect kore, ar VPS B-r local port `4222`-ke VPS A-r internal port `4222`-e forward kore dey.

```
VPS B Applications (Veto, TG, Watchdog)
  │
  ▼ connects to local
127.0.0.1:4222 (on VPS B)
  │
  ▼ forwarded via AutoSSH Tunnel (Port 22)
127.0.0.1:4222 (on VPS A - NATS Server)
```

### AutoSSH Service Configuration:
VPS B-te `/etc/systemd/system/nats-tunnel.service` file-ta cholche:
```ini
[Unit]
Description=NATS AutoSSH Port Forwarding Tunnel (VPS-B to VPS-A:4222)
After=network-online.service

[Service]
User=trader
Group=trader
EnvironmentFile=/opt/edge/.env
ExecStart=/usr/bin/autossh -M 0 -N -q -o "ServerAliveInterval 30" -o "ServerAliveCountMax 3" -o "ExitOnForwardFailure yes" -o "StrictHostKeyChecking no" -L 4222:127.0.0.1:4222 -i /opt/edge/.ssh/id_rsa trader@${VPS_A_IP}
Restart=always
RestartSec=5
```
Ei tunnel-er karone VPS B-r shob service `config/edge.yaml`-e shundor bhabe `nats://127.0.0.1:4222` connect kore kaaj korte pare! AutoSSH jodi disconnect hoy, se nijer theke auto-reconnect kore.

---

## 4. Fail-Closed Protocol (Axiom A3)

System-er golden rule: **"Any failure mode is NO_SIGNAL, never signal anyway."**
1. AutoSSH tunnel drop korle? VPS B NATS pabe na $\to$ Veto Engine kono signal pass korbe na $\to$ Shob freeze.
2. VPS A crash korle? VPS B 90 second heartbeat pabe na $\to$ Watchdog global killswitch on kore debe.
3. Database unwritable hole? Veto Engine G0 gate instant trigger hobe $\to$ Trade block.

Total capital safety is mathematically guaranteed.
