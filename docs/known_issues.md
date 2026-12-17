# Vetlog AI - Known Issues & Architecture Backlog

This document tracks known architectural limitations for the backend AI agent.

### 1. Context Window Management (Memory Compaction)
- **Context:** The agent uses `deepagents.create_deep_agent` with SQLite checkpointing (`data/checkpoints.db`). While the planning harness avoids dumping raw intermediate outputs into one call, there is no explicit message-pruning or summarization node capping unbounded growth over very long chat sessions.
- **Next step:** Add a bounded sliding window / summarization step on thread history and benchmark per-query token cost.

### 2. Per-Replica In-Memory Rate Limiting
- **Context:** SlowAPI (`app/limiter.py`) stores rate-limit counters in each container's RAM. Across 3 horizontally scaled replicas behind Envoy, a per-replica limit of $L$ req/min effectively permits up to $3L$ req/min globally.
- **Next step:** Back `Limiter(storage_uri=...)` with a shared Redis instance for strict global rate limiting.
