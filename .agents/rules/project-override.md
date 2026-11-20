---
trigger: glob
globs: "*.py, Dockerfile, docker-compose.yml"
description: "Overrides global database and messaging rules specifically for the distributed NATS project."
---

# Project Specific Overrides and Constraints

## Architectural Constraints

- **Database:** গ্লোবাল ইনস্ট্রাকশনে SQLite উল্লেখ থাকলেও, এই প্রোজেক্টের জন্য সেটি সম্পূর্ণভাবে বাতিল। আপনাকে প্রোডাকশন-গ্রেড PostgreSQL ব্যবহার করতে হবে। `dbhub` টুলের মাধ্যমে কোয়েরি করার সময় সর্বদা PostgreSQL ডায়ালেক্ট এবং কানেকশন স্ট্রিং ব্যবহার করুন।
- **Messaging System:** ডিস্ট্রিবিউটেড ইভেন্ট হ্যান্ডলিং এবং পাব-সাব (Pub/Sub) আর্কিটেকচারের জন্য শুধুমাত্র `nats` (NATS.io) টুল এবং লাইব্রেরি ব্যবহার করুন। কোনো প্রকার RabbitMQ, Kafka, বা Redis Pub/Sub ব্যবহার করা কঠোরভাবে নিষিদ্ধ।
- **Docker & Connectivity:** যখনই ডকারফাইল বা পাইথন কোড আপডেট করা হবে, `analyzer` টুলের মাধ্যমে নিশ্চিত করুন যে NATS এবং PostgreSQL-এর জন্য সঠিক পোর্ট এক্সপোজ করা আছে এবং নেটওয়ার্কিং সঠিকভাবে কনফিগার করা আছে। কোনো হার্ডকোডেড ক্রেডেনশিয়াল ব্যবহার করবেন না।
