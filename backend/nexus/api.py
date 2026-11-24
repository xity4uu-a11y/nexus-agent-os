"""FastAPI Control Plane REST + SSE + HTTP MCP Server for Nexus Agent OS."""

from __future__ import annotations

import asyncio
import json
import os
import re
from contextlib import asynccontextmanager
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

from nexus import __version__
from nexus.config import get_cors_origins
from nexus.database import get_db, init_db, session_scope
from nexus.evals.arena import EvalArena, run_self_benchmark
from nexus.mcp_hub.hub import McpHub, McpHubError
from nexus.mcp_server.server import MCP_PROTOCOL_VERSION, NexusMcpServer, TOOL_DEFINITIONS
from nexus.memory.store import HybridMemoryStore
from nexus.models import (
    ApprovalRequest,
    EvalRunRecord,
    McpServerRecord,
    MemoryEdge,
    MemoryItem,
    VaultSetting,
    Workflow,
    WorkflowRun,
    utcnow,
)
from nexus.router.llm_router import LLMRouter, get_router_cost_report
from nexus.runtime.dag import validate_dag
from nexus.runtime.engine import (
    WorkflowEngine,
    WorkflowRuntimeError,
    parse_workflow_yaml,
    serialize_approval,
    serialize_run,
    serialize_workflow,
    workflow_to_yaml,
)
from nexus.runtime.events import EVENT_BUS
from nexus.runtime.triggers import verify_webhook_hmac
from nexus.schemas import (
    ApprovalDecisionRequest,
    EvalCompareRequest,
    EvalRunRequest,
    GuardrailsInspectRequest,
    McpAuditRequest,
    McpServerCreateRequest,
    McpToolCallRequest,
    MemoryLinkRequest,
    MemorySearchRequest,
    MemoryWriteRequest,
    ReplayRunRequest,
    RouterSettingsUpdateRequest,
    WorkflowCreateRequest,
    WorkflowRunRequest,
    WorkflowUpdateRequest,
    WorkflowValidateRequest,
)
from nexus.security.guardrails import inspect_payload
from nexus.security.vault import (
    PROVIDER_KEY_MAP,
    decrypt_value,
    delete_secret,
    get_vault_status,
    set_secret,
    set_setting,
)
from nexus.seed import seed_initial_data


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug or "workflow"


