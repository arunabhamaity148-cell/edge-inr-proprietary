# EDGE | INR Quant — Beginner Master Guide (Benglish)

> **Signal-Only Quantitative Crypto Derivatives Research & Alert Platform**  
> *Author & System Architect: **Arun — The Crypto Researcher***  
> *Market Data: Binance Futures (USDT-M WebSocket) · Manual Execution: Delta Exchange India INR / CoinDCX INR-M*  
> *Current Production Baseline: **Phase 2** (`15 Pairs · Core-Anchored Soft-Confluence · S1–S6 · Cluster & BTC-Beta Caps · Limit-Zone Cards`)*

---

## 1. Ei System-ta Ki ebong Keno `SIGNAL_ONLY`?

**EDGE | INR Quant** ekta automated quantitative market scanner ebong risk-filtering engine. Sohoj bhashay bolle: ei software-ta 24 ghonta crypto market (15-ta pair) scan kore, math diye high-probability trade setup khuje bar kore, 20-ta safety check (Veto Gates) pass korle apnar Telegram-e ekta clean **Signal Card** pathay — kintu **nijer theke kono din order place kore na.**

### Keno Strictly `SIGNAL_ONLY` (No Auto-Trading)?
1. **Non-Custodial Security (Zero Private Key Risk):**  
   Amader server-e kono exchange API secret key ba trading permission store kora hoy na. Code-er moddhe `LiveExecutionEngine.execute_order` strictly `NotImplementedError` throw kore. Tai server hack holeo apnar taka churi howar chance zero.
2. **Indian VDA Tax Reality (31.2% Tax + 1% TDS):**  
   India-te Crypto/VDA trade korle per profitable trade-e **30% flat tax + 4% cess = 31.2% tax** lagte pare ebong **loss offset allow kore na** (spot/unregulated rails-e) ar **1% TDS** deduct hoy. Tai Delta Exchange India (INR settled futures/options) ba CoinDCX INR-M-e choto choto noise scalp korle fee + slippage + tax-ei account shesh hoye jabe.
   - Tai amader goal holo **kom kintu high-conviction, cost-cleared signals** — jekhane trader 15–45 second time niye manually **Post-Only Limit Order** bosate pare.

---

## 2. Dual-VPS Architecture (1GB RAM Each)

Oracle Cloud-er duto sosta **1 GB RAM VPS** (`amd-micro-1` ebong `amd-micro-2`) mile puro system-ta chalay. Duto server-er moddhe public internet diye NATS port khola thake na — ekta encrypted **AutoSSH loopback tunnel (`127.0.0.1:4222`)** diye tara kotha bole.

```
                         [ EXTERNAL MARKET DATA ]
                Binance USDT-M WS (15 Pairs) · CoinDCX Feeds
                                     │
         ┌───────────────────────────┴───────────────────────────┐
         ▼                                                       ▼
┌─────────────────────────────────────┐  AutoSSH Tunnel  ┌─────────────────────────────────────┐
│   VPS-A (amd-micro-1): CORE ALPHA   │   (Encrypted     │   VPS-B (amd-micro-2): RISK & GATE  │
│   RAM Budget: 1024 MB               │  127.0.0.1:4222) │   RAM Budget: 1024 MB               │
├─────────────────────────────────────┤                  ├─────────────────────────────────────┤
│ • edge-nats (NATS 2.10 JetStream)   │◄════════════════►│ • nats-tunnel (AutoSSH forwarder)   │
│ • edge-ingest (depth500ms + !markArr│                  │ • edge-news (RSS macro/news guard)  │
│ • edge-features (O(1) Ring Buffers) │                  │ • edge-veto (G01-G20 + Beta/Cluster)│
│ • edge-strategist (S1-S6 Scanners)  │                  │ • edge-tracker (Sole SQLite Writer) │
│                                     │                  │ • edge-tg (Telegram Bot + T+15s)    │
│                                     │                  │ • edge-watchdog (SRE + Killswitch)  │
└─────────────────────────────────────┘                  └─────────────────────────────────────┘
                                                                         │
                                                                         ▼
                                                       [ AUTHORIZED TELEGRAM CHANNEL ]
                                                  (Limit-Zone Retest Card -> [ACK / FILL])
```

