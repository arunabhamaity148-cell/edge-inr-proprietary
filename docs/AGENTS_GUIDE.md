# EDGE/INR Multi-Agent System Guide (Benglish)

Amader trading system-e 7-ti specialized autonomous agent / process kaaj kore. Prottek-tar specific role ar strict memory budget ache. Ei file-e shob agent-er kaaj sohoj bhabe bujhano holo.

---

## Agent 1: Ingest Engine (`edge.ingest.main`)
- **Host:** VPS A (Core)
- **RAM Limit:** 130 MB
- **Ki Kaaj Kore?**
  - Binance USD-M Perps WebSocket connect kore real-time 1m/5m/15m/1h klines, depth20 order book, mark price, ar liquidation order (`!forceOrder`) capture kore.
  - CoinDCX spot WebSocket theke INR pairs (`BTCINR`, `ETHINR`, `USDTINR`) er trade stream ingest kore.
- **Special Power (Integrity Check):**
  - Order book updates-e jodi sequence gap paay (update ID break hoy), se interpolation ba guessing kore na!
  - Instantly data-ke `stale=True` mark kore dey, jar fole Veto layer kono stale data-te trade korte dey na.

---

## Agent 2: Features & Regime Engine (`edge.features.main`)
- **Host:** VPS A (Core)
- **RAM Limit:** 220 MB
- **Ki Kaaj Kore?**
  - Raw tick data-ke clean, normalized feature vector-e convert kore.
  - NumPy `Ring` buffer use kore zero-allocation rolling window calculations kore (O(1) memory efficiency).
  - Calculates: Robust MAD z-scores, EMA stack (EMA20, 50, 200), ATR, Relative Volume (RVOL), Bollinger Bandwidth, VWAP.
- **Regime Classifier:**
  - Market-ke 3-ti Trend state (`TREND_UP`, `TREND_DOWN`, `CHOP`) ar 3-ti Volatility state (`VOL_LOW`, `VOL_MED`, `VOL_HIGH`)-e divide kore.
  - S1-S4 strategies shudhu admissible regime-ei scan kore.

---

## Agent 3: Strategist (`edge.strategist.main`)
- **Host:** VPS A (Core)
- **RAM Limit:** 320 MB
- **Ki Kaaj Kore?**
  - S1 theke S4 strategies continuous scan kore.
  - Jokhon-i kono strategy entry criteria meet kore, se ekta **`Candidate`** message create kore.
  - Ei candidate-e entry price range, stop loss, take profit targets (TP1, TP2, TP3), sub-scores, ar 64-float feature vector thake.
  - Candidate create kore NATS-e `edge.signal.candidate` subject-e publish kore dey.

---

## Agent 4: News Harvester & Sentiment Lexer (`edge.news.main`)
- **Host:** VPS B (Gate)
- **RAM Limit:** 110 MB
- **Ki Kaaj Kore?**
  - Tier-1 (Official exchange announcements, regulator feeds) ar Tier-2 (CryptoPanic, CoinDesk RSS)-ke poll kore.
  - Deterministic regex lexer use kore headline analyze kore:
    - *Hack, exploit, bridge drain, depeg, insolvency, lawsuit, SEC sanction* detect kore.
  - Headline-er polarity (-1.0 theke +1.0) ar 10-minute domain velocity calculate kore `NewsEvent` toiri kore `edge.news.event` subject-e pathay.

---

## Agent 5: Veto Engine (`edge.veto.main`)
- **Host:** VPS B (Gate)
- **RAM Limit:** 90 MB
- **Ki Kaaj Kore (System-er Shobcheye Critical Agent):**
  - Strategist theke asha prottek-ti candidate-ke 7-ti short-circuit gate (G0 theke G6) diye test kore:
    - **G0 (Hard Kill):** Clock skew > 1.5s? Feed stale > 60s? Loss limit hit? $\to$ Hard VETO.
    - **G1 (Market State):** Extreme volume (RVOL > 95th)? BTC crash? Stablecoin depeg? $\to$ Hard VETO.
    - **G2 (Venue & Rail):** CoinDCX order book thin? Spread > 35 bps? Dead zone hour (23:00 - 04:00 IST)? $\to$ Hard VETO.
    - **G3-G6:** Crowded funding, bad news, portfolio limit penalty check.
  - Isotonic probability calibration check kore: Final confidence $C_{\text{final}} \ge 0.85$ hole tobei signal pass kore!
  - Passed hole `VetoDecision` publish kore Telegram bot-ke inform kore. Shob veto SQLite `veto_log`-e record kore.

---

## Agent 6: Telegram Bridge (`edge.tg.main`)
- **Host:** VPS B (Gate)
- **RAM Limit:** 90 MB
- **Ki Kaaj Kore?**
  - Veto Engine theke passed signal peye Telegram-e Markdown format + Machine JSON copy broadcast kore.
  - Human trader-er shob commands (`/status`, `/pause`, `/resume`, `/fill`, `/sl`, `/tp`, `/size`, `/calib`, `/help`) listen kore system-e apply kore.

---

## Agent 7: Watchdog Sentinel (`edge.health.main`)
- **Host:** VPS B (Gate)
- **RAM Limit:** 40 MB
- **Ki Kaaj Kore:**
  - Prottek process theke asha 90-second heartbeat monitor kore.
  - Jodi kono service (e.g. Ingest ba Strategist) 90 second-er moddhe heartbeat na dey, Watchdog dhore ney process crash koreche! Se instantly global `Kill` switch broadcast kore trading halt kore dey.
  - Local process RAM monitor kore: jodi 800 MB cross kore, clean shutdown kore restart trigger kore.