def create_app() -> FastAPI:
    """Create and configure the FastAPI Nexus Agent OS Control Plane."""

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        init_db()
        with session_scope() as db:
            seed_initial_data(db)
        yield

    app = FastAPI(
        title="Nexus Agent OS Control Plane",
        version=__version__,
        description="Local-first Durable Multi-Agent Operating System, Hybrid RRF Memory, Universal MCP Hub, and Native 28-Tool MCP Server.",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=get_cors_origins(),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # ------------------------------------------------------------------
    # Health, Overview & Native MCP HTTP Transport
    # ------------------------------------------------------------------
    @app.get("/api/health")
    def health(db: Session = Depends(get_db)) -> dict[str, Any]:
        wf_count = db.query(func.count(Workflow.id)).scalar() or 0
        return {
            "status": "ok",
            "service": "nexus-agent-os",
            "version": __version__,
            "mcp_protocol_version": MCP_PROTOCOL_VERSION,
            "mcp_tool_count": len(TOOL_DEFINITIONS),
            "workflows_loaded": int(wf_count),
        }

    @app.get("/api/overview")
    def overview(db: Session = Depends(get_db)) -> dict[str, Any]:
        wf_count = int(db.query(func.count(Workflow.id)).scalar() or 0)
        run_count = int(db.query(func.count(WorkflowRun.id)).scalar() or 0)
        pending_approvals = int(
            db.query(func.count(ApprovalRequest.id)).filter(ApprovalRequest.status == "pending").scalar() or 0
        )
        mem_count = int(db.query(func.count(MemoryItem.id)).scalar() or 0)
        edge_count = int(db.query(func.count(MemoryEdge.id)).scalar() or 0)
        mcp_count = int(db.query(func.count(McpServerRecord.id)).scalar() or 0)
        eval_count = int(db.query(func.count(EvalRunRecord.id)).scalar() or 0)

        status_rows = (
            db.query(WorkflowRun.status, func.count(WorkflowRun.id))
            .group_by(WorkflowRun.status)
            .all()
        )
        runs_by_status = {str(st): int(cnt) for st, cnt in status_rows}
        recent_runs = (
            db.query(WorkflowRun).order_by(WorkflowRun.created_at.desc()).limit(8).all()
        )
        cost_report = get_router_cost_report(db)
        vault = get_vault_status(db)

        return {
            "version": __version__,
            "counts": {
                "workflows": wf_count,
                "runs": run_count,
                "pending_approvals": pending_approvals,
                "memories": mem_count,
                "memory_edges": edge_count,
                "mcp_servers": mcp_count,
                "mcp_native_tools": len(TOOL_DEFINITIONS),
                "eval_runs": eval_count,
            },
            "runs_by_status": runs_by_status,
            "cost": {
                "total_cost_usd": cost_report["total_cost_usd"],
                "total_tokens": cost_report["total_tokens"],
                "default_model": cost_report["default_model"],
                "global_budget_usd": cost_report["global_budget_usd"],
            },
            "vault": {
                "encryption": vault["encryption"],
                "encrypted_secret_count": vault["encrypted_secret_count"],
            },
            "recent_runs": [serialize_run(r) for r in recent_runs],
        }

    @app.get("/api/mcp/tools")
    def list_mcp_tools() -> dict[str, Any]:
        return {
            "protocol_version": MCP_PROTOCOL_VERSION,
            "count": len(TOOL_DEFINITIONS),
            "tools": TOOL_DEFINITIONS,
        }

    @app.post("/mcp")
    async def mcp_http_endpoint(request: Request) -> Response:
        try:
            payload = await request.json()
        except Exception as exc:
            err = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            return Response(content=json.dumps(err), media_type="application/json", status_code=400)

        server = NexusMcpServer()
        if isinstance(payload, list):
            responses = []
            for item in payload:
                resp = server.handle_message(item)
                if resp is not None:
                    responses.append(resp)
            return Response(content=json.dumps(responses, default=str), media_type="application/json")

        resp = server.handle_message(payload)
        if resp is None:
            return Response(status_code=204)
        return Response(content=json.dumps(resp, default=str), media_type="application/json")

    # ------------------------------------------------------------------
    # Workflows & Webhooks
    # ------------------------------------------------------------------
    @app.get("/api/workflows")
    def list_workflows(tag: str | None = None, db: Session = Depends(get_db)) -> dict[str, Any]:
        rows = db.query(Workflow).order_by(Workflow.updated_at.desc()).all()
        items = []
        for wf in rows:
            d = serialize_workflow(wf)
            if tag and tag not in d["tags"]:
                continue
            d["node_count"] = len(d["dag"].get("nodes", []))
            d["edge_count"] = len(d["dag"].get("edges", []))
            items.append(d)
        return {"count": len(items), "workflows": items}

    @app.post("/api/workflows", status_code=201)
    def create_workflow(req: WorkflowCreateRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
        if req.yaml_source:
            parsed = parse_workflow_yaml(req.yaml_source)
            name = req.name or parsed["name"]
            slug = req.slug or parsed["slug"] or _slugify(name)
            description = req.description or parsed["description"]
            version = req.version or parsed["version"]
            tags = req.tags or parsed["tags"]
            dag_obj = req.dag or parsed["dag"]
            yaml_src = req.yaml_source
        else:
            name = req.name
            slug = req.slug or _slugify(name)
            description = req.description
            version = req.version
            tags = req.tags
            dag_obj = req.dag or {}
            yaml_src = workflow_to_yaml(
                {
                    "slug": slug,
                    "name": name,
                    "description": description,
                    "version": version,
                    "tags": tags,
                    "dag": dag_obj,
                }
            )

        val = validate_dag(dag_obj)
        if not val["valid"]:
            raise HTTPException(status_code=422, detail={"message": "Invalid workflow DAG", "errors": val["errors"]})

        if db.query(Workflow).filter(Workflow.slug == slug).first() is not None:
            raise HTTPException(status_code=409, detail=f"Workflow with slug '{slug}' already exists")

        wf = Workflow(
            slug=slug,
            name=name,
            description=description,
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

    @app.post("/api/workflows/validate")
    def validate_workflow_endpoint(req: WorkflowValidateRequest) -> dict[str, Any]:
        dag_obj = req.dag
        if req.yaml_source:
            try:
                dag_obj = parse_workflow_yaml(req.yaml_source)["dag"]
            except Exception as exc:
                return {
                    "valid": False,
                    "errors": [str(exc)],
                    "warnings": [],
                    "topological_order": [],
                    "node_count": 0,
                    "edge_count": 0,
                }
        return validate_dag(dag_obj or {})

    @app.get("/api/workflows/{workflow_id}")
    def get_workflow(workflow_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
        try:
            wf = WorkflowEngine(db).get_workflow(workflow_id)
        except WorkflowRuntimeError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return serialize_workflow(wf)

    @app.put("/api/workflows/{workflow_id}")
    def update_workflow(workflow_id: str, req: WorkflowUpdateRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
        try:
            wf = WorkflowEngine(db).get_workflow(workflow_id)
        except WorkflowRuntimeError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        if req.yaml_source is not None:
            parsed = parse_workflow_yaml(req.yaml_source)
            dag_obj = req.dag if req.dag is not None else parsed["dag"]
            val = validate_dag(dag_obj)
            if not val["valid"]:
                raise HTTPException(status_code=422, detail={"message": "Invalid DAG", "errors": val["errors"]})
            wf.dag_json = json.dumps(dag_obj)
            wf.yaml_source = req.yaml_source
            wf.name = req.name or parsed["name"] or wf.name
            wf.description = req.description if req.description is not None else parsed["description"]
            wf.version = req.version or parsed["version"] or wf.version
            if req.tags is not None:
                wf.tags_json = json.dumps(req.tags)
            elif parsed["tags"]:
                wf.tags_json = json.dumps(parsed["tags"])
        else:
            if req.dag is not None:
                val = validate_dag(req.dag)
                if not val["valid"]:
                    raise HTTPException(status_code=422, detail={"message": "Invalid DAG", "errors": val["errors"]})
                wf.dag_json = json.dumps(req.dag)
            if req.name is not None:
                wf.name = req.name
            if req.description is not None:
                wf.description = req.description
            if req.version is not None:
                wf.version = req.version
            if req.tags is not None:
                wf.tags_json = json.dumps(req.tags)
            wf.yaml_source = workflow_to_yaml(serialize_workflow(wf))

        wf.updated_at = utcnow()
        db.commit()
        db.refresh(wf)
        return serialize_workflow(wf)

    @app.delete("/api/workflows/{workflow_id}")
    def delete_workflow(workflow_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
        try:
            wf = WorkflowEngine(db).get_workflow(workflow_id)
        except WorkflowRuntimeError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        wf_id = wf.id
        db.delete(wf)
        db.commit()
        return {"deleted": True, "workflow_id": wf_id}

    @app.post("/api/workflows/{workflow_id}/run")
    def run_workflow(workflow_id: str, req: WorkflowRunRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
        try:
            return WorkflowEngine(db).run_workflow(
                workflow_id,
                input_data=req.input,
                trigger_source=req.trigger_source,
                budget_usd=req.budget_usd,
            )
        except WorkflowRuntimeError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/api/webhooks/{slug}")
    async def trigger_webhook(slug: str, request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
        try:
            wf = WorkflowEngine(db).get_workflow(slug)
        except WorkflowRuntimeError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        dag = json.loads(wf.dag_json or "{}")
        triggers = dag.get("triggers") or {}
        if triggers.get("webhook_enabled") is False:
            raise HTTPException(status_code=403, detail=f"Webhook trigger disabled for workflow '{wf.slug}'")

        raw_body = await request.body()

        # Resolve optional HMAC secret from VaultSetting or env
        secret_key_name = triggers.get("webhook_secret_key") or f"webhook_secret_{wf.slug}"
        secret_val = ""
        row = db.get(VaultSetting, secret_key_name)
        if row is not None and row.value:
            secret_val = decrypt_value(row.value)
        elif os.environ.get("NEXUS_WEBHOOK_SECRET"):
            secret_val = os.environ["NEXUS_WEBHOOK_SECRET"]

        if secret_val:
            sig = request.headers.get("X-Nexus-Signature-256") or request.headers.get("X-Hub-Signature-256") or ""
            if not verify_webhook_hmac(raw_body, sig, secret_val):
                raise HTTPException(status_code=401, detail="Invalid or missing HMAC-SHA256 webhook signature")

        try:
            payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=400, detail=f"Invalid JSON webhook body: {exc}") from exc

        return WorkflowEngine(db).run_workflow(wf.id, input_data=payload, trigger_source="webhook")

    # ------------------------------------------------------------------
    # Runs, Traces, SSE Stream & Time-Travel Replay
    # ------------------------------------------------------------------
    @app.get("/api/runs")
    def list_runs(
        workflow_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
        db: Session = Depends(get_db),
    ) -> dict[str, Any]:
        q = db.query(WorkflowRun)
        if workflow_id:
            try:
                wf = WorkflowEngine(db).get_workflow(workflow_id)
                q = q.filter(WorkflowRun.workflow_id == wf.id)
            except WorkflowRuntimeError:
                return {"count": 0, "runs": []}
        if status:
            q = q.filter(WorkflowRun.status == status)
        rows = q.order_by(WorkflowRun.created_at.desc()).limit(max(1, min(200, limit))).all()
        return {"count": len(rows), "runs": [serialize_run(r) for r in rows]}

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
        try:
            run = WorkflowEngine(db).get_run(run_id)
        except WorkflowRuntimeError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return serialize_run(run)

    @app.get("/api/runs/{run_id}/trace")
    def get_run_trace(run_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
        try:
            return WorkflowEngine(db).get_run_trace(run_id)
        except WorkflowRuntimeError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/runs/{run_id}/stream")
    async def stream_run_events(run_id: str, request: Request, db: Session = Depends(get_db)) -> StreamingResponse:
        try:
            initial_trace = WorkflowEngine(db).get_run_trace(run_id)
        except WorkflowRuntimeError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

        terminal_states = {"completed", "failed", "cancelled", "awaiting_approval"}

        async def _event_generator():
            yield f"event: snapshot\ndata: {json.dumps(initial_trace, default=str)}\n\n"
            history = EVENT_BUS.get_history(run_id)
            for ev in history:
                yield f"event: {ev['event']}\ndata: {json.dumps(ev, default=str)}\n\n"

            if initial_trace["run"]["status"] in terminal_states:
                yield f"event: done\ndata: {json.dumps({'run_id': run_id, 'status': initial_trace['run']['status']})}\n\n"
                return

            q, _ = EVENT_BUS.subscribe(run_id)
            try:
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        ev = await asyncio.wait_for(q.get(), timeout=10.0)
                        yield f"event: {ev['event']}\ndata: {json.dumps(ev, default=str)}\n\n"
                        if ev["event"] in {"run_completed", "run_failed", "run_cancelled", "approval_required"}:
                            yield f"event: done\ndata: {json.dumps({'run_id': run_id, 'event': ev['event']})}\n\n"
                            break
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
            finally:
                EVENT_BUS.unsubscribe(run_id, q)

        return StreamingResponse(_event_generator(), media_type="text/event-stream")

    @app.post("/api/runs/{run_id}/replay")
    def replay_run(run_id: str, req: ReplayRunRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
        try:
            return WorkflowEngine(db).replay_from_node(
                run_id,
                from_node_id=req.from_node_id,
                override_inputs=req.override_inputs,
                override_context=req.override_context,
            )
        except WorkflowRuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ------------------------------------------------------------------
    # Human-in-the-Loop (HITL) Approvals
    # ------------------------------------------------------------------
    @app.get("/api/approvals")
    def list_approvals(status: str | None = None, db: Session = Depends(get_db)) -> dict[str, Any]:
        q = db.query(ApprovalRequest)
        if status and status != "all":
            q = q.filter(ApprovalRequest.status == status)
        rows = q.order_by(ApprovalRequest.created_at.desc()).all()
        return {"count": len(rows), "approvals": [serialize_approval(a) for a in rows]}

    @app.post("/api/approvals/{approval_id}/approve")
    def approve_request(approval_id: str, req: ApprovalDecisionRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
        try:
            return WorkflowEngine(db).resolve_approval(
                approval_id,
                decision="approved",
                reviewer_note=req.reviewer_note,
                override_payload=req.override_payload,
            )
        except WorkflowRuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/approvals/{approval_id}/reject")
    def reject_request(approval_id: str, req: ApprovalDecisionRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
        try:
            return WorkflowEngine(db).resolve_approval(
                approval_id,
                decision="rejected",
                reviewer_note=req.reviewer_note,
                override_payload=req.override_payload,
            )
        except WorkflowRuntimeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ------------------------------------------------------------------
    # Hybrid Long-Term Memory & Knowledge Graph
    # ------------------------------------------------------------------
    @app.get("/api/memory")
    def list_memories(namespace: str | None = None, limit: int = 100, db: Session = Depends(get_db)) -> dict[str, Any]:
        store = HybridMemoryStore(db)
        items = store.list_memories(namespace=namespace, limit=limit)
        return {"count": len(items), "items": items, "stats": store.get_stats()}

    @app.post("/api/memory", status_code=201)
    def write_memory(req: MemoryWriteRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
        try:
            return HybridMemoryStore(db).write(
                namespace=req.namespace,
                title=req.title,
                content=req.content,
                tags=req.tags,
                metadata=req.metadata,
                importance=req.importance,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @app.post("/api/memory/search")
    def search_memory(req: MemorySearchRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
        hits = HybridMemoryStore(db).search_hybrid(
            query=req.query,
            namespace=req.namespace,
            top_k=req.top_k,
            alpha=req.alpha,
        )
        return {"query": req.query, "count": len(hits), "hits": hits}

    @app.post("/api/memory/link", status_code=201)
    def link_memory(req: MemoryLinkRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
        try:
            return HybridMemoryStore(db).link_memories(
                source_id=req.source_id,
                target_id=req.target_id,
                relation=req.relation,
                weight=req.weight,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/memory/graph")
    def memory_graph(
        namespace: str | None = None,
        root_id: str | None = None,
        depth: int = 2,
        limit: int = 200,
        db: Session = Depends(get_db),
    ) -> dict[str, Any]:
        store = HybridMemoryStore(db)
        if root_id:
            try:
                return store.get_neighbors(root_id, depth=depth)
            except ValueError as exc:
                raise HTTPException(status_code=404, detail=str(exc)) from exc
        return store.get_graph_snapshot(namespace=namespace, limit=limit)

    @app.delete("/api/memory/{memory_id}")
    def delete_memory(memory_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
        deleted = HybridMemoryStore(db).delete_memory(memory_id)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"Memory '{memory_id}' not found")
        return {"deleted": True, "memory_id": memory_id}

    # ------------------------------------------------------------------
    # Universal MCP Hub
    # ------------------------------------------------------------------
    @app.get("/api/hub/servers")
    def list_hub_servers(db: Session = Depends(get_db)) -> dict[str, Any]:
        servers = McpHub(db).list_servers()
        return {"count": len(servers), "servers": servers}

    @app.post("/api/hub/servers", status_code=201)
    def register_hub_server(req: McpServerCreateRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
        try:
            return McpHub(db).register_server(
                name=req.name,
                transport=req.transport,
                command=req.command,
                url=req.url,
                enabled=req.enabled,
                rbac_allow=req.rbac_allow,
                rbac_deny=req.rbac_deny,
                auto_audit=req.auto_audit,
            )
        except McpHubError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/hub/servers/{server_id}/audit")
    def audit_hub_server(server_id: str, req: McpAuditRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
        try:
            return McpHub(db).audit_server(
                server_id,
                accept_updates=req.accept_updates,
                timeout_sec=req.timeout_sec,
            )
        except McpHubError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/hub/servers/{server_id}/call")
    def call_hub_server_tool(server_id: str, req: McpToolCallRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
        try:
            return McpHub(db).call_tool(
                server_id,
                req.tool_name,
                req.arguments,
                timeout_sec=req.timeout_sec,
            )
        except McpHubError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.delete("/api/hub/servers/{server_id}")
    def delete_hub_server(server_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
        deleted = McpHub(db).delete_server(server_id)
        if not deleted:
            raise HTTPException(status_code=404, detail=f"MCP server '{server_id}' not found")
        return {"deleted": True, "server_id": server_id}

    # ------------------------------------------------------------------
    # Guardrails & Router/Vault Settings
    # ------------------------------------------------------------------
    @app.post("/api/guardrails/inspect")
    def guardrails_inspect_endpoint(req: GuardrailsInspectRequest) -> dict[str, Any]:
        return inspect_payload(
            req.text,
            redact=req.redact_pii,
            block_threshold=req.block_threshold,
            tool_name=req.tool_name,
            tool_arguments=req.tool_arguments,
            rbac_allow=req.rbac_allow,
            rbac_deny=req.rbac_deny,
        )

    @app.get("/api/settings/router")
    def get_router_settings(db: Session = Depends(get_db)) -> dict[str, Any]:
        vault = get_vault_status(db)
        router = LLMRouter(db)
        cost = get_router_cost_report(db)
        return {
            "default_model": router.get_default_model(),
            "failover_chain": router.get_failover_chain(),
            "global_budget_usd": router.get_global_budget_usd(),
            "vault": vault,
            "cost_report": cost,
        }

    @app.put("/api/settings/router")
    def update_router_settings(req: RouterSettingsUpdateRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
        for provider, raw_key in req.provider_keys.items():
            spec = PROVIDER_KEY_MAP.get(provider.lower())
            if spec and raw_key.strip():
                set_secret(db, spec["vault_key"], raw_key.strip())
        for provider in req.delete_keys:
            spec = PROVIDER_KEY_MAP.get(provider.lower())
            if spec:
                delete_secret(db, spec["vault_key"])
        if req.ollama_base_url is not None:
            set_setting(db, "ollama_base_url", req.ollama_base_url.strip())
        if req.default_model is not None:
            set_setting(db, "router_default_model", req.default_model.strip())
        if req.failover_chain is not None:
            set_setting(db, "router_failover_chain", req.failover_chain)
        if req.global_budget_usd is not None:
            set_setting(db, "router_global_budget_usd", float(req.global_budget_usd))

        return get_router_settings(db)

    # ------------------------------------------------------------------
    # Eval Arena & Self-Benchmark
    # ------------------------------------------------------------------
    @app.get("/api/evals")
    def list_evals(limit: int = 50, db: Session = Depends(get_db)) -> dict[str, Any]:
        runs = EvalArena(db).list_runs(limit=limit)
        return {"count": len(runs), "eval_runs": runs}

    @app.post("/api/evals/run")
    def run_eval_suite(req: EvalRunRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
        try:
            return EvalArena(db).run_suite(
                suite=req.suite,
                suite_yaml=req.suite_yaml,
                suite_name_override=req.suite_name,
                model_override=req.model,
                trials=req.trials,
                seed=req.seed,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/evals/compare")
    def compare_eval_runs(req: EvalCompareRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
        try:
            return EvalArena(db).compare_runs(
                baseline_run_id=req.baseline_run_id,
                candidate_run_id=req.candidate_run_id,
                seed=req.seed,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/benchmark")
    def run_benchmark_endpoint() -> dict[str, Any]:
        return run_self_benchmark()

    return app


app = create_app()
