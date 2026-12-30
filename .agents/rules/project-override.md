---
trigger: glob
globs: "*.py, Dockerfile, docker-compose.yml"
description: "Overrides global database and messaging rules for the EDGE dual-VPS NATS project."
---

# Project Specific Overrides and Constraints

## Architectural Constraints

- **Database:** This project uses SQLite in WAL mode at `/var/lib/edge/edge.db`. Do not replace it with PostgreSQL. Query with the SQLite dialect. Connections apply `journal_mode=WAL`, `mmap_size=0`, and `cache_size` from `config/edge.yaml` `db.cache_size`.
- **Messaging System:** Distributed event handling uses NATS only. Do not introduce RabbitMQ, Kafka, or Redis Pub/Sub.
- **Execution:** Signal-only. Do not add exchange order placement.
- **Docker & Connectivity:** This deployment is dual-VPS systemd, not Docker. NATS listens on `127.0.0.1:4222` only. Do not hardcode credentials.
