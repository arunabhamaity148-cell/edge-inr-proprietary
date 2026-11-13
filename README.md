# 🎯 স্নাইপার ভি২ (SNIPER v2) — প্রাতিষ্ঠানিক ক্রিপ্টো ট্রেডিং ইন্টেলিজেন্স সিস্টেম

স্বাগতম **SNIPER v2**-এর সম্পূর্ণ বাংলা নির্দেশিকায়। এটি একটি উচ্চক্ষমতাসম্পন্ন প্রাতিষ্ঠানিক অ্যালগরিদমিক ট্রেডিং ইন্টেলিজেন্স প্ল্যাটফর্ম। ভারতীয় ক্রিপ্টো বাজার (CoinDCX) এবং আন্তর্জাতিক ফিউচার বাজার (Binance)-এর মধ্যে মূল্যের অসামঞ্জস্য (Dislocation) ও মাইক্রোস্ট্রাকচার সুযোগ খুঁজে বের করে লাভজনক ট্রেডিং সংকেত পাঠানোই এই সিস্টেমের প্রধান কাজ।

---

## 💡 সহজ ভাষায় এই বটটি কী এবং কেন তৈরি?

একটি সাধারণ উদাহরণ দিয়ে বোঝা যাক:
> ধরুন আপনি বাজারে আলু কিনতে গেছেন। বাজারে দুটি দোকান আছে। দোকান 'A' (Binance)-তে আলুর পাইকারি দাম ১০০ টাকা কেজি। কিন্তু দোকান 'B' (CoinDCX)-তে কিছু ক্রেতার তাড়াহুড়োয় আলুর দাম হঠাৎ বেড়ে ১০৫ টাকা হয়ে গেল। এই যে ৫ টাকার পার্থক্য তৈরি হলো, তাকে বলা হয় **Basis Spread**। কিছুক্ষণ পর এই দাম আবার স্বাভাবিক হয়ে যাবে। ঠিক এই সময়ে দ্রুত সিদ্ধান্ত নিয়ে লাভ করাই আমাদের অ্যালগরিদমের কাজ।

আমাদের এই সিস্টেম কোনো অন্ধ অনুমান বা জুয়া খেলে না। এটি সম্পূর্ণ গণিত, পরিসংখ্যান এবং কঠোর ঝুঁকি ব্যবস্থাপনার ওপর দাঁড়িয়ে কাজ করে।

---

## 🏛️ সিস্টেমের মূল নীতি: Axiom A1 (হাতে কলমে ট্রেডিং)

এই সিস্টেমের সবচেয়ে বড় নিরাপত্তা হলো **Axiom A1**:
* এই রোবট বা বটটি কখনো নিজে থেকে আপনার অ্যাকাউন্ট থেকে সরাসরি টাকা কাটবে না বা স্বয়ংক্রিয় অর্ডার প্লেস করবে না।
* বটটির কাছে আপনার কোনো এক্সচেঞ্জের Private Key বা গোপন পাসওয়ার্ড থাকে না।
* বট সব হিসাব-নিকাশ করে টেলিগ্রামে একটি সুন্দর **সিগন্যাল কার্ড (Signal Card)** পাঠাবে।
* আপনি নিজে টেলিগ্রামে সংকেত দেখে আপনার নিজের এক্সচেঞ্জ অ্যাপে গিয়ে অর্ডার প্লেস করবেন। এতে আপনার মূলধন সবসময় শতভাগ নিরাপদ থাকে।

---

## ⚙️ সিস্টেম কীভাবে চালু ও বন্ধ করবেন?

সিস্টেমটি দুটি আলাদা ক্লাউড সার্ভারে (Oracle ARM VPS) চলে:
1. **VPS A (Core):** তথ্য সংগ্রহ, গণিত এবং স্ট্র্যাটেজির মস্তিষ্ক।
2. **VPS B (Gate):** নিরাপত্তা পাহারা (Veto Engine), টেলিগ্রাম বট এবং ট্রেড ট্র্যাকার।

### 🖥️ VPS A (কোর সার্ভিসসমূহ)
```bash
# সার্ভিস চালু করতে:
sudo systemctl start edge-ingest edge-features edge-strategist

# সার্ভিস বন্ধ করতে:
sudo systemctl stop edge-ingest edge-features edge-strategist

# সার্ভিস রিস্টার্ট করতে:
sudo systemctl restart edge-ingest edge-features edge-strategist

# সার্ভিসের লাইভ অবস্থা দেখতে:
sudo systemctl status edge-ingest edge-features edge-strategist --no-pager
```

