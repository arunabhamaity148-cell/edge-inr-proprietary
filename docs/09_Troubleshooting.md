# 🛠️ ০৯. সমস্যা সমাধান সহায়িকা (Troubleshooting & Operations Guide)

লাইভ ট্রেডিং সিস্টেমে যে কোনো সময় নেটওয়ার্ক বিভ্রাট, মেমরি চাপ বা এক্সচেঞ্জ এপিআই সাময়িক বন্ধ হতে পারে। এই নির্দেশিকাটি আপনাকে দ্রুততম সময়ে সমস্যা শনাক্ত ও সমাধান করতে সাহায্য করবে।

---

## 🔍 লাইভ লগ দেখার নিয়ম (Checking Logs)

সিস্টেমের কোনো সমস্যা বুঝতে হলে সবচেয়ে বিশ্বস্ত উপায় হলো `journalctl` দিয়ে লগ দেখা।

### 🖥️ VPS A (কোর সার্ভিসসমূহ):
```bash
# তথ্য সংগ্রাহকের লাইভ লগ দেখতে:
sudo journalctl -u edge-ingest -f -n 50

# ফিচার ক্যালকুলেটরের লাইভ লগ দেখতে:
sudo journalctl -u edge-features -f -n 50

# স্ট্র্যাটেজিস্ট মস্তিষ্কের লাইভ লগ দেখতে:
sudo journalctl -u edge-strategist -f -n 50
```

### 🛡️ VPS B (গেট সার্ভিসসমূহ):
```bash
# ভিটো ইঞ্জিনের লাইভ লগ দেখতে:
sudo journalctl -u edge-veto -f -n 50

# টেলিগ্রাম বটের লাইভ লগ দেখতে:
sudo journalctl -u edge-tg -f -n 50

# ওয়াচডগ স্বাস্থ্য সেন্টিনেলের লাইভ লগ দেখতে:
sudo journalctl -u edge-watchdog -f -n 50
```

---

## 🚨 সাধারণ সমস্যা ও তাৎক্ষণিক সমাধান

### ১. টেলিগ্রাম বটের `/status` বলছে "Telemetry data unavailable. Waiting for Watchdog..."
* **কারণ:** ওয়াচডগ সার্ভিস (`edge-watchdog`) বন্ধ থাকতে পারে অথবা ডেটাবেসে এখনও প্রথম ৫ সেকেন্ডের মেট্রিক্স লেখা হয়নি।
* **সমাধান:** 
  ```bash
  # VPS B-তে গিয়ে ওয়াচডগ সার্ভিসের স্ট্যাটাস চেক করুন:
  sudo systemctl status edge-watchdog
  # যদি বন্ধ থাকে, রিস্টার্ট দিন:
  sudo systemctl restart edge-watchdog
  ```

### ২. NATS টানেল বিচ্ছিন্ন (NATS Tunnel Disconnected)
* **লক্ষণ:** VPS B থেকে সিগন্যাল আসছে না বা টেলিগ্রামে NATS Latency ০.০ms দেখাচ্ছে।
* **কারণ:** AutoSSH টানেল ড্রপ করেছে বা VPS A-এর NATS সার্ভার বন্ধ।
* **সমাধান:**
  ```bash
  # VPS B-তে টানেল সক্রিয় আছে কি না দেখুন:
  ps aux | grep autossh
  
  # যদি টানেল আটকে থাকে, টানেল রিস্টার্ট করুন:
  sudo systemctl restart autossh-tunnel
  
  # VPS A-তে NATS সার্ভার চেক করুন:
  sudo systemctl status nats-server
  ```

### ৩. CoinDCX WebSocket 503 ত্রুটি
* **লক্ষণ:** লগে দেখতে পাবেন `CoinDCX WS received HTTP 503 Service Unavailable`।
* **সিস্টেমের আচরণ:** আমাদের সিস্টেমে তিনবার ব্যর্থতার পর স্বয়ংক্রিয়ভাবে ১৫ মিনিটের জন্য REST Polling ফলব্যাকে চলে যায়।
* **ট্রেডারের করণীয়:** আপনাকে কিছু করতে হবে না। এটি স্বাভাবিক। ১৫ মিনিট পর সিস্টেম আবার স্বয়ংক্রিয়ভাবে ওয়েবসকেটে ফিরে যাবে।

### ৪. কোনো একটি সার্ভিস সম্পূর্ণ রিস্টার্ট করার নিয়ম
যদি কোনো সার্ভিস অপ্রত্যাশিত আচরণ করে, নিচের ক্রমানুসারে রিস্টার্ট দিন:

```bash
# VPS A:
sudo systemctl restart edge-ingest edge-features edge-strategist

# VPS B:
sudo systemctl restart edge-veto edge-watchdog edge-tg
```

---

## 🧼 ক্যাশ ও টেম্প ফাইল পরিষ্কার
```bash
# পাইথন বাইটকোড ক্যাশ পরিষ্কার করতে:
find . -type d -name "__pycache__" -exec rm -rf {} +
```
