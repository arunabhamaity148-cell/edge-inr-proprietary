# EDGE/INR Proprietary Trading Bot — Beginner Guide (Benglish)

Namaskar! Eta holo **EDGE/INR Proprietary Multi-Agent Trading System** er complete guide. 
Ei doc-ta pore tumi easily bujhte parbe bot-ta ki bhabe kaaj kore, VPS-e ki bhabe start/stop korte hoy, ar Telegram diye ki bhabe manage korte hoy.

---

## 1. Ei Bot-ta Asol-e Ki? (System Overview)

- **Purpose:** Bot-ta Binance (USDT perps) ar CoinDCX (INR spot) er live data analyze kore profitable swing/reversion trade opportunities khonje.
- **100% Manual Execution (Axiom A1):** Bot kokhono nijer theke order place kore na! Bot-er kache kono exchange API keys ba withdrawal permission thake na. Bot shudhu Telegram-e ekta beautifully formatted **SIGNAL** pathabe. Tumi (human trader) oi signal dekhe CoinDCX app ba web-e 60–180 seconds er moddhe manually limit order place korbe.
- **2-Node Architecture:** System-ta 2-to choto 1GB RAM Oracle ARM VPS-e split kora ache:
  1. **VPS A (Core):** Binance & CoinDCX data ingest kore, features calculate kore, ar trading strategy scan kore candidate generate kore.
  2. **VPS B (Gate):** News scrape kore, sentiment analyze kore, 7-tier Veto Gate (G0-G6) diye check kore, ar passed signals Telegram-e pathay.

---

## 2. Bot-ta Ki Bhabe Start / Stop Korbe? (VPS Commands)

Duto VPS-e shob services `systemd` background service hishebe run kore. Terminal bondho korleo bot bondho hobe na.

### VPS A (Core Node):
```bash
# Services Start kora:
sudo systemctl start edge-ingest edge-features edge-strategist

# Services Status check kora (Sob green 'active' ache kina):
sudo systemctl status edge-ingest edge-features edge-strategist

# Services Stop kora:
sudo systemctl stop edge-ingest edge-features edge-strategist

# Restart kora:
sudo systemctl restart edge-ingest edge-features edge-strategist
```

### VPS B (Gate Node):
```bash
# Age AutoSSH tunnel start korte hobe (NATS port forward):
sudo systemctl start nats-tunnel

# Tarpor baki Gate services start kora:
sudo systemctl start edge-news edge-veto edge-tg edge-watchdog

# Status check kora:
sudo systemctl status nats-tunnel edge-news edge-veto edge-tg edge-watchdog

# Stop kora:
sudo systemctl stop edge-news edge-veto edge-tg edge-watchdog nats-tunnel
```

---

## 3. Telegram Commands Guide (Kivabe Bot Control Korbe)

Telegram Bot-e giye ei commands gulo pathale bot instantly react korbe:

| Command | Ki Kaaj Kore? | Example Usage |
|---|---|---|
| `/status` | System health, feed latency, memory usage, open trades dekhar jonno. | `/status` |
| `/help` | Shob available commands er list dekhar jonno. | `/help` |
| `/pause` | Notun signal generation temporary freeze kore dey (kintu ager stop-loss monitor kore). | `/pause` |
| `/resume` | Paused obostha theke abar normal signal scanner on kore dey. | `/resume` |
| `/liquidate` | **EMERGENCY!** Shob open order cancel korar instruction dey ar killswitch on kore bot freeze kore. | `/liquidate` |
| `/size <pct>` | Default risk % override kora (1% theke 0.5% kora). | `/size 0.5` |
| `/fill <price>` | Tumi exchange-e order fill korle bot-ke janano (journal-e record hoy). | `/fill 5198000` |
| `/sl <price>` | Stop loss hit hole bot-ke inform kora. | `/sl 5052000` |
| `/tp <n> <price>` | Target hit hole acknowledge kora (e.g. TP1 ba TP2). | `/tp 1 5447000` |
| `/cancel` | Signal void ba cancelled hole journal-e update kora. | `/cancel` |
| `/vetolog` | Gate layer keno kono signal block koreche tar last 10 reasons dekha. | `/vetolog` ba `/veto log` |
| `/calib` | Calibration statistics ar win probability calibration dekha. | `/calib` |

---

## 4. Signal Ele Tumi Ki Korbe? (Step-by-Step Action)

Jokhon Telegram-e erom signal asbe:
```
🚨 SIGNAL #2026-0147 · TTL 300s
Pair: BTC/INR (coindcx spot)
Dir: LONG
Entry zone: 5,198,000 – 5,204,000 INR
SL: 5,052,000 INR
TP1: 5,447,000 INR (50%)  TP2: 5,662,000 INR (30%)
Risk: 1.00% equity → notional ₹1,84,000
```
1. **TTL Clock:** TTL 300s mane 5 minute time ache. Relax thako, tarahuro korbe na.
2. **Open CoinDCX:** CoinDCX Spot market-e BTC/INR kholo.
3. **Place Limit Order:** Entry zone er moddhe limit order lagao (e.g. 5,200,000 INR).
4. **Order Fill Hole:** Telegram-e giye type koro: `/fill 5200000`.
5. **Set SL & TP Alerts:** CoinDCX-e Stop loss (5,052,000) ar Take profit targets set kore dao.
6. **No Chase Rule:** Price jodi +0.40% upore chole jaay, chase korbe na! Order cancel kore Telegram-e `/cancel` likhe dao.

---

## 5. Folder & Project Structure
- `edge/bus/`: NATS client wrapper (`nats_client.py`), message schemas (`schemas.py`), subjects (`subjects.py`).
- `edge/features/`: Pure NumPy technical indicators (`indicators.py`) and market regime model (`regime.py`).
- `edge/strategies/`: 4 proprietary strategies (`s1_basis.py`, `s2_sweep.py`, `s3_coil.py`, `s4_positioning.py`).
- `edge/news/`: News RSS harvester (`harvester.py`) and sentiment regex lexer (`lexer.py`).
- `edge/veto/`: G0-G6 Short-circuit Veto Gate stack (`gates.py`) and SQLite audit ledger (`ledger.py`).
- `edge/scoring/`: Probability calibration ($C_{\text{raw}} \to C_{\text{cal}} \to C_{\text{final}}$) in `calibration.py`.
- `edge/risk/`: 31.2% Indian tax drag and quarter-Kelly sizing in `sizing.py`.
- `edge/tg/`: Telegram bot command interface and markdown signal formatter (`bot.py`).
- `edge/health/`: Process heartbeat and 800MB RSS memory sentinel (`watchdog.py`).
- `deploy/`: Systemd services templates and AutoSSH tunnel configuration.
- `docs/`: In-depth Benglish architecture, trading logic, agent guides, and troubleshooting manuals.

Baki details dekhar jonno `docs/` folder er file gulo check koro!
