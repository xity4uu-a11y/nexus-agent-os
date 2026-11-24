<div align="center">
  <img src="assets/banner.svg" alt="Nexus Agent OS" width="100%" />
</div>

<div align="center">
  <br />
  <a href="backend/tests/test_nexus_e2e.py">
    <img src="https://img.shields.io/badge/tests-34%20passed-15803D?style=flat" alt="Tests 34 Passed" />
  </a>
  <a href="https://github.com/xity4uu-a11y/nexus-agent-os/releases/tag/v1.0.0">
    <img src="https://img.shields.io/badge/release-v1.0.0-111318?style=flat" alt="Release v1.0.0" />
  </a>
  <a href="LICENSE">
    <img src="https://img.shields.io/badge/license-MIT-15803D?style=flat" alt="License MIT" />
  </a>
  <a href="#28-native-mcp-tools-reference">
    <img src="https://img.shields.io/badge/MCP-28%20Native%20Tools-1D4ED8?style=flat" alt="MCP 28 Native Tools" />
  </a>
  <img src="https://img.shields.io/badge/python-3.11%2B-3776AB?style=flat" alt="Python 3.11+" />
  <img src="https://img.shields.io/badge/Next.js-15-000000?style=flat" alt="Next.js 15" />
</div>

<br />

**Nexus Agent OS** is a local-first, self-hosted **Durable Multi-Agent Operating System, Visual Control Plane, Hybrid Knowledge Graph, Runtime Firewall, Eval Arena, and Native 28-Tool MCP Server**.

Run complex multi-agent DAG workflows with durable SQLite WAL checkpointing, Human-in-the-Loop (HITL) approvals, time-travel node replay, SHA-256 MCP rug-pull defense, Fernet AES-128 encrypted BYOK secret storage, and statistical `pass@k` reliability evaluations — with zero cloud lock-in, zero mandatory external databases, and zero monthly SaaS tax.

---

## Nexus Agent OS vs. Paid SaaS Platforms

| Capability | Nexus Agent OS (`$0` Local, MIT) | LangSmith | CrewAI Enterprise | Dify Cloud | Zapier / Make AI |
| --- | --- | --- | --- | --- | --- |
| **Visual DAG Studio** | **Built-in Next.js 15 SVG Studio + YAML** | Trace graph only | Enterprise tier | Cloud / heavy stack | Linear / basic branches |
| **Human-in-the-Loop Checkpointing** | **Durable SQLite Pause / Approve / Resume** | SDK-only | Enterprise tier | Limited | Polling workarounds |
| **Time-Travel Node Replay** | **Fork from any node `N` with cached upstream** | Paid tier | No | No | No |
| **Native 28-Tool MCP Server + Hub** | **Stdio + HTTP MCP + SHA-256 Rug-Pull Lock** | No | Partial client | Partial | No |
| **Hybrid FTS5 + Vector Memory Graph** | **Zero-infra SQLite FTS5 BM25 + 256d RRF Graph** | External DB | External DB | External Vector DB | No |
| **Fernet Encrypted Vault & Guardrails** | **AES-128/HMAC Vault + Unicode/PII Firewall** | Cloud-managed | Cloud-managed | Cloud-managed | Cloud-managed |
| **Eval Arena (`pass@k` + Bootstrap CI)** | **6 Graders + `pass@k` + `pass^k` + Permutation p** | Paid SaaS | Enterprise | Basic | No |
| **Offline Local-First Privacy** | **100% Local (`local-sim` + Ollama + BYOK)** | SaaS telemetry | Cloud / Enterprise | Docker cluster | Cloud-only |

---

## 30-Second Quick Start

Nexus Agent OS ships with a deterministic `local-sim/nexus-smart-1` simulator so every workflow, HITL checkpoint, hybrid search, guardrail rule, and eval suite works out of the box with **zero API keys required** — and seamlessly scales to **OpenAI, Anthropic, Gemini, DeepSeek, OpenRouter, and local Ollama** via BYOK env vars or the encrypted Vault.

