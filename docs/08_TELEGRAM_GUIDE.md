# 08_TELEGRAM_GUIDE.md — Telegram Controls & Signal Operations (Benglish)

Ei document-e amra bujhbo kivabe tomar smartphone ba computer-er **Telegram App** diye 24 ghonta bot-ke control korbe, Signal Card kivabe porbe, ar emergency situations-e kivabe handle korbe.

---

## 1. Anatomy of a SNIPER v2 Signal Card (Decode Kora)

Jokhon-i amader 9-Agent Cognitive Plane ekta high-probability trade detect kore ebong 20-Gate Veto check pass hoy, Telegram-e erokom ekta structured **Signal Card** ashe:

```
🚨 SNIPER v2 FUTURES SIGNAL DETECTED 🚨
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Symbol:    BTC/USDT:USDT (Binance Futures)
Direction: 🟢 LONG (Buy Low, Sell High)
Tier:      T2 (Normal Conviction | 1.0x Base)
Leverage:  1.5x (Safe Institutional Cap)

🎯 Entry Price: $95,000.00 (Limit Buy Zone)
🛑 Stop Loss:   $94,200.00 (-0.84% Risk)
🏁 Target 1:    $96,000.00 (+1.05% Gain) [50% Exit + Move SL to BE]
🏁 Target 2:    $97,500.00 (+2.63% Gain) [Runner 50% Exit]

📊 Quantitative Edges Triggered:
• [I1] Funding Rate Fade (8h FR: -0.038% | Shorts bleeding)
• [I5] Order Book Imbalance (OBI: +0.48 | Deep Bid wall)
• [I2] Short Covering Regime (OI dropping as price expands)

💰 Math Verification:
• Expected Value (EV_net): +24.6 bps (Hurdle >= 1.5 bps PASS)
• Carry Cost: -2.8 bps (Shorts pay Longs | Favorable Carry)
• Soft Degraders Active: None (100% Size Approved)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
⚠️ Action Required:
Place LIMIT BUY at $95,000.00 in Binance / CoinDCX app.
```

### Signal Card-er Protiti Line-er Mane:
1. **Direction (`LONG` ba `SHORT`):**
   - `🟢 LONG`: Price barle labh. Exchange app-e Limit Buy korte hobe.
   - `🔴 SHORT`: Price porle labh. Exchange app-e Limit Sell korte hobe.
2. **Tier & Leverage:**
   - T2 mane strong trade, 1.5x leverage recommended ($L_{eff} \le 3.0$).
3. **Target 1 (TP1) & Target 2 (TP2):**
   - TP1 hit hole automatically 50% profit book hoye jabe ar Stop-Loss entry-te chole ashbe.
   - TP2 holo full take-profit level.

---

## 2. Interactive Telegram Commands Reference

Telegram chat-e bot-ke pathanor jonno available commands:

### A. Health & Diagnostics:
- **`/status`**:
  - Duto VPS-er live status dekhiye dey:
    ```
    🖥️ SYSTEM HEALTH REPORT
    • VPS A (Core): RAM 142MB / 1000MB | GC Pauses: 0.12ms | Ticks: 420/s
    • VPS B (Gate): RAM 186MB / 1000MB | Heartbeats: ALL OK (9/9)
    • NATS Tunnel: Connected (Latency: 1.4ms)
    • Veto Engine: ACTIVE (20 Hard Gates Armed)
    • Status: 🟢 OPERATIONAL
    ```

### B. Portfolio & Open Positions:
- **`/positions`**:
  - Current open trades ar profit/loss dekhar jonno:
    ```
    📈 ACTIVE POSITIONS (1)
    [#TR-501] BTC/USDT:USDT (LONG 1.5x)
    • Entry: $95,000.00 | Current: $95,640.00
    • Unrealized PnL: +$96.00 (+0.67%)
    • Distance to TP1: +$360.00 | Distance to SL: +$1,440.00
    • State: FILLED (Monitoring for TP1)
    ```

### C. Performance Ledger:
- **`/perf`**:
  - Bot-er overall trading performance summary:
    ```
    📊 LIFETIME PERFORMANCE STATS
    • Total Trades: 84
    • Win Rate: 69.0% (58 Wins / 26 Losses)
    • Realized PnL: +$1,840.20
    • Profit Factor: 2.14
    • Max Drawdown: 1.8%
    ```

### D. Manual Trade Controls:
- **`/fill <ID> <price>`**:
  - Tumi jokhon exchange app-e limit order fill peye gele, bot-ke jananor jonno:
    `/fill TR-501 95000`
    $\implies$ Bot instant Tracker activate kore debe!
- **`/close <ID>`**:
  - Kono trade emergency market close korle bot-ke update kora:
    `/close TR-501`

### E. The Emergency Killswitch:
- **`/kill`**:
  - **PANIC BUTTON!**
  - Jodi kono boro global shock ashe ba tumi sob kichu freeze korte chao:
    - Shob pending orders instant cancel hoye jaay.
    - Shob active trading signals instant VETO hoye jaay.
    - System read-only lock state-e chole jaay.
- **`/resume`**:
  - Human review sheshe system-ke punoray shabhabik korte `/resume` type korte hoy.

---

## 3. Human Execution Best Practices (Exchange App Rules)

Jodi tumi manual / hybrid mode-e trading koro, ei 3-ti niyom kokhono bhulbe na:
1. **Always Use Limit Orders (Never Market Order):**
   - Market order dile exchange bhari taker fee kate ar slippage-e labh kome jaay. Bot-er Signal Card-e bola exact Entry Price-e Limit Order place korbe.
2. **Always Use Reduce-Only on Targets:**
   - TP1, TP2, ar SL order laganor somoy exchange app-e **"Reduce-Only"** checkbox-e tick dibe. Fole kono obosthatei unintended position open hobe na.
3. **Strictly Obey the Leverage Cap:**
   - Bot jodi 1.5x ba 2.0x bole, kokhono লোভ kore 10x ba 20x set korbe na. Capital banchiye rakha-i top 1% trader-der asol rohosyo!

---
*Next: Read [docs/09_TROUBLESHOOTING.md](file:///c:/Users/Arun/OneDrive/Desktop/edge-inr-proprietary/docs/09_TROUBLESHOOTING.md) to learn operations runbook and debugging.*
