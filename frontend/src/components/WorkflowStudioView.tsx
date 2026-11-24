"use client";

import React, { useEffect, useMemo, useRef, useState } from "react";
import {
  CheckCircle2,
  Code2,
  Maximize2,
  Play,
  Plus,
  Radio,
  Trash2,
  X,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import {
  createWorkflow,
  deleteWorkflow,
  fetchRunTrace,
  getRunStreamUrl,
  runWorkflow,
  updateWorkflow,
  validateWorkflow,
} from "@/lib/api";
import type {
  DagEdge,
  DagNode,
  NodeExecutionRecord,
  NodeType,
  RunTraceResponse,
  WorkflowRecord,
  WorkflowValidateResponse,
} from "@/lib/types";
import {
  ErrorBanner,
  JsonBlock,
  StatusPill,
  formatMs,
  formatUsd,
} from "./ui";

interface WorkflowStudioViewProps {
  workflows: WorkflowRecord[];
  selectedWorkflowId: string | null;
  onSelectWorkflow: (id: string) => void;
  onRefresh: () => Promise<void>;
  onOpenRun: (runId: string) => void;
}

interface PositionedNode {
  node: DagNode;
  x: number;
  y: number;
  level: number;
}

interface SseEventLogItem {
  id: string;
  event: string;
  timestamp: string;
  summary: string;
  payload?: unknown;
}

const NODE_WIDTH = 224;
const NODE_HEIGHT = 82;
const COL_GAP = 92;
const ROW_GAP = 42;
const CANVAS_PAD_X = 48;
const CANVAS_PAD_Y = 48;

const NODE_TYPE_META: Record<
  NodeType,
  { label: string; accent: string; short: string }
> = {
  trigger: { label: "Trigger", accent: "#64748b", short: "TRG" },
  llm: { label: "LLM", accent: "#2563eb", short: "LLM" },
  agent: { label: "ReAct Agent", accent: "#4f46e5", short: "AGT" },
  tool: { label: "Tool", accent: "#0d9488", short: "TOL" },
  router: { label: "Router", accent: "#d97706", short: "RTR" },
  parallel_map: { label: "Parallel Map", accent: "#7c3aed", short: "MAP" },
  human_approval: { label: "HITL Gate", accent: "#b45309", short: "HITL" },
  memory_op: { label: "Memory Op", accent: "#0284c7", short: "MEM" },
};

const NEW_WORKFLOW_TEMPLATE = `slug: custom-agent-pipeline
name: Custom Agent Pipeline
description: Editable multi-stage DAG workflow with tool compute, conditional routing, and synthesis.
version: 1.0.0
tags:
  - custom
  - studio
dag:
  budget_usd: 1.0
  triggers:
    webhook_enabled: true
  nodes:
    - id: start
      type: trigger
      label: Request Intake
      config:
        defaults:
          topic: Local-First Agent Runtime
          multiplier: 12
    - id: compute
      type: tool
      label: Safe Math Compute
      config:
        tool_name: math_eval_safe
        arguments:
          expression: "{{start.output.multiplier}} * 8 + 4"
    - id: analyze
      type: llm
      label: Executive Synthesis
      config:
        model: local-sim/nexus-smart-1
        prompt: "Summarize findings for {{start.output.topic}} with score {{compute.output.result}}"
  edges:
    - source: start
      target: compute
    - source: compute
      target: analyze
`;

function computeLayeredDagLayout(
  nodes: DagNode[],
  edges: DagEdge[]
): {
  positioned: PositionedNode[];
  byId: Record<string, PositionedNode>;
  width: number;
  height: number;
} {
  if (!nodes.length) {
    return { positioned: [], byId: {}, width: 720, height: 320 };
  }

  const nodeMap = new Map<string, DagNode>();
  const inDegree = new Map<string, number>();
  const adj = new Map<string, string[]>();
  const preds = new Map<string, string[]>();

  for (const n of nodes) {
    nodeMap.set(n.id, n);
    inDegree.set(n.id, 0);
    adj.set(n.id, []);
    preds.set(n.id, []);
  }

  for (const e of edges) {
    if (!nodeMap.has(e.source) || !nodeMap.has(e.target)) continue;
    adj.get(e.source)!.push(e.target);
    preds.get(e.target)!.push(e.source);
    inDegree.set(e.target, (inDegree.get(e.target) ?? 0) + 1);
  }

  // Kahn topological ordering
  const queue: string[] = [];
  for (const n of nodes) {
    if ((inDegree.get(n.id) ?? 0) === 0) {
      queue.push(n.id);
    }
  }

  const topoOrder: string[] = [];
  const remainingDeg = new Map(inDegree);
  while (queue.length > 0) {
    const curr = queue.shift()!;
    topoOrder.push(curr);
    for (const next of adj.get(curr) ?? []) {
      const deg = (remainingDeg.get(next) ?? 1) - 1;
      remainingDeg.set(next, deg);
      if (deg === 0) queue.push(next);
    }
  }

  // Fallback for any disconnected or cyclic draft nodes
  for (const n of nodes) {
    if (!topoOrder.includes(n.id)) topoOrder.push(n.id);
  }

  const levelMap = new Map<string, number>();
  for (const id of topoOrder) {
    const pList = preds.get(id) ?? [];
    if (pList.length === 0) {
      levelMap.set(id, 0);
    } else {
      const maxPredLevel = Math.max(...pList.map((pid) => levelMap.get(pid) ?? 0));
      levelMap.set(id, maxPredLevel + 1);
    }
  }

  const levels = new Map<number, DagNode[]>();
  for (const id of topoOrder) {
    const lv = levelMap.get(id) ?? 0;
    if (!levels.has(lv)) levels.set(lv, []);
    levels.get(lv)!.push(nodeMap.get(id)!);
  }

  const maxLevel = Math.max(...Array.from(levels.keys()), 0);
  const maxNodesInAnyCol = Math.max(
    ...Array.from(levels.values()).map((col) => col.length),
    1
  );

  const totalHeight =
    CANVAS_PAD_Y * 2 +
    maxNodesInAnyCol * NODE_HEIGHT +
    Math.max(0, maxNodesInAnyCol - 1) * ROW_GAP;
  const totalWidth =
    CANVAS_PAD_X * 2 +
    (maxLevel + 1) * NODE_WIDTH +
    Math.max(0, maxLevel) * COL_GAP;

  const positioned: PositionedNode[] = [];
  const byId: Record<string, PositionedNode> = {};

  for (let lv = 0; lv <= maxLevel; lv++) {
    const colNodes = levels.get(lv) ?? [];
    const colHeight =
      colNodes.length * NODE_HEIGHT + Math.max(0, colNodes.length - 1) * ROW_GAP;
    const startY = Math.max(CANVAS_PAD_Y, (totalHeight - colHeight) / 2);

    colNodes.forEach((node, idx) => {
      const item: PositionedNode = {
        node,
        level: lv,
        x: CANVAS_PAD_X + lv * (NODE_WIDTH + COL_GAP),
        y: startY + idx * (NODE_HEIGHT + ROW_GAP),
      };
      positioned.push(item);
      byId[node.id] = item;
    });
  }

  return {
    positioned,
    byId,
    width: Math.max(totalWidth, 760),
    height: Math.max(totalHeight, 340),
  };
}

function defaultTriggerInput(wf: WorkflowRecord | undefined): string {
  if (!wf) return "{}";
  const trig = wf.dag?.nodes?.find((n) => n.type === "trigger");
  const defaults = trig?.config?.defaults;
  if (defaults && typeof defaults === "object") {
    return JSON.stringify(defaults, null, 2);
  }
  return "{}";
}

function statusStrokeColor(status: string | undefined): string {
  switch (status) {
    case "completed":
      return "var(--pass-fg)";
    case "running":
      return "var(--info-fg)";
    case "awaiting_approval":
      return "var(--warn-fg)";
    case "failed":
    case "rejected":
      return "var(--fail-fg)";
    case "skipped":
      return "var(--neutral-fg)";
    default:
      return "var(--border-hairline)";
  }
}

export function WorkflowStudioView({
  workflows,
  selectedWorkflowId,
  onSelectWorkflow,
  onRefresh,
  onOpenRun,
}: WorkflowStudioViewProps) {
  const activeWorkflow = useMemo(
    () =>
      workflows.find((w) => w.id === selectedWorkflowId) ?? workflows[0] ?? null,
    [workflows, selectedWorkflowId]
  );

  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [zoom, setZoom] = useState<number>(1);
  const [drawerMode, setDrawerMode] = useState<"closed" | "edit" | "create">("closed");
  const [yamlDraft, setYamlDraft] = useState<string>("");
  const [validation, setValidation] = useState<WorkflowValidateResponse | null>(null);
  const [validating, setValidating] = useState(false);
  const [saving, setSaving] = useState(false);

  const [runInputText, setRunInputText] = useState<string>("{}");
  const [showRunInput, setShowRunInput] = useState<boolean>(false);
  const [running, setRunning] = useState(false);
  const [activeTrace, setActiveTrace] = useState<RunTraceResponse | null>(null);
  const [sseEvents, setSseEvents] = useState<SseEventLogItem[]>([]);
  const [sseConnected, setSseConnected] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const eventSourceRef = useRef<EventSource | null>(null);

  useEffect(() => {
    if (!activeWorkflow) return;
    setRunInputText(defaultTriggerInput(activeWorkflow));
    setSelectedNodeId((prev) =>
      activeWorkflow.dag?.nodes?.some((n) => n.id === prev)
        ? prev
        : activeWorkflow.dag?.nodes?.[0]?.id ?? null
    );
    if (activeTrace && activeTrace.run.workflow_id !== activeWorkflow.id) {
      setActiveTrace(null);
      setSseEvents([]);
    }
  }, [activeWorkflow, activeTrace]);

  useEffect(() => {
    return () => {
      if (eventSourceRef.current) {
        eventSourceRef.current.close();
        eventSourceRef.current = null;
      }
    };
  }, []);

  const layout = useMemo(
    () =>
      computeLayeredDagLayout(
        activeWorkflow?.dag?.nodes ?? [],
        activeWorkflow?.dag?.edges ?? []
      ),
    [activeWorkflow]
  );

  const nodeExecutionMap = useMemo(() => {
    const map: Record<string, NodeExecutionRecord> = {};
    if (activeTrace) {
      for (const ne of activeTrace.node_executions) {
        map[ne.node_id] = ne;
      }
    }
    return map;
  }, [activeTrace]);

  const selectedNode = useMemo(
    () =>
      activeWorkflow?.dag?.nodes?.find((n) => n.id === selectedNodeId) ?? null,
    [activeWorkflow, selectedNodeId]
  );

  const selectedNodeExecution = selectedNode
    ? nodeExecutionMap[selectedNode.id] ?? null
    : null;

  const openEditDrawer = () => {
    if (!activeWorkflow) return;
    setError(null);
    setValidation(null);
    setYamlDraft(activeWorkflow.yaml_source || "");
    setDrawerMode("edit");
  };

  const openCreateDrawer = () => {
    setError(null);
    setValidation(null);
    setYamlDraft(NEW_WORKFLOW_TEMPLATE);
    setDrawerMode("create");
  };

  const handleValidateYaml = async () => {
    setValidating(true);
    setError(null);
    try {
      const res = await validateWorkflow({ yaml_source: yamlDraft });
      setValidation(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Validation request failed");
    } finally {
      setValidating(false);
    }
  };

  const handleSaveYaml = async () => {
    setSaving(true);
    setError(null);
    try {
      const val = await validateWorkflow({ yaml_source: yamlDraft });
      setValidation(val);
      if (!val.valid) {
        setSaving(false);
        return;
      }

      if (drawerMode === "create") {
        const nameMatch = yamlDraft.match(/^name:\s*(.+)$/m);
        const created = await createWorkflow({
          name: nameMatch ? nameMatch[1].trim().replace(/^["']|["']$/g, "") : "Custom Workflow",
          yaml_source: yamlDraft,
        });
        await onRefresh();
        onSelectWorkflow(created.id);
        setDrawerMode("closed");
      } else if (drawerMode === "edit" && activeWorkflow) {
        await updateWorkflow(activeWorkflow.id, { yaml_source: yamlDraft });
        await onRefresh();
        setDrawerMode("closed");
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save workflow");
    } finally {
      setSaving(false);
    }
  };

  const handleDeleteWorkflow = async () => {
    if (!activeWorkflow) return;
    if (
      typeof window !== "undefined" &&
      !window.confirm(`Delete workflow "${activeWorkflow.name}"?`)
    ) {
      return;
    }
    setError(null);
    try {
      await deleteWorkflow(activeWorkflow.id);
      await onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to delete workflow");
    }
  };

  const subscribeToRunStream = (runId: string) => {
    if (eventSourceRef.current) {
      eventSourceRef.current.close();
      eventSourceRef.current = null;
    }
    setSseEvents([]);
    setSseConnected(true);

    const es = new EventSource(getRunStreamUrl(runId));
    eventSourceRef.current = es;

    const pushLog = (eventName: string, rawData: string) => {
      let parsed: unknown = rawData;
      let summary = rawData.slice(0, 140);
      try {
        const obj = JSON.parse(rawData) as Record<string, unknown>;
        parsed = obj;
        if (eventName === "snapshot") {
          const r = obj.run as { status?: string; id?: string } | undefined;
          const nes = Array.isArray(obj.node_executions) ? obj.node_executions.length : 0;
          summary = `Snapshot loaded · status=${r?.status ?? "unknown"} · ${nes} node executions`;
          setActiveTrace(obj as unknown as RunTraceResponse);
        } else if (eventName === "done") {
          summary = `Stream closed · status=${String(obj.status ?? obj.event ?? "done")}`;
        } else {
          const payloadObj = obj.payload as Record<string, unknown> | undefined;
          const nid = payloadObj?.node_id ?? obj.node_id;
          const st = payloadObj?.status ?? obj.status;
          summary = [
            nid ? `node=${String(nid)}` : null,
            st ? `status=${String(st)}` : null,
          ]
            .filter(Boolean)
            .join(" · ") || JSON.stringify(obj).slice(0, 140);
        }
      } catch {
        // Keep raw summary
      }
      setSseEvents((prev) => [
        ...prev,
        {
          id: `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`,
          event: eventName,
          timestamp: new Date().toLocaleTimeString(),
          summary,
          payload: parsed,
        },
      ]);
    };

    const eventTypes = [
      "snapshot",
      "run_started",
      "node_started",
      "node_completed",
      "node_failed",
      "approval_required",
      "run_completed",
      "run_failed",
      "run_cancelled",
      "done",
    ];

    for (const evType of eventTypes) {
      es.addEventListener(evType, (e: MessageEvent) => {
        pushLog(evType, String(e.data ?? ""));
        if (evType === "done") {
          setSseConnected(false);
          es.close();
          eventSourceRef.current = null;
          fetchRunTrace(runId)
            .then((fresh) => setActiveTrace(fresh))
            .catch(() => {});
        }
      });
    }

    es.onerror = () => {
      setSseConnected(false);
      es.close();
      eventSourceRef.current = null;
    };
  };

  const handleRunWorkflow = async () => {
    if (!activeWorkflow) return;
    setError(null);
    let parsedInput: Record<string, unknown> = {};
    try {
      const candidate = JSON.parse(runInputText || "{}");
      if (!candidate || typeof candidate !== "object" || Array.isArray(candidate)) {
        throw new Error("Input payload must be a JSON object");
      }
      parsedInput = candidate as Record<string, unknown>;
    } catch (err) {
      setError(
        `Invalid trigger JSON: ${err instanceof Error ? err.message : "Syntax error"}`
      );
      return;
    }

    setRunning(true);
    try {
      const trace = await runWorkflow(activeWorkflow.id, {
        input: parsedInput,
        trigger_source: "dag-studio",
      });
      setActiveTrace(trace);
      subscribeToRunStream(trace.run.id);
      await onRefresh();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Workflow execution failed");
    } finally {
      setRunning(false);
    }
  };

  return (
    <div className="space-y-4">
      {/* Header & Controls */}
      <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-ink-primary">
            Visual DAG Studio
          </h1>
          <p className="text-xs text-ink-secondary mt-0.5">
            Inspect topological layers, conditional branches, YAML specs, and live SSE execution telemetry.
          </p>
        </div>

        <div className="flex items-center gap-2 flex-wrap">
          <select
            aria-label="Select workflow"
            value={activeWorkflow?.id ?? ""}
            onChange={(e) => onSelectWorkflow(e.target.value)}
            className="nexus-input px-3 py-1.5 text-xs font-medium min-w-[220px]"
          >
            {workflows.map((wf) => (
              <option key={wf.id} value={wf.id}>
                {wf.name} ({wf.slug})
              </option>
            ))}
          </select>

          <button
            type="button"
            onClick={openCreateDrawer}
            className="nexus-btn-secondary inline-flex items-center gap-1.5 px-2.5 py-1.5"
          >
            <Plus className="w-3.5 h-3.5" />
            <span>New YAML</span>
          </button>

          <button
            type="button"
            disabled={!activeWorkflow}
            onClick={openEditDrawer}
            className="nexus-btn-secondary inline-flex items-center gap-1.5 px-2.5 py-1.5"
          >
            <Code2 className="w-3.5 h-3.5" />
            <span>Edit YAML</span>
          </button>

          <button
            type="button"
            disabled={!activeWorkflow}
            onClick={() => setShowRunInput((v) => !v)}
            className="nexus-btn-secondary px-2.5 py-1.5"
          >
            {showRunInput ? "Hide Payload" : "Input JSON"}
          </button>

          <button
            type="button"
            disabled={!activeWorkflow || running}
            onClick={handleRunWorkflow}
            className="nexus-btn-primary inline-flex items-center gap-1.5 px-3 py-1.5"
          >
            <Play className="w-3.5 h-3.5" />
            <span>{running ? "Executing..." : "Run Workflow"}</span>
          </button>

          <button
            type="button"
            disabled={!activeWorkflow}
            onClick={handleDeleteWorkflow}
            title="Delete workflow"
            className="nexus-btn-danger p-1.5"
          >
            <Trash2 className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>

      <ErrorBanner message={error} onDismiss={() => setError(null)} />

      {/* Optional Editable Trigger Payload Strip */}
      {showRunInput && activeWorkflow && (
        <div className="nexus-card p-3.5 space-y-2">
          <div className="flex items-center justify-between">
            <span className="text-[11px] font-semibold uppercase tracking-wider text-ink-muted">
              Trigger Node Input JSON
            </span>
            <button
              type="button"
              onClick={() => setRunInputText(defaultTriggerInput(activeWorkflow))}
              className="text-[11px] text-ink-secondary hover:text-ink-primary underline"
            >
              Reset Defaults
            </button>
          </div>
          <textarea
            value={runInputText}
            onChange={(e) => setRunInputText(e.target.value)}
            rows={4}
            spellCheck={false}
            className="nexus-input w-full p-2.5 font-mono text-xs leading-relaxed"
          />
        </div>
      )}

      {/* Main Split: Layered SVG Canvas + Right-Hand Node Inspector */}
      <div className="grid grid-cols-1 xl:grid-cols-12 gap-4">
        {/* DAG Canvas */}
        <div className="xl:col-span-8 nexus-card overflow-hidden flex flex-col">
          <div className="px-4 py-2.5 border-b border-hairline flex items-center justify-between gap-2 bg-elevated/60">
            <div className="flex items-center gap-2 min-w-0">
              <span className="text-xs font-semibold text-ink-primary truncate">
                {activeWorkflow?.name ?? "No Workflow Selected"}
              </span>
              {activeWorkflow && (
                <span className="font-mono text-[11px] text-ink-muted">
                  {activeWorkflow.dag?.nodes?.length ?? 0} nodes ·{" "}
                  {activeWorkflow.dag?.edges?.length ?? 0} edges
                </span>
              )}
              {activeTrace && (
                <StatusPill status={activeTrace.run.status} />
              )}
            </div>

            <div className="flex items-center gap-1">
              <button
                type="button"
                onClick={() => setZoom((z) => Math.max(0.6, Number((z - 0.1).toFixed(2))))}
                className="nexus-btn-secondary p-1"
                title="Zoom out"
              >
                <ZoomOut className="w-3.5 h-3.5" />
              </button>
              <button
                type="button"
                onClick={() => setZoom(1)}
                className="nexus-btn-secondary px-2 py-1 text-[11px] font-mono"
                title="Reset zoom"
              >
                {Math.round(zoom * 100)}%
              </button>
              <button
                type="button"
                onClick={() => setZoom((z) => Math.min(1.5, Number((z + 0.1).toFixed(2))))}
                className="nexus-btn-secondary p-1"
                title="Zoom in"
              >
                <ZoomIn className="w-3.5 h-3.5" />
              </button>
              <button
                type="button"
                onClick={() => setZoom(0.85)}
                className="nexus-btn-secondary p-1"
                title="Fit view"
              >
                <Maximize2 className="w-3.5 h-3.5" />
              </button>
            </div>
          </div>

          <div className="overflow-auto bg-canvas min-h-[420px] max-h-[540px] relative">
            <svg
              width={layout.width * zoom}
              height={layout.height * zoom}
              viewBox={`0 0 ${layout.width} ${layout.height}`}
              className="block select-none"
            >
              <defs>
                <pattern
                  id="nexus-dag-dots"
                  width="24"
                  height="24"
                  patternUnits="userSpaceOnUse"
                >
                  <circle cx="1.5" cy="1.5" r="1" fill="var(--svg-grid)" />
                </pattern>
                <marker
                  id="nexus-arrow"
                  viewBox="0 0 10 10"
                  refX="8.5"
                  refY="5"
                  markerWidth="6"
                  markerHeight="6"
                  orient="auto-start-reverse"
                >
                  <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="var(--svg-edge)" />
                </marker>
              </defs>

              <rect width={layout.width} height={layout.height} fill="url(#nexus-dag-dots)" />

              {/* Curved Bezier Edges */}
              {(activeWorkflow?.dag?.edges ?? []).map((edge, idx) => {
                const src = layout.byId[edge.source];
                const tgt = layout.byId[edge.target];
                if (!src || !tgt) return null;

                const x1 = src.x + NODE_WIDTH;
                const y1 = src.y + NODE_HEIGHT / 2;
                const x2 = tgt.x;
                const y2 = tgt.y + NODE_HEIGHT / 2;
                const dx = Math.max(48, Math.abs(x2 - x1) * 0.45);
                const pathD = `M ${x1} ${y1} C ${x1 + dx} ${y1}, ${x2 - dx} ${y2}, ${x2} ${y2}`;

                const midX = (x1 + x2) / 2;
                const midY = (y1 + y2) / 2;
                const edgeText = edge.label || edge.condition || "";

                const srcExec = nodeExecutionMap[edge.source];
                const tgtExec = nodeExecutionMap[edge.target];
                const edgeActive =
                  srcExec?.status === "completed" &&
                  tgtExec &&
                  tgtExec.status !== "skipped";

                return (
                  <g key={`${edge.source}-${edge.target}-${idx}`}>
                    <path
                      d={pathD}
                      fill="none"
                      stroke={edgeActive ? "var(--accent)" : "var(--svg-edge)"}
                      strokeWidth={edgeActive ? 2 : 1.4}
                      strokeDasharray={tgtExec?.status === "skipped" ? "4 4" : undefined}
                      markerEnd="url(#nexus-arrow)"
                    />
                    {edgeText && (
                      <g transform={`translate(${midX}, ${midY})`}>
                        <rect
                          x={-Math.max(36, edgeText.length * 3.8 + 10)}
                          y={-10}
                          width={Math.max(72, edgeText.length * 7.6 + 20)}
                          height={20}
                          rx={10}
                          fill="var(--bg-surface)"
                          stroke="var(--border-strong)"
                          strokeWidth={1}
                        />
                        <text
                          textAnchor="middle"
                          dominantBaseline="central"
                          fill="var(--text-secondary)"
                          fontSize="10"
                          fontFamily="JetBrains Mono, ui-monospace, monospace"
                        >
                          {edgeText}
                        </text>
                      </g>
                    )}
                  </g>
                );
              })}

              {/* Node Cards */}
              {layout.positioned.map(({ node, x, y }) => {
                const meta = NODE_TYPE_META[node.type] ?? {
                  label: node.type,
                  accent: "#64748b",
                  short: "NOD",
                };
                const isSelected = selectedNodeId === node.id;
                const exec = nodeExecutionMap[node.id];
                const execStatus = exec?.status;
                const borderColor = isSelected
                  ? "var(--accent)"
                  : execStatus
                  ? statusStrokeColor(execStatus)
                  : "var(--border-hairline)";

                const title = node.label || node.id;
                const truncatedTitle =
                  title.length > 24 ? `${title.slice(0, 23)}...` : title;

                return (
                  <g
                    key={node.id}
                    transform={`translate(${x}, ${y})`}
                    onClick={() => setSelectedNodeId(node.id)}
                    className="cursor-pointer"
                  >
                    <rect
                      x={0}
                      y={0}
                      width={NODE_WIDTH}
                      height={NODE_HEIGHT}
                      rx={10}
                      fill={
                        isSelected
                          ? "var(--svg-card-selected)"
                          : "var(--svg-card-bg)"
                      }
                      stroke={borderColor}
                      strokeWidth={isSelected || execStatus ? 1.75 : 1}
                    />
                    {/* Left type accent strip */}
                    <rect
                      x={0}
                      y={0}
                      width={4}
                      height={NODE_HEIGHT}
                      rx={2}
                      fill={meta.accent}
                    />

                    {/* Type badge */}
                    <text
                      x={14}
                      y={21}
                      fill={meta.accent}
                      fontSize="10"
                      fontWeight="600"
                      fontFamily="JetBrains Mono, ui-monospace, monospace"
                    >
                      {meta.short} · {meta.label.toUpperCase()}
                    </text>

                    {/* Live execution indicator dot */}
                    {execStatus && (
                      <g transform={`translate(${NODE_WIDTH - 14}, 17)`}>
                        <circle
                          r={4.5}
                          fill={statusStrokeColor(execStatus)}
                        />
                      </g>
                    )}

                    {/* Node Label */}
                    <text
                      x={14}
                      y={44}
                      fill="var(--text-primary)"
                      fontSize="12.5"
                      fontWeight="600"
                    >
                      {truncatedTitle}
                    </text>

                    {/* Node ID + Latency */}
                    <text
                      x={14}
                      y={65}
                      fill="var(--text-muted)"
                      fontSize="10.5"
                      fontFamily="JetBrains Mono, ui-monospace, monospace"
                    >
                      {node.id}
                    </text>

                    {exec && (
                      <text
                        x={NODE_WIDTH - 12}
                        y={65}
                        textAnchor="end"
                        fill="var(--text-secondary)"
                        fontSize="10"
                        fontFamily="JetBrains Mono, ui-monospace, monospace"
                      >
                        {exec.status === "skipped"
                          ? "skipped"
                          : `${exec.duration_ms.toFixed(1)}ms`}
                      </text>
                    )}
                  </g>
                );
              })}
            </svg>
          </div>

          {/* Live SSE Event Log Strip */}
          <div className="border-t border-hairline bg-elevated/50 px-4 py-3 space-y-2">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2 text-xs font-medium text-ink-primary">
                <Radio
                  className={`w-3.5 h-3.5 ${
                    sseConnected ? "text-accent animate-pulse" : "text-ink-muted"
                  }`}
                />
                <span>Live SSE Execution Stream</span>
                {activeTrace && (
                  <span className="font-mono text-[11px] text-ink-muted">
                    {activeTrace.run.id}
                  </span>
                )}
              </div>
              {activeTrace && (
                <button
                  type="button"
                  onClick={() => onOpenRun(activeTrace.run.id)}
                  className="text-xs font-medium text-accent hover:underline"
                >
                  Open in Traces &amp; Approvals
                </button>
              )}
            </div>

            {sseEvents.length > 0 ? (
              <div className="max-h-28 overflow-y-auto space-y-1 font-mono text-[11px]">
                {sseEvents.map((ev) => (
                  <div
                    key={ev.id}
                    className="flex items-center gap-2.5 text-ink-secondary bg-surface border border-hairline rounded px-2.5 py-1"
                  >
                    <span className="text-ink-muted shrink-0">{ev.timestamp}</span>
                    <span className="px-1.5 py-0.5 rounded bg-elevated text-ink-primary font-semibold shrink-0">
                      {ev.event}
                    </span>
                    <span className="truncate">{ev.summary}</span>
                  </div>
                ))}
              </div>
            ) : (
              <div className="text-[11px] text-ink-muted">
                Click &quot;Run Workflow&quot; to execute this DAG and stream live Server-Sent Events from{" "}
                <span className="font-mono">/api/runs/&#123;id&#125;/stream</span>.
              </div>
            )}
          </div>
        </div>

        {/* Right-Hand Node Inspector Panel */}
        <div className="xl:col-span-4 nexus-card p-4 space-y-4 overflow-y-auto max-h-[680px]">
          <div className="flex items-center justify-between border-b border-hairline pb-3">
            <div>
              <h2 className="text-sm font-semibold text-ink-primary">
                Node Inspector
              </h2>
              <p className="text-[11px] text-ink-muted">
                Click any node on the canvas to inspect config and runtime output.
              </p>
            </div>
            {selectedNode && (
              <span className="font-mono text-[11px] px-2 py-0.5 rounded bg-elevated border border-hairline text-ink-secondary">
                {selectedNode.type}
              </span>
            )}
          </div>

          {selectedNode ? (
            <div className="space-y-4">
              <div className="space-y-1">
                <div className="text-sm font-semibold text-ink-primary">
                  {selectedNode.label || selectedNode.id}
                </div>
                <div className="font-mono text-xs text-ink-muted">
                  id: {selectedNode.id}
                </div>
              </div>

              {/* Highlighted Model / Prompt / Tool fields if present */}
              {selectedNode.config && (
                <div className="space-y-2.5">
                  {typeof selectedNode.config.model === "string" && (
                    <div className="flex items-center justify-between text-xs bg-elevated border border-hairline rounded-lg px-3 py-2">
                      <span className="text-ink-muted">Model</span>
                      <span className="font-mono text-ink-primary">
                        {selectedNode.config.model}
                      </span>
                    </div>
                  )}
                  {typeof selectedNode.config.tool_name === "string" && (
                    <div className="flex items-center justify-between text-xs bg-elevated border border-hairline rounded-lg px-3 py-2">
                      <span className="text-ink-muted">Tool</span>
                      <span className="font-mono text-ink-primary">
                        {selectedNode.config.tool_name}
                      </span>
                    </div>
                  )}
                  {typeof selectedNode.config.prompt === "string" && (
                    <div className="space-y-1">
                      <span className="text-[11px] font-medium uppercase tracking-wider text-ink-muted">
                        Prompt Template
                      </span>
                      <div className="text-xs text-ink-primary bg-elevated border border-hairline rounded-lg p-2.5 leading-relaxed whitespace-pre-wrap">
                        {selectedNode.config.prompt}
                      </div>
                    </div>
                  )}
                  <div className="space-y-1">
                    <span className="text-[11px] font-medium uppercase tracking-wider text-ink-muted">
                      Node Configuration JSON
                    </span>
                    <JsonBlock data={selectedNode.config} maxHeight="max-h-48" />
                  </div>
                </div>
              )}

              {/* Live Execution Output if Run Active */}
              {selectedNodeExecution && (
                <div className="pt-3 border-t border-hairline space-y-3">
                  <div className="flex items-center justify-between">
                    <span className="text-xs font-semibold text-ink-primary">
                      Latest Run Execution
                    </span>
                    <StatusPill status={selectedNodeExecution.status} />
                  </div>

                  <div className="grid grid-cols-3 gap-2 text-center">
                    <div className="bg-elevated border border-hairline rounded-lg p-2">
                      <div className="text-[10px] uppercase text-ink-muted">Latency</div>
                      <div className="font-mono text-xs text-ink-primary mt-0.5">
                        {formatMs(selectedNodeExecution.duration_ms)}
                      </div>
                    </div>
                    <div className="bg-elevated border border-hairline rounded-lg p-2">
                      <div className="text-[10px] uppercase text-ink-muted">Tokens</div>
                      <div className="font-mono text-xs text-ink-primary mt-0.5">
                        {selectedNodeExecution.prompt_tokens +
                          selectedNodeExecution.completion_tokens}
                      </div>
                    </div>
                    <div className="bg-elevated border border-hairline rounded-lg p-2">
                      <div className="text-[10px] uppercase text-ink-muted">Cost</div>
                      <div className="font-mono text-xs text-ink-primary mt-0.5">
                        {formatUsd(selectedNodeExecution.cost_usd)}
                      </div>
                    </div>
                  </div>

                  {selectedNodeExecution.error && (
                    <ErrorBanner message={selectedNodeExecution.error} />
                  )}

                  <div className="space-y-1">
                    <span className="text-[11px] font-medium uppercase tracking-wider text-ink-muted">
                      Output JSON
                    </span>
                    <JsonBlock data={selectedNodeExecution.output} maxHeight="max-h-56" />
                  </div>
                </div>
              )}
            </div>
          ) : (
            <div className="py-12 text-center text-xs text-ink-muted">
              Select a node on the SVG canvas to view its configuration and execution state.
            </div>
          )}
        </div>
      </div>

      {/* Create / Edit YAML Drawer Modal */}
      {drawerMode !== "closed" && (
        <div className="fixed inset-0 z-50 bg-black/45 backdrop-blur-[1px] flex justify-end">
          <div className="w-full max-w-2xl bg-surface border-l border-hairline h-full flex flex-col shadow-xl">
            <div className="px-5 py-4 border-b border-hairline flex items-center justify-between">
              <div>
                <h2 className="text-sm font-semibold text-ink-primary">
                  {drawerMode === "create"
                    ? "Create Workflow from YAML"
                    : `Edit Workflow YAML — ${activeWorkflow?.name}`}
                </h2>
                <p className="text-[11px] text-ink-muted">
                  Validated server-side via Kahn topological sort (/api/workflows/validate).
                </p>
              </div>
              <button
                type="button"
                onClick={() => setDrawerMode("closed")}
                className="nexus-btn-secondary p-1.5"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <div className="p-5 flex-1 overflow-y-auto space-y-4">
              <textarea
                value={yamlDraft}
                onChange={(e) => setYamlDraft(e.target.value)}
                rows={20}
                spellCheck={false}
                className="nexus-input w-full p-3 font-mono text-xs leading-relaxed"
              />

              {validation && (
                <div
                  style={{
                    backgroundColor: validation.valid
                      ? "var(--pass-bg)"
                      : "var(--fail-bg)",
                    borderColor: validation.valid
                      ? "var(--pass-border)"
                      : "var(--fail-border)",
                    color: validation.valid ? "var(--pass-fg)" : "var(--fail-fg)",
                  }}
                  className="border rounded-lg p-3.5 space-y-2 text-xs"
                >
                  <div className="flex items-center justify-between font-semibold">
                    <span className="inline-flex items-center gap-1.5">
                      <CheckCircle2 className="w-4 h-4" />
                      {validation.valid
                        ? "DAG Validated Successfully"
                        : "DAG Validation Failed"}
                    </span>
                    <span className="font-mono text-[11px]">
                      {validation.node_count} nodes · {validation.edge_count} edges
                    </span>
                  </div>

                  {validation.topological_order.length > 0 && (
                    <div className="font-mono text-[11px] opacity-90">
                      Order: {validation.topological_order.join(" -> ")}
                    </div>
                  )}

                  {validation.errors.length > 0 && (
                    <ul className="list-disc pl-5 space-y-0.5">
                      {validation.errors.map((e, i) => (
                        <li key={i}>{e}</li>
                      ))}
                    </ul>
                  )}

                  {validation.warnings.length > 0 && (
                    <div className="text-[11px] opacity-90">
                      Warnings: {validation.warnings.join("; ")}
                    </div>
                  )}
                </div>
              )}
            </div>

            <div className="px-5 py-3.5 border-t border-hairline flex items-center justify-between gap-2 bg-elevated/50">
              <button
                type="button"
                disabled={validating}
                onClick={handleValidateYaml}
                className="nexus-btn-secondary px-3.5 py-1.5"
              >
                {validating ? "Validating..." : "Validate DAG"}
              </button>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => setDrawerMode("closed")}
                  className="nexus-btn-secondary px-3.5 py-1.5"
                >
                  Cancel
                </button>
                <button
                  type="button"
                  disabled={saving}
                  onClick={handleSaveYaml}
                  className="nexus-btn-primary px-4 py-1.5"
                >
                  {saving
                    ? "Saving..."
                    : drawerMode === "create"
                    ? "Create Workflow"
                    : "Save Changes"}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
