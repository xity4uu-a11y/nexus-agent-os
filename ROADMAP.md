# Nexus Agent OS Roadmap

This roadmap tracks shipped milestones and upcoming engineering priorities for **Nexus Agent OS**.

## v1.0.0 (Shipped)

- **Durable Multi-Agent DAG Runtime:** Kahn topological validator, 8 node types (`trigger`, `llm`, `agent`, `tool`, `router`, `parallel_map`, `human_approval`, `memory_op`), SQLite WAL checkpointing, HMAC-SHA256 webhook triggers, and per-run USD budget circuit breakers.
- **Human-in-the-Loop & Time-Travel Replay:** Pause/resume approval queues with audit notes and payload overrides; branch any historical run from node `N` while reusing cached upstream outputs.
- **Hybrid Long-Term Memory & Knowledge Graph:** SQLite FTS5 BM25 + 256-dim dense subword vectors fused via Reciprocal Rank Fusion (`RRF`), SHA-256 content deduplication, and multi-hop typed graph traversal.
- **Native 28-Tool MCP Server & Universal MCP Hub:** Dual stdio (`nexus mcp`) and HTTP (`POST /mcp`) JSON-RPC 2.0 (`protocolVersion 2024-11-05`) server, external MCP server registry, canonical SHA-256 rug-pull lockfiles, and description linting.
- **Runtime Guardrails & Encrypted Vault:** Unicode homoglyph/zero-width/bidi normalizer, Base64 hidden payload detector, reversible Luhn credit card / SSN / email / JWT / API key PII redaction, per-agent RBAC glob policies, and Fernet AES-128-CBC + HMAC-SHA256 secret vault with WAL purge.
- **Eval Arena & Micro-Benchmarks:** 6 deterministic graders, exact unbiased `pass@k`, consistency `pass^k`, seeded 95% bootstrap confidence intervals, paired sign-flip permutation p-values, and isolated self-benchmarking.
- **Next.js 15 Visual Studio:** Minimalist light/dark web control plane with layered SVG DAG canvas, live SSE stream strip, hierarchical waterfall spans, interactive Knowledge Graph canvas, Guardrails playground, and 1-click MCP client configurator.

## v1.1.0 (Planned)

- **Visual Drag-and-Drop DAG Composer:** Direct canvas node creation, edge wiring, and inline YAML bi-directional synchronization.
- **Built-in Cron Scheduler Daemon:** Background APScheduler/asyncio runner executing workflow `triggers.cron` schedules with missed-run policies.
- **OpenTelemetry OTLP Exporter:** Optional export of `TraceSpan` waterfalls directly to Jaeger, Grafana Tempo, or local OTLP collectors.
- **Pluggable External Embedding Providers:** Optional local ONNX / Ollama / OpenAI dense embeddings alongside the zero-dependency 256-dim subword embedder.

## v1.2.0 (Exploring)

- **WASM / Containerized Custom Tool Sandboxes:** Ephemeral micro-isolated tool execution for untrusted third-party Python/JS actions.
- **Multi-Workspace Profiles & Encrypted Export Bundles:** Portable encrypted backup/restore of workflows, memories, lockfiles, and eval baselines.
- **Streaming Token-Level LLM Deltas over SSE:** Real-time token streaming for long-running ReAct agents inside the Visual Studio.
