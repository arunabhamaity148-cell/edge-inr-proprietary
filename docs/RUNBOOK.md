# EDGE | INR Quant — Daily Operator Runbook & Paper-to-Live Checklist

> **Limit-Zone Retest Cards, `T+15s` Delay, Telegram Commands & 35-Day Validation**  
> *Author: Arun — The Crypto Researcher*  
> *Language: Beginner-Friendly Benglish*

---

## 1. Latency-Proof Limit-Zone Retest Card (Kivabe Trade Nite Hoy?)

Manual human trader jokhon Telegram-e signal dekhe exchange khule order bosay, tokhon **15–45 second** time lage. Jodi candle close howar sathe sathe alert ashe ar price already move kore jay, tobe market chase korle **negative EV (slippage loss)** hoy!

Ei problem solve korte Phase 2-te **duita safety mechanism** ache:

### Step A: `T+15s` Post-Close Confirmation Delay (`edge/tg/bot.py`)
1. `15m` / intraday signal (`S2–S6` or `ttl_s <= 3600`) Veto pass korle `edge-tg` sathe sathe card pathay na — **`post_close_delay_sec: 15` second wait kore**.
2. `edge-tg` (`v2.tick.>` ar `v2.mark.>` live feed diye) check kore oi 15 second-e live mid price **Stop-Loss (`SL`)** break koreche kina.
   - **Jodi SL breach hoy:** Telegram-e useless card na pathiye abort kore ebong `signal_execution_audit`-e `INVALIDATED_DELAY` log kore!
   - **Jodi SL intact thake:** Card Telegram-e pathay ebong audit table-e `SENT` record kore.

### Step B: Telegram Card-e Ki Ki Dekhben? (`edge/tg/eval_curator.py`)
Protiti card-e exact manual execution guidelines thake:
- **Post-Only Limit Zone:** Example `$90,000.00 – $90,100.00 (Mid: $90,050.00)` — ei zone-e maker/post-only limit order bosan (fee save hoy!).
- **Max Chase Ceiling (`<= 0.25 ATR15`):** Example `Max Chase Ceiling: $90,125.00` — Jodi exchange-e price er opore (LONG-e) ba niche (SHORT-e) chole jay, **KOKHONO CHASE KORBEN NA!** `/skip <sig_id>` kore din.
- **Card TTL (`300s – 900s`):** Time sesh hole setup void (`/cancel` / Tracker auto-marks `EXPIRED`).
- **`[✅ ACK / FILL]` Button:** Apnar limit order fill howar sathe sathe Telegram button-e tap korun (ba `/fill <sig_id> <price>` likhun) — ete real fill price ebong **Implementation Shortfall (`IS_bps`)** automatically DB-te log hoy.

---

## 2. Complete Telegram Command Reference (All Registered Commands)

Shob command strictly `.env`-er `TELEGRAM_ADMIN_CHAT_IDS` diye verified (unauthorized user block hoy).

### A. Read-Only & Diagnostic Commands
| Command | Example | Ki Kaj Kore (Beginner Explanation) |
| :--- | :--- | :--- |
| **`/status`** | `/status` | 9-ta systemd process alive ache kina, RAM (RSS), NATS health, equity, ar killswitch state dekhay. |
| **`/why`** *(or `/diagnose`)* | `/why` | Shob tracked pair-e last signal keno block/veto hoyechilo (ar koto age, e.g. `5m ago`) report kore. |
| **`/positions`** | `/positions` | Currently open `ACTIVE` trades, entry, live price, trailing SL, ar unrealized P&L dekhay. |
| **`/pnl`** | `/pnl` | Realized P&L summary, win rate, daily/weekly/monthly returns + 31.2% tax / 1% TDS estimate. |
| **`/vetolog`** *(or `/veto`)* | `/vetolog` | Recent vetoed candidates, trigger gate (`G01`–`G20`), ar confidence score list kore. |
| **`/calib`** | `/calib` | PAVA isotonic calibration stats (win probability buckets & Brier score) dekhay. |
| **`/help` · `/start`** | `/help` | Shob command-er categorized menu ebong authorization verify kore. |

### B. Execution, Journal & Emergency Control Commands
| Command | Example | Ki Kaj Kore |
| :--- | :--- | :--- |
| **`/fill`** | `/fill S5-LONG-BTC_USDT-173... 90040` *(or `/fill 90040` for last card)* | Manual exchange limit fill record kore: `fills` insert kore, signal `ACTIVE` kore, ebong `signal_execution_audit`-e `is_bps` compute kore. |
| **`/tp`** | `/tp <sig_id> 1 91200` | TP1/TP2 partial profit hit record kore (`0.5` / `0.3` / `0.2` fraction). |
| **`/sl`** | `/sl <sig_id> 90050` | Stop-Loss update ba SL hit record kore (e.g. TP1 por Break-Even-e shift kora). |
| **`/close`** | `/close <sig_id> 91100` | Trade manual close kore final exit P&L lock kore. |
| **`/confirm`** | `/confirm <sig_id>` | TTL expire howar aage signal acknowledge kore `JournalAck(CONFIRM)` pathay. |
| **`/skip` · `/cancel`** | `/skip <sig_id>` | Price max-chase cross korle ba trade na nile signal `CANCELLED` mark kore. |
| **`/size`** | `/size 0.5` | Risk % override adjust kore (bounded by hard risk limits). |
| **`/pause` · `/resume`** | `/pause` / `/resume` | Temporary signal dispatch pause/unpause kore. |
| **`/kill`** *(or `/liquidate`)* | `/kill` | **Emergency Master Killswitch:** SQLite `config (k='killswitch', v='1')`-te latch kore shob new trade lock kore! |

