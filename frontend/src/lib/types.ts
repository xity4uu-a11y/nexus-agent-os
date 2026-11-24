export type NodeType =
  | "trigger"
  | "llm"
  | "agent"
  | "tool"
  | "router"
  | "parallel_map"
  | "human_approval"
  | "memory_op";

export type MemoryNamespace = "episodic" | "semantic" | "procedural";

export interface HealthResponse {
  status: string;
  service: string;
  version: string;
  mcp_protocol_version: string;
  mcp_tool_count: number;
  workflows_loaded: number;
}

export interface OverviewResponse {
  version: string;
  counts: {
    workflows: number;
    runs: number;
    pending_approvals: number;
    memories: number;
    memory_edges: number;
    mcp_servers: number;
    mcp_native_tools: number;
    eval_runs: number;
  };
  runs_by_status: Record<string, number>;
  cost: {
    total_cost_usd: number;
    total_tokens: number;
    default_model: string;
    global_budget_usd: number;
  };
  vault: {
    encryption: string;
    encrypted_secret_count: number;
  };
  recent_runs: WorkflowRun[];
}

export interface McpToolDefinition {
  name: string;
  description: string;
  inputSchema: Record<string, unknown>;
}

export interface McpToolsListResponse {
  protocol_version: string;
  count: number;
  tools: McpToolDefinition[];
}

export interface DagNode {
  id: string;
  type: NodeType;
  label?: string;
  config?: Record<string, unknown>;
  position?: { x: number; y: number };
}

export interface DagEdge {
  source: string;
  target: string;
  condition?: string | null;
  label?: string | null;
}

export interface WorkflowDag {
  nodes: DagNode[];
  edges: DagEdge[];
  triggers?: {
    cron?: string | null;
    webhook_enabled?: boolean;
    webhook_secret_key?: string | null;
  };
  budget_usd?: number;
}

export interface WorkflowRecord {
  id: string;
  slug: string;
  name: string;
  description: string;
  version: string;
  tags: string[];
  dag: WorkflowDag;
  yaml_source: string;
  created_at: string | null;
  updated_at: string | null;
  node_count?: number;
  edge_count?: number;
}

export interface WorkflowValidateResponse {
  valid: boolean;
  errors: string[];
  warnings: string[];
  topological_order: string[];
  node_count: number;
  edge_count: number;
}

export interface WorkflowRun {
  id: string;
  workflow_id: string;
  status: string;
  trigger_source: string;
  input: Record<string, unknown>;
  output: Record<string, unknown>;
  total_prompt_tokens: number;
  total_completion_tokens: number;
  total_cost_usd: number;
  duration_ms: number;
  parent_run_id: string | null;
  forked_from_node: string | null;
  error: string | null;
  started_at: string | null;
  completed_at: string | null;
  created_at: string | null;
}

export interface NodeExecutionRecord {
  id: string;
  run_id: string;
  node_id: string;
  node_type: string;
  status: string;
  attempt: number;
  input: Record<string, unknown>;
  output: Record<string, unknown>;
  prompt_tokens: number;
  completion_tokens: number;
  cost_usd: number;
  duration_ms: number;
  error: string | null;
  started_at: string | null;
  completed_at: string | null;
}

export interface TraceSpanRecord {
  id: string;
  run_id: string;
  parent_span_id: string | null;
  node_id: string | null;
  span_type: string;
  name: string;
  status: string;
  attributes: Record<string, unknown>;
  started_at_ms: number;
  duration_ms: number;
}

export interface ApprovalRecord {
  id: string;
  run_id: string;
  workflow_id: string;
  node_id: string;
  status: string;
  prompt: string;
  payload: Record<string, unknown>;
  reviewer_note: string | null;
  decided_at: string | null;
  created_at: string | null;
}

export interface ChildRunSummary {
  id: string;
  forked_from_node: string | null;
  status: string;
  created_at: string | null;
}

