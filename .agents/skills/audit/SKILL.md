---
name: audit
description: "Performs a full deep-dive code review, bug remediation, and architecture validation using sequential-thinking, analyzer, and serena MCP tools. Use this before finalizing any major feature, submitting a PR, or when requested to audit the codebase."
---

# Comprehensive Code Audit Workflow

এই স্কিলটি ট্রিগার হলে আপনি একটি মেথডিক্যাল অ্যাপ্রোচ অনুসরণ করে পুরো কোডবেস রিভিউ করবেন। তাড়াহুড়ো করবেন না, প্রতিটি ধাপে নির্দিষ্ট MCP টুল ব্যবহার করে যাচাই-বাছাই সম্পন্ন করবেন।

## Phase 1: Deep Planning (Sequential Thinking)
সরাসরি কোড এডিট করার আগে `sequential-thinking` টুল ব্যবহার করে বর্তমান কোডবেসের আর্কিটেকচার বিশ্লেষণ করুন। বিশেষ করে NATS মেসেজ ব্রোকার এবং ডিস্ট্রিবিউটেড লজিকের ক্ষেত্রে ইভেন্ট ড্রিভেন ফ্লো সঠিকভাবে কাজ করছে কিনা তা নিয়ে চিন্তা করুন। আপনার চিন্তাধারা এবং প্ল্যানিং একটি স্ট্রাকচার্ড ফর্মে আউটপুট দিন।

## Phase 2: Static Analysis (Analyzer)
ডকার কনফিগারেশন এবং পাইথন কোডের উপর `analyzer` টুলটি প্রয়োগ করুন। ডকারফাইলে কোনো সিকিউরিটি ভালনারেবিলিটি আছে কিনা, পাইথন কোডে মেমরি লিক হওয়ার সম্ভাবনা আছে কিনা বা কোনো অ্যান্টি-প্যাটার্ন ব্যবহৃত হয়েছে কিনা তা এই টুলের সাহায্যে খুঁজে বের করুন।

## Phase 3: Automated Remediation (Serena AST Edits)
যদি Phase 2-এ কোনো ত্রুটি ধরা পড়ে, তবে তা সমাধানের জন্য `serena` টুল ব্যবহার করুন। সাধারণ টেক্সট রিপ্লেসমেন্টের পরিবর্তে serena-এর Abstract Syntax Tree (AST) ম্যানিপুলেশন সক্ষমতা ব্যবহার করা বাধ্যতামূলক। এর ফলে কোডের ইনডেন্টেশন বা সিনট্যাক্স ভেঙে যাওয়ার কোনো ঝুঁকি থাকবে না।

## Phase 4: Final Validation and Report
যেকোনো জটিল লজিক ফ্লো ভেরিফাই করার জন্য `mcp-debugger` ব্যবহার করে কোডটি স্টেপ-থ্রু (step-through) করুন। সবশেষে, ইউজারের জন্য একটি বিস্তারিত মার্কডাউন রিপোর্ট তৈরি করুন যেখানে ফাইন্ডিংস, ফিক্স এবং আর্কিটেকচারাল রেকমেন্ডেশনগুলো সুন্দরভাবে সাজানো থাকবে।
