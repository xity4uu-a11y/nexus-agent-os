import type {
  ApprovalRecord,
  BenchmarkResponse,
  EvalCompareResponse,
  EvalRunRecord,
  GuardrailsInspectResponse,
  HealthResponse,
  McpAuditReport,
  McpServerItem,
  McpToolCallResponse,
  McpToolsListResponse,
  MemoryEdgeRecord,
  MemoryGraphSnapshot,
  MemoryItemRecord,
  MemoryNamespace,
  MemorySearchHit,
  MemoryStats,
  OverviewResponse,
  RouterSettingsResponse,
  RunTraceResponse,
  WorkflowRecord,
  WorkflowRun,
  WorkflowValidateResponse,
} from "./types";

export const API_BASE_URL = (
  process.env.NEXT_PUBLIC_API_URL || "http://127.0.0.1:8000"
).replace(/\/+$/, "");

export class ApiError extends Error {
  status: number;
  detail: unknown;

  constructor(message: string, status: number, detail?: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  const url = `${API_BASE_URL}${path}`;
  const res = await fetch(url, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(init?.headers || {}),
    },
    cache: "no-store",
  });

  if (!res.ok) {
    let detail: unknown = null;
    let message = `Request failed with HTTP ${res.status}`;
    try {
      const parsed = await res.json();
      detail = parsed?.detail ?? parsed;
      if (typeof parsed?.detail === "string") {
        message = parsed.detail;
      } else if (parsed?.detail && typeof parsed.detail === "object") {
        const dObj = parsed.detail as { message?: string; errors?: string[] };
        if (dObj.message) {
          message = dObj.errors?.length
            ? `${dObj.message}: ${dObj.errors.join("; ")}`
            : dObj.message;
        }
      }
    } catch {
      const txt = await res.text().catch(() => "");
      if (txt) message = txt.slice(0, 240);
    }
    throw new ApiError(message, res.status, detail);
  }

  return (await res.json()) as T;
}

// Health, Overview & Native MCP Tools
export function fetchHealth(): Promise<HealthResponse> {
  return requestJson<HealthResponse>("/api/health");
}

export function fetchOverview(): Promise<OverviewResponse> {
  return requestJson<OverviewResponse>("/api/overview");
}

export function fetchMcpTools(): Promise<McpToolsListResponse> {
  return requestJson<McpToolsListResponse>("/api/mcp/tools");
}

// Workflows
export function fetchWorkflows(tag?: string): Promise<{ count: number; workflows: WorkflowRecord[] }> {
  const qs = tag ? `?tag=${encodeURIComponent(tag)}` : "";
  return requestJson<{ count: number; workflows: WorkflowRecord[] }>(`/api/workflows${qs}`);
}

