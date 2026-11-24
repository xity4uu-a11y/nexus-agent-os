"""Durable DAG workflow execution engine with HITL checkpointing, tracing, and time-travel replay."""

from __future__ import annotations

import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import yaml
from sqlalchemy.orm import Session

from nexus.database import session_scope
from nexus.memory.store import HybridMemoryStore
from nexus.models import (
    ApprovalRequest,
    NodeExecution,
    TraceSpan,
    Workflow,
    WorkflowRun,
    new_id,
    utcnow,
)
from nexus.router.llm_router import BudgetExceededError, LLMRouter, extract_json_object
from nexus.runtime.dag import get_downstream_nodes, render_template, resolve_path, validate_dag
from nexus.runtime.events import EVENT_BUS
from nexus.runtime.tools import BUILTIN_TOOL_REGISTRY, execute_tool
from nexus.security.guardrails import evaluate_tool_policy, inspect_payload
from nexus.security.vault import scrub_secrets


class WorkflowRuntimeError(RuntimeError):
    """Raised when a workflow definition, run, or approval operation fails."""


def serialize_workflow(wf: Workflow) -> dict[str, Any]:
    return {
        "id": wf.id,
        "slug": wf.slug,
        "name": wf.name,
        "description": wf.description,
        "version": wf.version,
        "tags": json.loads(wf.tags_json or "[]"),
        "dag": json.loads(wf.dag_json or "{}"),
        "yaml_source": wf.yaml_source,
        "created_at": wf.created_at.isoformat() if wf.created_at else None,
        "updated_at": wf.updated_at.isoformat() if wf.updated_at else None,
    }


def serialize_run(run: WorkflowRun) -> dict[str, Any]:
    return {
        "id": run.id,
        "workflow_id": run.workflow_id,
        "status": run.status,
        "trigger_source": run.trigger_source,
        "input": json.loads(run.input_json or "{}"),
        "output": json.loads(run.output_json or "{}"),
        "total_prompt_tokens": run.total_prompt_tokens,
        "total_completion_tokens": run.total_completion_tokens,
        "total_cost_usd": round(float(run.total_cost_usd or 0.0), 8),
        "duration_ms": round(float(run.duration_ms or 0.0), 3),
        "parent_run_id": run.parent_run_id,
        "forked_from_node": run.forked_from_node,
        "error": run.error,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "completed_at": run.completed_at.isoformat() if run.completed_at else None,
        "created_at": run.created_at.isoformat() if run.created_at else None,
    }


def serialize_node_execution(ne: NodeExecution) -> dict[str, Any]:
    return {
        "id": ne.id,
        "run_id": ne.run_id,
        "node_id": ne.node_id,
        "node_type": ne.node_type,
        "status": ne.status,
        "attempt": ne.attempt,
        "input": json.loads(ne.input_json or "{}"),
        "output": json.loads(ne.output_json or "{}"),
        "prompt_tokens": ne.prompt_tokens,
        "completion_tokens": ne.completion_tokens,
        "cost_usd": round(float(ne.cost_usd or 0.0), 8),
        "duration_ms": round(float(ne.duration_ms or 0.0), 3),
        "error": ne.error,
        "started_at": ne.started_at.isoformat() if ne.started_at else None,
        "completed_at": ne.completed_at.isoformat() if ne.completed_at else None,
    }


def serialize_span(sp: TraceSpan) -> dict[str, Any]:
    return {
        "id": sp.id,
        "run_id": sp.run_id,
        "parent_span_id": sp.parent_span_id,
        "node_id": sp.node_id,
        "span_type": sp.span_type,
        "name": sp.name,
        "status": sp.status,
        "attributes": json.loads(sp.attributes_json or "{}"),
        "started_at_ms": round(float(sp.started_at_ms or 0.0), 3),
        "duration_ms": round(float(sp.duration_ms or 0.0), 3),
    }


def serialize_approval(ap: ApprovalRequest) -> dict[str, Any]:
    return {
        "id": ap.id,
        "run_id": ap.run_id,
        "workflow_id": ap.workflow_id,
        "node_id": ap.node_id,
        "status": ap.status,
        "prompt": ap.prompt,
        "payload": json.loads(ap.payload_json or "{}"),
        "reviewer_note": ap.reviewer_note,
        "decided_at": ap.decided_at.isoformat() if ap.decided_at else None,
        "created_at": ap.created_at.isoformat() if ap.created_at else None,
    }


def workflow_to_yaml(wf_dict: dict[str, Any]) -> str:
    """Export a workflow dictionary cleanly to canonical YAML."""
    doc = {
        "slug": wf_dict.get("slug"),
        "name": wf_dict.get("name"),
        "description": wf_dict.get("description", ""),
        "version": wf_dict.get("version", "1.0.0"),
        "tags": wf_dict.get("tags", []),
        "dag": wf_dict.get("dag", {}),
    }
    return yaml.safe_dump(doc, sort_keys=False, allow_unicode=True)


def parse_workflow_yaml(yaml_source: str) -> dict[str, Any]:
    """Parse a workflow YAML specification into normalized metadata + DAG."""
    parsed = yaml.safe_load(yaml_source)
    if not isinstance(parsed, dict):
        raise WorkflowRuntimeError("Workflow YAML must define a top-level mapping")
    if "dag" in parsed and isinstance(parsed["dag"], dict):
        dag = parsed["dag"]
    else:
        dag = {
            "nodes": parsed.get("nodes", []),
            "edges": parsed.get("edges", []),
            "triggers": parsed.get("triggers", {}),
            "budget_usd": parsed.get("budget_usd", 5.0),
        }
    return {
        "slug": parsed.get("slug"),
        "name": parsed.get("name") or parsed.get("slug") or "Untitled Workflow",
        "description": parsed.get("description", ""),
        "version": str(parsed.get("version", "1.0.0")),
        "tags": parsed.get("tags", []),
        "dag": dag,
    }