export interface RunTraceResponse {
  run: WorkflowRun;
  workflow: {
    id: string;
    slug: string;
    name: string;
    version: string;
  } | null;
  node_executions: NodeExecutionRecord[];
  spans: TraceSpanRecord[];
  approvals: ApprovalRecord[];
  child_runs: ChildRunSummary[];
}

export interface MemoryItemRecord {
  id: string;
  namespace: MemoryNamespace;
  title: string;
  content: string;
  tags: string[];
  metadata: Record<string, unknown>;
  importance: number;
  content_hash: string;
  created_at: string | null;
  updated_at: string | null;
  deduplicated?: boolean;
  hop?: number;
}

export interface MemoryEdgeRecord {
  id: string;
  source_id: string;
  target_id: string;
  relation: string;
  weight: number;
  created_at: string | null;
}

export interface MemoryStats {
  total_memories: number;
  total_edges: number;
  fts_indexed_rows: number;
  embedding_dim: number;
  by_namespace: Record<MemoryNamespace, number>;
}

export interface MemorySearchHit {
  memory: MemoryItemRecord;
  bm25_rank: number | null;
  vector_rank: number | null;
  vector_score: number;
  rrf_score: number;
}

export interface MemoryGraphSnapshot {
  nodes: MemoryItemRecord[];
  edges: MemoryEdgeRecord[];
  stats?: MemoryStats;
  root_id?: string;
  depth?: number;
  node_count?: number;
  edge_count?: number;
}

export interface McpLintFinding {
  tool?: string;
  code: string;
  severity: string;
  detail: string;
}

export interface McpMutatedTool {
  tool: string;
  code: string;
  severity: string;
  locked_sha256: string;
  observed_sha256: string;
}

export interface McpAuditReport {
  server_id: string;
  server_name: string;
  transport: string;
  status: "verified" | "rug_pull_detected" | "unsafe_definitions" | "drift_detected" | string;
  rug_pull_detected: boolean;
  lock_action: string;
  tool_count: number;
  tools: McpToolDefinition[];
  current_hashes: Record<string, string>;
  mutated_tools: McpMutatedTool[];
  added_tools: string[];
  removed_tools: string[];
  lint_findings: McpLintFinding[];
  latency_ms: number;
  audited_at: string | null;
}

export interface McpServerItem {
  id: string;
  name: string;
  transport: "stdio" | "http";
  command: string[];
  url: string | null;
  enabled: boolean;
  tools: McpToolDefinition[];
  tool_count: number;
  lock_hashes: Record<string, string>;
  rbac_allow: string[];
  rbac_deny: string[];
  last_audited_at: string | null;
  created_at: string | null;
  initial_audit?: McpAuditReport;
}

export interface McpToolCallResponse {
  server_id: string;
  server_name: string;
  tool_name: string;
  result: Record<string, unknown>;
  latency_ms: number;
  rbac: {
    allowed: boolean;
    reason: string;
    matched_policy: string | null;
    argument_issues: Array<Record<string, unknown>>;
  };
  guardrails_risk_score: number;
}

export interface GuardrailsFinding {
  rule_id: string;
  name: string;
  severity: string;
  weight: number;
  source: string;
  span: [number, number];
  excerpt: string;
  nested_rules?: string[];
}

export interface GuardrailsInspectResponse {
  verdict: "allow" | "warn" | "block";
  risk_score: number;
  block_threshold: number;
  normalized_text: string;
  obfuscation: {
    zero_width_count: number;
    bidi_count: number;
    tag_char_count: number;
    homoglyph_count: number;
    obfuscation_detected: boolean;
  };
  findings: GuardrailsFinding[];
  redacted_text: string;
  redaction_map: Record<string, string>;
  pii_findings: Array<{
    type: string;
    span: [number, number];
    placeholder: string;
  }>;
  pii_count: number;
  rbac: {
    allowed: boolean;
    reason: string;
    matched_policy: string | null;
    argument_issues: Array<{ code: string; argument: string; detail: string }>;
  } | null;
}