---

## 3. Daily Step-by-Step Trade Lifecycle

1. **Card Ashto (`edge-tg` T+15s passed):** Limit Zone, Max Chase Ceiling, SL, TP1/TP2, ar TTL check korun.
2. **Order Bosan:** CoinDCX / Delta India-te Post-Only Limit order din Limit Zone-er bhetore (`<= Max Chase`).
3. **Fill Record Korun:** Order fill hole Telegram-e **`✅ ACK / FILL`** button click korun (jodi midpoint-e fill hoy) othoba exact price diye `/fill <sig_id> <exact_fill_price>` likhun.
4. **Target / Stop Manage Korun:** Tracker (`edge-tracker`) auto monitor kore Telegram-e `TP1 HIT` / `SL HIT` alert pathabe. TP1 hit hole SL Break-Even-e shift korun.

---

## 4. Emergency Procedures & Exit Code `42`

### Sudden Market Crash / Bug Hole:
```text
/pause   # Temporary stop (new signals off)
/kill    # Hard fail-closed lock in SQLite config (persists across restarts!)
```
Shob normal hole check kore `/resume` pathan (evong `/status` diye confirm korun `KILLSWITCH: NORMAL`).

### Systemd Logs-e `Exit Code 42` Dekhle Ghabraben Na!
- Jodi kono service restart hoy ebong `journalctl`-e **`Exit Code 42`** lekha thake, tar mane Python `MemoryBreaker` dekheche je process RSS safe cap-er kachakachi gelo, tai DB cleanly flush kore nijei graceful exit niyeeche.
- Systemd `Restart=always` thakay **5 second-er moddhe** fresh clean memory niye automatic start hoye jay — etai OOM killer-er haat theke 1GB VPS bachanor security guard!

---

## 5. Paper → Live INR Transition Checklist (Minimum 35 Days & 150 Trades)

Phase 2 paper validation shesh kore live taka (Delta India INR / CoinDCX INR-M) deploy korar aage **ei 6-ta gate 100% GREEN** hote hobe:

| # | Validation Metric | Target Requirement | Kothay Dekhben (`SQLite / Telegram`) |
| :---: | :--- | :--- | :--- |
| **1** | **Sample Size & Duration** | **`>= 35 Days`** AND **`>= 150 Completed Paper Trades`** | `/pnl` & `SELECT count(*) FROM pnl_ledger;` |
| **2** | **Cohort A vs Cohort B Lift** | Cohort `B` (Phase 1/2 unlocked setups) expectancy positive, non-inferior or superior to Cohort `A` | `SELECT cohort, count(*), avg(r_multiple) FROM signals WHERE state IN ('TP1_HIT','TP2_HIT','SL_HIT','CLOSED') GROUP BY cohort;` |
| **3** | **Execution Slippage (`IS_bps`)** | Median Implementation Shortfall **`<= +8 bps`** (`p_fill` vs `p_signal` within Limit Zone + Max Chase) | `SELECT strategy, count(*), avg(is_bps) FROM signal_execution_audit WHERE status='FILLED' GROUP BY strategy;` |
| **4** | **Kill-Funnel Health** | Kon strategy-te kon gate beshi block korche check — zero unexpected `FAIL_CLOSED_MISSING` errors | `SELECT strategy, gate_or_stage, sum(count) FROM kill_funnel GROUP BY 1, 2 ORDER BY 3 DESC;` |
| **5** | **Drawdown & Beta Cap Safety** | Zero Weekly (`-6%`) / Monthly (`-10%`) breaches ebong Net BTC-Beta Cap working cleanly | `/vetolog` & `pnl_ledger` max drawdown check |
| **6** | **VPS Stability (1GB RAM)** | Zero OOM-kills (`dmesg -T | grep -i oom`), NATS tunnel 99.9%+ uptime, zero WAL bloat | `free -m`, `ls -lh /var/lib/edge/edge.db*`, `/status` |

> [!CAUTION]
> **Capital Safety Rule:** Upore-r 6-ta criteria 35 din + 150 trade-e proven na howa porjonto `config/edge.yaml`-e `env: "paper"` change kore live capital deploy korben na!

---
*Runbook Version: Phase 2 Production Baseline.*