def _evaluate_router_rule(rule: dict[str, Any], context: dict[str, Any]) -> bool:
    """Evaluate a deterministic router condition rule against workflow context."""
    op = str(rule.get("operator", "equals")).strip().lower()
    if op == "default":
        return True

    if "path" in rule and rule["path"]:
        actual = resolve_path(context, str(rule["path"]))
    elif "value" in rule:
        actual = render_template(rule["value"], context, preserve_types=True)
    else:
        actual = None

    expected = rule.get("expected")
    if isinstance(expected, str) and "{{" in expected:
        expected = render_template(expected, context, preserve_types=True)

    if op == "truthy":
        return bool(actual)
    if op == "falsy":
        return not bool(actual)
    if op == "equals":
        return str(actual).lower() == str(expected).lower() if isinstance(actual, str) and isinstance(expected, str) else actual == expected
    if op == "not_equals":
        return actual != expected
    if op == "contains":
        if isinstance(actual, (list, tuple, set)):
            return expected in actual
        return str(expected).lower() in str(actual or "").lower()
    if op == "in":
        return actual in (expected or [])
    if op == "regex":
        return bool(re.search(str(expected or ""), str(actual or "")))
    if op in {"gt", "gte", "lt", "lte"}:
        try:
            a_num = float(actual)
            e_num = float(expected)
        except (TypeError, ValueError):
            return False
        if op == "gt":
            return a_num > e_num
        if op == "gte":
            return a_num >= e_num
        if op == "lt":
            return a_num < e_num
        return a_num <= e_num
    return False


