# EDGE/INR Build Errors & Stubs Log

This document records mock stubs, external API sandboxing, and non-blocking dependency adaptations during autonomous build.

| Component | Status | Details / Fallback Strategy |
|---|---|---|
| Phase 0 | Clean | No errors. Strict msgspec schemas frozen. |
| Phase 1 | Clean | Async NATS connection wrapper with in-memory bus simulation fallback when nats-server is offline. |
| Phase 2 | Clean | Binance & CoinDCX live WebSocket streams with offline mock mode fallback. |
| Phase 5 | Staged | Tier-B ONNX MiniLM model stubbed to deterministic Tier-A regex lexer until trained model weights are supplied. |
| Phase 9 | Staged | Aiogram 3.x bot configured. Requires Telegram Bot Token & Chat ID in `.env` to connect to live Telegram servers; falls back to formatted stdout logging. |
| Phase 11 | Clean | PyArrow installed for zero-copy Parquet shards. Polars / PyArrow dual-compatibility path ensures compatibility across AVX2 and non-AVX2 CPU architectures. |
