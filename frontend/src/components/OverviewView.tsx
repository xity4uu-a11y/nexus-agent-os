"use client";

import React, { useMemo, useState } from "react";
import {
  Activity,
  ArrowUpRight,
  Cpu,
  Database,
  GitBranch,
  Play,
  ShieldCheck,
  Terminal,
  Workflow,
} from "lucide-react";
import { API_BASE_URL, runWorkflow } from "@/lib/api";
import type { OverviewResponse, RunTraceResponse, WorkflowRecord } from "@/lib/types";
import {
  CopyButton,
  ErrorBanner,
  StatusPill,
  formatMs,
  formatShortTime,
  formatUsd,
} from "./ui";

type McpClientId = "claude-code" | "cursor" | "codex" | "openclaw" | "antigravity";

interface OverviewViewProps {
  overview: OverviewResponse | null;
  workflows: WorkflowRecord[];
  onRefresh: () => Promise<void>;
  onOpenRun: (runId: string) => void;
  onOpenWorkflow: (workflowId: string) => void;
  onNavigateApprovals: () => void;
}

function getDefaultInputForWorkflow(wf: WorkflowRecord): string {
  const triggerNode = wf.dag?.nodes?.find((n) => n.type === "trigger");
  const defaults = triggerNode?.config?.defaults;
  if (defaults && typeof defaults === "object") {
    return JSON.stringify(defaults, null, 2);
  }
  return "{}";
}

function buildMcpClientSnippet(client: McpClientId, apiBase: string): {
  title: string;
  subtitle: string;
  fileHint: string;
  code: string;
  skillHint: string;
} {
  const httpEndpoint = `${apiBase}/mcp`;
  switch (client) {
    case "claude-code":
      return {
        title: "Claude Code",
        subtitle: "Register the 28-tool native stdio server via CLI or project .mcp.json",
        fileHint: "CLI command or .mcp.json",
        code: `# One-line CLI registration\nclaude mcp add nexus-agent-os -- nexus mcp\n\n# Or add to .mcp.json\n{\n  "mcpServers": {\n    "nexus-agent-os": {\n      "command": "nexus",\n      "args": ["mcp"]\n    }\n  }\n}`,
        skillHint: "Copy skills/nexus-agent-os/SKILL.md into ~/.claude/skills/nexus-agent-os/SKILL.md",
      };
    case "cursor":
      return {
        title: "Cursor",
        subtitle: "Drop into .cursor/mcp.json (workspace) or ~/.cursor/mcp.json (global)",
        fileHint: ".cursor/mcp.json",
        code: `{\n  "mcpServers": {\n    "nexus-agent-os": {\n      "command": "nexus",\n      "args": ["mcp"]\n    },\n    "nexus-agent-os-http": {\n      "url": "${httpEndpoint}"\n    }\n  }\n}`,
        skillHint: "Reference skills/nexus-agent-os/SKILL.md in .cursor/rules or project skills",
      };
    case "codex":
      return {
        title: "Codex",
        subtitle: "Configure native stdio MCP tool discovery in ~/.codex/config.toml",
        fileHint: "~/.codex/config.toml",
        code: `[mcp_servers.nexus_agent_os]\ncommand = "nexus"\nargs = ["mcp"]\n\n# Optional HTTP control plane endpoint:\n# POST ${httpEndpoint}`,
        skillHint: "Place skills/nexus-agent-os/SKILL.md in ~/.codex/skills/nexus-agent-os/SKILL.md",
      };
    case "openclaw":
      return {
        title: "OpenClaw",
        subtitle: "Connect OpenClaw agents to Nexus durable DAGs, memory, and guardrails",
        fileHint: "openclaw.mcp.json",
        code: `{\n  "mcpServers": {\n    "nexus-agent-os": {\n      "transport": "stdio",\n      "command": "nexus",\n      "args": ["mcp"]\n    }\n  },\n  "skills": ["./skills/nexus-agent-os/SKILL.md"]\n}`,
        skillHint: "Load skills/nexus-agent-os/SKILL.md directly as an OpenClaw agent skill pack",
      };
    case "antigravity":
      return {
        title: "Antigravity",
        subtitle: "Wire all 28 Nexus tools over stdio or live HTTP JSON-RPC 2.0",
        fileHint: "mcp_config.json",
        code: `{\n  "mcpServers": {\n    "nexus-agent-os": {\n      "command": "nexus",\n      "args": ["mcp"],\n      "env": {\n        "NEXUS_DATA_DIR": "./data"\n      }\n    }\n  }\n}`,
        skillHint: "Install skills/nexus-agent-os/SKILL.md in your workspace skills directory",
      };
  }
}

