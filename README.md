# EDGE/INR Proprietary Crypto Trading Bot — Master Guide (Benglish)

Namaskar! Ei file-ta holo amader **EDGE/INR Proprietary Multi-Agent Crypto Trading Bot** er main homepage ar master guide. 
Tumi jodi ekdom beginner hou (jemon ekjon school student notun kono topic sekhe), kono chinta nei! Ei document-e amra ekdom simple bhabe bujhbo:
1. Ei bot-ta asole ki?
2. Bot-ta ki bhabe amader taka banchiye profit kore?
3. VPS-e bot-ta kivabe start, stop, ba restart korte hoy?
4. Telegram diye kivabe bot control korte hoy?

---

## 1. Ei Bot-ta Asole Ki? (Simple Overview)

Sohoj bhashay bolte gele:
- **Market Watcher:** Amader bot-ta 24 ghonta Binance (USDT perps) ar CoinDCX (INR spot) er price, order book, ar volume monitor kore.
- **Smart Scanner:** Jokhon-i market-e kono high-probability swing ba mean-reversion setup toiri hoy, bot-ta instant scan kore signal banay.
- **20-Gate Security Guard (Veto Layer):** Kono signal pawa matroi bot trade ney na! Tar age 20-ti kothin security gate (G0 theke G6) check kore dekhe: market crash korche kina, news kharap kina, liquidity ache kina. Jodi 1-tao risk thake, signal-ta **VETO** (block) hoye jaay.
- **Human-in-the-Loop Execution (A1 Axiom):** Bot-er kache kono exchange API key ba withdrawal permission nei! Bot kokhono nijer theke direct real money order place kore na. Bot shudhu Telegram-e ekta sundor **Signal Card** pathay. Tumi CoinDCX app-e giye 1-2 minute er moddhe manually limit order place korbe.
- **Real-Time Trade Tracker:** Ekbar order fill hoye gele, bot-er Tracker agent continuously oi trade track kore. TP1 hit hole automatically Stop-Loss-ke Entry-te (Breakeven) shift kore dey, jate pore market reverse korleo 1 taka-o loss na hoy!

---

## 2. 2-Node VPS Setup (Kothay Ki Cholche?)

Memory banchate ar crash theke bachte amra bot-ke duto choto 1GB RAM Oracle VPS-e bhag korechi:

| Node | Name | Kothay Ache? | Ki Kaaj Kore? |
|---|---|---|---|
| **VPS A** | **Core Node** | `edge-core` | Binance ar CoinDCX theke live data ingest kore, technical indicators banay, ar 4-ti strategy (S1-S4) scan kore candidate toiri kore. |
| **VPS B** | **Gate Node** | `gate` | News scrape kore, 20-Gate Veto check chalay, SQLite database maintain kore, trade track kore, ar Telegram-e alert pathay. |

Duto VPS aposh-e kotha bole **NATS Message Bus** diye (port 4222). VPS B AutoSSH tunnel diye VPS A-r NATS port forward kore connect thake.

---

## 3. Bot Kivabe Start / Stop Korbe? (VPS Terminal Commands)

Duto VPS-e shob services Ubuntu `systemd` background process hishebe chole. Tumi terminal bondho kore dileo bot 24/7 cholte thakbe.

### VPS A (Core Node) Commands:
```bash
# 1. Shob Core services Start kora:
sudo systemctl start edge-ingest edge-features edge-strategist

# 2. Check kora shob thikbhabe cholche kina (Green 'active' thakbe):
sudo systemctl status edge-ingest edge-features edge-strategist

# 3. Kono dorkare Stop kora:
sudo systemctl stop edge-ingest edge-features edge-strategist

# 4. Restart kora:
sudo systemctl restart edge-ingest edge-features edge-strategist
```

### VPS B (Gate Node) Commands:
```bash
# 1. Shobar age AutoSSH tunnel start korte hobe (NATS port 4222 connect kore):
sudo systemctl start nats-tunnel

# 2. Gate services start kora:
sudo systemctl start edge-news edge-veto edge-tg edge-watchdog

# 3. Check kora sob green active ache kina:
sudo systemctl status nats-tunnel edge-news edge-veto edge-tg edge-watchdog

# 4. Stop kora:
sudo systemctl stop edge-news edge-veto edge-tg edge-watchdog nats-tunnel

# 5. Restart kora:
sudo systemctl restart nats-tunnel edge-news edge-veto edge-tg edge-watchdog
```

---

## 4. Telegram Basic Commands

Telegram Bot-e giye ei simple commands pathale bot instant uttor debe:

| Command | Ki Kaaj Kore? | Example |
|---|---|---|
| `/status` | Bot active kina, memory koto lagche, open trades ki ache sob dekha jaay. | `/status` |
| `/help` | Shob commands er reference list ashe. | `/help` |
| `/pause` | Notun signal generate kora temporary bondho kore dey (existing trades monitor kore). | `/pause` |
| `/resume` | Pause theke abar normal scanning shuru kore dey. | `/resume` |
| `/liquidate` | **EMERGENCY!** Shob trade close korte bole ar system freeze kore. | `/liquidate` |
| `/size <pct>` | Trade risk change kora (e.g. 1% theke 0.5% kora). | `/size 0.5` |
| `/fill <px>` | Tumi exchange-e order fill korle bot-ke janano. | `/fill 5198000` |
| `/sl <px>` | Stop loss hit hole acknowledge kora. | `/sl 5052000` |
| `/tp <n> <px>` | Target hit hole acknowledge kora. | `/tp 1 5447000` |
| `/cancel` | Signal cancel hole bot-ke janano. | `/cancel` |
| `/calib` | Win probability calibration table dekha. | `/calib` |
| `/vetolog` | Gate keno kono trade reject koreche tar last 10 reasons dekha. | `/vetolog` |

---

## 5. Master Documentation Index (A to Z Guide)

Amader `docs/` folder-e aro 9-ti detailed guide ache, step-by-step porar jonno:

1. [docs/01_ARCHITECTURE.md](docs/01_ARCHITECTURE.md) — VPS A, VPS B, NATS, ar 9 Agents er connection diagram.
2. [docs/02_AGENTS_GUIDE.md](docs/02_AGENTS_GUIDE.md) — A0 theke A9 obdi 9-ti Agent er complete porichiti.
3. [docs/03_MCP_TOOLS.md](docs/03_MCP_TOOLS.md) — MCP ki? `mcp-ccxt` ar `mcp-news` kivabe data ane (USB port for AI).
4. [docs/04_TRADING_LOGIC.md](docs/04_TRADING_LOGIC.md) — S1 theke S4 strategy ar G0 theke G6 Veto gates er simple explanation.
5. [docs/05_SIGNAL_FLOW.md](docs/05_SIGNAL_FLOW.md) — Live tick theke Telegram signal obdi step-by-step A to Z flow.
6. [docs/06_TRADE_TRACKING.md](docs/06_TRADE_TRACKING.md) — Tracker agent kivabe TP1, TP2, Breakeven, ar SL track kore.
7. [docs/07_MATH_AND_RISK.md](docs/07_MATH_AND_RISK.md) — Quarter-Kelly, 31.2% VDA Tax drag, ar TCR math er sohoj hisheb.
8. [docs/08_TELEGRAM_GUIDE.md](docs/08_TELEGRAM_GUIDE.md) — Telegram signal card kivabe porbe ar button use korbe.
9. [docs/09_TROUBLESHOOTING.md](docs/09_TROUBLESHOOTING.md) — Kono service bondho hole journalctl log dekhe fix korar step-by-step upaay.
