"""Pydantic v2 request and response schemas for Nexus Agent OS."""

from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, Field


NodeType = Literal[
    "trigger",
    "llm",
    "agent",
    "tool",
    "router",
    "parallel_map",
    "human_approval",
    "memory_op",
]


class DagNode(BaseModel):
    id: str
    type: NodeType
    label: str = ""
    config: dict[str, Any] = Field(default_factory=dict)
    position: dict[str, float] = Field(default_factory=lambda: {"x": 0.0, "y": 0.0})


class DagEdge(BaseModel):
    source: str
    target: str
    condition: str | None = None
    label: str | None = None


class WorkflowTriggerConfig(BaseModel):
    cron: str | None = None
    webhook_enabled: bool = False
    webhook_secret_key: str | None = None


class WorkflowDag(BaseModel):
    nodes: list[DagNode] = Field(default_factory=list)
    edges: list[DagEdge] = Field(default_factory=list)
    triggers: WorkflowTriggerConfig = Field(default_factory=WorkflowTriggerConfig)
    budget_usd: float = Field(default=5.0, ge=0.0)


class WorkflowCreateRequest(BaseModel):
    slug: str | None = None
    name: str
    description: str = ""
    version: str = "1.0.0"
    tags: list[str] = Field(default_factory=list)
    dag: dict[str, Any] | None = None
    yaml_source: str | None = None


class WorkflowUpdateRequest(BaseModel):
    name: str | None = None
    description: str | None = None
    version: str | None = None
    tags: list[str] | None = None
    dag: dict[str, Any] | None = None
    yaml_source: str | None = None


class WorkflowValidateRequest(BaseModel):
    dag: dict[str, Any] | None = None
    yaml_source: str | None = None


class WorkflowRunRequest(BaseModel):
    input: dict[str, Any] = Field(default_factory=dict)
    trigger_source: str = "api"
    budget_usd: float | None = None


class ReplayRunRequest(BaseModel):
    from_node_id: str
    override_inputs: dict[str, Any] = Field(default_factory=dict)
    override_context: dict[str, Any] = Field(default_factory=dict)


class ApprovalDecisionRequest(BaseModel):
    reviewer_note: str = ""
    override_payload: dict[str, Any] | None = None


class MemoryWriteRequest(BaseModel):
    namespace: Literal["episodic", "semantic", "procedural"] = "semantic"
    title: str
    content: str
    tags: list[str] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)
    importance: float = Field(default=0.5, ge=0.0, le=1.0)


class MemorySearchRequest(BaseModel):
    query: str
    namespace: Literal["episodic", "semantic", "procedural"] | None = None
    top_k: int = Field(default=10, ge=1, le=100)
    alpha: float = Field(default=0.5, ge=0.0, le=1.0)


class MemoryLinkRequest(BaseModel):
    source_id: str
    target_id: str
    relation: str
    weight: float = Field(default=1.0, ge=0.0, le=10.0)


class McpServerCreateRequest(BaseModel):
    name: str
    transport: Literal["stdio", "http"] = "stdio"
    command: list[str] = Field(default_factory=list)
    url: str | None = None
    enabled: bool = True
    rbac_allow: list[str] = Field(default_factory=list)
    rbac_deny: list[str] = Field(default_factory=list)
    auto_audit: bool = True


class McpAuditRequest(BaseModel):
    accept_updates: bool = False
    timeout_sec: float = Field(default=10.0, ge=1.0, le=60.0)


class McpToolCallRequest(BaseModel):
    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    timeout_sec: float = Field(default=15.0, ge=1.0, le=120.0)


class GuardrailsInspectRequest(BaseModel):
    text: str
    redact_pii: bool = True
    block_threshold: int = Field(default=60, ge=1, le=100)
    tool_name: str | None = None
    tool_arguments: dict[str, Any] | None = None
    rbac_allow: list[str] = Field(default_factory=list)
    rbac_deny: list[str] = Field(default_factory=list)


class RouterSettingsUpdateRequest(BaseModel):
    provider_keys: dict[str, str] = Field(default_factory=dict)
    delete_keys: list[str] = Field(default_factory=list)
    default_model: str | None = None
    failover_chain: list[str] | None = None
    global_budget_usd: float | None = Field(default=None, ge=0.0)
    ollama_base_url: str | None = None


class EvalRunRequest(BaseModel):
    suite_name: str | None = None
    suite_yaml: str | None = None
    suite: dict[str, Any] | None = None
    model: str | None = None
    trials: int = Field(default=1, ge=1, le=10)
    seed: int = 42


class EvalCompareRequest(BaseModel):
    baseline_run_id: str
    candidate_run_id: str
    seed: int = 42
