"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  Check,
  Clock,
  GitBranch,
  History,
  Play,
  RefreshCw,
  ShieldAlert,
  X,
} from "lucide-react";
import {
  approveRequest,
  fetchApprovals,
  fetchRunTrace,
  fetchRuns,
  rejectRequest,
  replayRunFromNode,
} from "@/lib/api";
import type {
  ApprovalRecord,
  RunTraceResponse,
  TraceSpanRecord,
  WorkflowRecord,
  WorkflowRun,
} from "@/lib/types";
import {
  ErrorBanner,
  JsonBlock,
  StatusPill,
  formatMs,
  formatShortTime,
  formatUsd,
} from "./ui";

interface TracesApprovalsViewProps {
  workflows: WorkflowRecord[];
  selectedRunId: string | null;
  onSelectRun: (runId: string) => void;
  onRefreshOverview: () => Promise<void>;
}

const SPAN_COLORS: Record<string, string> = {
  workflow: "#475569",
  node: "#2563eb",
  llm: "#4f46e5",
  tool: "#0d9488",
  memory: "#0284c7",
  guardrail: "#d97706",
  hitl: "#b45309",
};

interface FlattenedSpan {
  span: TraceSpanRecord;
  depth: number;
}

function buildSpanHierarchy(spans: TraceSpanRecord[]): FlattenedSpan[] {
  const byId = new Map<string, TraceSpanRecord>();
  const children = new Map<string, TraceSpanRecord[]>();
  const roots: TraceSpanRecord[] = [];

  for (const sp of spans) {
    byId.set(sp.id, sp);
    children.set(sp.id, []);
  }

  for (const sp of spans) {
    if (sp.parent_span_id && byId.has(sp.parent_span_id)) {
      children.get(sp.parent_span_id)!.push(sp);
    } else {
      roots.push(sp);
    }
  }

  const out: FlattenedSpan[] = [];
  const visit = (node: TraceSpanRecord, depth: number) => {
    out.push({ span: node, depth });
    const kids = (children.get(node.id) ?? []).sort(
      (a, b) => a.started_at_ms - b.started_at_ms
    );
    for (const kid of kids) visit(kid, depth + 1);
  };

  roots.sort((a, b) => a.started_at_ms - b.started_at_ms);
  for (const r of roots) visit(r, 0);
  return out;
}

