# 03_MCP_TOOLS.md — Model Context Protocol (MCP) & Market Tools (Benglish)

Ei document-e amra bujhbo **MCP (Model Context Protocol)** ki, keno amra eta use korchi, ar amader system-e `mcp-ccxt` ebong `mcp-news` kivabe kaaj kore.

---

## 1. MCP (Model Context Protocol) Ki? (Sohoj Analogy)

Mone koro tomar kache ekta computer ache. Tumi chaile mouse, keyboard, pen-drive ba external hard disk lagate paro. Kintu ei shob device computer-e laganor jonno tomar alada alada port dorkar hoy na — shob kichu ektai **Standard USB Port** diye lege jaay!

**MCP (Model Context Protocol)** holo AI ar Trading Agent-er jonno thik oi **Standard USB Port**-er moto:
- Exchange (Binance, Bybit), News sites, ba Databases-er alada alada bhasha ba API thakte pare.
- MCP oi shob kichuke ekta standard protocol-e wrap kore dey.
- Amader trading agents-ke bar bar alada alada exchange API likhte hoy na; tara shudhu MCP tool call kore!

---

## 2. Keno Order Execution-e MCP Use Kora Hoy Na? (Axiom Check)

Eti ekta khub critical institutional rule:
> **RULE:** MCP is used strictly for Market Data & News Reading. MCP is NEVER used for Order Execution.

### Keno?
1. **Latency (Goti):** MCP protocol thik data fetching-er jonno perfect, kintu order execution-e 10 millisecond-er late hole slippage bere jaay. Execution amader internal fast C++/Python engine direct exchange socket ba manual limit order diye kore.
2. **Security (Fund Suraksha):** Amader MCP client-er kache kono exchange API Secret Key ba withdrawal permission thake na. Fole keo MCP hack korleo 1 poisha-o churi korte parbe na!

---

## 3. Futures Data Tool: `mcp-ccxt` (`edge/mcp/ccxt_client.py`)

Amader A1 Feed Steward `mcp-ccxt` client use kore Binance USDT-M Futures theke real-time institutional data fetch kore.

### A. Futures Symbol Normalization
Futures market-e symbol format spot-er theke alada hoy:
- Spot format: `BTC/USDT`
- Futures Perpetual format: `BTC/USDT:USDT` (Binance USDT-Margined Perpetual)

Client automatically spot symbol-ke futures format-e normalize kore:
```python
def normalize_symbol(self, symbol: str) -> str:
    s = symbol.upper()
    if ":USDT" not in s and ("USDT" in s or "/" in s):
        base = s.replace("/USDT", "").replace("USDT", "")
        return f"{base}/USDT:USDT"
    return s
```

### B. Core Futures Data Methods
`edge/mcp/ccxt_client.py`-te 5-ti core futures method implement kora ache:

1. **`get_mark_price(symbol)`:**
   - Mark Price holo Binance-er calculated fair price ja manipulation-free.
   - Futures liquidation ar profit calculation Mark Price diye hoy.
2. **`get_funding_rate(symbol)`:**
   - 8-ghontar funding rate fetch kore.
   - Positive funding rate mane Longs pay Shorts; Negative funding rate mane Shorts pay Longs.
3. **`get_open_interest(symbol)`:**
   - Market-e koto dollar-er futures contracts open ache ta track kore.
4. **`get_futures_state(symbol)`:**
   - Ekshathe Mark Price, Index Price, Funding Rate, ar Open Interest ekta single unified `FuturesState` object-e return kore.
5. **`get_order_book(symbol, limit=20)`:**
   - Top 20 bid/ask depth fetch kore Order Book Imbalance (OBI) calculate korar jonno.

### C. Fail-Safe Timeout Protection
Exchange API kokhono network hang hoye jete pare. Tar jonno protek-ti call **5.0 second async timeout** diye ghera:
```python
async def get_funding_rate(self, symbol: str) -> Optional[float]:
    try:
        res = await asyncio.wait_for(
            self.exchange.fetch_funding_rate(norm_symbol),
            timeout=5.0  # Strict 5-second deadline!
        )
        return float(res["fundingRate"])
    except asyncio.TimeoutError:
        logger.error("mcp_ccxt_timeout", symbol=symbol)
        return None  # Fail-closed!
```
Jodi Binance 5 second-e uttor na dey, client hang hoye boshe thakbe na, instant `None` return korbe ar Veto engine trade cancel kore debe!

---

## 4. Context Tool: `mcp-news` (`edge/mcp/news_client.py`)

Amader A4 Veto Engine market-er breaking news check korar jonno `mcp-news` use kore.

### News Scraping & Analysis Pipeline:
1. **Headline Ingestion:** RSS feeds theke CoinDesk, CoinTelegraph, Decrypt theke latest headline scrape kore.
2. **Keyword Sentiment Classifier:**
   - **Severe Negative Keywords:** `hack`, `sec investigation`, `exploit`, `halt`, `insolvent`, `subpoena`, `ban`, `drain`.
   - **Bullish Keywords:** `etf approval`, `institutional adoption`, `strategic reserve`, `partnership`.
3. **Gate G03 / G11 Veto Action:**
   - Jodi kono coin-er jonno severe negative news pawa jaay (e.g. SOL-er kono bridge exploit), tokhon `mcp-news` instant Veto trigger kore:
     `VETO: Breaking adverse news detected within last 30 minutes.`

---

## 5. Summary Cheat Sheet

| Feature | Spot Mode | SNIPER v2 Futures Mode |
|---|---|---|
| **Symbol Format** | `BTC/USDT` | `BTC/USDT:USDT` |
| **Data Streams** | Ticker + OHLCV | Ticker + Mark + Index + OI + Funding + Depth |
| **API Latency Guard** | 10.0s Timeout | **5.0s Strict Async Timeout** |
| **Memory Buffer** | Unbounded list | **Ring Buffer `deque(maxlen=300)`** |
| **Failure State** | Silent exception | **Fail-Closed `VETO` Trigger** |

---
*Next: Read [docs/04_TRADING_LOGIC.md](file:///c:/Users/Arun/OneDrive/Desktop/edge-inr-proprietary/docs/04_TRADING_LOGIC.md) to master the 14 Institutional Edges & 20 Veto Gates.*
