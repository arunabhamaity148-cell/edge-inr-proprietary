# Document 03: Model Context Protocol (MCP) Tools (Benglish)

Ei document-e amra bujhbo **MCP (Model Context Protocol)** ki, keno eta AI trading-e eto revolutionary, ar amader bot-e `mcp-ccxt` ebong `mcp-news` kivabe kaaj kore.

---

## 1. MCP Ki? (Sohoj Bhashay USB Port for AI!)

Mone koro tomar kache ekta computer ache. Tumi mouse, keyboard, pendrive, ba webcam lagate chao. Tumi ki computer khule motherboard-e taar jholai koro?
**Kokhono na!** Tumi shudhu ekta **USB Port**-e plug kore dao, ar shob instantly kaaj korte shuru kore!

**MCP (Model Context Protocol) holo AI Agent-der jonno oi USB Port-er moto!**
- Age ki hoto: Prottek AI script-er moddhe hazar hazar line exchange API, scraping code, ar custom library likhte hoto. Kono ekta API change hole pura bot venge jeto!
- MCP ashate ki holo: AI Agent shudhu ekta standard protocol (MCP Server) er sathe kotha bole. Exchange theke data anar dorkar? `mcp-ccxt` call koro. News janar dorkar? `mcp-news` call koro.
- Shob data ekta standard format-e clean bhabe agent-er kache chole ashe!

---

## 2. The Golden Rule: Data Fetching YES, Order Execution NO!

Amader architecture-e ekta khub strict security principle ache:

> [!IMPORTANT]
> **MCP-ke shudhu READ-ONLY market data anar jonno use kora hoy (`fetch_ticker`, `fetch_order_book`, `fetch_news`).**
> **MCP-r haate kokhono Order Execution ba Private Key dewa hoy na!**

Keno amra MCP diye order execute kori na?
1. **Zero Latency:** MCP JSON-RPC protocol ektu extra network overhead add kore. Market order ba limit entry-te microsecond timing lage, tai execution amader internal `edge/execution/engine.py` direct handle kore.
2. **Absolute Security:** Kono external MCP tool compromise holeo tomar wallet theke 1 taka-o churi hote pare na! Private key kokhono MCP server-e thake na.

---

## 3. Tool 1: `mcp-ccxt` (Market Data Bridge)

- **File:** `edge/mcp/ccxt_client.py`
- **Agent Owner:** Agent A1 (Feed Steward)
- **Kaaj:** International exchange (Binance) ar Domestic exchange (CoinDCX) theke ultra-fast market snapshot pull kora.

### Main Functions:
1. `get_ticker(symbol, venue)`:
   - Current price, best bid (highest buyer), best ask (lowest seller), 24h volume ane.
   - **Timeout Guard:** Prottek call strictly `5.0` seconds timeout diye wrap kora. Exchange jodi 5s hang kore, instant timeout throw hoy ar data-ke `stale: True` mark kora hoy.
2. `get_order_book(symbol, venue, limit=20)`:
   - Order book-er top 20 bid ar ask depth pull kore.
   - Imbalance calculate kore: $(Bid - Ask) / (Bid + Ask)$. Buyers beshi na sellers beshi ta instant dhore fele.
3. `get_l3_snapshot(symbol, venue)`:
   - Total bid notional ar ask notional evaluate kore dekhe je 0.5% price range-e koto Lakh INR-er liquidity ache.

---

## 4. Tool 2: `mcp-news` (Macro Context Bridge)

- **File:** `edge/mcp/news_client.py`
- **Agent Owner:** Agent A6 (Context Analyst)
- **Kaaj:** Global macroeconomic calendar, institutional flow proxy, ar breaking news filter kora.

### Main Functions:
1. `is_macro_blackout_active(current_ts)`:
   - High-impact events track kore:
     - US Federal Reserve FOMC Interest Rate Decision
     - US Core CPI (Inflation Print)
     - RBI MPC Repo Rate Announcement
   - Jodi dekhe je news release hote 20 minute baki ba release houar 20 minute hoyeche, tobe instant bolbe: `Macro blackout active: TRUE`! System kono notun trade nebe na.
2. `get_fii_dii_flow_sentiment()`:
   - Institutional equity & crypto-corridor liquidity flow check kore. Foreign Institutional Investors (FII) net buying korche na selling korche tar score dey.
3. `classify_headline(headline, source)`:
   - Breaking news headline scan kore deterministic regex diye 4-ti category-te divide kore:
     - `structural_adverse` (Hack, Exploit, Insolvency, Exchange freeze) $\to$ **INSTANT VETO!**
     - `structural_favorable` (ETF Approval, Sovereign reserve purchase)
     - `directional` (Analyst upgrade/downgrade)
     - `noise` (Twitter gossip, memes) $\to$ Ignored.

---

## 5. Fail-Forward Protocol (Tool Crash Hole Ki Hoy?)

Mone koro internet disconnect hoye gelo ba CoinDCX/Binance API temporarily down hoye gelo. Bot ki crash kore bondho hoye jabe?
**NO!**
Amader MCP client-e **Fail-Forward Protocol** ache:
1. External exchange call fail korle, MCP client internal cache theke safe baseline quote return kore.
2. Kintu sathe sathe `stale: True` flag on kore dey.
3. Veto Gate G0 sei `stale: True` flag dekhe sathe sathe oi specific candidate-ke VETO kore block kore dey.
4. System kokhono crash kore na, safe fail-closed obosthay wait kore!
