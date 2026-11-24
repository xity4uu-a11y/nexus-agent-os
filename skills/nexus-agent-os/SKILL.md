---
name: nexus-agent-os
description: Control plane, durable multi-agent DAG workflow orchestrator, Hybrid RRF Knowledge Graph memory, Universal MCP Hub supply-chain auditor, runtime guardrails, and Eval Arena exposed via 28 native MCP tools. Use whenever building, running, auditing, debugging, or evaluating multi-agent workflows, persisting long-term agent memory, managing HITL approvals, or inspecting prompt/tool security.
---

# Nexus Agent OS — Plug-and-Play Agent Skill

Nexus Agent OS is a local-first Durable Multi-Agent Operating System exposing **28 native MCP tools** over both **stdio** (`nexus mcp`) and **HTTP JSON-RPC 2.0** (`POST http://127.0.0.1:8000/mcp`).

## Quick MCP Registration

### Claude Code / Cursor / Codex / Antigravity / OpenClaw (stdio)

```json
{
  "mcpServers": {
    "nexus-agent-os": {
      "command": "nexus",
      "args": ["mcp"]
    }
  }
}
```

### HTTP JSON-RPC 2.0 Transport

Start the control plane:

```bash
nexus serve --host 127.0.0.1 --port 8000
```

Send MCP JSON-RPC 2.0 requests (`protocolVersion: "2024-11-05"`) to:
`POST http://127.0.0.1:8000/mcp`

## Core Capabilities & 28 Native MCP Tools

### 1. Durable DAG Workflows (6 tools)
- `list_workflows` — list workflows with tags, versions, and DAG sizes.
- `get_workflow` — fetch workflow definition, DAG nodes/edges, and YAML source.
- `create_workflow` — validate and register a new workflow from DAG JSON or YAML.
- `validate_workflow_dag` — verify acyclicity (Kahn topological sort), node types (`trigger`, `llm`, `agent`, `tool`, `router`, `parallel_map`, `human_approval`, `memory_op`), and edge integrity.
- `run_workflow` — execute a durable workflow with full tracing and per-run USD budget circuit breaker.
- `export_workflow_yaml` — export a workflow to canonical portable YAML.

### 2. Execution Traces, Time-Travel & Human-in-the-Loop (6 tools)
- `list_runs` — inspect workflow run history with status, token totals, cost, and fork lineage.
- `get_run_trace` — retrieve complete `NodeExecution` history, hierarchical `TraceSpan` waterfall, approvals, and child forks.
- `replay_from_node` — time-travel fork from any node `N`, preserving cached upstream outputs while re-executing downstream with optional input/context overrides.
- `list_pending_approvals` — list paused runs awaiting Human-in-the-Loop (HITL) review.
- `approve_run` — approve a checkpointed HITL gate and resume durable execution.
- `reject_run` — reject a HITL gate with an audit note.

### 3. Hybrid Long-Term Memory & Knowledge Graph (6 tools)
- `memory_write` — store deduplicated `episodic`, `semantic`, or `procedural` memories indexed in SQLite FTS5 + 256-dim NumPy vectors.
- `memory_search_hybrid` — execute FTS5 BM25 + dense cosine vector + Reciprocal Rank Fusion (RRF) search with per-hit ranks.
- `memory_link` — connect memories with typed Knowledge Graph relations (`mitigated_by`, `depends_on`, `references`).
- `memory_graph_neighbors` — traverse multi-hop graph neighborhoods around a memory node.
- `memory_delete` — remove a memory cleanly from SQLite, FTS5, and Knowledge Graph edges.
- `memory_stats` — inspect namespace counts, edge totals, and FTS5 synchronization metrics.

### 4. Universal MCP Hub & Supply-Chain Rug-Pull Defense (4 tools)
- `hub_list_servers` — inspect registered external stdio and HTTP MCP servers.
- `hub_register_server` — register external MCP servers with RBAC allow/deny glob rules.
- `hub_audit_tools` — perform live MCP `tools/list`, lock/verify canonical SHA-256 fingerprints to catch silent tool-definition mutations ("rug pulls"), and lint descriptions for hidden control characters or prompt injection.
- `hub_call_tool` — invoke external MCP tools through RBAC and runtime guardrails.

### 5. Runtime Guardrails, Encrypted Vault & Cost Governance (3 tools)
- `guardrails_inspect` — detect Unicode homoglyph/zero-width/bidi smuggling, hidden Base64 payloads, prompt-injection risk (`0-100`), reversibly redact PII/credentials (emails, Luhn credit cards, SSNs, JWTs, API keys), and evaluate RBAC tool policies.
- `vault_status` — verify Fernet encryption status and env-var precedence for BYOK providers (`openai`, `anthropic`, `gemini`, `deepseek`, `openrouter`, `ollama`).
- `router_cost_report` — audit cumulative token consumption, USD spend, failover chains, and pricing catalog.

### 6. Eval Arena & Self-Benchmark (3 tools)
- `eval_run_suite` — execute deterministic eval suites (`exact`, `contains`, `regex`, `json_schema`, `max_cost_usd`, `max_latency_ms`) reporting unbiased `pass@k`, `pass^k`, and seeded 95% bootstrap confidence intervals.
- `eval_compare_runs` — compare baseline vs candidate runs using a paired sign-flip permutation p-value test.
- `benchmark_self` — measure real local DAG execution throughput, Hybrid Memory RRF latency, Guardrails scan throughput, and MCP dispatch latency.

## Recommended Operating Workflows

1. **Before executing an untrusted prompt or tool call**: call `guardrails_inspect` and block if `verdict == "block"`.
2. **When onboarding an external MCP server**: call `hub_register_server` with explicit `rbac_allow`/`rbac_deny` patterns and `auto_audit: true`, then re-run `hub_audit_tools` periodically to verify `rug_pull_detected == false`.
3. **When iterating on a complex workflow**: run `run_workflow`, inspect spans with `get_run_trace`, and iterate rapidly using `replay_from_node` without re-paying for upstream LLM calls.
4. **Before promoting prompt or model changes**: run `eval_run_suite` on baseline and candidate models, then verify statistical significance with `eval_compare_runs`.
