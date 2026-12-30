# EDGE | INR Quant — শুরুর মানচিত্র

এই ফোল্ডারটা নতুন মানুষের জন্য। Trading আর Linux দুটোই নতুন হলে এখান থেকে শুরু কর।

এই সিস্টেম নিজে trade করে না। Binance থেকে দাম আসে, scanner setup খোঁজে, veto খারাপ setup কাটে, Telegram-এ card আসে। তুই CoinDCX Futures বা Delta Exchange India-তে হাতে order দিস। Auto-order নেই।

বাংলা লেখা ঠিকমতো দেখাবে কিনা, সেটা তোর ফোন বা ব্রাউজারের font-এর ওপর নির্ভর করে।

## কোন ফাইল কখন খুলবি

| File | কখন পড়বি |
|---|---|
| [ARCHITECTURE.md](ARCHITECTURE.md) | দুই VPS কীভাবে কথা বলে, সেটা বুঝতে |
| [STRATEGIES_AND_EDGES.md](STRATEGIES_AND_EDGES.md) | কোন scanner কখন candidate বানায়। S7 চালু, S8–S10 flag বন্ধ |
| [VETOS_AND_NEWS.md](VETOS_AND_NEWS.md) | কেন card আটকে গেল, news কী করছে |
| [RUNBOOK_DEPLOY.md](RUNBOOK_DEPLOY.md) | pull, restart, permission, rollback |
| [INDIA_TAX_AND_MATH.md](INDIA_TAX_AND_MATH.md) | paper R, fee, GST, FX, tax |

## প্রথম দিনের checklist

1. Telegram-এ `/status` পাঠা। `17 Hard Gates Armed` আর heartbeat দেখ।
2. `/why` পাঠা। কোন pair কেন চুপ, সেটা পড়।
3. Card এলে entry zone, SL, TP, TTL দেখ। `SKIP THIS TRADE` থাকলে সেই card ধরিস না।
4. `/positions` আর `/pnl` paper হিসাব। তোর exchange fill আলাদা।
5. Service user আন্দাজ করিস না। `systemctl show -p User <unit>` চালা।

## Glossary

| শব্দ | মানে |
|---|---|
| Signal-only | কোড order পাঠায় না। তুই হাতে trade করিস। |
| Candidate | Scanner-এর প্রস্তাব। Veto পাস না করলে card হয় না। |
| Veto | Risk filter। খারাপ বা অসম্পূর্ণ data হলে কাটে। |
| Paper track | Card price-এ কাল্পনিক হিসাব। Real fill না। |
| Entry zone | Card-এর `entry_lo` থেকে `entry_hi`। |
| TTL | Card কতক্ষণ বাঁচে। শেষ হলে paper fill হয় না। |
| SL / TP | Stop-loss / take-profit। একই bar-এ দুটো ছুঁলে SL আগে। |
| R | Risk unit। SL পর্যন্ত দূরত্বকে 1R ধরা হয়। |
| Fail-closed | Data না থাকলে trade বন্ধ। চুপচাপ চালিয়ে যায় না। |
| JetStream | NATS-এর disk store। Restart-এর পর killswitch ফিরিয়ে আনতে লাগে। |
| Heartbeat | প্রতিটা process বেঁচে আছে কিনা, তার খবর। |
| `UNVERIFIED_LIVE` | Repo-র assumption। Live statement থেকে মেলানো হয়নি। |

## যা এই repo-তে নেই

- Exchange trading API
- Auto order
- `shadow_outcomes.db`। Shadow path PR #4-এ উঠে গেছে। Code-এ আর নেই।
- S4 scanner। `edge/strategies/s4_positioning.py` নেই।

কমান্ড, path, আর identifier ইংরেজিতেই রাখা আছে। সেগুলো বদলাস না।