export interface ProviderVaultEntry {
  configured: boolean;
  source: "env" | "vault" | "default" | "none" | string;
  env_var: string;
  masked?: string;
  value?: string;
}

export interface RouterSettingsResponse {
  default_model: string;
  failover_chain: string[];
  global_budget_usd: number;
  vault: {
    encryption: string;
    key_file_present: boolean;
    key_path_name: string;
    encrypted_secret_count: number;
    providers: Record<string, ProviderVaultEntry>;
  };
  cost_report: {
    default_model: string;
    failover_chain: string[];
    global_budget_usd: number;
    total_runs: number;
    total_prompt_tokens: number;
    total_completion_tokens: number;
    total_tokens: number;
    total_cost_usd: number;
    by_node_type: Record<
      string,
      {
        executions: number;
        cost_usd: number;
        prompt_tokens: number;
        completion_tokens: number;
      }
    >;
    pricing_catalog: Record<
      string,
      {
        prompt_per_1m_usd: number;
        completion_per_1m_usd: number;
      }
    >;
  };
}

export interface EvalGraderOutcome {
  type: string;
  passed: boolean;
  detail: string;
}

export interface EvalTrialRecord {
  trial: number;
  passed: boolean;
  latency_ms: number;
  cost_usd: number;
  error: string | null;
  graders: EvalGraderOutcome[];
  output_preview: string;
}

export interface EvalCaseResult {
  case_id: string;
  description: string;
  mode: string;
  trials: number;
  passed_trials: number;
  pass_rate: number;
  pass_at_1: number;
  pass_at_k: number;
  pass_power_k: number;
  trial_records: EvalTrialRecord[];
}

export interface EvalRunRecord {
  id: string;
  suite_name: string;
  summary: {
    suite_name: string;
    model: string;
    case_count: number;
    trials_per_case: number;
    passed_cases: number;
    mean_pass_rate: number;
    pass_at_1: number;
    pass_at_k: number;
    pass_power_k: number;
    bootstrap_ci_95: {
      mean: number;
      low: number;
      high: number;
    };
    latency: {
      min_ms: number;
      p50_ms: number;
      p95_ms: number;
      mean_ms: number;
      max_ms: number;
    };
    total_cost_usd: number;
    seed: number;
  };
  cases: EvalCaseResult[];
  created_at: string | null;
}

export interface EvalCompareResponse {
  baseline_run_id: string;
  candidate_run_id: string;
  common_case_count: number;
  baseline_mean: number;
  candidate_mean: number;
  mean_delta: number;
  ci_95: {
    mean: number;
    low: number;
    high: number;
  };
  p_value: number;
  significant: boolean;
  method: string;
  improved_cases: number;
  regressed_cases: number;
  unchanged_cases: number;
  case_diffs: Array<{
    case_id: string;
    baseline_pass_rate: number;
    candidate_pass_rate: number;
    delta: number;
  }>;
}

export interface BenchmarkMetric {
  min_ms: number;
  p50_ms: number;
  p95_ms: number;
  mean_ms: number;
  max_ms: number;
  [key: string]: number;
}

export interface BenchmarkResponse {
  environment: {
    python: string;
    platform: string;
    cpu_count: number;
  };
  benchmarks: {
    dag_execution: BenchmarkMetric & {
      iterations: number;
      nodes_per_run: number;
      throughput_runs_per_sec: number;
    };
    hybrid_memory_rrf: BenchmarkMetric & {
      indexed_documents: number;
      queries: number;
      throughput_queries_per_sec: number;
    };
    guardrails_scan: BenchmarkMetric & {
      scans: number;
      throughput_scans_per_sec: number;
    };
    mcp_jsonrpc_dispatch: BenchmarkMetric & {
      calls: number;
      throughput_calls_per_sec: number;
    };
  };
}
