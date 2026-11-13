# Document 08: Telegram Interface & Operator Guide (Benglish)

Ei document-e amra bujhbo Telegram-e signal ashle ki bhabe dekhte hoy, kon button-e ki kaaj kore, ar commands kivabe use korte hoy.

---

## 1. Telegram Signal Card Kivabe Porbe? (Deconstruct Example)

Telegram-e jokhon signal ashe, seta dekhte erom hoy:

```
🚀 FIRE FULL SIZE · #2026-0147 · TTL: 300s
━━━━━━━━━━━━━━━━━━━━━
• Instrument: BTC/INR (COINDCX)
• Setup: S2-SWEEP (v3.1) · 🟢 LONG
• Entry Zone: ₹5,198,000 - ₹5,204,000 (Limit IOC)
• Stop Loss: ₹5,052,000 (-2.85% · Risk Protected)
• TP1 (50%): ₹5,447,000 (+4.73% · Move SL to BE)
• TP2 (30%): ₹5,662,000 (+8.86% · Trail to TP1)
• TP3 (20%): Trail 1H EMA20
• Risk Sizing: 1.00% equity (₹1,75,000 notional)
• Confidence: 0.88 (Calibrated Isotonic)
  [Setup 0.90 | Align 0.85 | Regime 0.88 | Rail 0.92]
• Invalidation: 15m close below 5,052,000
• Rationale: Liquidity sweep of Asian low with 15m displacement FVG retest.
━━━━━━━━━━━━━━━━━━━━━
[⚡ Confirm Fill]   [🚫 Cancel]
[❌ Emergency Close] [📊 Status]
```

### Ekta Ekta Line-er Ortho:
1. `FIRE FULL SIZE`: Veto score $\ge 0.85$, mane full 1% risk size approved!
2. `TTL: 300s`: Time-to-Live 300 seconds (5 minute). 5 minute-er moddhe entry na pele trade void!
3. `Entry Zone: ₹5,198,000 - ₹5,204,000`: Ei range-er moddhe Limit order dite hobe.
4. `Stop Loss: ₹5,052,000`: Hard stop loss.
5. `TP1 (50%): Move SL to BE`: Target 1 hit hole 50% book korbe ar Stop Loss entry price-e tene debe.
6. `No Chase Rule`: Price jodi already +0.40% upore chole jaay, **KOKHONO CHASE KORBE NA!**

---

## 2. Interactive Buttons Ki Bhabe Kaaj Kore?

Message-er niche 4-ti interactive buttons thake:

| Button | Ki Kaaj Kore? | Kokhono Click Korbe? |
|---|---|---|
| `⚡ Confirm Fill` | Tumi exchange-e order place kore fill peye gele ei button tap korbe. Bot-er Tracker agent instant oi trade-ke `ACTIVE` hishebe live track kora shuru korbe. | Order fill houar sathe sathe. |
| `🚫 Cancel` | Jodi 5 minute-e order fill na hoy ba price chase kore palie jaay, cancel tap koro. | Order void hole. |
| `❌ Emergency Close` | Jodi dekho exchange-e kono issue ba tumi manually position theke berote chao, eta tap korle bot position flat mark kore. | Emergency situation-e. |
| `📊 Status` | Instant system health, memory, ar active trade count dekhar jonno. | Jokhon icche. |

---

## 3. Telegram Text Commands Full Reference

Telegram bot-e tumi direct message type koreo control korte paro:

### `/status`
- Bot active kina, memory usage koto MB, default risk koto, ar active trades ki ache dekha jaay.

### `/pause`
- Notun signal scanner temporary freeze kore dey. Existing trades monitor kora cholte thake. Market-e high volatility thakle ba tumi baje mood-e thakle `/pause` use koro.

### `/resume`
- Pause theke normal signal generation re-enable kore dey.

### `/size <pct>`
- Risk percentage temporary override kora.
- Example: `/size 0.5` mane 0.5% risk nebe. (Hard cap 2.0%).

### `/fill <price>`
- Button chara manual price fill record kora.
- Example: `/fill 5200000`

### `/sl <price>`
- Stop loss hit hole record kora.
- Example: `/sl 5052000`

### `/tp <target> <price>`
- Target hit hole acknowledge kora.
- Example: `/tp 1 5447000`

### `/liquidate`
- **PANIC BUTTON!** System killswitch broadcast kore ar shob trade close korte instruction dey.

### `/vetolog`
- Last 10-ti candidate signal keno veto hoyechilo tar audit hash shobha dekha jaay.

### `/calib`
- Machine learning win-probability isotonic calibration table dekha jaay.