### Protiti Node-e Ki Hoy? (Simple Example)
- **VPS-A (Brain / Scanner):** Protiti second-e hajar hajar price tick ebong orderbook update pore, candle close hole indicator calculate kore ebong `S1–S6` strategy diye raw **Candidate** banay.
- **VPS-B (Bodyguard / Judge + Secretary):** VPS-A theke asha candidate-ke 20-ta risk rule (`edge-veto`) ebong bad news (`edge-news`) diye check kore. Pass korle `edge-tg` T+15s wait kore verified **Limit-Zone Card** apnar Telegram-e pathay ebong SQLite WAL database (`/var/lib/edge/edge.db`)-e shob hisheb rakhe.

---

## 3. At-a-Glance: Phase 2 Live System Snapshot

| Component | Live Production Value (`config/edge.yaml`) | Beginner Explanation |
| :--- | :--- | :--- |
| **Universe** | **15 Pairs** (`BTC, ETH, SOL, XRP, DOGE, LINK, ADA, XAU, BNB, UNI, AAVE, LTC, BCH, AVAX, NEAR`) | Major crypto + Tokenized Gold (`XAUUSDT`). Weak/unlock-heavy tokens (`ARB, OP, SUI, TRX`) excluded. |
| **Strategies** | **`S1`–`S6`** (Core-Anchored Soft-Confluence) | `S1` (1h Basis), `S2` (15m Sweep), `S3` (15m Coil), `S4` (15m Posn Fade), `S5` (15m VWAP Fade), `S6` (15m ORB-Retest). |
| **Expected Move Gate** | **Hybrid Cost-Floored ATR Hurdle** (`k_15m=1.8`, `k_1h=1.2`, floors `65–120 bps`) | Dynamic target requirement — quiet market-e reality-check floor rakhe, high-vol-e boro target chay. |
| **Confidence Tiers** | **T1 ≥ `0.78`** (`1.00x`) · **T2 `0.70–0.78`** (`0.65x`) · **Watchlist `0.65–0.70`** | Strong setup full risk pay, medium setup 65% risk pay, weak setup signal emit hoy na. |
| **Base Risk & Limits** | `0.50%` base risk (`max 2.0%`), Weekly `-6%` / Monthly `-10%` / Daily `-3%` halt | Choto risk-e beshi setup test hoy, boro drawdown theke account safe thake. |
| **Portfolio Caps** | Max `5` open total · `2`/cluster · `1` same-dir in `C2` · `3` same-dir crypto · Net BTC-Beta `<= 2.5x` | Ekshathe shob eki dike pump/dump risk na nite automatic exposure cap. |
| **Execution Card** | **`T+15s` Delay** + Post-Only Limit Zone + Max Chase `<= 0.25 ATR15` + `[ACK / FILL]` | Candle close-er 15s por SL intact thakle card pathay; live slippage `signal_execution_audit`-e save hoy. |

---

## 4. Daily Operations & Telegram Cheat Sheet

### A. Key Telegram Commands (Shob Command Authenticated via `TELEGRAM_ADMIN_CHAT_IDS`)

| Category | Command | Example / Ki Kaj Kore |
| :--- | :--- | :--- |
| **Health & Logs** | `/status` | 9-ti systemd service alive ache kina, memory (RSS), NATS tunnel ebong killswitch state dekhay. |
| **Why No Signal?** | `/why` (or `/diagnose`) | Protiti pair-e last candidate keno reject hoyechilo (`[HARD_VETO]` / `[LOW_SCORE_REJECT]`) ebong koto age (`5m ago`) seta dekhay. |
| **Positions & PnL** | `/positions` · `/pnl` | Active trades, unrealized/realized P&L, Win Rate ebong 31.2% tax / 1% TDS breakdown dekhay. |
| **Veto & Calib** | `/vetolog` · `/calib` | Recent veto logs ebong PAVA probability calibration Brier score dekhay. |
| **Manual Fill** | `[ACK / FILL]` button or `/fill` | `/fill <sig_id> <price>` — Delta/CoinDCX-e limit order fill hole eta tap/type korle trade `ACTIVE` hoy ebong `is_bps` (slippage) track hoy. |
| **Trade Exit** | `/tp` · `/sl` · `/close` | Example: `/sl <sig_id> 68500` ba `/tp <sig_id> 1 71000` ba `/close <sig_id> 70900`. |
| **Skip / Cancel** | `/skip` · `/cancel` · `/confirm` | Signal miss korle `/skip <sig_id>`, trade na nile `/cancel <sig_id>`. |
| **Risk / Emergency** | `/size` · `/pause` · `/resume` · `/kill` | `/pause` temporary signal bondho kore; `/kill` (ba `/liquidate`) DB-te fail-closed emergency lock bosay. |