export function OverviewView({
  overview,
  workflows,
  onRefresh,
  onOpenRun,
  onOpenWorkflow,
  onNavigateApprovals,
}: OverviewViewProps) {
  const [selectedClient, setSelectedClient] = useState<McpClientId>("claude-code");
  const [inputDrafts, setInputDrafts] = useState<Record<string, string>>({});
  const [expandedWfId, setExpandedWfId] = useState<string | null>(null);
  const [runningWfId, setRunningWfId] = useState<string | null>(null);
  const [lastLaunch, setLastLaunch] = useState<{
    workflowName: string;
    trace: RunTraceResponse;
  } | null>(null);
  const [error, setError] = useState<string | null>(null);

  const workflowById = useMemo(() => {
    const map: Record<string, WorkflowRecord> = {};
    for (const wf of workflows) {
      map[wf.id] = wf;
    }
    return map;
  }, [workflows]);

  const mcpSnippet = useMemo(
    () => buildMcpClientSnippet(selectedClient, API_BASE_URL),
    [selectedClient]
  );

  const handleQuickRun = async (wf: WorkflowRecord) => {
    setError(null);
    const raw = inputDrafts[wf.id] ?? getDefaultInputForWorkflow(wf);
    let parsed: Record<string, unknown> = {};
    try {
      const candidate = JSON.parse(raw || "{}");
      if (!candidate || typeof candidate !== "object" || Array.isArray(candidate)) {
        throw new Error("Input must be a JSON object");
      }
      parsed = candidate as Record<string, unknown>;
    } catch (err) {
      setError(
        `Invalid JSON input for ${wf.name}: ${
          err instanceof Error ? err.message : "Parse error"
        }`
      );
      return;
    }

    setRunningWfId(wf.id);
    try {
      const trace = await runWorkflow(wf.id, {
        input: parsed,
        trigger_source: "studio-overview",
      });
      setLastLaunch({ workflowName: wf.name, trace });
      await onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to run workflow");
    } finally {
      setRunningWfId(null);
    }
  };

  const counts = overview?.counts;
  const cost = overview?.cost;
  const vault = overview?.vault;

  return (
    <div className="space-y-6">
      <div className="flex flex-col sm:flex-row sm:items-end justify-between gap-2">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-ink-primary">
            Command Center
          </h1>
          <p className="text-xs text-ink-secondary mt-1">
            Local-first durable multi-agent runtime, Hybrid RRF Knowledge Graph, and native 28-tool MCP server.
          </p>
        </div>
        {vault && (
          <div className="inline-flex items-center gap-2 px-3 py-1.5 rounded-lg bg-surface border border-hairline text-xs text-ink-secondary">
            <ShieldCheck className="w-3.5 h-3.5 text-ink-primary" />
            <span className="font-mono text-[11px]">{vault.encryption}</span>
            <span className="text-ink-muted">|</span>
            <span>{vault.encrypted_secret_count} vaulted</span>
          </div>
        )}
      </div>

      <ErrorBanner message={error} onDismiss={() => setError(null)} />

      {/* Live KPI Strip */}
      <div className="grid grid-cols-2 lg:grid-cols-6 gap-3">
        <div className="nexus-card p-4">
          <div className="flex items-center justify-between text-ink-muted text-[11px] font-medium uppercase tracking-wider">
            <span>Workflows</span>
            <Workflow className="w-3.5 h-3.5" />
          </div>
          <div className="mt-2 text-2xl font-semibold font-mono tabular-nums text-ink-primary">
            {counts?.workflows ?? workflows.length}
          </div>
          <div className="mt-1 text-[11px] text-ink-muted">Validated DAG templates</div>
        </div>

        <div className="nexus-card p-4">
          <div className="flex items-center justify-between text-ink-muted text-[11px] font-medium uppercase tracking-wider">
            <span>Total Runs</span>
            <Activity className="w-3.5 h-3.5" />
          </div>
          <div className="mt-2 text-2xl font-semibold font-mono tabular-nums text-ink-primary">
            {counts?.runs ?? 0}
          </div>
          <div className="mt-1 text-[11px] text-ink-muted">
            {overview?.runs_by_status?.completed ?? 0} completed
          </div>
        </div>

        <button
          type="button"
          onClick={onNavigateApprovals}
          className="nexus-card p-4 text-left hover:border-strong transition-colors"
        >
          <div className="flex items-center justify-between text-ink-muted text-[11px] font-medium uppercase tracking-wider">
            <span>Pending HITL</span>
            <ArrowUpRight className="w-3.5 h-3.5" />
          </div>
          <div className="mt-2 flex items-baseline gap-2">
            <span className="text-2xl font-semibold font-mono tabular-nums text-ink-primary">
              {counts?.pending_approvals ?? 0}
            </span>
            {(counts?.pending_approvals ?? 0) > 0 && (
              <StatusPill status="pending" label="Action needed" />
            )}
          </div>
          <div className="mt-1 text-[11px] text-ink-muted">Durable checkpoints</div>
        </button>

        <div className="nexus-card p-4">
          <div className="flex items-center justify-between text-ink-muted text-[11px] font-medium uppercase tracking-wider">
            <span>Memory Graph</span>
            <Database className="w-3.5 h-3.5" />
          </div>
          <div className="mt-2 text-2xl font-semibold font-mono tabular-nums text-ink-primary">
            {counts?.memories ?? 0}
          </div>
          <div className="mt-1 text-[11px] text-ink-muted">
            {counts?.memory_edges ?? 0} typed graph edges
          </div>
        </div>

        <div className="nexus-card p-4">
          <div className="flex items-center justify-between text-ink-muted text-[11px] font-medium uppercase tracking-wider">
            <span>MCP Surface</span>
            <Cpu className="w-3.5 h-3.5" />
          </div>
          <div className="mt-2 text-2xl font-semibold font-mono tabular-nums text-ink-primary">
            {counts?.mcp_native_tools ?? 28}
          </div>
          <div className="mt-1 text-[11px] text-ink-muted">
            Native tools + {counts?.mcp_servers ?? 0} hub servers
          </div>
        </div>

        <div className="nexus-card p-4">
          <div className="flex items-center justify-between text-ink-muted text-[11px] font-medium uppercase tracking-wider">
            <span>Total Spend</span>
            <ShieldCheck className="w-3.5 h-3.5" />
          </div>
          <div className="mt-2 text-2xl font-semibold font-mono tabular-nums text-ink-primary">
            {formatUsd(cost?.total_cost_usd)}
          </div>
          <div className="mt-1 text-[11px] text-ink-muted font-mono">
            Cap {formatUsd(cost?.global_budget_usd ?? 25)}
          </div>
        </div>
      </div>

      {/* Last Quick-Launch Result Banner */}
      {lastLaunch && (
        <div className="nexus-card p-4 flex flex-col md:flex-row md:items-center justify-between gap-3 bg-elevated">
          <div className="space-y-1">
            <div className="flex items-center gap-2.5 flex-wrap">
              <span className="text-xs font-semibold text-ink-primary">
                Launched: {lastLaunch.workflowName}
              </span>
              <StatusPill status={lastLaunch.trace.run.status} />
              <span className="font-mono text-[11px] text-ink-muted">
                {lastLaunch.trace.run.id}
              </span>
            </div>
            <p className="text-xs text-ink-secondary">
              {lastLaunch.trace.node_executions.length} node executions ·{" "}
              {formatMs(lastLaunch.trace.run.duration_ms)} ·{" "}
              {formatUsd(lastLaunch.trace.run.total_cost_usd)}
              {lastLaunch.trace.run.status === "awaiting_approval"
                ? " — Paused at Human-in-the-Loop approval gate."
                : ""}
            </p>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={() => onOpenRun(lastLaunch.trace.run.id)}
              className="nexus-btn-primary px-3 py-1.5"
            >
              Inspect Trace
            </button>
            <button
              type="button"
              onClick={() => setLastLaunch(null)}
              className="nexus-btn-secondary px-3 py-1.5"
            >
              Dismiss
            </button>
          </div>
        </div>
      )}

      {/* Quick-Launch Workflow Gallery + 1-Click MCP Client Config Generator */}
      <div className="grid grid-cols-1 xl:grid-cols-12 gap-5">
        <div className="xl:col-span-7 space-y-3">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold text-ink-primary">
              Quick-Launch Workflow Gallery
            </h2>
            <span className="text-xs text-ink-muted">
              1-click durable execution with custom JSON payload
            </span>
          </div>

          <div className="grid grid-cols-1 gap-3">
            {workflows.map((wf) => {
              const isExpanded = expandedWfId === wf.id;
              const draft = inputDrafts[wf.id] ?? getDefaultInputForWorkflow(wf);
              const isRunning = runningWfId === wf.id;
              return (
                <div key={wf.id} className="nexus-card p-4 space-y-3">
                  <div className="flex flex-col sm:flex-row sm:items-start justify-between gap-3">
                    <div className="space-y-1 min-w-0">
                      <div className="flex items-center gap-2 flex-wrap">
                        <h3 className="text-sm font-semibold text-ink-primary">
                          {wf.name}
                        </h3>
                        <span className="font-mono text-[11px] text-ink-muted px-1.5 py-0.5 rounded bg-elevated border border-hairline">
                          {wf.slug}
                        </span>
                        <span className="font-mono text-[11px] text-ink-muted">
                          v{wf.version}
                        </span>
                      </div>
                      <p className="text-xs text-ink-secondary leading-relaxed">
                        {wf.description}
                      </p>
                      <div className="flex items-center gap-1.5 flex-wrap pt-1">
                        <span className="text-[11px] font-mono text-ink-muted">
                          {wf.dag?.nodes?.length ?? wf.node_count ?? 0} nodes ·{" "}
                          {wf.dag?.edges?.length ?? wf.edge_count ?? 0} edges
                        </span>
                        {wf.tags.map((tag) => (
                          <span
                            key={tag}
                            className="text-[11px] px-2 py-0.5 rounded-full bg-elevated text-ink-secondary border border-hairline"
                          >
                            {tag}
                          </span>
                        ))}
                      </div>
                    </div>

                    <div className="flex items-center gap-2 shrink-0">
                      <button
                        type="button"
                        onClick={() =>
                          setExpandedWfId(isExpanded ? null : wf.id)
                        }
                        className="nexus-btn-secondary px-2.5 py-1.5 text-xs"
                      >
                        {isExpanded ? "Hide JSON" : "Edit Input"}
                      </button>
                      <button
                        type="button"
                        onClick={() => onOpenWorkflow(wf.id)}
                        className="nexus-btn-secondary px-2.5 py-1.5 text-xs"
                      >
                        DAG Studio
                      </button>
                      <button
                        type="button"
                        disabled={isRunning}
                        onClick={() => handleQuickRun(wf)}
                        className="nexus-btn-primary inline-flex items-center gap-1.5 px-3 py-1.5 text-xs"
                      >
                        <Play className="w-3.5 h-3.5" />
                        <span>{isRunning ? "Running..." : "Run"}</span>
                      </button>
                    </div>
                  </div>

                  {isExpanded && (
                    <div className="pt-2 border-t border-hairline space-y-1.5">
                      <label className="block text-[11px] font-medium text-ink-muted uppercase tracking-wider">
                        Trigger Input JSON
                      </label>
                      <textarea
                        value={draft}
                        onChange={(e) =>
                          setInputDrafts((prev) => ({
                            ...prev,
                            [wf.id]: e.target.value,
                          }))
                        }
                        rows={5}
                        spellCheck={false}
                        className="nexus-input w-full p-2.5 font-mono text-xs leading-relaxed"
                      />
                    </div>
                  )}
                </div>
              );
            })}
            {workflows.length === 0 && (
              <div className="nexus-card p-6 text-center text-xs text-ink-muted">
                No workflows loaded yet. Verify the backend FastAPI server is running on{" "}
                <span className="font-mono">{API_BASE_URL}</span>.
              </div>
            )}
          </div>
        </div>

        {/* 1-Click MCP Client Config Generator */}
        <div className="xl:col-span-5 space-y-3">
          <div className="flex items-center justify-between">
            <h2 className="text-sm font-semibold text-ink-primary flex items-center gap-2">
              <Terminal className="w-4 h-4 text-ink-secondary" />
              <span>1-Click MCP Client Setup</span>
            </h2>
            <span className="font-mono text-[11px] text-ink-muted">
              28 Tools · stdio / HTTP
            </span>
          </div>

          <div className="nexus-card p-4 space-y-4">
            <div className="flex items-center gap-1 p-1 rounded-lg bg-elevated border border-hairline overflow-x-auto">
              {(
                [
                  { id: "claude-code", label: "Claude Code" },
                  { id: "cursor", label: "Cursor" },
                  { id: "codex", label: "Codex" },
                  { id: "openclaw", label: "OpenClaw" },
                  { id: "antigravity", label: "Antigravity" },
                ] as const
              ).map((tab) => {
                const active = selectedClient === tab.id;
                return (
                  <button
                    key={tab.id}
                    type="button"
                    onClick={() => setSelectedClient(tab.id)}
                    className={`px-2.5 py-1.5 rounded-md text-xs font-medium transition-colors whitespace-nowrap flex-1 ${
                      active
                        ? "bg-surface text-ink-primary border border-hairline shadow-hairline"
                        : "text-ink-secondary hover:text-ink-primary"
                    }`}
                  >
                    {tab.label}
                  </button>
                );
              })}
            </div>

            <div className="space-y-1">
              <div className="flex items-center justify-between gap-2">
                <div>
                  <h3 className="text-xs font-semibold text-ink-primary">
                    {mcpSnippet.title}
                  </h3>
                  <p className="text-[11px] text-ink-secondary">
                    {mcpSnippet.subtitle}
                  </p>
                </div>
                <CopyButton value={mcpSnippet.code} label="Copy Config" />
              </div>
            </div>

            <div className="space-y-1.5">
              <div className="flex items-center justify-between text-[11px] text-ink-muted font-mono">
                <span>{mcpSnippet.fileHint}</span>
                <span>protocol 2024-11-05</span>
              </div>
              <pre className="font-mono text-[11px] leading-relaxed bg-elevated border border-hairline rounded-lg p-3 overflow-x-auto text-ink-primary">
                {mcpSnippet.code}
              </pre>
            </div>

            <div className="rounded-lg bg-elevated border border-hairline p-3 space-y-1">
              <div className="text-[11px] font-medium text-ink-primary">
                Agent Skill Companion (SKILL.md)
              </div>
              <p className="text-[11px] text-ink-secondary leading-relaxed">
                {mcpSnippet.skillHint}
              </p>
              <div className="pt-1 flex items-center justify-between gap-2 text-[11px] font-mono text-ink-muted">
                <span>HTTP JSON-RPC: POST {API_BASE_URL}/mcp</span>
                <CopyButton value={`${API_BASE_URL}/mcp`} label="Copy URL" />
              </div>
            </div>
          </div>
        </div>
      </div>

      {/* Recent Runs Table */}
      <div className="nexus-card overflow-hidden">
        <div className="px-4 py-3 border-b border-hairline flex items-center justify-between">
          <div>
            <h2 className="text-sm font-semibold text-ink-primary">Recent Workflow Runs</h2>
            <p className="text-[11px] text-ink-muted">
              Click any execution to inspect hierarchical trace spans, approvals, or time-travel replay.
            </p>
          </div>
          <span className="font-mono text-[11px] text-ink-muted">
            Showing {overview?.recent_runs?.length ?? 0} latest
          </span>
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-left border-collapse text-xs">
            <thead>
              <tr className="border-b border-hairline bg-elevated text-[11px] font-medium text-ink-muted uppercase tracking-wider">
                <th className="py-2.5 px-4">Run ID</th>
                <th className="py-2.5 px-4">Workflow</th>
                <th className="py-2.5 px-4">Status</th>
                <th className="py-2.5 px-4">Trigger</th>
                <th className="py-2.5 px-4 text-right">Tokens</th>
                <th className="py-2.5 px-4 text-right">Cost</th>
                <th className="py-2.5 px-4 text-right">Duration</th>
                <th className="py-2.5 px-4 text-right">Started</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-hairline">
              {(overview?.recent_runs ?? []).map((run) => {
                const wf = workflowById[run.workflow_id];
                const totalTokens =
                  (run.total_prompt_tokens || 0) + (run.total_completion_tokens || 0);
                return (
                  <tr
                    key={run.id}
                    onClick={() => onOpenRun(run.id)}
                    className="hover:bg-elevated/70 cursor-pointer transition-colors"
                  >
                    <td className="py-2.5 px-4 font-mono text-[11px] text-ink-primary whitespace-nowrap">
                      <div className="flex items-center gap-1.5">
                        <span>{run.id}</span>
                        {run.parent_run_id && (
                          <span
                            title={`Forked from ${run.parent_run_id} at ${run.forked_from_node}`}
                            className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded bg-elevated border border-hairline text-[10px] text-ink-secondary"
                          >
                            <GitBranch className="w-2.5 h-2.5" />
                            fork
                          </span>
                        )}
                      </div>
                    </td>
                    <td className="py-2.5 px-4 text-ink-primary font-medium">
                      {wf ? wf.name : run.workflow_id}
                    </td>
                    <td className="py-2.5 px-4">
                      <StatusPill status={run.status} />
                    </td>
                    <td className="py-2.5 px-4 font-mono text-[11px] text-ink-secondary">
                      {run.trigger_source}
                    </td>
                    <td className="py-2.5 px-4 text-right font-mono tabular-nums text-ink-secondary">
                      {totalTokens.toLocaleString()}
                    </td>
                    <td className="py-2.5 px-4 text-right font-mono tabular-nums text-ink-primary">
                      {formatUsd(run.total_cost_usd)}
                    </td>
                    <td className="py-2.5 px-4 text-right font-mono tabular-nums text-ink-secondary">
                      {formatMs(run.duration_ms)}
                    </td>
                    <td className="py-2.5 px-4 text-right text-ink-muted whitespace-nowrap">
                      {formatShortTime(run.created_at)}
                    </td>
                  </tr>
                );
              })}
              {(overview?.recent_runs?.length ?? 0) === 0 && (
                <tr>
                  <td
                    colSpan={8}
                    className="py-8 px-4 text-center text-xs text-ink-muted"
                  >
                    No workflow runs recorded yet. Launch any workflow above to generate a live trace.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
