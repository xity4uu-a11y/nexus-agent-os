"""Native 28-Tool MCP JSON-RPC 2.0 Server (protocolVersion 2024-11-05) over stdio and HTTP."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

from nexus.database import init_db, session_scope
from nexus.evals.arena import EvalArena, run_self_benchmark
from nexus.mcp_hub.hub import McpHub
from nexus.memory.store import HybridMemoryStore
from nexus.models import ApprovalRequest, Workflow, WorkflowRun, utcnow
from nexus.router.llm_router import get_router_cost_report
from nexus.runtime.dag import validate_dag
from nexus.runtime.engine import (
    WorkflowEngine,
    parse_workflow_yaml,
    serialize_approval,
    serialize_run,
    serialize_workflow,
    workflow_to_yaml,
)
from nexus.security.guardrails import inspect_payload
from nexus.security.vault import get_vault_status
from nexus.seed import seed_initial_data

MCP_PROTOCOL_VERSION = "2024-11-05"

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    # --- Workflows (1-6) ---
    {
        "name": "list_workflows",
        "description": "List all registered Nexus Agent OS workflows with slugs, tags, versions, and node counts.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "tag": {"type": "string", "description": "Optional tag filter"},
            },
        },
    },
    {
        "name": "get_workflow",
        "description": "Fetch full definition, DAG structure, and YAML source of a workflow by ID or slug.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workflow_id": {"type": "string", "description": "Workflow ID or slug"},
            },
            "required": ["workflow_id"],
        },
    },
    {
        "name": "create_workflow",
        "description": "Create and validate a new DAG workflow from either a structured DAG JSON object or YAML source.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Workflow display name"},
                "slug": {"type": "string", "description": "Unique URL-safe workflow slug"},
                "description": {"type": "string", "description": "Workflow description"},
                "version": {"type": "string", "description": "Semantic version string"},
                "tags": {"type": "array", "items": {"type": "string"}},
                "dag": {"type": "object", "description": "Workflow DAG object with nodes and edges"},
                "yaml_source": {"type": "string", "description": "Optional YAML workflow specification"},
            },
        },
    },
    {
        "name": "validate_workflow_dag",
        "description": "Validate a workflow DAG (or YAML specification) for acyclicity, node types, edge integrity, and topological order.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "dag": {"type": "object", "description": "DAG dictionary containing nodes and edges"},
                "yaml_source": {"type": "string", "description": "Optional YAML workflow definition"},
            },
        },
    },
    {
        "name": "run_workflow",
        "description": "Execute a durable multi-agent DAG workflow run and return full trace, outputs, costs, or pending HITL approval.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workflow_id": {"type": "string", "description": "Workflow ID or slug"},
                "input": {"type": "object", "description": "Initial JSON input payload for the trigger node"},
                "trigger_source": {"type": "string", "description": "Source label (e.g. mcp, cli, webhook)"},
                "budget_usd": {"type": "number", "description": "Optional per-run USD budget circuit-breaker cap"},
            },
            "required": ["workflow_id"],
        },
    },
    {
        "name": "export_workflow_yaml",
        "description": "Export a stored workflow definition into canonical YAML source.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workflow_id": {"type": "string", "description": "Workflow ID or slug"},
            },
            "required": ["workflow_id"],
        },
    },
    # --- Runs, Traces, Time-Travel & HITL Approvals (7-12) ---
    {
        "name": "list_runs",
        "description": "List workflow execution runs with status, cost, token totals, duration, and fork lineage.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "workflow_id": {"type": "string", "description": "Optional filter by workflow ID or slug"},
                "status": {"type": "string", "description": "Optional status filter (running, awaiting_approval, completed, failed, cancelled)"},
                "limit": {"type": "integer", "description": "Maximum number of runs to return (default 25)"},
            },
        },
    },
    {
        "name": "get_run_trace",
        "description": "Retrieve complete execution trace for a run including node executions, hierarchical TraceSpans, approvals, and child forks.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "description": "Workflow run ID"},
            },
            "required": ["run_id"],
        },
    },
    {
        "name": "replay_from_node",
        "description": "Time-travel branch a historical run from a specific node, preserving upstream cached outputs and re-executing downstream with optional overrides.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "description": "Original parent run ID"},
                "from_node_id": {"type": "string", "description": "Node ID to fork and re-execute from"},
                "override_inputs": {"type": "object", "description": "Optional input fields to override"},
                "override_context": {"type": "object", "description": "Optional upstream node output overrides"},
            },
            "required": ["run_id", "from_node_id"],
        },
    },
    {
        "name": "list_pending_approvals",
        "description": "List Human-in-the-Loop (HITL) approval requests awaiting reviewer decision (or all approvals by status).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "description": "Status filter: pending (default), approved, rejected, or all"},
            },
        },
    },
    {
        "name": "approve_run",
        "description": "Approve a pending HITL checkpoint and resume durable execution of the paused workflow run.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "approval_id": {"type": "string", "description": "ApprovalRequest ID"},
                "reviewer_note": {"type": "string", "description": "Audit note attached to the approval decision"},
                "override_payload": {"type": "object", "description": "Optional edited payload passed downstream"},
            },
            "required": ["approval_id"],
        },
    },
    {
        "name": "reject_run",
        "description": "Reject a pending HITL checkpoint, cancelling the run or routing along a configured rejected branch.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "approval_id": {"type": "string", "description": "ApprovalRequest ID"},
                "reviewer_note": {"type": "string", "description": "Reason for rejection"},
            },
            "required": ["approval_id"],
        },
    },
    # --- Hybrid Long-Term Memory & Knowledge Graph (13-18) ---
    {
        "name": "memory_write",
        "description": "Write and index a memory into SQLite FTS5 + dense vector store with automatic SHA-256 content-hash deduplication.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "namespace": {"type": "string", "enum": ["episodic", "semantic", "procedural"]},
                "title": {"type": "string", "description": "Concise title for the memory"},
                "content": {"type": "string", "description": "Detailed memory content"},
                "tags": {"type": "array", "items": {"type": "string"}},
                "metadata": {"type": "object"},
                "importance": {"type": "number", "minimum": 0.0, "maximum": 1.0},
            },
            "required": ["title", "content"],
        },
    },
    {
        "name": "memory_search_hybrid",
        "description": "Search memories using SQLite FTS5 BM25 + NumPy Dense Cosine Vector + Reciprocal Rank Fusion (RRF).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Natural language or keyword search query"},
                "namespace": {"type": "string", "enum": ["episodic", "semantic", "procedural"]},
                "top_k": {"type": "integer", "description": "Max hits to return (default 8)"},
                "alpha": {"type": "number", "description": "Vector weight in [0.0, 1.0] (default 0.5)"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "memory_link",
        "description": "Create a typed relation edge between two memories in the Knowledge Graph.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "source_id": {"type": "string"},
                "target_id": {"type": "string"},
                "relation": {"type": "string", "description": "Relation label (e.g. depends_on, mitigated_by, references)"},
                "weight": {"type": "number", "description": "Edge weight (default 1.0)"},
            },
            "required": ["source_id", "target_id", "relation"],
        },
    },
    {
        "name": "memory_graph_neighbors",
        "description": "Traverse multi-hop Knowledge Graph neighbors around a memory item.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "memory_id": {"type": "string", "description": "Root memory item ID"},
                "depth": {"type": "integer", "description": "BFS hop depth 1-5 (default 2)"},
            },
            "required": ["memory_id"],
        },
    },
    {
        "name": "memory_delete",
        "description": "Delete a memory item from SQLite, FTS5 index, and cascade its Knowledge Graph edges.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "memory_id": {"type": "string"},
            },
            "required": ["memory_id"],
        },
    },
    {
        "name": "memory_stats",
        "description": "Return memory counts by namespace, Knowledge Graph edge totals, embedding dimensions, and FTS5 sync count.",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
    # --- Universal MCP Hub (19-22) ---
    {
        "name": "hub_list_servers",
        "description": "List all registered external stdio and HTTP MCP servers with tool counts, RBAC rules, and lockfile status.",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "hub_register_server",
        "description": "Register an external stdio or HTTP MCP server in the Universal MCP Hub with RBAC allow/deny rules.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Unique MCP server name"},
                "transport": {"type": "string", "enum": ["stdio", "http"]},
                "command": {"type": "array", "items": {"type": "string"}, "description": "Command argv for stdio transport"},
                "url": {"type": "string", "description": "Endpoint URL for HTTP transport"},
                "enabled": {"type": "boolean"},
                "rbac_allow": {"type": "array", "items": {"type": "string"}},
                "rbac_deny": {"type": "array", "items": {"type": "string"}},
                "auto_audit": {"type": "boolean", "description": "Audit and lock tool SHA-256 hashes immediately"},
            },
            "required": ["name", "transport"],
        },
    },
    {
        "name": "hub_audit_tools",
        "description": "Connect to a registered MCP server, verify canonical SHA-256 tool hashes to detect rug pulls, and lint tool descriptions.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "server_id": {"type": "string", "description": "Server ID or name"},
                "accept_updates": {"type": "boolean", "description": "Update lockfile hashes after review (default false)"},
                "timeout_sec": {"type": "number", "description": "Transport timeout in seconds (default 10)"},
            },
            "required": ["server_id"],
        },
    },
    {
        "name": "hub_call_tool",
        "description": "Invoke a tool on a registered external MCP server with RBAC policy enforcement and Guardrails inspection.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "server_id": {"type": "string", "description": "Server ID or name"},
                "tool_name": {"type": "string", "description": "Remote MCP tool name"},
                "arguments": {"type": "object", "description": "Tool arguments object"},
                "timeout_sec": {"type": "number"},
            },
            "required": ["server_id", "tool_name"],
        },
    },
    # --- Security, Vault & Router Cost Governance (23-25) ---
    {
        "name": "guardrails_inspect",
        "description": "Inspect text and optional tool invocations for Unicode smuggling, Base64 payloads, prompt injection risk, reversible PII redaction, and RBAC compliance.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string"},
                "redact_pii": {"type": "boolean"},
                "block_threshold": {"type": "integer", "minimum": 1, "maximum": 100},
                "tool_name": {"type": "string"},
                "tool_arguments": {"type": "object"},
                "rbac_allow": {"type": "array", "items": {"type": "string"}},
                "rbac_deny": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["text"],
        },
    },
    {
        "name": "vault_status",
        "description": "Return masked status of BYOK LLM provider credentials, env-var precedence sources, and Fernet vault health.",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "router_cost_report",
        "description": "Aggregate LLM token usage, USD spend, per-node-type breakdown, failover chain, and pricing catalog.",
        "inputSchema": {
            "type": "object",
            "properties": {},
        },
    },
    # --- Eval Arena & Self-Benchmark (26-28) ---
    {
        "name": "eval_run_suite",
        "description": "Execute a deterministic eval suite with pass@k, pass^k, and seeded 95% bootstrap confidence intervals.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "suite_name": {"type": "string"},
                "suite_yaml": {"type": "string"},
                "suite": {"type": "object"},
                "model": {"type": "string"},
                "trials": {"type": "integer", "minimum": 1, "maximum": 10},
                "seed": {"type": "integer"},
            },
        },
    },
    {
        "name": "eval_compare_runs",
        "description": "Compare two Eval Arena runs using a paired sign-flip permutation p-value test and per-case diff.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "baseline_run_id": {"type": "string"},
                "candidate_run_id": {"type": "string"},
                "seed": {"type": "integer"},
            },
            "required": ["baseline_run_id", "candidate_run_id"],
        },
    },
    {
        "name": "benchmark_self",
        "description": "Run isolated real-time micro-benchmarks across DAG execution, Hybrid Memory RRF, Guardrails scanning, and MCP JSON-RPC dispatch.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "dag_iterations": {"type": "integer", "minimum": 5, "maximum": 100},
                "memory_docs": {"type": "integer", "minimum": 20, "maximum": 500},
                "memory_queries": {"type": "integer", "minimum": 10, "maximum": 200},
                "guardrails_scans": {"type": "integer", "minimum": 20, "maximum": 1000},
                "mcp_calls": {"type": "integer", "minimum": 20, "maximum": 500},
            },
        },
    },
]

assert len(TOOL_DEFINITIONS) == 28, f"Expected exactly 28 MCP tools, found {len(TOOL_DEFINITIONS)}"


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "workflow"


class NexusMcpServer:
    """JSON-RPC 2.0 Native 28-Tool MCP Server supporting stdio and HTTP transports."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = db_path
        self._tool_names = {t["name"] for t in TOOL_DEFINITIONS}

    def list_tools(self) -> list[dict[str, Any]]:
        return list(TOOL_DEFINITIONS)

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """Execute one of the 28 native tools against live Nexus services."""
        args = arguments or {}
        if name not in self._tool_names:
            raise KeyError(f"Unknown MCP tool: '{name}'")

        if name == "benchmark_self":
            return run_self_benchmark(
                dag_iterations=int(args.get("dag_iterations", 25)),
                memory_docs=int(args.get("memory_docs", 100)),
                memory_queries=int(args.get("memory_queries", 50)),
                guardrails_scans=int(args.get("guardrails_scans", 200)),
                mcp_calls=int(args.get("mcp_calls", 100)),
            )

        if name == "guardrails_inspect":
            return inspect_payload(
                str(args.get("text", "")),
                redact=bool(args.get("redact_pii", True)),
                block_threshold=int(args.get("block_threshold", 60)),
                tool_name=args.get("tool_name"),
                tool_arguments=args.get("tool_arguments"),
                rbac_allow=args.get("rbac_allow"),
                rbac_deny=args.get("rbac_deny"),
            )

        if name == "validate_workflow_dag":
            dag_obj = args.get("dag")
            if args.get("yaml_source"):
                dag_obj = parse_workflow_yaml(str(args["yaml_source"]))["dag"]
            return validate_dag(dag_obj or {})

        with session_scope(self.db_path) as db:
            # --- Workflows ---
            if name == "list_workflows":
                rows = db.query(Workflow).order_by(Workflow.updated_at.desc()).all()
                tag_filter = args.get("tag")
                result = []
                for wf in rows:
                    item = serialize_workflow(wf)
                    if tag_filter and tag_filter not in item["tags"]:
                        continue
                    item["node_count"] = len(item["dag"].get("nodes", []))
                    item["edge_count"] = len(item["dag"].get("edges", []))
                    result.append(item)
                return {"count": len(result), "workflows": result}

            if name == "get_workflow":
                wf = WorkflowEngine(db).get_workflow(str(args["workflow_id"]))
                return serialize_workflow(wf)

            if name == "create_workflow":
                if args.get("yaml_source"):
                    parsed = parse_workflow_yaml(str(args["yaml_source"]))
                    wf_name = args.get("name") or parsed["name"]
                    slug = args.get("slug") or parsed["slug"] or _slugify(wf_name)
                    desc = args.get("description") if args.get("description") is not None else parsed["description"]
                    version = args.get("version") or parsed["version"]
                    tags = args.get("tags") if args.get("tags") is not None else parsed["tags"]
                    dag_obj = parsed["dag"]
                    yaml_src = str(args["yaml_source"])
                else:
                    wf_name = str(args.get("name") or "Untitled Workflow")
                    slug = str(args.get("slug") or _slugify(wf_name))
                    desc = str(args.get("description") or "")
                    version = str(args.get("version") or "1.0.0")
                    tags = list(args.get("tags") or [])
                    dag_obj = args.get("dag") or {}
                    yaml_src = workflow_to_yaml(
                        {"slug": slug, "name": wf_name, "description": desc, "version": version, "tags": tags, "dag": dag_obj}
                    )
                val = validate_dag(dag_obj)
                if not val["valid"]:
                    raise ValueError(f"Invalid DAG: {val['errors']}")
                if db.query(Workflow).filter(Workflow.slug == slug).first() is not None:
                    raise ValueError(f"Workflow slug '{slug}' already exists")
                wf = Workflow(
                    slug=slug,
                    name=wf_name,
                    description=desc,
                    version=version,
                    tags_json=json.dumps(tags),
                    dag_json=json.dumps(dag_obj),
                    yaml_source=yaml_src,
                    created_at=utcnow(),
                    updated_at=utcnow(),
                )
                db.add(wf)
                db.commit()
                db.refresh(wf)
                return serialize_workflow(wf)

            if name == "run_workflow":
                return WorkflowEngine(db).run_workflow(
                    str(args["workflow_id"]),
                    input_data=args.get("input") or {},
                    trigger_source=str(args.get("trigger_source") or "mcp"),
                    budget_usd=float(args["budget_usd"]) if args.get("budget_usd") is not None else None,
                )

            if name == "export_workflow_yaml":
                wf = WorkflowEngine(db).get_workflow(str(args["workflow_id"]))
                wf_dict = serialize_workflow(wf)
                yaml_text = wf.yaml_source.strip() or workflow_to_yaml(wf_dict)
                return {"workflow_id": wf.id, "slug": wf.slug, "yaml": yaml_text}

            # --- Runs, Traces, Time-Travel & HITL ---
            if name == "list_runs":
                q = db.query(WorkflowRun)
                if args.get("workflow_id"):
                    wf = WorkflowEngine(db).get_workflow(str(args["workflow_id"]))
                    q = q.filter(WorkflowRun.workflow_id == wf.id)
                if args.get("status"):
                    q = q.filter(WorkflowRun.status == str(args["status"]))
                limit = max(1, min(100, int(args.get("limit", 25))))
                rows = q.order_by(WorkflowRun.created_at.desc()).limit(limit).all()
                return {"count": len(rows), "runs": [serialize_run(r) for r in rows]}

            if name == "get_run_trace":
                return WorkflowEngine(db).get_run_trace(str(args["run_id"]))

            if name == "replay_from_node":
                return WorkflowEngine(db).replay_from_node(
                    str(args["run_id"]),
                    from_node_id=str(args["from_node_id"]),
                    override_inputs=args.get("override_inputs") or {},
                    override_context=args.get("override_context") or {},
                )

            if name == "list_pending_approvals":
                status_filter = str(args.get("status", "pending")).strip().lower()
                q = db.query(ApprovalRequest)
                if status_filter != "all":
                    q = q.filter(ApprovalRequest.status == status_filter)
                rows = q.order_by(ApprovalRequest.created_at.desc()).all()
                return {"count": len(rows), "approvals": [serialize_approval(a) for a in rows]}

            if name == "approve_run":
                return WorkflowEngine(db).resolve_approval(
                    str(args["approval_id"]),
                    decision="approved",
                    reviewer_note=str(args.get("reviewer_note", "")),
                    override_payload=args.get("override_payload"),
                )

            if name == "reject_run":
                return WorkflowEngine(db).resolve_approval(
                    str(args["approval_id"]),
                    decision="rejected",
                    reviewer_note=str(args.get("reviewer_note", "")),
                )

            # --- Hybrid Memory & Knowledge Graph ---
            if name == "memory_write":
                return HybridMemoryStore(db).write(
                    namespace=str(args.get("namespace", "semantic")),
                    title=str(args["title"]),
                    content=str(args["content"]),
                    tags=list(args.get("tags") or []),
                    metadata=dict(args.get("metadata") or {}),
                    importance=float(args.get("importance", 0.5)),
                )

            if name == "memory_search_hybrid":
                hits = HybridMemoryStore(db).search_hybrid(
                    query=str(args["query"]),
                    namespace=args.get("namespace"),
                    top_k=int(args.get("top_k", 8)),
                    alpha=float(args.get("alpha", 0.5)),
                )
                return {"query": str(args["query"]), "count": len(hits), "hits": hits}

            if name == "memory_link":
                return HybridMemoryStore(db).link_memories(
                    source_id=str(args["source_id"]),
                    target_id=str(args["target_id"]),
                    relation=str(args["relation"]),
                    weight=float(args.get("weight", 1.0)),
                )

            if name == "memory_graph_neighbors":
                return HybridMemoryStore(db).get_neighbors(
                    memory_id=str(args["memory_id"]),
                    depth=int(args.get("depth", 2)),
                )

            if name == "memory_delete":
                deleted = HybridMemoryStore(db).delete_memory(str(args["memory_id"]))
                return {"memory_id": str(args["memory_id"]), "deleted": deleted}

            if name == "memory_stats":
                return HybridMemoryStore(db).get_stats()

            # --- Universal MCP Hub ---
            if name == "hub_list_servers":
                servers = McpHub(db).list_servers()
                return {"count": len(servers), "servers": servers}

            if name == "hub_register_server":
                return McpHub(db).register_server(
                    name=str(args["name"]),
                    transport=str(args.get("transport", "stdio")),
                    command=args.get("command"),
                    url=args.get("url"),
                    enabled=bool(args.get("enabled", True)),
                    rbac_allow=args.get("rbac_allow"),
                    rbac_deny=args.get("rbac_deny"),
                    auto_audit=bool(args.get("auto_audit", False)),
                )

            if name == "hub_audit_tools":
                return McpHub(db).audit_server(
                    str(args["server_id"]),
                    accept_updates=bool(args.get("accept_updates", False)),
                    timeout_sec=float(args.get("timeout_sec", 10.0)),
                )

            if name == "hub_call_tool":
                return McpHub(db).call_tool(
                    str(args["server_id"]),
                    str(args["tool_name"]),
                    args.get("arguments") or {},
                    timeout_sec=float(args.get("timeout_sec", 15.0)),
                )

            # --- Vault & Router Cost ---
            if name == "vault_status":
                return get_vault_status(db)

            if name == "router_cost_report":
                return get_router_cost_report(db)

            # --- Eval Arena ---
            if name == "eval_run_suite":
                return EvalArena(db).run_suite(
                    suite=args.get("suite"),
                    suite_yaml=args.get("suite_yaml"),
                    suite_name_override=args.get("suite_name"),
                    model_override=args.get("model"),
                    trials=int(args.get("trials", 1)),
                    seed=int(args.get("seed", 42)),
                )

            if name == "eval_compare_runs":
                return EvalArena(db).compare_runs(
                    baseline_run_id=str(args["baseline_run_id"]),
                    candidate_run_id=str(args["candidate_run_id"]),
                    seed=int(args.get("seed", 42)),
                )

        raise KeyError(f"Unhandled MCP tool: '{name}'")

    def handle_message(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        """Process a single JSON-RPC 2.0 MCP message and return a response dict (or None for notifications)."""
        if not isinstance(payload, dict) or payload.get("jsonrpc") != "2.0":
            return {
                "jsonrpc": "2.0",
                "id": payload.get("id") if isinstance(payload, dict) else None,
                "error": {"code": -32600, "message": "Invalid JSON-RPC 2.0 request"},
            }

        msg_id = payload.get("id")
        method = str(payload.get("method", ""))
        params = payload.get("params") or {}

        # Notifications have no 'id' and must not elicit a response
        if msg_id is None and method.startswith("notifications/"):
            return None

        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": False}},
                    "serverInfo": {"name": "nexus-agent-os", "version": "1.0.0"},
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

        if method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {"tools": self.list_tools()},
            }

        if method == "tools/call":
            if not isinstance(params, dict) or not params.get("name"):
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32602, "message": "tools/call requires params.name"},
                }
            tool_name = str(params["name"])
            tool_args = params.get("arguments") or {}
            if tool_name not in self._tool_names:
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "error": {"code": -32601, "message": f"Unknown tool: {tool_name}"},
                }
            try:
                result_data = self.call_tool(tool_name, tool_args)
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [
                            {
                                "type": "text",
                                "text": json.dumps(result_data, ensure_ascii=False, default=str),
                            }
                        ],
                        "structuredContent": result_data,
                        "isError": False,
                    },
                }
            except Exception as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": msg_id,
                    "result": {
                        "content": [{"type": "text", "text": f"Error: {exc}"}],
                        "isError": True,
                    },
                }

        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def serve_stdio(self) -> None:
        """Run the MCP JSON-RPC 2.0 server over stdin/stdout (diagnostics restricted to stderr)."""
        init_db(self.db_path)
        with session_scope(self.db_path) as db:
            seed_initial_data(db)

        sys.stderr.write("[nexus-mcp] Started native 28-tool MCP server on stdio\n")
        sys.stderr.flush()

        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except json.JSONDecodeError as exc:
                err_resp = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
                sys.stdout.write(json.dumps(err_resp, ensure_ascii=False) + "\n")
                sys.stdout.flush()
                continue

            resp = self.handle_message(msg)
            if resp is not None:
                sys.stdout.write(json.dumps(resp, ensure_ascii=False, default=str) + "\n")
                sys.stdout.flush()