export function TracesApprovalsView({
  workflows,
  selectedRunId,
  onSelectRun,
  onRefreshOverview,
}: TracesApprovalsViewProps) {
  const [approvalsFilter, setApprovalsFilter] = useState<"pending" | "all">("pending");
  const [approvals, setApprovals] = useState<ApprovalRecord[]>([]);
  const [runs, setRuns] = useState<WorkflowRun[]>([]);
  const [trace, setTrace] = useState<RunTraceResponse | null>(null);
  const [selectedSpan, setSelectedSpan] = useState<TraceSpanRecord | null>(null);

  const [reviewerNotes, setReviewerNotes] = useState<Record<string, string>>({});
  const [decidingId, setDecidingId] = useState<string | null>(null);

  // Time-Travel Replay Drawer state
  const [replayOpen, setReplayOpen] = useState(false);
  const [replayNodeId, setReplayNodeId] = useState<string>("");
  const [replayOverrideInputs, setReplayOverrideInputs] = useState<string>("{}");
  const [replayOverrideContext, setReplayOverrideContext] = useState<string>("{}");
  const [replaying, setReplaying] = useState(false);

  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const workflowById = useMemo(() => {
    const map: Record<string, WorkflowRecord> = {};
    for (const wf of workflows) map[wf.id] = wf;
    return map;
  }, [workflows]);

  const loadListData = useCallback(async () => {
    setLoading(true);
    try {
      const [apRes, runsRes] = await Promise.all([
        fetchApprovals(approvalsFilter),
        fetchRuns({ limit: 50 }),
      ]);
      setApprovals(apRes.approvals);
      setRuns(runsRes.runs);
      if (!selectedRunId && runsRes.runs.length > 0) {
        onSelectRun(runsRes.runs[0].id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load traces and approvals");
    } finally {
      setLoading(false);
    }
  }, [approvalsFilter, selectedRunId, onSelectRun]);

  useEffect(() => {
    loadListData();
  }, [loadListData]);

  const loadSelectedTrace = useCallback(async (runId: string) => {
    try {
      const data = await fetchRunTrace(runId);
      setTrace(data);
      setSelectedSpan(data.spans[0] ?? null);
      if (data.node_executions.length > 0) {
        setReplayNodeId((prev) =>
          data.node_executions.some((ne) => ne.node_id === prev)
            ? prev
            : data.node_executions[data.node_executions.length - 1].node_id
        );
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to fetch run trace");
    }
  }, []);

  useEffect(() => {
    if (selectedRunId) {
      loadSelectedTrace(selectedRunId);
    }
  }, [selectedRunId, loadSelectedTrace]);

  const handleDecision = async (approval: ApprovalRecord, decision: "approve" | "reject") => {
    setError(null);
    setDecidingId(approval.id);
    const note =
      reviewerNotes[approval.id]?.trim() ||
      (decision === "approve"
        ? "Approved via Nexus Studio"
        : "Rejected via Nexus Studio");

    try {
      const updatedTrace =
        decision === "approve"
          ? await approveRequest(approval.id, { reviewer_note: note })
          : await rejectRequest(approval.id, { reviewer_note: note });
      setTrace(updatedTrace);
      onSelectRun(updatedTrace.run.id);
      await Promise.all([loadListData(), onRefreshOverview()]);
    } catch (err) {
      setError(err instanceof Error ? err.message : `Failed to ${decision} request`);
    } finally {
      setDecidingId(null);
    }
  };

  const openReplayAtNode = (nodeId: string) => {
    setReplayNodeId(nodeId);
    setReplayOverrideInputs(JSON.stringify(trace?.run.input ?? {}, null, 2));
    setReplayOverrideContext("{}");
    setReplayOpen(true);
  };

  const handleReplaySubmit = async () => {
    if (!trace || !replayNodeId) return;
    setError(null);

    let parsedInputs: Record<string, unknown> = {};
    let parsedContext: Record<string, unknown> = {};
    try {
      parsedInputs = JSON.parse(replayOverrideInputs || "{}") as Record<string, unknown>;
      parsedContext = JSON.parse(replayOverrideContext || "{}") as Record<string, unknown>;
    } catch (err) {
      setError(
        `Invalid replay override JSON: ${
          err instanceof Error ? err.message : "Parse error"
        }`
      );
      return;
    }

    setReplaying(true);
    try {
      const forkedTrace = await replayRunFromNode(trace.run.id, {
        from_node_id: replayNodeId,
        override_inputs: parsedInputs,
        override_context: parsedContext,
      });
      setReplayOpen(false);
      setTrace(forkedTrace);
      onSelectRun(forkedTrace.run.id);
      await Promise.all([loadListData(), onRefreshOverview()]);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Time-travel replay failed");
    } finally {
      setReplaying(false);
    }
  };

  // Waterfall timeline calculations
  const flatSpans = useMemo(
    () => buildSpanHierarchy(trace?.spans ?? []),
    [trace]
  );

  const timelineBounds = useMemo(() => {
    if (!flatSpans.length) return { minStart: 0, totalRange: 1 };
    const minStart = Math.min(...flatSpans.map((f) => f.span.started_at_ms));
    const maxEnd = Math.max(
      ...flatSpans.map((f) => f.span.started_at_ms + Math.max(0.1, f.span.duration_ms))
    );
    return {
      minStart,
      totalRange: Math.max(0.5, maxEnd - minStart),
    };
  }, [flatSpans]);

  return (
    <div className="space-y-5">
      <div className="flex flex-col sm:flex-row sm:items-end justify-between gap-2">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-ink-primary">
            Traces, Time-Travel &amp; HITL Approvals
          </h1>
          <p className="text-xs text-ink-secondary mt-0.5">
            Resolve checkpointed Human-in-the-Loop gates, inspect hierarchical span waterfalls, and fork runs from any node.
          </p>
        </div>
        <button
          type="button"
          onClick={() => loadListData()}
          className="nexus-btn-secondary inline-flex items-center gap-1.5 px-3 py-1.5 self-start sm:self-auto"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? "animate-spin" : ""}`} />
          <span>Refresh</span>
        </button>
      </div>

      <ErrorBanner message={error} onDismiss={() => setError(null)} />

      {/* Pending HITL Approval Queue */}
      <div className="nexus-card overflow-hidden">
        <div className="px-4 py-3 border-b border-hairline flex flex-wrap items-center justify-between gap-2 bg-elevated/60">
          <div className="flex items-center gap-2">
            <ShieldAlert className="w-4 h-4 text-ink-primary" />
            <h2 className="text-sm font-semibold text-ink-primary">
              Human-in-the-Loop Approval Queue
            </h2>
            <span className="font-mono text-[11px] px-1.5 py-0.5 rounded bg-surface border border-hairline text-ink-secondary">
              {approvals.length}
            </span>
          </div>
          <div className="flex items-center gap-1 p-0.5 rounded-lg bg-surface border border-hairline">
            {(["pending", "all"] as const).map((tab) => (
              <button
                key={tab}
                type="button"
                onClick={() => setApprovalsFilter(tab)}
                className={`px-2.5 py-1 rounded-md text-xs font-medium capitalize ${
                  approvalsFilter === tab
                    ? "bg-elevated text-ink-primary"
                    : "text-ink-muted hover:text-ink-primary"
                }`}
              >
                {tab}
              </button>
            ))}
          </div>
        </div>

        <div className="divide-y divide-hairline">
          {approvals.map((ap) => {
            const wf = workflowById[ap.workflow_id];
            const isPending = ap.status === "pending";
            const busy = decidingId === ap.id;
            return (
              <div key={ap.id} className="p-4 space-y-3">
                <div className="flex flex-col lg:flex-row lg:items-start justify-between gap-3">
                  <div className="space-y-1">
                    <div className="flex items-center gap-2 flex-wrap">
                      <StatusPill status={ap.status} />
                      <span className="text-xs font-semibold text-ink-primary">
                        {wf ? wf.name : ap.workflow_id}
                      </span>
                      <span className="font-mono text-[11px] text-ink-muted">
                        node: {ap.node_id}
                      </span>
                      <button
                        type="button"
                        onClick={() => onSelectRun(ap.run_id)}
                        className="font-mono text-[11px] text-accent hover:underline"
                      >
                        run: {ap.run_id}
                      </button>
                    </div>
                    <p className="text-sm text-ink-primary font-medium">
                      {ap.prompt}
                    </p>
                    {ap.reviewer_note && !isPending && (
                      <p className="text-xs text-ink-secondary">
                        Reviewer note: {ap.reviewer_note}
                      </p>
                    )}
                  </div>

                  <div className="text-[11px] text-ink-muted whitespace-nowrap">
                    Created {formatShortTime(ap.created_at)}
                  </div>
                </div>

                {ap.payload && Object.keys(ap.payload).length > 0 && (
                  <JsonBlock data={ap.payload} maxHeight="max-h-36" />
                )}

                {isPending && (
                  <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-2 pt-1">
                    <input
                      type="text"
                      placeholder="Reviewer audit note (optional)"
                      value={reviewerNotes[ap.id] ?? ""}
                      onChange={(e) =>
                        setReviewerNotes((prev) => ({
                          ...prev,
                          [ap.id]: e.target.value,
                        }))
                      }
                      className="nexus-input flex-1 px-3 py-1.5 text-xs"
                    />
                    <div className="flex items-center gap-2 shrink-0">
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => handleDecision(ap, "approve")}
                        className="nexus-btn-pass inline-flex items-center gap-1.5 px-3 py-1.5"
                      >
                        <Check className="w-3.5 h-3.5" />
                        <span>{busy ? "Resuming..." : "Approve & Resume"}</span>
                      </button>
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => handleDecision(ap, "reject")}
                        className="nexus-btn-danger inline-flex items-center gap-1.5 px-3 py-1.5"
                      >
                        <X className="w-3.5 h-3.5" />
                        <span>Reject</span>
                      </button>
                    </div>
                  </div>
                )}
              </div>
            );
          })}

          {approvals.length === 0 && (
            <div className="px-4 py-6 text-center text-xs text-ink-muted">
              {approvalsFilter === "pending"
                ? "No pending HITL approvals. Launch the PR Security Gate (HITL) workflow to test durable pause and resume."
                : "No approval records found."}
            </div>
          )}
        </div>
      </div>

      {/* Main Trace Explorer: Runs List + Hierarchical Waterfall & Replay */}
      <div className="grid grid-cols-1 xl:grid-cols-12 gap-4">
        {/* Runs Sidebar */}
        <div className="xl:col-span-4 nexus-card overflow-hidden flex flex-col max-h-[760px]">
          <div className="px-4 py-3 border-b border-hairline flex items-center justify-between bg-elevated/50">
            <span className="text-xs font-semibold text-ink-primary">
              Execution History
            </span>
            <span className="font-mono text-[11px] text-ink-muted">
              {runs.length} runs
            </span>
          </div>

          <div className="divide-y divide-hairline overflow-y-auto flex-1">
            {runs.map((r) => {
              const wf = workflowById[r.workflow_id];
              const active = trace?.run.id === r.id;
              return (
                <button
                  key={r.id}
                  type="button"
                  onClick={() => onSelectRun(r.id)}
                  className={`w-full text-left px-4 py-3 transition-colors space-y-1.5 ${
                    active ? "bg-accent-soft/70" : "hover:bg-elevated/60"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-semibold text-ink-primary truncate">
                      {wf ? wf.name : r.workflow_id}
                    </span>
                    <StatusPill status={r.status} />
                  </div>
                  <div className="flex items-center justify-between text-[11px] font-mono text-ink-muted">
                    <span className="flex items-center gap-1 truncate">
                      {r.parent_run_id && <GitBranch className="w-3 h-3 text-accent shrink-0" />}
                      {r.id}
                    </span>
                    <span>{formatMs(r.duration_ms)}</span>
                  </div>
                  <div className="flex items-center justify-between text-[11px] text-ink-muted">
                    <span>
                      {(r.total_prompt_tokens + r.total_completion_tokens).toLocaleString()} tok ·{" "}
                      {formatUsd(r.total_cost_usd)}
                    </span>
                    <span>{formatShortTime(r.created_at)}</span>
                  </div>
                </button>
              );
            })}
            {runs.length === 0 && (
              <div className="p-6 text-center text-xs text-ink-muted">
                No workflow runs recorded yet.
              </div>
            )}
          </div>
        </div>

        {/* Selected Run Trace Detail */}
        <div className="xl:col-span-8 space-y-4">
          {trace ? (
            <>
              {/* Run Header Summary */}
              <div className="nexus-card p-4 space-y-3">
                <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                  <div className="space-y-1">
                    <div className="flex items-center gap-2 flex-wrap">
                      <h2 className="text-sm font-semibold text-ink-primary">
                        {trace.workflow?.name ?? trace.run.workflow_id}
                      </h2>
                      <StatusPill status={trace.run.status} />
                      <span className="font-mono text-[11px] text-ink-muted">
                        {trace.run.id}
                      </span>
                    </div>
                    {trace.run.parent_run_id && (
                      <div className="text-xs text-ink-secondary flex items-center gap-1.5">
                        <GitBranch className="w-3.5 h-3.5 text-accent" />
                        <span>Forked from</span>
                        <button
                          type="button"
                          onClick={() => onSelectRun(trace.run.parent_run_id!)}
                          className="font-mono text-accent hover:underline"
                        >
                          {trace.run.parent_run_id}
                        </button>
                        <span>at node</span>
                        <span className="font-mono font-semibold text-ink-primary">
                          {trace.run.forked_from_node}
                        </span>
                      </div>
                    )}
                  </div>

                  <button
                    type="button"
                    disabled={trace.node_executions.length === 0}
                    onClick={() =>
                      openReplayAtNode(
                        trace.node_executions[trace.node_executions.length - 1]?.node_id || ""
                      )
                    }
                    className="nexus-btn-primary inline-flex items-center gap-1.5 px-3 py-1.5 self-start sm:self-auto"
                  >
                    <History className="w-3.5 h-3.5" />
                    <span>Time-Travel Replay</span>
                  </button>
                </div>

                <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
                  <div className="bg-elevated border border-hairline rounded-lg p-2.5">
                    <div className="text-[10px] uppercase text-ink-muted">Duration</div>
                    <div className="font-mono text-xs font-semibold text-ink-primary mt-0.5">
                      {formatMs(trace.run.duration_ms)}
                    </div>
                  </div>
                  <div className="bg-elevated border border-hairline rounded-lg p-2.5">
                    <div className="text-[10px] uppercase text-ink-muted">Tokens (P/C)</div>
                    <div className="font-mono text-xs font-semibold text-ink-primary mt-0.5">
                      {trace.run.total_prompt_tokens} / {trace.run.total_completion_tokens}
                    </div>
                  </div>
                  <div className="bg-elevated border border-hairline rounded-lg p-2.5">
                    <div className="text-[10px] uppercase text-ink-muted">Total Cost</div>
                    <div className="font-mono text-xs font-semibold text-ink-primary mt-0.5">
                      {formatUsd(trace.run.total_cost_usd)}
                    </div>
                  </div>
                  <div className="bg-elevated border border-hairline rounded-lg p-2.5">
                    <div className="text-[10px] uppercase text-ink-muted">Trigger</div>
                    <div className="font-mono text-xs font-semibold text-ink-primary mt-0.5">
                      {trace.run.trigger_source}
                    </div>
                  </div>
                </div>

                {trace.child_runs.length > 0 && (
                  <div className="flex items-center gap-2 flex-wrap pt-1 text-xs">
                    <span className="text-ink-muted">Forked child runs:</span>
                    {trace.child_runs.map((cr) => (
                      <button
                        key={cr.id}
                        type="button"
                        onClick={() => onSelectRun(cr.id)}
                        className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-elevated border border-hairline font-mono text-[11px] text-accent hover:border-strong"
                      >
                        <GitBranch className="w-3 h-3" />
                        <span>{cr.id}</span>
                        {cr.forked_from_node && (
                          <span className="text-ink-muted">@{cr.forked_from_node}</span>
                        )}
                      </button>
                    ))}
                  </div>
                )}
              </div>

              {/* Hierarchical Waterfall Span Timeline */}
              <div className="nexus-card overflow-hidden">
                <div className="px-4 py-3 border-b border-hairline flex items-center justify-between bg-elevated/50">
                  <div className="flex items-center gap-2">
                    <Clock className="w-4 h-4 text-ink-secondary" />
                    <h3 className="text-xs font-semibold text-ink-primary">
                      Hierarchical Waterfall Span Timeline
                    </h3>
                  </div>
                  <span className="font-mono text-[11px] text-ink-muted">
                    {flatSpans.length} spans · total {formatMs(timelineBounds.totalRange)}
                  </span>
                </div>

                <div className="divide-y divide-hairline max-h-80 overflow-y-auto">
                  {flatSpans.map(({ span, depth }) => {
                    const leftPct = Math.max(
                      0,
                      Math.min(
                        98,
                        ((span.started_at_ms - timelineBounds.minStart) /
                          timelineBounds.totalRange) *
                          100
                      )
                    );
                    const widthPct = Math.max(
                      1.5,
                      Math.min(
                        100 - leftPct,
                        (Math.max(0.05, span.duration_ms) / timelineBounds.totalRange) * 100
                      )
                    );
                    const barColor = SPAN_COLORS[span.span_type] ?? "#64748b";
                    const isSelected = selectedSpan?.id === span.id;
                    const costAttr = span.attributes?.cost_usd as number | undefined;
                    const tokAttr =
                      ((span.attributes?.prompt_tokens as number | undefined) ?? 0) +
                      ((span.attributes?.completion_tokens as number | undefined) ?? 0);

                    return (
                      <div
                        key={span.id}
                        onClick={() => setSelectedSpan(span)}
                        className={`px-4 py-2 grid grid-cols-12 items-center gap-3 cursor-pointer text-xs transition-colors ${
                          isSelected ? "bg-accent-soft/70" : "hover:bg-elevated/60"
                        }`}
                      >
                        <div
                          className="col-span-5 flex items-center gap-2 min-w-0"
                          style={{ paddingLeft: `${depth * 14}px` }}
                        >
                          <span
                            className="w-2 h-2 rounded-sm shrink-0"
                            style={{ backgroundColor: barColor }}
                          />
                          <span className="font-mono text-[10px] uppercase px-1.5 py-0.5 rounded bg-elevated border border-hairline text-ink-secondary shrink-0">
                            {span.span_type}
                          </span>
                          <span className="truncate text-ink-primary font-medium">
                            {span.name}
                          </span>
                        </div>

                        <div className="col-span-4 relative h-5 bg-elevated rounded overflow-hidden border border-hairline/70">
                          <div
                            style={{
                              left: `${leftPct}%`,
                              width: `${widthPct}%`,
                              backgroundColor: barColor,
                            }}
                            className="absolute top-0.5 bottom-0.5 rounded-sm opacity-85"
                          />
                        </div>

                        <div className="col-span-3 flex items-center justify-end gap-2 font-mono text-[11px] tabular-nums text-ink-secondary">
                          {tokAttr > 0 && (
                            <span className="text-ink-muted">{tokAttr}t</span>
                          )}
                          {costAttr != null && costAttr > 0 && (
                            <span className="text-ink-muted">{formatUsd(costAttr)}</span>
                          )}
                          <span className="text-ink-primary font-medium">
                            {formatMs(span.duration_ms)}
                          </span>
                        </div>
                      </div>
                    );
                  })}
                </div>

                {selectedSpan && (
                  <div className="p-4 border-t border-hairline bg-elevated/40 space-y-2">
                    <div className="flex items-center justify-between">
                      <span className="text-xs font-semibold text-ink-primary">
                        Span Attributes — {selectedSpan.name} ({selectedSpan.span_type})
                      </span>
                      <StatusPill status={selectedSpan.status} />
                    </div>
                    <JsonBlock data={selectedSpan.attributes} maxHeight="max-h-40" />
                  </div>
                )}
              </div>

              {/* Node Executions Table with Quick Replay */}
              <div className="nexus-card overflow-hidden">
                <div className="px-4 py-3 border-b border-hairline bg-elevated/50 flex items-center justify-between">
                  <h3 className="text-xs font-semibold text-ink-primary">
                    Node Execution Checkpoints
                  </h3>
                  <span className="text-[11px] text-ink-muted">
                    Select any checkpoint to time-travel fork downstream
                  </span>
                </div>
                <div className="divide-y divide-hairline">
                  {trace.node_executions.map((ne) => (
                    <details key={ne.id} className="group">
                      <summary className="px-4 py-2.5 flex items-center justify-between gap-2 cursor-pointer hover:bg-elevated/50 list-none">
                        <div className="flex items-center gap-2.5 min-w-0">
                          <StatusPill status={ne.status} />
                          <span className="font-mono text-xs font-semibold text-ink-primary">
                            {ne.node_id}
                          </span>
                          <span className="font-mono text-[11px] text-ink-muted">
                            {ne.node_type}
                          </span>
                        </div>
                        <div className="flex items-center gap-3 shrink-0">
                          <span className="font-mono text-[11px] text-ink-secondary">
                            {formatMs(ne.duration_ms)} · {formatUsd(ne.cost_usd)}
                          </span>
                          <button
                            type="button"
                            onClick={(e) => {
                              e.preventDefault();
                              openReplayAtNode(ne.node_id);
                            }}
                            className="nexus-btn-secondary inline-flex items-center gap-1 px-2 py-1 text-[11px]"
                          >
                            <Play className="w-3 h-3" />
                            <span>Replay from here</span>
                          </button>
                        </div>
                      </summary>
                      <div className="px-4 pb-3 pt-1 grid grid-cols-1 md:grid-cols-2 gap-3 bg-elevated/30">
                        <div className="space-y-1">
                          <div className="text-[10px] font-semibold uppercase tracking-wider text-ink-muted">
                            Input
                          </div>
                          <JsonBlock data={ne.input} maxHeight="max-h-40" />
                        </div>
                        <div className="space-y-1">
                          <div className="text-[10px] font-semibold uppercase tracking-wider text-ink-muted">
                            Output
                          </div>
                          <JsonBlock data={ne.output} maxHeight="max-h-40" />
                        </div>
                      </div>
                    </details>
                  ))}
                </div>
              </div>
            </>
          ) : (
            <div className="nexus-card p-10 text-center text-xs text-ink-muted">
              Select a run from the left panel to inspect its waterfall trace, checkpointed nodes, and time-travel forks.
            </div>
          )}
        </div>
      </div>

      {/* Time-Travel Replay Drawer */}
      {replayOpen && trace && (
        <div className="fixed inset-0 z-50 bg-black/45 backdrop-blur-[1px] flex justify-end">
          <div className="w-full max-w-xl bg-surface border-l border-hairline h-full flex flex-col shadow-xl">
            <div className="px-5 py-4 border-b border-hairline flex items-center justify-between">
              <div>
                <h2 className="text-sm font-semibold text-ink-primary">
                  Time-Travel Replay Fork
                </h2>
                <p className="text-[11px] text-ink-muted">
                  Preserves cached upstream outputs and re-executes downstream from the chosen node.
                </p>
              </div>
              <button
                type="button"
                onClick={() => setReplayOpen(false)}
                className="nexus-btn-secondary p-1.5"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <div className="p-5 flex-1 overflow-y-auto space-y-4">
              <div className="bg-elevated border border-hairline rounded-lg p-3 text-xs flex items-center justify-between">
                <span className="text-ink-muted">Parent Run</span>
                <span className="font-mono text-ink-primary">{trace.run.id}</span>
              </div>

              <div className="space-y-1.5">
                <label className="block text-xs font-medium text-ink-primary">
                  Fork From Node
                </label>
                <select
                  value={replayNodeId}
                  onChange={(e) => setReplayNodeId(e.target.value)}
                  className="nexus-input w-full px-3 py-2 font-mono text-xs"
                >
                  {trace.node_executions.map((ne) => (
                    <option key={ne.node_id} value={ne.node_id}>
                      {ne.node_id} ({ne.node_type} · {ne.status})
                    </option>
                  ))}
                </select>
              </div>

              <div className="space-y-1.5">
                <label className="block text-xs font-medium text-ink-primary">
                  Override Trigger Inputs JSON
                </label>
                <textarea
                  value={replayOverrideInputs}
                  onChange={(e) => setReplayOverrideInputs(e.target.value)}
                  rows={6}
                  spellCheck={false}
                  className="nexus-input w-full p-2.5 font-mono text-xs leading-relaxed"
                />
              </div>

              <div className="space-y-1.5">
                <label className="block text-xs font-medium text-ink-primary">
                  Override Upstream Node Context JSON (optional)
                </label>
                <textarea
                  value={replayOverrideContext}
                  onChange={(e) => setReplayOverrideContext(e.target.value)}
                  rows={4}
                  spellCheck={false}
                  className="nexus-input w-full p-2.5 font-mono text-xs leading-relaxed"
                />
              </div>
            </div>

            <div className="px-5 py-3.5 border-t border-hairline flex items-center justify-end gap-2 bg-elevated/50">
              <button
                type="button"
                onClick={() => setReplayOpen(false)}
                className="nexus-btn-secondary px-3.5 py-1.5"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={replaying || !replayNodeId}
                onClick={handleReplaySubmit}
                className="nexus-btn-primary inline-flex items-center gap-1.5 px-4 py-1.5"
              >
                <History className="w-3.5 h-3.5" />
                <span>{replaying ? "Replaying..." : "Replay from Node"}</span>
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