### Option A: Local Development (Windows PowerShell & macOS/Linux)

**1. Start the Backend Control Plane (Port `8000`)**

```powershell
# Windows (PowerShell)
cd backend
python -m venv .venv
.\.venv\Scripts\pip.exe install -r requirements.txt
.\.venv\Scripts\pip.exe install --no-deps -e .
.\.venv\Scripts\nexus.exe serve --host 127.0.0.1 --port 8000
```

```bash
# macOS / Linux
cd backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install --no-deps -e .
nexus serve --host 127.0.0.1 --port 8000
```

**2. Start the Visual Studio UI (Port `3000`)**

```bash
cd frontend
npm ci
npm run dev
```

Open **`http://127.0.0.1:3000`** for the Visual Studio and **`http://127.0.0.1:8000/docs`** for interactive OpenAPI docs.

### Option B: Docker Compose (Full Stack)

```bash
cp .env.example .env
docker compose up --build
```

- Visual Studio: `http://127.0.0.1:3000`
- Control Plane API + SSE + HTTP MCP: `http://127.0.0.1:8000`
- Persistent data and encrypted keys are mounted to named volumes `nexus-data` and `nexus-keys`.

---

## Plug Into Any AI Coding Agent (1-Line MCP & Skill Setup)

Nexus Agent OS exposes **all 28 core capabilities** over native MCP JSON-RPC 2.0 (`protocolVersion: "2024-11-05"`) via both **stdio** (`nexus mcp`) and **HTTP** (`POST http://127.0.0.1:8000/mcp`), paired with a portable agent skill definition at [`skills/nexus-agent-os/SKILL.md`](skills/nexus-agent-os/SKILL.md).

### Claude Code

```bash
claude mcp add nexus-agent-os -- nexus mcp
```

Or add to `.mcp.json` (and copy `skills/nexus-agent-os/SKILL.md` into `~/.claude/skills/nexus-agent-os/SKILL.md`):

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

### Cursor

Add to `.cursor/mcp.json` (workspace) or `~/.cursor/mcp.json` (global):

```json
{
  "mcpServers": {
    "nexus-agent-os": {
      "command": "nexus",
      "args": ["mcp"]
    },
    "nexus-agent-os-http": {
      "url": "http://127.0.0.1:8000/mcp"
    }
  }
}
```

### Codex

Add to `~/.codex/config.toml` (and place `skills/nexus-agent-os/SKILL.md` in `~/.codex/skills/nexus-agent-os/SKILL.md`):

```toml
[mcp_servers.nexus_agent_os]
command = "nexus"
args = ["mcp"]
```

### OpenClaw

Add to `openclaw.mcp.json`:

```json
{
  "mcpServers": {
    "nexus-agent-os": {
      "transport": "stdio",
      "command": "nexus",
      "args": ["mcp"]
    }
  },
  "skills": ["./skills/nexus-agent-os/SKILL.md"]
}
```

### Antigravity

Add to `mcp_config.json` (and install `skills/nexus-agent-os/SKILL.md` in your skills folder):

```json
{
  "mcpServers": {
    "nexus-agent-os": {
      "command": "nexus",
      "args": ["mcp"],
      "env": {
        "NEXUS_DATA_DIR": "./data"
      }
    }
  }
}
```

---

## Real Measured Local Benchmarks

Measured locally using the built-in isolated micro-benchmark harness (`nexus benchmark` / `POST /api/benchmark`) against real SQLite WAL + FTS5 + NumPy + FastAPI/MCP code paths with zero mocks:

| Subsystem Benchmark | Workload | Measured Throughput |
| --- | --- | --- |
| **Runtime Guardrails Firewall** | 200 payload inspections (Unicode normalization + injection scoring + reversible Luhn/SSN/Email/JWT PII redaction) | **7,542.73 scans/sec** |
| **Native MCP JSON-RPC Dispatch** | 100 live JSON-RPC 2.0 `tools/list` and `tools/call` tool invocations | **242.84 calls/sec** |
| **Hybrid Memory RRF Search** | 50 FTS5 BM25 + 256-dim dense cosine + Reciprocal Rank Fusion queries over 100 indexed documents | **31.00 queries/sec** |
| **Durable Multi-Agent DAG Runtime** | 25 end-to-end 4-node durable DAG runs (trigger, safe AST tool, conditional router, structured JSON LLM, spans, SQLite WAL commits) | **14.79 runs/sec** |

Reproduce on your own hardware at any time:

```bash
nexus benchmark
```

---

## Architecture

```mermaid
flowchart TB
    subgraph Clients["AI Coding Agents & Human Operators"]
        Studio["Next.js 15 Visual Studio (:3000)"]
        Agents["Claude Code / Cursor / Codex / OpenClaw / Antigravity"]
        CLI["Typer CLI (nexus)"]
    end

    subgraph ControlPlane["Nexus Agent OS Control Plane (FastAPI :8000)"]
        API["REST API + Live SSE Event Bus + HMAC Webhooks"]
        MCPServer["Native 28-Tool MCP Server (stdio & HTTP /mcp)"]
        Engine["Durable DAG Engine (8 Node Types, HITL, Time-Travel Replay)"]
        Router["Multi-Provider BYOK LLM Router (Failover + USD Budget Cap)"]
        Guardrails["Runtime Guardrails Firewall (Unicode + Injection + PII + RBAC)"]
        Hub["Universal MCP Hub (Stdio/HTTP Client + SHA-256 Lockfile Audit)"]
        Eval["Eval Arena (6 Graders, pass@k, pass^k, Bootstrap CI, Permutation Test)"]
    end

    subgraph Storage["Local-First Durable State"]
        SQLite["SQLite WAL + FTS5 BM25 + 256d Vector Knowledge Graph"]
        Vault["Fernet AES-128-CBC + HMAC-SHA256 Encrypted Secret Vault"]
    end

    Studio --> API
    Agents --> MCPServer
    CLI --> Engine
    API --> Engine
    API --> Hub
    API --> Eval
    API --> Guardrails
    MCPServer --> Engine
    MCPServer --> Hub
    MCPServer --> Eval
    MCPServer --> Guardrails
    Engine --> Router
    Engine --> Guardrails
    Engine --> SQLite
    Hub --> Guardrails
    Router --> Vault
    Eval --> Engine
    Eval --> Router
    SQLite --- Vault
```

---

## 28 Native MCP Tools Reference

All 28 tools are exposed identically over stdio (`nexus mcp`) and HTTP (`POST /mcp`) with full JSON Schema validation.

### Durable DAG Workflows (6 Tools)

| # | Tool Name | Purpose |
| --- | --- | --- |
| 1 | `list_workflows` | List registered workflows with slugs, versions, tags, and node/edge counts. |
| 2 | `get_workflow` | Fetch complete workflow definition, DAG structure, and canonical YAML source. |
| 3 | `create_workflow` | Validate and register a new workflow from structured DAG JSON or YAML source. |
| 4 | `validate_workflow_dag` | Verify acyclicity (Kahn topological sort), node types, and edge integrity. |
| 5 | `run_workflow` | Execute a durable multi-agent DAG run with full tracing and USD budget enforcement. |
| 6 | `export_workflow_yaml` | Export any stored workflow into portable canonical YAML. |

### Execution Traces, Time-Travel & HITL Approvals (6 Tools)

| # | Tool Name | Purpose |
| --- | --- | --- |
| 7 | `list_runs` | List workflow runs with status, token totals, USD spend, duration, and fork lineage. |
| 8 | `get_run_trace` | Retrieve complete `NodeExecution` checkpoints, hierarchical `TraceSpan` waterfall, approvals, and child forks. |
| 9 | `replay_from_node` | Time-travel fork from any historical node `N`, reusing cached upstream outputs with input/context overrides. |
| 10 | `list_pending_approvals` | List paused workflow checkpoints awaiting Human-in-the-Loop review. |
| 11 | `approve_run` | Approve a pending HITL checkpoint with audit note/payload override and resume durable execution. |
| 12 | `reject_run` | Reject a pending HITL checkpoint and record reviewer audit metadata. |