export function createWorkflow(payload: {
  name: string;
  slug?: string;
  description?: string;
  version?: string;
  tags?: string[];
  dag?: Record<string, unknown>;
  yaml_source?: string;
}): Promise<WorkflowRecord> {
  return requestJson<WorkflowRecord>("/api/workflows", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function updateWorkflow(
  workflowId: string,
  payload: {
    name?: string;
    description?: string;
    version?: string;
    tags?: string[];
    dag?: Record<string, unknown>;
    yaml_source?: string;
  }
): Promise<WorkflowRecord> {
  return requestJson<WorkflowRecord>(`/api/workflows/${encodeURIComponent(workflowId)}`, {
    method: "PUT",
    body: JSON.stringify(payload),
  });
}

export function deleteWorkflow(workflowId: string): Promise<{ deleted: boolean; workflow_id: string }> {
  return requestJson<{ deleted: boolean; workflow_id: string }>(
    `/api/workflows/${encodeURIComponent(workflowId)}`,
    { method: "DELETE" }
  );
}

export function validateWorkflow(payload: {
  dag?: Record<string, unknown>;
  yaml_source?: string;
}): Promise<WorkflowValidateResponse> {
  return requestJson<WorkflowValidateResponse>("/api/workflows/validate", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function runWorkflow(
  workflowId: string,
  payload: {
    input?: Record<string, unknown>;
    trigger_source?: string;
    budget_usd?: number | null;
  }
): Promise<RunTraceResponse> {
  return requestJson<RunTraceResponse>(`/api/workflows/${encodeURIComponent(workflowId)}/run`, {
    method: "POST",
    body: JSON.stringify({
      input: payload.input ?? {},
      trigger_source: payload.trigger_source ?? "studio",
      ...(payload.budget_usd != null ? { budget_usd: payload.budget_usd } : {}),
    }),
  });
}

// Runs, Traces, SSE Stream & Time-Travel Replay
export function fetchRuns(params?: {
  workflow_id?: string;
  status?: string;
  limit?: number;
}): Promise<{ count: number; runs: WorkflowRun[] }> {
  const qs = new URLSearchParams();
  if (params?.workflow_id) qs.set("workflow_id", params.workflow_id);
  if (params?.status) qs.set("status", params.status);
  if (params?.limit) qs.set("limit", String(params.limit));
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return requestJson<{ count: number; runs: WorkflowRun[] }>(`/api/runs${suffix}`);
}

export function fetchRunTrace(runId: string): Promise<RunTraceResponse> {
  return requestJson<RunTraceResponse>(`/api/runs/${encodeURIComponent(runId)}/trace`);
}

export function getRunStreamUrl(runId: string): string {
  return `${API_BASE_URL}/api/runs/${encodeURIComponent(runId)}/stream`;
}

export function replayRunFromNode(
  runId: string,
  payload: {
    from_node_id: string;
    override_inputs?: Record<string, unknown>;
    override_context?: Record<string, unknown>;
  }
): Promise<RunTraceResponse> {
  return requestJson<RunTraceResponse>(`/api/runs/${encodeURIComponent(runId)}/replay`, {
    method: "POST",
    body: JSON.stringify({
      from_node_id: payload.from_node_id,
      override_inputs: payload.override_inputs ?? {},
      override_context: payload.override_context ?? {},
    }),
  });
}

// HITL Approvals
export function fetchApprovals(
  status?: string
): Promise<{ count: number; approvals: ApprovalRecord[] }> {
  const qs = status ? `?status=${encodeURIComponent(status)}` : "";
  return requestJson<{ count: number; approvals: ApprovalRecord[] }>(`/api/approvals${qs}`);
}

export function approveRequest(
  approvalId: string,
  payload: { reviewer_note?: string; override_payload?: Record<string, unknown> | null }
): Promise<RunTraceResponse> {
  return requestJson<RunTraceResponse>(`/api/approvals/${encodeURIComponent(approvalId)}/approve`, {
    method: "POST",
    body: JSON.stringify({
      reviewer_note: payload.reviewer_note ?? "",
      override_payload: payload.override_payload ?? null,
    }),
  });
}

export function rejectRequest(
  approvalId: string,
  payload: { reviewer_note?: string; override_payload?: Record<string, unknown> | null }
): Promise<RunTraceResponse> {
  return requestJson<RunTraceResponse>(`/api/approvals/${encodeURIComponent(approvalId)}/reject`, {
    method: "POST",
    body: JSON.stringify({
      reviewer_note: payload.reviewer_note ?? "",
      override_payload: payload.override_payload ?? null,
    }),
  });
}

// Hybrid Memory & Knowledge Graph
export function fetchMemories(
  namespace?: MemoryNamespace | null,
  limit = 100
): Promise<{ count: number; items: MemoryItemRecord[]; stats: MemoryStats }> {
  const qs = new URLSearchParams({ limit: String(limit) });
  if (namespace) qs.set("namespace", namespace);
  return requestJson<{ count: number; items: MemoryItemRecord[]; stats: MemoryStats }>(
    `/api/memory?${qs.toString()}`
  );
}

export function writeMemory(payload: {
  namespace: MemoryNamespace;
  title: string;
  content: string;
  tags?: string[];
  metadata?: Record<string, unknown>;
  importance?: number;
}): Promise<MemoryItemRecord> {
  return requestJson<MemoryItemRecord>("/api/memory", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function searchMemory(payload: {
  query: string;
  namespace?: MemoryNamespace | null;
  top_k?: number;
  alpha?: number;
}): Promise<{ query: string; count: number; hits: MemorySearchHit[] }> {
  return requestJson<{ query: string; count: number; hits: MemorySearchHit[] }>(
    "/api/memory/search",
    {
      method: "POST",
      body: JSON.stringify({
        query: payload.query,
        namespace: payload.namespace ?? null,
        top_k: payload.top_k ?? 10,
        alpha: payload.alpha ?? 0.5,
      }),
    }
  );
}

export function linkMemories(payload: {
  source_id: string;
  target_id: string;
  relation: string;
  weight?: number;
}): Promise<MemoryEdgeRecord> {
  return requestJson<MemoryEdgeRecord>("/api/memory/link", {
    method: "POST",
    body: JSON.stringify({
      source_id: payload.source_id,
      target_id: payload.target_id,
      relation: payload.relation,
      weight: payload.weight ?? 1.0,
    }),
  });
}

export function fetchMemoryGraph(params?: {
  namespace?: MemoryNamespace | null;
  root_id?: string | null;
  depth?: number;
  limit?: number;
}): Promise<MemoryGraphSnapshot> {
  const qs = new URLSearchParams();
  if (params?.namespace) qs.set("namespace", params.namespace);
  if (params?.root_id) qs.set("root_id", params.root_id);
  if (params?.depth) qs.set("depth", String(params.depth));
  if (params?.limit) qs.set("limit", String(params.limit));
  const suffix = qs.toString() ? `?${qs.toString()}` : "";
  return requestJson<MemoryGraphSnapshot>(`/api/memory/graph${suffix}`);
}

export function deleteMemory(memoryId: string): Promise<{ deleted: boolean; memory_id: string }> {
  return requestJson<{ deleted: boolean; memory_id: string }>(
    `/api/memory/${encodeURIComponent(memoryId)}`,
    { method: "DELETE" }
  );
}

// Universal MCP Hub
export function fetchHubServers(): Promise<{ count: number; servers: McpServerItem[] }> {
  return requestJson<{ count: number; servers: McpServerItem[] }>("/api/hub/servers");
}

export function registerHubServer(payload: {
  name: string;
  transport: "stdio" | "http";
  command?: string[];
  url?: string | null;
  enabled?: boolean;
  rbac_allow?: string[];
  rbac_deny?: string[];
  auto_audit?: boolean;
}): Promise<McpServerItem> {
  return requestJson<McpServerItem>("/api/hub/servers", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function deleteHubServer(serverId: string): Promise<{ deleted: boolean; server_id: string }> {
  return requestJson<{ deleted: boolean; server_id: string }>(
    `/api/hub/servers/${encodeURIComponent(serverId)}`,
    { method: "DELETE" }
  );
}

export function auditHubServer(
  serverId: string,
  payload?: { accept_updates?: boolean; timeout_sec?: number }
): Promise<McpAuditReport> {
  return requestJson<McpAuditReport>(`/api/hub/servers/${encodeURIComponent(serverId)}/audit`, {
    method: "POST",
    body: JSON.stringify({
      accept_updates: payload?.accept_updates ?? false,
      timeout_sec: payload?.timeout_sec ?? 10.0,
    }),
  });
}

export function callHubServerTool(
  serverId: string,
  payload: { tool_name: string; arguments?: Record<string, unknown>; timeout_sec?: number }
): Promise<McpToolCallResponse> {
  return requestJson<McpToolCallResponse>(`/api/hub/servers/${encodeURIComponent(serverId)}/call`, {
    method: "POST",
    body: JSON.stringify({
      tool_name: payload.tool_name,
      arguments: payload.arguments ?? {},
      timeout_sec: payload.timeout_sec ?? 15.0,
    }),
  });
}

// Guardrails & Router/Vault Settings
export function inspectGuardrails(payload: {
  text: string;
  redact_pii?: boolean;
  block_threshold?: number;
  tool_name?: string | null;
  tool_arguments?: Record<string, unknown> | null;
  rbac_allow?: string[];
  rbac_deny?: string[];
}): Promise<GuardrailsInspectResponse> {
  return requestJson<GuardrailsInspectResponse>("/api/guardrails/inspect", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function fetchRouterSettings(): Promise<RouterSettingsResponse> {
  return requestJson<RouterSettingsResponse>("/api/settings/router");
}

export function updateRouterSettings(payload: {
  provider_keys?: Record<string, string>;
  delete_keys?: string[];
  default_model?: string;
  failover_chain?: string[];
  global_budget_usd?: number;
  ollama_base_url?: string;
}): Promise<RouterSettingsResponse> {
  return requestJson<RouterSettingsResponse>("/api/settings/router", {
    method: "PUT",
    body: JSON.stringify({
      provider_keys: payload.provider_keys ?? {},
      delete_keys: payload.delete_keys ?? [],
      default_model: payload.default_model,
      failover_chain: payload.failover_chain,
      global_budget_usd: payload.global_budget_usd,
      ollama_base_url: payload.ollama_base_url,
    }),
  });
}

// Eval Arena & Self-Benchmark
export function fetchEvalRuns(limit = 50): Promise<{ count: number; eval_runs: EvalRunRecord[] }> {
  return requestJson<{ count: number; eval_runs: EvalRunRecord[] }>(`/api/evals?limit=${limit}`);
}

export function runEvalSuite(payload: {
  suite_name?: string | null;
  suite_yaml?: string | null;
  suite?: Record<string, unknown> | null;
  model?: string | null;
  trials?: number;
  seed?: number;
}): Promise<EvalRunRecord> {
  return requestJson<EvalRunRecord>("/api/evals/run", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function compareEvalRuns(payload: {
  baseline_run_id: string;
  candidate_run_id: string;
  seed?: number;
}): Promise<EvalCompareResponse> {
  return requestJson<EvalCompareResponse>("/api/evals/compare", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export function runBenchmark(): Promise<BenchmarkResponse> {
  return requestJson<BenchmarkResponse>("/api/benchmark", {
    method: "POST",
  });
}