### 🛡️ VPS B (গেট সার্ভিসসমূহ)
```bash
# সার্ভিস চালু করতে:
sudo systemctl start edge-veto edge-tg edge-watchdog

# সার্ভিস বন্ধ করতে:
sudo systemctl stop edge-veto edge-tg edge-watchdog

# সার্ভিস রিস্টার্ট করতে:
sudo systemctl restart edge-veto edge-tg edge-watchdog

# সার্ভিসের লাইভ অবস্থা দেখতে:
sudo systemctl status edge-veto edge-tg edge-watchdog --no-pager
```

---

## 📱 টেলিগ্রাম বটের ব্যবহার বিধি

টেলিগ্রামে যুক্ত হয়ে অনুমোদিত অ্যাডমিন হিসেবে নিচের কমান্ডগুলো ব্যবহার করা যায়:

| কমান্ড | কাজ ও ব্যাখ্যা |
| :--- | :--- |
| `/status` | সম্পূর্ণ সিস্টেমের রিয়েল-টাইম স্বাস্থ্য, মেমরি (RAM), টিক রেট এবং NATS লেটেন্সি রিপোর্ট দেয়। |
| `/pause` | নতুন সব সিগন্যাল পাঠানো সাময়িকভাবে বন্ধ করে দেয় (জরুরি পরিস্থিতিতে)। |
| `/resume` | সিস্টেমকে পুনরায় সচল করে সিগন্যাল খোঁজা শুরু করে। |
| `/liquidate` | জরুরি লাল সংকেত জারি করে এবং সব ওপেন পজিশন বন্ধ করার নির্দেশ দেয়। |
| `/fill <দাম>` | আপনি এক্সচেঞ্জে কোন দামে এন্ট্রি নিয়েছেন তা রেকর্ড করে ট্র্যাকার চালু করে। |
| `/tp <1/2> <দাম>` | লাভ বুকিং (Take Profit 1 বা 2) কার্যকর হলে রেকর্ড করে। |
| `/sl <দাম>` | স্টপ লস কার্যকর হলে রেকর্ড করে। |
| `/help` | সব কমান্ডের বিস্তারিত সহায়িকা দেখায়। |

---

## 📚 বিস্তারিত নথিপত্র সূচিপত্র (Documentation Index)

সিস্টেমের প্রতিটি অংশ গভীরভাবে বোঝার জন্য `docs/` ফোল্ডারের ফাইলগুলো পড়ুন:

1. [docs/01_Architecture.md](file:///c:/Users/Arun/OneDrive/Desktop/edge-inr-proprietary/docs/01_Architecture.md) — সিস্টেম আর্কিটেকচার (VPS A, VPS B ও NATS টানেল)
2. [docs/02_Agents_Guide.md](file:///c:/Users/Arun/OneDrive/Desktop/edge-inr-proprietary/docs/02_Agents_Guide.md) — ৯টি স্বয়ংক্রিয় এজেন্টের ভূমিকা ও দায়িত্ব
3. [docs/03_Trading_Strategies.md](file:///c:/Users/Arun/OneDrive/Desktop/edge-inr-proprietary/docs/03_Trading_Strategies.md) — ৪টি প্রধান ট্রেডিং স্ট্র্যাটেজি (S1–S4)
4. [docs/04_Quant_Edges.md](file:///c:/Users/Arun/OneDrive/Desktop/edge-inr-proprietary/docs/04_Quant_Edges.md) — ১৪টি গাণিতিক এজ (I1–I14)
5. [docs/05_Veto_Engine.md](file:///c:/Users/Arun/OneDrive/Desktop/edge-inr-proprietary/docs/05_Veto_Engine.md) — ২০টি কঠোর ভিটো গেট (G01–G20)
6. [docs/06_Trade_Tracker.md](file:///c:/Users/Arun/OneDrive/Desktop/edge-inr-proprietary/docs/06_Trade_Tracker.md) — রিয়েল-টাইম ট্রেড ট্র্যাকার ও ব্রেক-ইভেন
7. [docs/07_Math_And_Risk.md](file:///c:/Users/Arun/OneDrive/Desktop/edge-inr-proprietary/docs/07_Math_And_Risk.md) — গণিত, কেলি সাইজিং ও কর ব্যবস্থাপনা
8. [docs/08_Telegram_Guide.md](file:///c:/Users/Arun/OneDrive/Desktop/edge-inr-proprietary/docs/08_Telegram_Guide.md) — টেলিগ্রাম সিগন্যাল কার্ড ও অপারেশনাল গাইড
9. [docs/09_Troubleshooting.md](file:///c:/Users/Arun/OneDrive/Desktop/edge-inr-proprietary/docs/09_Troubleshooting.md) — সমস্যা সমাধান ও লগ বিশ্লেষণ