### Hybrid Long-Term Memory & Knowledge Graph (6 Tools)

| # | Tool Name | Purpose |
| --- | --- | --- |
| 13 | `memory_write` | Store and SHA-256 deduplicate `episodic`, `semantic`, or `procedural` memories indexed in FTS5 + 256d vectors. |
| 14 | `memory_search_hybrid` | Execute FTS5 BM25 + dense cosine similarity + weighted Reciprocal Rank Fusion (`RRF`) search. |
| 15 | `memory_link` | Create or update a typed directed relation edge between two memories in the Knowledge Graph. |
| 16 | `memory_graph_neighbors` | Run multi-hop BFS traversal (depth 1-5) around a root memory node. |
| 17 | `memory_delete` | Delete a memory cleanly from SQLite, FTS5 virtual table, and cascade its edges. |
| 18 | `memory_stats` | Inspect namespace distribution, graph edge count, embedding dimension, and FTS5 sync totals. |

### Universal MCP Hub & Supply-Chain Defense (4 Tools)

| # | Tool Name | Purpose |
| --- | --- | --- |
| 19 | `hub_list_servers` | List registered external stdio/HTTP MCP servers, RBAC patterns, and SHA-256 lockfile states. |
| 20 | `hub_register_server` | Register an external stdio or HTTP MCP server with RBAC allow/deny globs and optional immediate audit. |
| 21 | `hub_audit_tools` | Perform live MCP `tools/list`, verify canonical SHA-256 hashes to detect rug pulls, and lint tool descriptions. |
| 22 | `hub_call_tool` | Invoke an external MCP tool through RBAC glob enforcement and runtime Guardrails inspection. |

### Security, Encrypted Vault & Cost Governance (3 Tools)

| # | Tool Name | Purpose |
| --- | --- | --- |
| 23 | `guardrails_inspect` | Inspect text/tool calls for Unicode smuggling, Base64 payloads, prompt injection risk (`0-100`), reversible PII redaction, and RBAC compliance. |
| 24 | `vault_status` | Report Fernet encryption status, env-var precedence sources, and masked BYOK provider credentials. |
| 25 | `router_cost_report` | Aggregate cumulative prompt/completion tokens, USD spend, per-node-type breakdown, and pricing catalog. |

### Eval Arena & Self-Benchmark (3 Tools)

| # | Tool Name | Purpose |
| --- | --- | --- |
| 26 | `eval_run_suite` | Execute deterministic eval suites (`exact`, `contains`, `regex`, `json_schema`, `max_cost_usd`, `max_latency_ms`) with `pass@k`, `pass^k`, and seeded 95% bootstrap CI. |
| 27 | `eval_compare_runs` | Compare baseline vs candidate runs using a two-sided paired sign-flip permutation test and per-case diff. |
| 28 | `benchmark_self` | Run isolated real-time micro-benchmarks across DAG execution, Hybrid Memory RRF, Guardrails, and MCP dispatch. |

---

## CLI Reference

```bash
# Start FastAPI control plane (REST + SSE + HTTP /mcp)
nexus serve --host 127.0.0.1 --port 8000

# Run native 28-tool MCP server over stdio
nexus mcp

# Execute a workflow with custom trigger JSON and budget cap
nexus run pr-security-gate-hitl --input '{"pr_id":"PR-2048","diff_summary":"Auth token rotation refactor"}' --budget-usd 1.50

# Resolve Human-in-the-Loop approvals from the terminal
nexus approve <approval_id> --note "Verified test coverage and rollback plan"
nexus reject <approval_id> --note "Missing migration rollback guard"

# Hybrid Long-Term Memory operations
nexus memory write --namespace procedural --title "PgBouncer Pool Reset" --content "Drain queue before reload" --tags "db,runbook"
nexus memory search "PgBouncer pool saturation" --alpha 0.5 --top-k 5
nexus memory stats

# Statistical Evals, Diagnostics & Local Benchmarks
nexus eval --trials 3 --seed 42
nexus doctor
nexus benchmark
```

