---
name: scaffold
description: "Initializes a standard production-grade project structure with src, tests, and docs folders, sets up Docker configurations, and initializes a Git repository. Use this explicitly when starting a completely new project."
---

# Project Scaffolding Workflow

আপনি যখন এই স্কিলটি এক্সিকিউট করবেন, তখন আপনাকে একটি প্রমিত এবং প্রোডাকশন-রেডি ডিরেক্টরি স্ট্রাকচার তৈরি করতে হবে। এই কাজের জন্য আপনি সরাসরি `run_command` টুলটি ব্যবহার করবেন এবং নিচের ধাপগুলো কঠোরভাবে অনুসরণ করবেন।

## Step 1: Directory Structure Creation
লজিক্যাল সেপারেশন নিশ্চিত করতে প্রোজেক্টের রুট ডিরেক্টরিতে নিচের ফোল্ডারগুলো তৈরি করুন:
- `src/` (মূল সোর্স কোড এবং মাইক্রোসার্ভিস লজিকের জন্য)
- `tests/` (Pytest ভিত্তিক ইউনিট এবং ইন্টিগ্রেশন টেস্টের জন্য)
- `docs/` (আর্কিটেকচারাল ডকুমেন্টেশনের জন্য)

এরপর, বেসিক ডিপেন্ডেন্সি এবং কন্টেইনারাইজেশনের জন্য একটি `requirements.txt` এবং একটি `Dockerfile` তৈরি করুন। ডকারফাইলটিতে মাল্টি-স্টেজ বিল্ড ব্যবহার করার চেষ্টা করবেন যাতে ফাইনাল ইমেজের সাইজ ছোট হয়।

## Step 2: Git Initialization and Configuration
সোর্স কন্ট্রোল সেটআপ করার জন্য `run_command` ব্যবহার করে `git init` কমান্ড চালান। এরপর একটি `.gitignore` ফাইল তৈরি করুন এবং সেখানে পাইথন ও ডকার এনভায়রনমেন্টের জন্য প্রয়োজনীয় ইগনোর রুলস যুক্ত করুন। নিশ্চিত করুন যে `__pycache__/`, `.env`, `venv/`, এবং `.agents/` ফোল্ডারগুলো `.gitignore`-এ অন্তর্ভুক্ত আছে।

## Step 3: Initial Commit
সব ফাইল তৈরি হয়ে গেলে `git add .` কমান্ড দিন এবং `git commit -m "chore: initial project scaffolding"` চালিয়ে প্রথম কমিট সম্পন্ন করুন।

## Step 4: Verification
সবশেষে, প্রজেক্ট রুট ডিরেক্টরির একটি ট্রি (tree) ভিউ জেনারেট করে আউটপুট হিসেবে প্রদান করুন, যাতে ইউজার বুঝতে পারে যে স্ট্রাকচারটি সফলভাবে তৈরি হয়েছে।