---

### B. Safe VPS Deploy Commands (Git Repo vs `/opt/edge`)

> [!IMPORTANT]
> Server-e **git repo** (`~/edge-inr-proprietary` ba `/root/edge-repo`) ar **live production folder** (`/opt/edge`) alada. Systemd services shobshomoy `/opt/edge` theke `trader` user hoye chole. Tai `git pull` korar por oboshshoi `/opt/edge`-e sync korte hobe!

**VPS-A (`amd-micro-1`) Deploy & Restart:**
```bash
cd /root/edge-repo && git pull --ff-only origin main
sudo cp -a /root/edge-repo/config /root/edge-repo/edge /root/edge-repo/deploy /opt/edge/
sudo chown -R trader:trader /opt/edge
sudo systemctl restart edge-nats edge-ingest edge-features edge-strategist
journalctl -u edge-strategist -n 50 --no-pager
```

**VPS-B (`amd-micro-2`) Deploy & Restart:**
```bash
cd /root/edge-repo && git pull --ff-only origin main
sudo cp -a /root/edge-repo/config /root/edge-repo/edge /root/edge-repo/deploy /opt/edge/
sudo chown -R trader:trader /opt/edge
sudo systemctl restart nats-tunnel edge-news edge-veto edge-tracker edge-tg edge-watchdog
journalctl -u edge-tg -n 50 --no-pager
```
*(Full repository mirror korte `sudo rsync -av --exclude='.git' --exclude='tests' --exclude='__pycache__' /root/edge-repo/ /opt/edge/` use kora jay — details [VPS_DEPLOY_GUIDE.md](docs/VPS_DEPLOY_GUIDE.md)-te ache.)*

**Live Logs Dekhar Quick Commands:**
```bash
journalctl -u edge-ingest -f -o cat      # Binance 15-pair ticks & !markPrice@arr@1s
journalctl -u edge-strategist -f -o cat  # S1-S6 signals & confluence scores
journalctl -u edge-veto -f -o cat        # G01-G20 vetoes & cluster/beta checks
journalctl -u edge-tg -f -o cat          # T+15s delay & Telegram card dispatch
```

---

## 5. Documentation Index (`docs/`)

Protiti topic-er detailed beginner-friendly Benglish guide ekhane dewa holo:

1. **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)** — Dual-VPS architecture, 1GB RAM engineering (`depth20@500ms`, `!markPrice@arr@1s`, `__slots__`, SQLite WAL PRAGMAs `cache_size=-16000` & `mmap_size=0`), NATS subjects, ar 9-ta systemd services + `nats-tunnel`.
2. **[docs/STRATEGY_AND_GATES.md](docs/STRATEGY_AND_GATES.md)** — 15-pair universe + `XAUUSDT` (why `ARB/OP/SUI/TRX` excluded), 6 clusters + BTC-Beta Cap math, `S1–S6` strategies, Core-Anchored Soft-Confluence, Hybrid ATR Hurdle, ebong Hard vs Soft Veto Gates (`G01–G20`).
3. **[docs/BLUEPRINT.md](docs/BLUEPRINT.md)** — System axioms (`A1–A8`), Indian 31.2% VDA tax + 1% TDS math, position sizing formulas, PAVA calibration, ebong Sole-Writer SQLite discipline.
4. **[docs/RUNBOOK.md](docs/RUNBOOK.md)** — Beginner-friendly Limit-Zone Retest Telegram Card walkthrough, `T+15s` protection, shob Telegram commands, emergency `/kill` procedure, ebong **35-Day / 150-Trade Paper → Live INR Validation Checklist**.
5. **[docs/DATA_DICTIONARY.md](docs/DATA_DICTIONARY.md)** — SQLite tables (`signals`, `fills`, `veto_log`, `config (k, v)`, `kill_funnel`, `signal_execution_audit` with `IS_bps`, `pnl_ledger`, `calib`) ebong `msgspec` NATS structs.
6. **[docs/VPS_DEPLOY_GUIDE.md](docs/VPS_DEPLOY_GUIDE.md)** — Fresh Ubuntu 22.04/24.04 VPS provisioning, Chrony NTP, AutoSSH tunnel, safe `git pull` + sync + restart workflow, hot DB backup, ar one-command rollback.

---
*© 2026 Arun — The Crypto Researcher. Strictly `SIGNAL_ONLY` Non-Custodial Quant System.*