---

## REST & SSE API Overview

| Domain | Endpoints |
| --- | --- |
| **Health & Native MCP** | `GET /api/health`, `GET /api/overview`, `GET /api/mcp/tools`, `POST /mcp` |
| **Workflows & Webhooks** | `GET/POST /api/workflows`, `POST /api/workflows/validate`, `GET/PUT/DELETE /api/workflows/{id}`, `POST /api/workflows/{id}/run`, `POST /api/webhooks/{slug}` |
| **Traces, SSE & Time-Travel** | `GET /api/runs`, `GET /api/runs/{id}`, `GET /api/runs/{id}/trace`, `GET /api/runs/{id}/stream` (SSE), `POST /api/runs/{id}/replay` |
| **HITL Approvals** | `GET /api/approvals`, `POST /api/approvals/{id}/approve`, `POST /api/approvals/{id}/reject` |
| **Hybrid Memory & Graph** | `GET/POST /api/memory`, `POST /api/memory/search`, `POST /api/memory/link`, `GET /api/memory/graph`, `DELETE /api/memory/{id}` |
| **Universal MCP Hub** | `GET/POST /api/hub/servers`, `POST /api/hub/servers/{id}/audit`, `POST /api/hub/servers/{id}/call`, `DELETE /api/hub/servers/{id}` |
| **Guardrails & Vault** | `POST /api/guardrails/inspect`, `GET/PUT /api/settings/router` |
| **Eval Arena & Benchmark** | `GET /api/evals`, `POST /api/evals/run`, `POST /api/evals/compare`, `POST /api/benchmark` |

---

## Security Model

- **Fernet AES-128-CBC + HMAC-SHA256 Secret Vault:** Provider keys saved through the UI or API are encrypted with an owner-locked local master key (`0600` on POSIX / restricted ACL via `icacls` on Windows). Every secret mutation executes `PRAGMA wal_checkpoint(TRUNCATE)` and `VACUUM` to purge residual SQLite WAL pages.
- **Strict Environment Precedence:** Environment variables (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `DEEPSEEK_API_KEY`, `OPENROUTER_API_KEY`) take priority over vaulted secrets and are never persisted back to SQLite.
- **MCP Rug-Pull Lockfiles:** Canonical SHA-256 hashes lock every external MCP tool's `name`, `description`, and `inputSchema`. Post-registration tampering immediately flags `rug_pull_detected` and alerts operators.
- **Runtime Defense-in-Depth:** Every inspected payload undergoes NFKC normalization, zero-width/bidi/tag/homoglyph stripping, Base64 hidden-payload decoding, prompt-injection risk scoring (`0-100`), reversible Luhn credit card / SSN / email / JWT / API key PII redaction, and RBAC allow/deny argument safety checks (blocking path traversal, shell smuggling, and private/loopback SSRF hosts).

See [`SECURITY.md`](SECURITY.md) for the full security architecture and private vulnerability disclosure policy.

---

## Testing & Verification

```bash
# Run all 34 backend end-to-end tests (DAGs, HITL, replay, memory RRF, MCP stdio/HTTP, rug-pull audit, guardrails, vault, evals)
pytest -v backend/tests/test_nexus_e2e.py

# Verify system health and isolated micro-benchmarks
nexus doctor
nexus benchmark

# Verify frontend TypeScript types and standalone Next.js 15 production build
cd frontend
npm run typecheck
npm run build
```

---

## License

Released under the [MIT License](LICENSE). Contributions are welcome — see [`CONTRIBUTING.md`](CONTRIBUTING.md) and [`ROADMAP.md`](ROADMAP.md).