class WorkflowEngine:
    """Durable multi-agent DAG execution runtime with HITL, tracing, and time-travel."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def get_workflow(self, identifier: str) -> Workflow:
        wf = self.db.get(Workflow, identifier)
        if wf is None:
            wf = self.db.query(Workflow).filter(Workflow.slug == identifier).first()
        if wf is None:
            raise WorkflowRuntimeError(f"Workflow '{identifier}' not found")
        return wf

    def get_run(self, run_id: str) -> WorkflowRun:
        run = self.db.get(WorkflowRun, run_id)
        if run is None:
            raise WorkflowRuntimeError(f"WorkflowRun '{run_id}' not found")
        return run

    def get_run_trace(self, run_id: str) -> dict[str, Any]:
        """Return full run details, node executions, hierarchical trace spans, and approval requests."""
        run = self.get_run(run_id)
        wf = self.db.get(Workflow, run.workflow_id)
        nodes = (
            self.db.query(NodeExecution)
            .filter(NodeExecution.run_id == run_id)
            .order_by(NodeExecution.started_at.asc(), NodeExecution.id.asc())
            .all()
        )
        spans = (
            self.db.query(TraceSpan)
            .filter(TraceSpan.run_id == run_id)
            .order_by(TraceSpan.started_at_ms.asc(), TraceSpan.id.asc())
            .all()
        )
        approvals = (
            self.db.query(ApprovalRequest)
            .filter(ApprovalRequest.run_id == run_id)
            .order_by(ApprovalRequest.created_at.asc())
            .all()
        )
        child_runs = (
            self.db.query(WorkflowRun)
            .filter(WorkflowRun.parent_run_id == run_id)
            .order_by(WorkflowRun.created_at.asc())
            .all()
        )
        return {
            "run": serialize_run(run),
            "workflow": {
                "id": wf.id,
                "slug": wf.slug,
                "name": wf.name,
                "version": wf.version,
            }
            if wf
            else None,
            "node_executions": [serialize_node_execution(n) for n in nodes],
            "spans": [serialize_span(s) for s in spans],
            "approvals": [serialize_approval(a) for a in approvals],
            "child_runs": [
                {
                    "id": cr.id,
                    "forked_from_node": cr.forked_from_node,
                    "status": cr.status,
                    "created_at": cr.created_at.isoformat() if cr.created_at else None,
                }
                for cr in child_runs
            ],
        }

    def _record_span(
        self,
        *,
        run_id: str,
        parent_span_id: str | None,
        node_id: str | None,
        span_type: str,
        name: str,
        status: str,
        attributes: dict[str, Any],
        started_at_ms: float,
        duration_ms: float,
    ) -> TraceSpan:
        span = TraceSpan(
            id=new_id("sp"),
            run_id=run_id,
            parent_span_id=parent_span_id,
            node_id=node_id,
            span_type=span_type,
            name=name,
            status=status,
            attributes_json=json.dumps(attributes, default=str),
            started_at_ms=round(started_at_ms, 3),
            duration_ms=round(duration_ms, 3),
        )
        self.db.add(span)
        self.db.flush()
        return span

    def _is_node_active(
        self,
        node_id: str,
        incoming_edges: list[dict[str, Any]],
        completed_nodes: set[str],
        skipped_nodes: set[str],
        node_routes: dict[str, str],
        outgoing_by_source: dict[str, list[dict[str, Any]]],
    ) -> bool:
        """Determine whether at least one incoming edge activates node_id."""
        if not incoming_edges:
            return True

        for edge in incoming_edges:
            src = edge["source"]
            if src in skipped_nodes or src not in completed_nodes:
                continue
            cond = edge.get("condition")
            if cond is None or str(cond).strip() == "":
                return True
            selected = node_routes.get(src)
            if selected is not None:
                if str(cond).strip().lower() == str(selected).strip().lower():
                    return True
                if str(cond).strip().lower() == "default":
                    # Default edge activates only if no sibling edge explicitly matched selected route
                    siblings = outgoing_by_source.get(src, [])
                    explicit_match = any(
                        str(sib.get("condition", "")).strip().lower() == str(selected).strip().lower()
                        for sib in siblings
                        if sib.get("condition")
                    )
                    if not explicit_match:
                        return True
        return False

    def _execute_node(
        self,
        *,
        run: WorkflowRun,
        workflow: Workflow,
        node: dict[str, Any],
        context: dict[str, Any],
        root_span_id: str,
        run_budget: float,
        run_epoch_ms: float,
    ) -> tuple[str, dict[str, Any], int, int, float]:
        """Execute a single DAG node and return (status, output_dict, prompt_tokens, completion_tokens, cost_usd)."""
        node_id = node["id"]
        node_type = node["type"]
        config = node.get("config", {}) or {}
        now_rel_ms = max(0.0, time.time() * 1000.0 - run_epoch_ms)

        node_span = self._record_span(
            run_id=run.id,
            parent_span_id=root_span_id,
            node_id=node_id,
            span_type="node",
            name=f"{node_type}:{node.get('label') or node_id}",
            status="running",
            attributes={"node_type": node_type},
            started_at_ms=now_rel_ms,
            duration_ms=0.0,
        )
        t_node = time.perf_counter()

        try:
            if node_type == "trigger":
                defaults = config.get("defaults", {}) or {}
                merged = dict(defaults)
                merged.update(context.get("input", {}))
                output = {
                    "trigger_source": run.trigger_source,
                    "payload": merged,
                    **merged,
                }
                node_span.status = "ok"
                node_span.duration_ms = round((time.perf_counter() - t_node) * 1000.0, 3)
                return "completed", output, 0, 0, 0.0

            if node_type == "llm":
                system_prompt = render_template(str(config.get("system_prompt", "")), context, preserve_types=False)
                prompt = render_template(str(config.get("prompt", "")), context, preserve_types=False)

                if config.get("guardrails", True):
                    g_t0 = time.perf_counter()
                    guard = inspect_payload(
                        prompt,
                        redact=bool(config.get("redact_pii", False)),
                        block_threshold=int(config.get("block_threshold", 70)),
                    )
                    self._record_span(
                        run_id=run.id,
                        parent_span_id=node_span.id,
                        node_id=node_id,
                        span_type="guardrail",
                        name="guardrails:prompt_check",
                        status="blocked" if guard["verdict"] == "block" else "ok",
                        attributes={"verdict": guard["verdict"], "risk_score": guard["risk_score"], "pii_count": guard["pii_count"]},
                        started_at_ms=max(0.0, time.time() * 1000.0 - run_epoch_ms),
                        duration_ms=round((time.perf_counter() - g_t0) * 1000.0, 3),
                    )
                    if guard["verdict"] == "block" and bool(config.get("enforce_guardrails", False)):
                        raise WorkflowRuntimeError(f"Guardrails blocked LLM node '{node_id}' (risk_score={guard['risk_score']})")
                    if config.get("redact_pii", False):
                        prompt = guard["redacted_text"]

                messages: list[dict[str, str]] = []
                if system_prompt:
                    messages.append({"role": "system", "content": system_prompt})
                messages.append({"role": "user", "content": prompt})

                router = LLMRouter(self.db)
                l_start_ms = max(0.0, time.time() * 1000.0 - run_epoch_ms)
                resp = router.complete(
                    messages=messages,
                    model=config.get("model"),
                    fallback_models=config.get("fallback_models"),
                    temperature=float(config.get("temperature", 0.2)),
                    max_tokens=int(config.get("max_tokens", 1024)),
                    response_format=config.get("response_format"),
                    json_schema=config.get("json_schema"),
                    budget_usd=run_budget,
                    spent_usd=float(run.total_cost_usd or 0.0),
                )
                self._record_span(
                    run_id=run.id,
                    parent_span_id=node_span.id,
                    node_id=node_id,
                    span_type="llm",
                    name=f"llm:{resp.model}",
                    status="ok",
                    attributes={
                        "model": resp.model,
                        "provider": resp.provider,
                        "prompt_tokens": resp.prompt_tokens,
                        "completion_tokens": resp.completion_tokens,
                        "cost_usd": resp.cost_usd,
                        "repaired_json": resp.repaired_json,
                        "attempts": resp.attempts,
                    },
                    started_at_ms=l_start_ms,
                    duration_ms=resp.latency_ms,
                )
                output: dict[str, Any] = {
                    "text": resp.content,
                    "json": resp.parsed_json,
                    "model": resp.model,
                    "provider": resp.provider,
                    "prompt_tokens": resp.prompt_tokens,
                    "completion_tokens": resp.completion_tokens,
                    "cost_usd": resp.cost_usd,
                    "repaired_json": resp.repaired_json,
                    "attempts": resp.attempts,
                }
                if isinstance(resp.parsed_json, dict):
                    for k, v in resp.parsed_json.items():
                        if k not in output:
                            output[k] = v
                node_span.status = "ok"
                node_span.duration_ms = round((time.perf_counter() - t_node) * 1000.0, 3)
                return "completed", output, resp.prompt_tokens, resp.completion_tokens, resp.cost_usd

            if node_type == "tool":
                tool_name = str(config.get("tool_name", "")).strip()
                raw_args = config.get("arguments", {}) or {}
                if tool_name == "template_render" and isinstance(raw_args, dict):
                    rendered_vars = render_template(raw_args.get("variables", {}), context, preserve_types=True)
                    merged_vars = dict(context)
                    if isinstance(rendered_vars, dict):
                        merged_vars.update(rendered_vars)
                    rendered_args: Any = {
                        "template": str(raw_args.get("template", "")),
                        "variables": merged_vars,
                    }
                else:
                    rendered_args = render_template(raw_args, context, preserve_types=True)
                rbac_allow = config.get("rbac_allow", [])
                rbac_deny = config.get("rbac_deny", [])

                g_t0 = time.perf_counter()
                rbac = evaluate_tool_policy(
                    tool_name=tool_name,
                    arguments=rendered_args if isinstance(rendered_args, dict) else {},
                    allow_patterns=rbac_allow,
                    deny_patterns=rbac_deny,
                )
                self._record_span(
                    run_id=run.id,
                    parent_span_id=node_span.id,
                    node_id=node_id,
                    span_type="guardrail",
                    name=f"rbac:{tool_name}",
                    status="ok" if rbac["allowed"] else "blocked",
                    attributes=rbac,
                    started_at_ms=max(0.0, time.time() * 1000.0 - run_epoch_ms),
                    duration_ms=round((time.perf_counter() - g_t0) * 1000.0, 3),
                )
                if not rbac["allowed"]:
                    raise WorkflowRuntimeError(f"Tool '{tool_name}' blocked by RBAC/safety policy: {rbac['reason']}")

                t_call = time.perf_counter()
                t_start_ms = max(0.0, time.time() * 1000.0 - run_epoch_ms)
                tool_res = execute_tool(self.db, tool_name, rendered_args if isinstance(rendered_args, dict) else {})
                self._record_span(
                    run_id=run.id,
                    parent_span_id=node_span.id,
                    node_id=node_id,
                    span_type="tool",
                    name=f"tool:{tool_name}",
                    status="ok",
                    attributes={"tool_name": tool_name, "arguments": raw_args},
                    started_at_ms=t_start_ms,
                    duration_ms=round((time.perf_counter() - t_call) * 1000.0, 3),
                )
                output = {"tool_name": tool_name, "data": tool_res}
                if isinstance(tool_res, dict):
                    for k, v in tool_res.items():
                        if k not in ("tool_name", "data"):
                            output[k] = v
                    if "result" not in output:
                        output["result"] = tool_res
                else:
                    output["result"] = tool_res
                node_span.status = "ok"
                node_span.duration_ms = round((time.perf_counter() - t_node) * 1000.0, 3)
                return "completed", output, 0, 0, 0.0

            if node_type == "agent":
                goal = render_template(str(config.get("goal") or config.get("prompt", "")), context, preserve_types=False)
                system_prompt = render_template(
                    str(
                        config.get(
                            "system_prompt",
                            "You are a disciplined ReAct agent. Respond in JSON with either {thought, action, arguments} or {thought, final_answer}.",
                        )
                    ),
                    context,
                    preserve_types=False,
                )
                max_steps = max(1, min(10, int(config.get("max_steps", 4))))
                tool_names = list(config.get("tools", ["math_eval_safe", "text_transform"]))
                rbac_allow = config.get("rbac_allow", tool_names)
                rbac_deny = config.get("rbac_deny", [])

                tool_specs = [
                    {
                        "name": t,
                        "description": BUILTIN_TOOL_REGISTRY[t]["description"] if t in BUILTIN_TOOL_REGISTRY else f"External MCP tool {t}",
                    }
                    for t in tool_names
                ]

                messages = [
                    {"role": "system", "content": f"{system_prompt}\nAvailable tools: {json.dumps(tool_specs)}"},
                    {"role": "user", "content": goal},
                ]
                router = LLMRouter(self.db)
                total_pt = 0
                total_ct = 0
                total_cost = 0.0
                steps_log: list[dict[str, Any]] = []
                final_answer = ""

                for step_idx in range(1, max_steps + 1):
                    l_start_ms = max(0.0, time.time() * 1000.0 - run_epoch_ms)
                    resp = router.complete(
                        messages=messages,
                        model=config.get("model"),
                        fallback_models=config.get("fallback_models"),
                        temperature=float(config.get("temperature", 0.1)),
                        response_format="json",
                        available_tools=tool_specs,
                        budget_usd=run_budget,
                        spent_usd=float(run.total_cost_usd or 0.0) + total_cost,
                    )
                    total_pt += resp.prompt_tokens
                    total_ct += resp.completion_tokens
                    total_cost += resp.cost_usd
                    self._record_span(
                        run_id=run.id,
                        parent_span_id=node_span.id,
                        node_id=node_id,
                        span_type="llm",
                        name=f"agent:step_{step_idx}:{resp.model}",
                        status="ok",
                        attributes={"step": step_idx, "model": resp.model, "cost_usd": resp.cost_usd},
                        started_at_ms=l_start_ms,
                        duration_ms=resp.latency_ms,
                    )

                    parsed = resp.parsed_json
                    if not isinstance(parsed, dict):
                        try:
                            parsed = extract_json_object(resp.content)
                        except ValueError:
                            parsed = {"final_answer": resp.content}

                    thought = str(parsed.get("thought", ""))
                    if "final_answer" in parsed and parsed["final_answer"]:
                        final_answer = str(parsed["final_answer"])
                        steps_log.append({"step": step_idx, "thought": thought, "final_answer": final_answer})
                        break

                    action = str(parsed.get("action", "")).strip()
                    arguments = parsed.get("arguments", {})
                    if not action:
                        final_answer = resp.content
                        steps_log.append({"step": step_idx, "thought": thought, "final_answer": final_answer})
                        break

                    rbac = evaluate_tool_policy(
                        tool_name=action,
                        arguments=arguments if isinstance(arguments, dict) else {},
                        allow_patterns=rbac_allow,
                        deny_patterns=rbac_deny,
                    )
                    if not rbac["allowed"]:
                        observation = {"error": f"RBAC blocked tool '{action}': {rbac['reason']}"}
                        self._record_span(
                            run_id=run.id,
                            parent_span_id=node_span.id,
                            node_id=node_id,
                            span_type="guardrail",
                            name=f"agent:rbac_block:{action}",
                            status="blocked",
                            attributes=rbac,
                            started_at_ms=max(0.0, time.time() * 1000.0 - run_epoch_ms),
                            duration_ms=0.1,
                        )
                    else:
                        t_call = time.perf_counter()
                        t_start_ms = max(0.0, time.time() * 1000.0 - run_epoch_ms)
                        try:
                            observation = execute_tool(self.db, action, arguments if isinstance(arguments, dict) else {})
                            t_status = "ok"
                        except Exception as tool_exc:
                            observation = {"error": scrub_secrets(str(tool_exc))}
                            t_status = "error"
                        self._record_span(
                            run_id=run.id,
                            parent_span_id=node_span.id,
                            node_id=node_id,
                            span_type="tool",
                            name=f"agent:tool:{action}",
                            status=t_status,
                            attributes={"step": step_idx, "tool": action, "arguments": arguments},
                            started_at_ms=t_start_ms,
                            duration_ms=round((time.perf_counter() - t_call) * 1000.0, 3),
                        )

                    steps_log.append(
                        {
                            "step": step_idx,
                            "thought": thought,
                            "action": action,
                            "arguments": arguments,
                            "observation": observation,
                        }
                    )
                    messages.append({"role": "assistant", "content": resp.content})
                    messages.append({"role": "user", "content": f"OBSERVATION: {json.dumps(observation, default=str)}"})

                if not final_answer and steps_log:
                    final_answer = f"Agent completed {len(steps_log)} ReAct steps: {json.dumps(steps_log[-1].get('observation', {}), default=str)}"

                output = {
                    "final_answer": final_answer,
                    "steps": steps_log,
                    "step_count": len(steps_log),
                    "tools_used": [s["action"] for s in steps_log if "action" in s],
                }
                node_span.status = "ok"
                node_span.duration_ms = round((time.perf_counter() - t_node) * 1000.0, 3)
                return "completed", output, total_pt, total_ct, round(total_cost, 8)

            if node_type == "router":
                rules = config.get("rules", []) or []
                default_route = str(config.get("default_route", "default"))
                selected_route = default_route
                matched_rule = None
                for idx, rule in enumerate(rules):
                    if _evaluate_router_rule(rule, context):
                        selected_route = str(rule.get("route", default_route))
                        matched_rule = {"index": idx, **rule}
                        break
                context.setdefault("_node_routes", {})[node_id] = selected_route
                output = {
                    "route": selected_route,
                    "matched_rule": matched_rule,
                }
                node_span.status = "ok"
                node_span.attributes_json = json.dumps({"node_type": "router", "route": selected_route})
                node_span.duration_ms = round((time.perf_counter() - t_node) * 1000.0, 3)
                return "completed", output, 0, 0, 0.0

            if node_type == "parallel_map":
                if config.get("items_path"):
                    items = resolve_path(context, str(config["items_path"]))
                else:
                    items = render_template(config.get("items", []), context, preserve_types=True)
                if not isinstance(items, list):
                    items = [items] if items is not None else []

                mode = str(config.get("mode", "llm")).strip().lower()
                max_workers = max(1, min(8, int(config.get("max_workers", 4))))

                def _run_item(idx_and_item: tuple[int, Any]) -> dict[str, Any]:
                    idx, item_val = idx_and_item
                    local_ctx = dict(context)
                    local_ctx["item"] = item_val
                    local_ctx["index"] = idx
                    if mode == "tool":
                        tname = str(config.get("tool_name", "text_transform"))
                        targs = render_template(config.get("arguments", {}), local_ctx, preserve_types=True)
                        with session_scope() as worker_db:
                            res = execute_tool(worker_db, tname, targs if isinstance(targs, dict) else {})
                        return {"index": idx, "item": item_val, "output": res, "prompt_tokens": 0, "completion_tokens": 0, "cost_usd": 0.0}

                    item_prompt = render_template(str(config.get("prompt", "Analyze: {{item}}")), local_ctx, preserve_types=False)
                    item_sys = render_template(str(config.get("system_prompt", "")), local_ctx, preserve_types=False)
                    msgs = ([{"role": "system", "content": item_sys}] if item_sys else []) + [{"role": "user", "content": item_prompt}]
                    with session_scope() as worker_db:
                        worker_router = LLMRouter(worker_db)
                        resp = worker_router.complete(
                            messages=msgs,
                            model=config.get("model"),
                            fallback_models=config.get("fallback_models"),
                            temperature=float(config.get("temperature", 0.2)),
                            response_format=config.get("response_format"),
                            json_schema=config.get("json_schema"),
                            budget_usd=run_budget,
                            spent_usd=float(run.total_cost_usd or 0.0),
                        )
                    return {
                        "index": idx,
                        "item": item_val,
                        "output": resp.parsed_json if resp.parsed_json is not None else resp.content,
                        "model": resp.model,
                        "prompt_tokens": resp.prompt_tokens,
                        "completion_tokens": resp.completion_tokens,
                        "cost_usd": resp.cost_usd,
                    }

                results: list[dict[str, Any]] = []
                if items:
                    with ThreadPoolExecutor(max_workers=min(max_workers, len(items))) as pool:
                        results = list(pool.map(_run_item, list(enumerate(items))))

                total_pt = sum(int(r.get("prompt_tokens", 0)) for r in results)
                total_ct = sum(int(r.get("completion_tokens", 0)) for r in results)
                total_cost = round(sum(float(r.get("cost_usd", 0.0)) for r in results), 8)
                if run_budget > 0 and (float(run.total_cost_usd or 0.0) + total_cost) > run_budget:
                    raise BudgetExceededError(
                        f"parallel_map cost (${total_cost:.6f}) pushed spend over budget (${run_budget:.6f})"
                    )
                output = {
                    "mode": mode,
                    "count": len(results),
                    "results": [r["output"] for r in results],
                    "items": results,
                }
                node_span.status = "ok"
                node_span.attributes_json = json.dumps({"node_type": "parallel_map", "count": len(results), "mode": mode})
                node_span.duration_ms = round((time.perf_counter() - t_node) * 1000.0, 3)
                return "completed", output, total_pt, total_ct, total_cost

            if node_type == "memory_op":
                op = str(config.get("operation", "search")).strip().lower()
                store = HybridMemoryStore(self.db)
                m_start_ms = max(0.0, time.time() * 1000.0 - run_epoch_ms)
                m_t0 = time.perf_counter()
                if op == "write":
                    res = store.write(
                        namespace=str(render_template(config.get("namespace", "episodic"), context, preserve_types=False)),
                        title=str(render_template(config.get("title", f"Run {run.id} memory"), context, preserve_types=False)),
                        content=str(render_template(config.get("content", ""), context, preserve_types=False)),
                        tags=render_template(config.get("tags", []), context, preserve_types=True),
                        metadata=render_template(config.get("metadata", {"run_id": run.id}), context, preserve_types=True),
                        importance=float(config.get("importance", 0.6)),
                    )
                    output = {"operation": "write", "memory": res, "memory_id": res["id"]}
                elif op == "link":
                    edge = store.link_memories(
                        source_id=str(render_template(config.get("source_id", ""), context, preserve_types=False)),
                        target_id=str(render_template(config.get("target_id", ""), context, preserve_types=False)),
                        relation=str(render_template(config.get("relation", "related_to"), context, preserve_types=False)),
                        weight=float(config.get("weight", 1.0)),
                    )
                    output = {"operation": "link", "edge": edge}
                else:
                    query = str(render_template(config.get("query", ""), context, preserve_types=False))
                    ns = config.get("namespace")
                    hits = store.search_hybrid(
                        query=query,
                        namespace=str(ns) if ns else None,
                        top_k=int(config.get("top_k", 5)),
                        alpha=float(config.get("alpha", 0.5)),
                    )
                    output = {
                        "operation": "search",
                        "query": query,
                        "hit_count": len(hits),
                        "hits": hits,
                        "context_summary": "\n".join(
                            f"- {h['memory']['title']}: {h['memory']['content']}" for h in hits
                        ),
                    }

                self._record_span(
                    run_id=run.id,
                    parent_span_id=node_span.id,
                    node_id=node_id,
                    span_type="memory",
                    name=f"memory:{op}",
                    status="ok",
                    attributes={"operation": op},
                    started_at_ms=m_start_ms,
                    duration_ms=round((time.perf_counter() - m_t0) * 1000.0, 3),
                )
                node_span.status = "ok"
                node_span.duration_ms = round((time.perf_counter() - t_node) * 1000.0, 3)
                return "completed", output, 0, 0, 0.0

            if node_type == "human_approval":
                prompt = str(render_template(config.get("prompt", "Human approval required to proceed."), context, preserve_types=False))
                payload = render_template(config.get("payload", {}), context, preserve_types=True)
                approval = ApprovalRequest(
                    id=new_id("apr"),
                    run_id=run.id,
                    workflow_id=workflow.id,
                    node_id=node_id,
                    status="pending",
                    prompt=prompt,
                    payload_json=json.dumps(payload, default=str),
                    created_at=utcnow(),
                )
                self.db.add(approval)
                self.db.flush()

                self._record_span(
                    run_id=run.id,
                    parent_span_id=node_span.id,
                    node_id=node_id,
                    span_type="hitl",
                    name=f"hitl:awaiting:{node_id}",
                    status="awaiting_approval",
                    attributes={"approval_id": approval.id, "prompt": prompt},
                    started_at_ms=max(0.0, time.time() * 1000.0 - run_epoch_ms),
                    duration_ms=round((time.perf_counter() - t_node) * 1000.0, 3),
                )
                node_span.status = "awaiting_approval"
                node_span.duration_ms = round((time.perf_counter() - t_node) * 1000.0, 3)
                return (
                    "awaiting_approval",
                    {"approval_id": approval.id, "status": "pending", "prompt": prompt, "payload": payload},
                    0,
                    0,
                    0.0,
                )

            raise WorkflowRuntimeError(f"Unsupported node type '{node_type}'")
        except Exception as exc:
            node_span.status = "error"
            node_span.attributes_json = json.dumps({"node_type": node_type, "error": scrub_secrets(str(exc))})
            node_span.duration_ms = round((time.perf_counter() - t_node) * 1000.0, 3)
            raise

    def _drive_execution(
        self,
        *,
        run: WorkflowRun,
        workflow: Workflow,
        dag: dict[str, Any],
        topo_order: list[str],
        context: dict[str, Any],
        run_budget: float,
    ) -> dict[str, Any]:
        """Execute remaining uncompleted nodes in topological order until completion, HITL pause, or error."""
        nodes_by_id = {n["id"]: n for n in dag.get("nodes", [])}
        incoming_by_target: dict[str, list[dict[str, Any]]] = {nid: [] for nid in nodes_by_id}
        outgoing_by_source: dict[str, list[dict[str, Any]]] = {nid: [] for nid in nodes_by_id}
        for edge in dag.get("edges", []):
            incoming_by_target[edge["target"]].append(edge)
            outgoing_by_source[edge["source"]].append(edge)

        completed_nodes: set[str] = set(context.get("_completed_nodes", []))
        skipped_nodes: set[str] = set(context.get("_skipped_nodes", []))
        node_routes: dict[str, str] = context.setdefault("_node_routes", {})
        root_span_id = context.get("_root_span_id")
        run_epoch_ms = float(context.get("_run_epoch_ms", time.time() * 1000.0))

        t_segment = time.perf_counter()
        last_completed_output: dict[str, Any] = {}

        for nid in topo_order:
            if nid in completed_nodes or nid in skipped_nodes:
                if nid in context and isinstance(context[nid], dict) and "output" in context[nid]:
                    last_completed_output = context[nid]["output"]
                continue

            node = nodes_by_id[nid]
            active = self._is_node_active(
                nid,
                incoming_by_target[nid],
                completed_nodes,
                skipped_nodes,
                node_routes,
                outgoing_by_source,
            )
            if not active:
                skipped_nodes.add(nid)
                context["_skipped_nodes"] = sorted(skipped_nodes)
                ne_skip = NodeExecution(
                    id=new_id("ne"),
                    run_id=run.id,
                    node_id=nid,
                    node_type=node["type"],
                    status="skipped",
                    attempt=1,
                    input_json="{}",
                    output_json=json.dumps({"skipped": True, "reason": "Inactive conditional branch"}),
                    started_at=utcnow(),
                    completed_at=utcnow(),
                    duration_ms=0.0,
                )
                self.db.add(ne_skip)
                self.db.flush()
                EVENT_BUS.publish(run.id, "node_skipped", {"node_id": nid, "node_type": node["type"]})
                continue

            EVENT_BUS.publish(run.id, "node_started", {"node_id": nid, "node_type": node["type"]})
            ne = NodeExecution(
                id=new_id("ne"),
                run_id=run.id,
                node_id=nid,
                node_type=node["type"],
                status="running",
                attempt=1,
                input_json=json.dumps(node.get("config", {}), default=str),
                started_at=utcnow(),
            )
            self.db.add(ne)
            self.db.flush()

            t_n = time.perf_counter()
            try:
                status, output, pt, ct, cost = self._execute_node(
                    run=run,
                    workflow=workflow,
                    node=node,
                    context=context,
                    root_span_id=root_span_id,
                    run_budget=run_budget,
                    run_epoch_ms=run_epoch_ms,
                )
                elapsed_ms = round((time.perf_counter() - t_n) * 1000.0, 3)

                ne.status = status
                ne.output_json = json.dumps(output, default=str)
                ne.prompt_tokens = pt
                ne.completion_tokens = ct
                ne.cost_usd = cost
                ne.duration_ms = elapsed_ms

                run.total_prompt_tokens = int(run.total_prompt_tokens or 0) + pt
                run.total_completion_tokens = int(run.total_completion_tokens or 0) + ct
                run.total_cost_usd = round(float(run.total_cost_usd or 0.0) + cost, 8)

                if status == "awaiting_approval":
                    context["_paused_node_id"] = nid
                    context["_paused_node_exec_id"] = ne.id
                    context[nid] = {"status": "awaiting_approval", "output": output}
                    context.setdefault("nodes", {})[nid] = {"status": "awaiting_approval", "output": output}
                    run.status = "awaiting_approval"
                    run.context_json = json.dumps(context, default=str)
                    run.output_json = json.dumps({"awaiting_approval": output}, default=str)
                    run.duration_ms = round(float(run.duration_ms or 0.0) + (time.perf_counter() - t_segment) * 1000.0, 3)
                    self.db.commit()
                    EVENT_BUS.publish(run.id, "approval_required", {"node_id": nid, **output})
                    return self.get_run_trace(run.id)

                ne.completed_at = utcnow()
                completed_nodes.add(nid)
                context["_completed_nodes"] = list(completed_nodes)
                context[nid] = {"status": "completed", "output": output}
                context.setdefault("nodes", {})[nid] = {"status": "completed", "output": output}
                last_completed_output = output
                run.context_json = json.dumps(context, default=str)
                self.db.commit()

                EVENT_BUS.publish(
                    run.id,
                    "node_completed",
                    {
                        "node_id": nid,
                        "node_type": node["type"],
                        "duration_ms": elapsed_ms,
                        "cost_usd": cost,
                    },
                )
            except Exception as exc:
                elapsed_ms = round((time.perf_counter() - t_n) * 1000.0, 3)
                safe_err = scrub_secrets(str(exc))
                ne.status = "failed"
                ne.error = safe_err
                ne.duration_ms = elapsed_ms
                ne.completed_at = utcnow()

                run.status = "failed"
                run.error = safe_err
                run.context_json = json.dumps(context, default=str)
                run.duration_ms = round(float(run.duration_ms or 0.0) + (time.perf_counter() - t_segment) * 1000.0, 3)
                run.completed_at = utcnow()

                root_sp = self.db.get(TraceSpan, root_span_id) if root_span_id else None
                if root_sp is not None:
                    root_sp.status = "error"
                    root_sp.duration_ms = run.duration_ms
                self.db.commit()
                EVENT_BUS.publish(run.id, "run_failed", {"node_id": nid, "error": safe_err})
                return self.get_run_trace(run.id)

        # All nodes processed cleanly
        run.status = "completed"
        run.completed_at = utcnow()
        run.duration_ms = round(float(run.duration_ms or 0.0) + (time.perf_counter() - t_segment) * 1000.0, 3)
        final_output = {
            "final": last_completed_output,
            "nodes": {nid: context[nid]["output"] for nid in topo_order if nid in context and isinstance(context[nid], dict) and "output" in context[nid]},
        }
        run.output_json = json.dumps(final_output, default=str)
        run.context_json = json.dumps(context, default=str)

        root_sp = self.db.get(TraceSpan, root_span_id) if root_span_id else None
        if root_sp is not None:
            root_sp.status = "ok"
            root_sp.duration_ms = run.duration_ms
        self.db.commit()
        EVENT_BUS.publish(run.id, "run_completed", {"status": "completed", "duration_ms": run.duration_ms, "cost_usd": run.total_cost_usd})
        return self.get_run_trace(run.id)

    def run_workflow(
        self,
        workflow_identifier: str,
        *,
        input_data: dict[str, Any] | None = None,
        trigger_source: str = "manual",
        budget_usd: float | None = None,
    ) -> dict[str, Any]:
        """Start and execute a durable DAG workflow run from entry nodes."""
        workflow = self.get_workflow(workflow_identifier)
        dag = json.loads(workflow.dag_json or "{}")
        validation = validate_dag(dag)
        if not validation["valid"]:
            raise WorkflowRuntimeError(f"Invalid workflow DAG: {validation['errors']}")

        run_budget = (
            float(budget_usd)
            if budget_usd is not None
            else float(dag.get("budget_usd", LLMRouter(self.db).get_global_budget_usd()))
        )
        run_epoch_ms = time.time() * 1000.0

        run = WorkflowRun(
            id=new_id("run"),
            workflow_id=workflow.id,
            status="running",
            trigger_source=trigger_source,
            input_json=json.dumps(input_data or {}, default=str),
            output_json="{}",
            context_json="{}",
            started_at=utcnow(),
            created_at=utcnow(),
        )
        self.db.add(run)
        self.db.flush()

        root_span = self._record_span(
            run_id=run.id,
            parent_span_id=None,
            node_id=None,
            span_type="workflow",
            name=f"workflow:{workflow.slug}",
            status="running",
            attributes={"workflow_id": workflow.id, "trigger_source": trigger_source, "budget_usd": run_budget},
            started_at_ms=0.0,
            duration_ms=0.0,
        )

        context: dict[str, Any] = {
            "input": input_data or {},
            "meta": {
                "run_id": run.id,
                "workflow_id": workflow.id,
                "workflow_slug": workflow.slug,
                "trigger_source": trigger_source,
            },
            "nodes": {},
            "_completed_nodes": [],
            "_skipped_nodes": [],
            "_node_routes": {},
            "_root_span_id": root_span.id,
            "_run_epoch_ms": run_epoch_ms,
            "_budget_usd": run_budget,
        }
        run.context_json = json.dumps(context, default=str)
        self.db.commit()

        EVENT_BUS.publish(run.id, "run_started", {"workflow_id": workflow.id, "workflow_slug": workflow.slug})
        return self._drive_execution(
            run=run,
            workflow=workflow,
            dag=dag,
            topo_order=validation["topological_order"],
            context=context,
            run_budget=run_budget,
        )

    def resolve_approval(
        self,
        approval_id: str,
        *,
        decision: str,
        reviewer_note: str = "",
        override_payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Approve or reject a pending Human-in-the-Loop checkpoint and resume the durable run."""
        if decision not in {"approved", "rejected"}:
            raise WorkflowRuntimeError("Approval decision must be 'approved' or 'rejected'")

        approval = self.db.get(ApprovalRequest, approval_id)
        if approval is None:
            raise WorkflowRuntimeError(f"ApprovalRequest '{approval_id}' not found")
        if approval.status != "pending":
            raise WorkflowRuntimeError(f"ApprovalRequest '{approval_id}' is already '{approval.status}'")

        run = self.get_run(approval.run_id)
        workflow = self.get_workflow(approval.workflow_id)
        dag = json.loads(workflow.dag_json or "{}")
        validation = validate_dag(dag)
        if not validation["valid"]:
            raise WorkflowRuntimeError(f"Workflow DAG invalid during resume: {validation['errors']}")

        approval.status = decision
        approval.reviewer_note = reviewer_note
        approval.decided_at = utcnow()

        context = json.loads(run.context_json or "{}")
        node_id = approval.node_id
        paused_ne_id = context.get("_paused_node_exec_id")
        paused_ne = self.db.get(NodeExecution, paused_ne_id) if paused_ne_id else None

        approval_output = {
            "approval_id": approval.id,
            "decision": decision,
            "approved": decision == "approved",
            "reviewer_note": reviewer_note,
            "payload": override_payload if override_payload is not None else json.loads(approval.payload_json or "{}"),
            "decided_at": approval.decided_at.isoformat(),
        }

        if paused_ne is not None:
            paused_ne.status = "completed" if decision == "approved" else "rejected"
            paused_ne.output_json = json.dumps(approval_output, default=str)
            paused_ne.completed_at = utcnow()

        root_span_id = context.get("_root_span_id")
        run_epoch_ms = float(context.get("_run_epoch_ms", time.time() * 1000.0))
        self._record_span(
            run_id=run.id,
            parent_span_id=root_span_id,
            node_id=node_id,
            span_type="hitl",
            name=f"hitl:{decision}:{node_id}",
            status="ok" if decision == "approved" else "rejected",
            attributes={"approval_id": approval.id, "decision": decision, "reviewer_note": reviewer_note},
            started_at_ms=max(0.0, time.time() * 1000.0 - run_epoch_ms),
            duration_ms=0.1,
        )

        completed_nodes = list(context.get("_completed_nodes", []))
        if node_id not in completed_nodes:
            completed_nodes.append(node_id)
        context["_completed_nodes"] = completed_nodes
        context.setdefault("_node_routes", {})[node_id] = decision
        context[node_id] = {"status": "completed" if decision == "approved" else "rejected", "output": approval_output}
        context.setdefault("nodes", {})[node_id] = context[node_id]
        context.pop("_paused_node_id", None)
        context.pop("_paused_node_exec_id", None)

        EVENT_BUS.publish(
            run.id,
            "approval_resolved",
            {"approval_id": approval.id, "node_id": node_id, "decision": decision, "reviewer_note": reviewer_note},
        )

        if decision == "rejected":
            has_reject_branch = any(
                e.get("source") == node_id and str(e.get("condition", "")).strip().lower() == "rejected"
                for e in dag.get("edges", [])
            )
            if not has_reject_branch:
                run.status = "cancelled"
                run.error = f"Approval rejected at node '{node_id}': {reviewer_note or 'Rejected by reviewer'}"
                run.output_json = json.dumps({"rejected": approval_output}, default=str)
                run.context_json = json.dumps(context, default=str)
                run.completed_at = utcnow()
                root_sp = self.db.get(TraceSpan, root_span_id) if root_span_id else None
                if root_sp is not None:
                    root_sp.status = "cancelled"
                self.db.commit()
                EVENT_BUS.publish(run.id, "run_cancelled", {"approval_id": approval.id, "reason": run.error})
                return self.get_run_trace(run.id)

        run.status = "running"
        run.context_json = json.dumps(context, default=str)
        self.db.commit()

        run_budget = float(context.get("_budget_usd", dag.get("budget_usd", 5.0)))
        return self._drive_execution(
            run=run,
            workflow=workflow,
            dag=dag,
            topo_order=validation["topological_order"],
            context=context,
            run_budget=run_budget,
        )

    def replay_from_node(
        self,
        run_id: str,
        *,
        from_node_id: str,
        override_inputs: dict[str, Any] | None = None,
        override_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Time-travel fork: create a new child run reusing cached upstream outputs and re-executing from from_node_id."""
        original_run = self.get_run(run_id)
        workflow = self.get_workflow(original_run.workflow_id)
        dag = json.loads(workflow.dag_json or "{}")
        validation = validate_dag(dag)
        if not validation["valid"]:
            raise WorkflowRuntimeError(f"Invalid workflow DAG: {validation['errors']}")

        nodes_by_id = {n["id"]: n for n in dag.get("nodes", [])}
        if from_node_id not in nodes_by_id:
            raise WorkflowRuntimeError(f"Node '{from_node_id}' does not exist in workflow '{workflow.slug}'")

        topo_order = validation["topological_order"]
        downstream = get_downstream_nodes(dag, from_node_id)

        orig_context = json.loads(original_run.context_json or "{}")
        orig_inputs = json.loads(original_run.input_json or "{}")
        merged_inputs = dict(orig_inputs)
        if override_inputs:
            merged_inputs.update(override_inputs)

        orig_execs = {
            ne.node_id: ne
            for ne in self.db.query(NodeExecution).filter(NodeExecution.run_id == original_run.id).all()
        }

        run_budget = float(orig_context.get("_budget_usd", dag.get("budget_usd", 5.0)))
        run_epoch_ms = time.time() * 1000.0

        child_run = WorkflowRun(
            id=new_id("run"),
            workflow_id=workflow.id,
            status="running",
            trigger_source=f"replay:{from_node_id}",
            input_json=json.dumps(merged_inputs, default=str),
            output_json="{}",
            context_json="{}",
            parent_run_id=original_run.id,
            forked_from_node=from_node_id,
            started_at=utcnow(),
            created_at=utcnow(),
        )
        self.db.add(child_run)
        self.db.flush()

        root_span = self._record_span(
            run_id=child_run.id,
            parent_span_id=None,
            node_id=None,
            span_type="workflow",
            name=f"replay:{workflow.slug}@{from_node_id}",
            status="running",
            attributes={"parent_run_id": original_run.id, "forked_from_node": from_node_id},
            started_at_ms=0.0,
            duration_ms=0.0,
        )

        new_context: dict[str, Any] = {
            "input": merged_inputs,
            "meta": {
                "run_id": child_run.id,
                "workflow_id": workflow.id,
                "workflow_slug": workflow.slug,
                "trigger_source": child_run.trigger_source,
                "parent_run_id": original_run.id,
                "forked_from_node": from_node_id,
            },
            "nodes": {},
            "_completed_nodes": [],
            "_skipped_nodes": [],
            "_node_routes": {},
            "_root_span_id": root_span.id,
            "_run_epoch_ms": run_epoch_ms,
            "_budget_usd": run_budget,
        }

        orig_routes = orig_context.get("_node_routes", {})
        for nid in topo_order:
            if nid in downstream:
                continue
            orig_ne = orig_execs.get(nid)
            if orig_ne is None:
                continue
            if orig_ne.status == "skipped":
                new_context["_skipped_nodes"].append(nid)
                self.db.add(
                    NodeExecution(
                        id=new_id("ne"),
                        run_id=child_run.id,
                        node_id=nid,
                        node_type=orig_ne.node_type,
                        status="skipped",
                        attempt=1,
                        input_json=orig_ne.input_json,
                        output_json=orig_ne.output_json,
                        duration_ms=0.0,
                        started_at=utcnow(),
                        completed_at=utcnow(),
                    )
                )
            elif orig_ne.status in {"completed", "replayed"}:
                saved_output = json.loads(orig_ne.output_json or "{}")
                if override_context and nid in override_context:
                    saved_output = override_context[nid]
                new_context["_completed_nodes"].append(nid)
                new_context[nid] = {"status": "replayed", "output": saved_output}
                new_context["nodes"][nid] = {"status": "replayed", "output": saved_output}
                if nid in orig_routes:
                    new_context["_node_routes"][nid] = orig_routes[nid]
                self.db.add(
                    NodeExecution(
                        id=new_id("ne"),
                        run_id=child_run.id,
                        node_id=nid,
                        node_type=orig_ne.node_type,
                        status="replayed",
                        attempt=1,
                        input_json=orig_ne.input_json,
                        output_json=json.dumps(saved_output, default=str),
                        duration_ms=0.0,
                        started_at=utcnow(),
                        completed_at=utcnow(),
                    )
                )
                self._record_span(
                    run_id=child_run.id,
                    parent_span_id=root_span.id,
                    node_id=nid,
                    span_type="node",
                    name=f"replayed:{nid}",
                    status="replayed",
                    attributes={"reused_from_run": original_run.id},
                    started_at_ms=0.0,
                    duration_ms=0.0,
                )

        # Allow explicit context overrides on arbitrary upstream keys if provided
        if override_context:
            for key, val in override_context.items():
                if key not in downstream and key not in new_context:
                    new_context[key] = {"status": "replayed", "output": val}

        child_run.context_json = json.dumps(new_context, default=str)
        self.db.commit()

        EVENT_BUS.publish(
            child_run.id,
            "run_replayed",
            {"parent_run_id": original_run.id, "forked_from_node": from_node_id},
        )
        return self._drive_execution(
            run=child_run,
            workflow=workflow,
            dag=dag,
            topo_order=validation["topological_order"],
            context=new_context,
            run_budget=run_budget,
        )
