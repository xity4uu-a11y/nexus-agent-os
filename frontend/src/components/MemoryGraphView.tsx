"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  Database,
  Link2,
  Plus,
  RefreshCw,
  Search,
  Trash2,
  X,
} from "lucide-react";
import {
  deleteMemory,
  fetchMemoryGraph,
  linkMemories,
  searchMemory,
  writeMemory,
} from "@/lib/api";
import type {
  MemoryEdgeRecord,
  MemoryGraphSnapshot,
  MemoryItemRecord,
  MemoryNamespace,
  MemorySearchHit,
} from "@/lib/types";
import { ErrorBanner, formatShortTime } from "./ui";

interface MemoryGraphViewProps {
  onRefreshOverview: () => Promise<void>;
}

const NAMESPACE_COLORS: Record<MemoryNamespace, { stroke: string; badge: string }> = {
  episodic: { stroke: "#d97706", badge: "Episodic" },
  semantic: { stroke: "#2563eb", badge: "Semantic" },
  procedural: { stroke: "#0d9488", badge: "Procedural" },
};

const RELATION_PRESETS = [
  "mitigated_by",
  "enforced_by",
  "depends_on",
  "derived_from",
  "complements",
  "contradicts",
  "references",
];

interface GraphPoint {
  node: MemoryItemRecord;
  x: number;
  y: number;
}

function layoutMemoryGraph(
  nodes: MemoryItemRecord[],
  width = 760,
  height = 420
): { points: GraphPoint[]; byId: Record<string, GraphPoint> } {
  const cx = width / 2;
  const cy = height / 2;
  const rx = Math.min(285, width * 0.37);
  const ry = Math.min(155, height * 0.36);

  const points: GraphPoint[] = [];
  const byId: Record<string, GraphPoint> = {};

  if (nodes.length === 1) {
    const pt = { node: nodes[0], x: cx, y: cy };
    points.push(pt);
    byId[nodes[0].id] = pt;
    return { points, byId };
  }

  nodes.forEach((node, idx) => {
    const angle = (2 * Math.PI * idx) / nodes.length - Math.PI / 2;
    const ringScale = nodes.length > 10 && idx % 2 === 1 ? 0.64 : 1.0;
    const x = cx + Math.cos(angle) * rx * ringScale;
    const y = cy + Math.sin(angle) * ry * ringScale;
    const pt = { node, x, y };
    points.push(pt);
    byId[node.id] = pt;
  });

  return { points, byId };
}

export function MemoryGraphView({ onRefreshOverview }: MemoryGraphViewProps) {
  const [namespaceFilter, setNamespaceFilter] = useState<MemoryNamespace | "all">("all");
  const [graph, setGraph] = useState<MemoryGraphSnapshot | null>(null);
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [loadingGraph, setLoadingGraph] = useState(false);

  // Hybrid Search state
  const [searchQuery, setSearchQuery] = useState("checkout pool saturation fts5 rrf");
  const [alpha, setAlpha] = useState<number>(0.5);
  const [topK, setTopK] = useState<number>(8);
  const [searching, setSearching] = useState(false);
  const [searchHits, setSearchHits] = useState<MemorySearchHit[] | null>(null);

  // Write Memory form state
  const [showAddForm, setShowAddForm] = useState(false);
  const [newNamespace, setNewNamespace] = useState<MemoryNamespace>("semantic");
  const [newTitle, setNewTitle] = useState("");
  const [newContent, setNewContent] = useState("");
  const [newTags, setNewTags] = useState("");
  const [newImportance, setNewImportance] = useState(0.75);
  const [writing, setWriting] = useState(false);

  // Link Memories modal state
  const [showLinkModal, setShowLinkModal] = useState(false);
  const [linkSourceId, setLinkSourceId] = useState("");
  const [linkTargetId, setLinkTargetId] = useState("");
  const [linkRelation, setLinkRelation] = useState("depends_on");
  const [linkWeight, setLinkWeight] = useState(1.0);
  const [linking, setLinking] = useState(false);

  const [error, setError] = useState<string | null>(null);

  const loadGraph = useCallback(async () => {
    setLoadingGraph(true);
    try {
      const snap = await fetchMemoryGraph({
        namespace: namespaceFilter === "all" ? null : namespaceFilter,
        limit: 120,
      });
      setGraph(snap);
      setSelectedNodeId((prev) =>
        snap.nodes.some((n) => n.id === prev) ? prev : snap.nodes[0]?.id ?? null
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load memory graph");
    } finally {
      setLoadingGraph(false);
    }
  }, [namespaceFilter]);

  useEffect(() => {
    loadGraph();
  }, [loadGraph]);

  const handleHybridSearch = async (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    if (!searchQuery.trim()) return;
    setError(null);
    setSearching(true);
    try {
      const res = await searchMemory({
        query: searchQuery.trim(),
        namespace: namespaceFilter === "all" ? null : namespaceFilter,
        top_k: topK,
        alpha,
      });
      setSearchHits(res.hits);
      if (res.hits.length > 0) {
        setSelectedNodeId(res.hits[0].memory.id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "Hybrid memory search failed");
    } finally {
      setSearching(false);
    }
  };

  const handleWriteMemory = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!newTitle.trim() || !newContent.trim()) {
      setError("Title and content are required.");
      return;
    }
    setError(null);
    setWriting(true);
    try {
      const created = await writeMemory({
        namespace: newNamespace,
        title: newTitle.trim(),
        content: newContent.trim(),
        tags: newTags
          .split(",")
          .map((t) => t.trim())
          .filter(Boolean),
        importance: newImportance,
      });
      setNewTitle("");
      setNewContent("");
      setNewTags("");
      setShowAddForm(false);
      setSelectedNodeId(created.id);
      await Promise.all([loadGraph(), onRefreshOverview()]);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to write memory");
    } finally {
      setWriting(false);
    }
  };

  const openLinkModal = () => {
    const nodes = graph?.nodes ?? [];
    setLinkSourceId(selectedNodeId || nodes[0]?.id || "");
    const second = nodes.find((n) => n.id !== (selectedNodeId || nodes[0]?.id));
    setLinkTargetId(second?.id || "");
    setShowLinkModal(true);
  };

  const handleLinkMemories = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!linkSourceId || !linkTargetId || !linkRelation.trim()) {
      setError("Source, target, and relation are required.");
      return;
    }
    setError(null);
    setLinking(true);
    try {
      await linkMemories({
        source_id: linkSourceId,
        target_id: linkTargetId,
        relation: linkRelation.trim(),
        weight: linkWeight,
      });
      setShowLinkModal(false);
      await Promise.all([loadGraph(), onRefreshOverview()]);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to link memories");
    } finally {
      setLinking(false);
    }
  };

  const handleDeleteMemory = async (memoryId: string, title: string) => {
    if (
      typeof window !== "undefined" &&
      !window.confirm(`Delete memory "${title}" and its connected edges?`)
    ) {
      return;
    }
    setError(null);
    try {
      await deleteMemory(memoryId);
      setSearchHits((prev) =>
        prev ? prev.filter((h) => h.memory.id !== memoryId) : prev
      );
      await Promise.all([loadGraph(), onRefreshOverview()]);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to delete memory");
    }
  };

  const nodes = useMemo(() => graph?.nodes ?? [], [graph]);
  const edges = useMemo(() => graph?.edges ?? [], [graph]);

  const { points, byId } = useMemo(() => layoutMemoryGraph(nodes), [nodes]);

  const selectedNode = useMemo(
    () => nodes.find((n) => n.id === selectedNodeId) ?? null,
    [nodes, selectedNodeId]
  );

  const connectedEdges = useMemo<MemoryEdgeRecord[]>(() => {
    if (!selectedNodeId) return [];
    return edges.filter(
      (e) => e.source_id === selectedNodeId || e.target_id === selectedNodeId
    );
  }, [edges, selectedNodeId]);

  const connectedNeighborIds = useMemo(() => {
    const set = new Set<string>();
    if (!selectedNodeId) return set;
    set.add(selectedNodeId);
    for (const e of connectedEdges) {
      set.add(e.source_id);
      set.add(e.target_id);
    }
    return set;
  }, [connectedEdges, selectedNodeId]);

  const nodeTitleById = useMemo(() => {
    const map: Record<string, string> = {};
    for (const n of nodes) map[n.id] = n.title;
    return map;
  }, [nodes]);

  return (
    <div className="space-y-5">
      <div className="flex flex-col lg:flex-row lg:items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-ink-primary">
            Hybrid Memory &amp; Knowledge Graph
          </h1>
          <p className="text-xs text-ink-secondary mt-0.5">
            SQLite FTS5 BM25 lexical ranking fused with 256-dim dense vector cosine similarity via Reciprocal Rank Fusion (RRF).
          </p>
        </div>

        <div className="flex items-center gap-2 flex-wrap">
          <button
            type="button"
            onClick={() => setShowAddForm((v) => !v)}
            className="nexus-btn-primary inline-flex items-center gap-1.5 px-3 py-1.5"
          >
            <Plus className="w-3.5 h-3.5" />
            <span>Add Memory</span>
          </button>
          <button
            type="button"
            disabled={nodes.length < 2}
            onClick={openLinkModal}
            className="nexus-btn-secondary inline-flex items-center gap-1.5 px-3 py-1.5"
          >
            <Link2 className="w-3.5 h-3.5" />
            <span>Link Memories</span>
          </button>
          <button
            type="button"
            onClick={() => loadGraph()}
            className="nexus-btn-secondary inline-flex items-center gap-1.5 px-3 py-1.5"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loadingGraph ? "animate-spin" : ""}`} />
            <span>Refresh</span>
          </button>
        </div>
      </div>

      <ErrorBanner message={error} onDismiss={() => setError(null)} />

      {/* Stats Bar */}
      {graph?.stats && (
        <div className="grid grid-cols-2 sm:grid-cols-5 gap-2.5">
          <div className="nexus-card px-3.5 py-2.5">
            <div className="text-[10px] uppercase text-ink-muted">Total Nodes</div>
            <div className="font-mono text-base font-semibold text-ink-primary">
              {graph.stats.total_memories}
            </div>
          </div>
          <div className="nexus-card px-3.5 py-2.5">
            <div className="text-[10px] uppercase text-ink-muted">Graph Edges</div>
            <div className="font-mono text-base font-semibold text-ink-primary">
              {graph.stats.total_edges}
            </div>
          </div>
          <div className="nexus-card px-3.5 py-2.5">
            <div className="text-[10px] uppercase text-ink-muted">FTS5 Indexed</div>
            <div className="font-mono text-base font-semibold text-ink-primary">
              {graph.stats.fts_indexed_rows}
            </div>
          </div>
          <div className="nexus-card px-3.5 py-2.5">
            <div className="text-[10px] uppercase text-ink-muted">Vector Dim</div>
            <div className="font-mono text-base font-semibold text-ink-primary">
              {graph.stats.embedding_dim}d
            </div>
          </div>
          <div className="nexus-card px-3.5 py-2.5">
            <div className="text-[10px] uppercase text-ink-muted">Namespaces</div>
            <div className="font-mono text-[11px] text-ink-secondary mt-1">
              S:{graph.stats.by_namespace.semantic} · P:{graph.stats.by_namespace.procedural} · E:{graph.stats.by_namespace.episodic}
            </div>
          </div>
        </div>
      )}

      {/* Collapsible Add Memory Form */}
      {showAddForm && (
        <form onSubmit={handleWriteMemory} className="nexus-card p-4 space-y-3 bg-elevated/40">
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold text-ink-primary">
              Store New Deduplicated Memory (Auto-Indexed in FTS5 + 256d Vector)
            </span>
            <button
              type="button"
              onClick={() => setShowAddForm(false)}
              className="text-xs text-ink-muted hover:text-ink-primary"
            >
              Close
            </button>
          </div>
          <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
            <select
              value={newNamespace}
              onChange={(e) => setNewNamespace(e.target.value as MemoryNamespace)}
              className="nexus-input px-3 py-1.5 text-xs"
            >
              <option value="semantic">semantic (Facts &amp; Architecture)</option>
              <option value="procedural">procedural (Runbooks &amp; Policies)</option>
              <option value="episodic">episodic (Incidents &amp; Events)</option>
            </select>
            <input
              type="text"
              required
              placeholder="Concise memory title"
              value={newTitle}
              onChange={(e) => setNewTitle(e.target.value)}
              className="nexus-input px-3 py-1.5 text-xs md:col-span-2"
            />
          </div>
          <textarea
            required
            rows={3}
            placeholder="Detailed memory content..."
            value={newContent}
            onChange={(e) => setNewContent(e.target.value)}
            className="nexus-input w-full p-2.5 text-xs"
          />
          <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
            <div className="flex items-center gap-3 flex-1">
              <input
                type="text"
                placeholder="Tags (comma-separated, e.g. security, sqlite)"
                value={newTags}
                onChange={(e) => setNewTags(e.target.value)}
                className="nexus-input px-3 py-1.5 text-xs flex-1"
              />
              <div className="flex items-center gap-2 text-xs shrink-0">
                <span className="text-ink-muted">Importance</span>
                <input
                  type="number"
                  min={0}
                  max={1}
                  step={0.05}
                  value={newImportance}
                  onChange={(e) => setNewImportance(Number(e.target.value))}
                  className="nexus-input w-20 px-2 py-1 font-mono text-xs"
                />
              </div>
            </div>
            <button
              type="submit"
              disabled={writing}
              className="nexus-btn-primary px-4 py-1.5"
            >
              {writing ? "Indexing..." : "Store Memory"}
            </button>
          </div>
        </form>
      )}

      {/* Hybrid BM25 + Vector RRF Search Bar */}
      <form onSubmit={handleHybridSearch} className="nexus-card p-4 space-y-3">
        <div className="flex flex-col lg:flex-row items-stretch lg:items-center gap-3">
          <div className="relative flex-1">
            <Search className="w-4 h-4 text-ink-muted absolute left-3 top-1/2 -translate-y-1/2" />
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Search memory using hybrid BM25 lexical + dense cosine RRF..."
              className="nexus-input w-full pl-9 pr-3 py-2 text-xs"
            />
          </div>

          <div className="flex items-center gap-1 p-1 rounded-lg bg-elevated border border-hairline">
            {(["all", "semantic", "procedural", "episodic"] as const).map((ns) => (
              <button
                key={ns}
                type="button"
                onClick={() => setNamespaceFilter(ns)}
                className={`px-2.5 py-1 rounded-md text-xs font-medium capitalize transition-colors ${
                  namespaceFilter === ns
                    ? "bg-surface text-ink-primary border border-hairline"
                    : "text-ink-secondary hover:text-ink-primary"
                }`}
              >
                {ns}
              </button>
            ))}
          </div>

          <button
            type="submit"
            disabled={searching}
            className="nexus-btn-primary px-4 py-2 shrink-0"
          >
            {searching ? "Searching..." : "Hybrid Search"}
          </button>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-4 text-xs">
          <div className="flex items-center gap-3 flex-1 min-w-[240px] max-w-md">
            <span className="text-ink-muted whitespace-nowrap">
              RRF Alpha ({alpha.toFixed(2)})
            </span>
            <input
              type="range"
              min={0}
              max={1}
              step={0.05}
              value={alpha}
              onChange={(e) => setAlpha(Number(e.target.value))}
              className="flex-1 accent-current"
            />
            <span className="font-mono text-[11px] text-ink-muted whitespace-nowrap">
              {alpha <= 0.25
                ? "Lexical BM25"
                : alpha >= 0.75
                ? "Dense Vector"
                : "Balanced RRF"}
            </span>
          </div>

          <div className="flex items-center gap-2 text-ink-muted">
            <span>Top-K</span>
            <select
              value={topK}
              onChange={(e) => setTopK(Number(e.target.value))}
              className="nexus-input px-2 py-1 font-mono text-xs"
            >
              {[5, 8, 12, 20].map((k) => (
                <option key={k} value={k}>
                  {k}
                </option>
              ))}
            </select>
          </div>
        </div>

        {/* Hybrid Search Hits Breakdown */}
        {searchHits !== null && (
          <div className="pt-3 border-t border-hairline space-y-2">
            <div className="flex items-center justify-between text-xs">
              <span className="font-semibold text-ink-primary">
                Hybrid RRF Results ({searchHits.length})
              </span>
              <button
                type="button"
                onClick={() => setSearchHits(null)}
                className="text-ink-muted hover:text-ink-primary text-[11px]"
              >
                Clear Results
              </button>
            </div>
            {searchHits.length > 0 ? (
              <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5 max-h-64 overflow-y-auto pr-1">
                {searchHits.map((hit) => {
                  const nsColor =
                    NAMESPACE_COLORS[hit.memory.namespace]?.stroke ?? "#64748b";
                  return (
                    <div
                      key={hit.memory.id}
                      onClick={() => setSelectedNodeId(hit.memory.id)}
                      className={`border rounded-lg p-3 cursor-pointer transition-colors space-y-2 ${
                        selectedNodeId === hit.memory.id
                          ? "border-accent bg-accent-soft/50"
                          : "border-hairline bg-surface hover:bg-elevated/60"
                      }`}
                    >
                      <div className="flex items-start justify-between gap-2">
                        <div className="min-w-0">
                          <div className="flex items-center gap-1.5">
                            <span
                              className="w-2 h-2 rounded-full shrink-0"
                              style={{ backgroundColor: nsColor }}
                            />
                            <span className="text-xs font-semibold text-ink-primary truncate">
                              {hit.memory.title}
                            </span>
                          </div>
                          <p className="text-[11px] text-ink-secondary mt-1 line-clamp-2">
                            {hit.memory.content}
                          </p>
                        </div>
                      </div>
                      <div className="flex items-center gap-1.5 flex-wrap font-mono text-[10px]">
                        <span className="px-1.5 py-0.5 rounded bg-elevated border border-hairline text-ink-primary font-semibold">
                          RRF {hit.rrf_score.toFixed(5)}
                        </span>
                        <span className="px-1.5 py-0.5 rounded bg-elevated border border-hairline text-ink-secondary">
                          BM25 #{hit.bm25_rank ?? "--"}
                        </span>
                        <span className="px-1.5 py-0.5 rounded bg-elevated border border-hairline text-ink-secondary">
                          Vec #{hit.vector_rank ?? "--"}
                        </span>
                        <span className="px-1.5 py-0.5 rounded bg-elevated border border-hairline text-ink-secondary">
                          Cos {hit.vector_score.toFixed(3)}
                        </span>
                      </div>
                    </div>
                  );
                })}
              </div>
            ) : (
              <div className="text-xs text-ink-muted py-2">
                No matching memories for this query.
              </div>
            )}
          </div>
        )}
      </form>

      {/* Interactive SVG Knowledge Graph + Node Inspector */}
      <div className="grid grid-cols-1 xl:grid-cols-12 gap-4">
        <div className="xl:col-span-8 nexus-card overflow-hidden">
          <div className="px-4 py-2.5 border-b border-hairline bg-elevated/50 flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <Database className="w-4 h-4 text-ink-secondary" />
              <span className="text-xs font-semibold text-ink-primary">
                Interactive Knowledge Graph Canvas
              </span>
            </div>
            <div className="flex items-center gap-3 text-[11px] text-ink-secondary">
              {(["semantic", "procedural", "episodic"] as const).map((ns) => (
                <span key={ns} className="inline-flex items-center gap-1.5">
                  <span
                    className="w-2.5 h-2.5 rounded-full"
                    style={{ backgroundColor: NAMESPACE_COLORS[ns].stroke }}
                  />
                  <span className="capitalize">{ns}</span>
                </span>
              ))}
            </div>
          </div>

          <div className="bg-canvas overflow-x-auto">
            <svg
              viewBox="0 0 760 420"
              className="w-full h-[420px] block select-none"
            >
              <defs>
                <marker
                  id="mem-arrow"
                  viewBox="0 0 10 10"
                  refX="18"
                  refY="5"
                  markerWidth="6"
                  markerHeight="6"
                  orient="auto"
                >
                  <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="var(--svg-edge)" />
                </marker>
                <marker
                  id="mem-arrow-active"
                  viewBox="0 0 10 10"
                  refX="18"
                  refY="5"
                  markerWidth="6"
                  markerHeight="6"
                  orient="auto"
                >
                  <path d="M 0 1.5 L 8.5 5 L 0 8.5 z" fill="var(--accent)" />
                </marker>
              </defs>

              {/* Directed Edges */}
              {edges.map((edge) => {
                const s = byId[edge.source_id];
                const t = byId[edge.target_id];
                if (!s || !t) return null;
                const isConnected =
                  selectedNodeId !== null &&
                  (edge.source_id === selectedNodeId ||
                    edge.target_id === selectedNodeId);
                const dimmed = selectedNodeId !== null && !isConnected;
                const midX = (s.x + t.x) / 2;
                const midY = (s.y + t.y) / 2;

                return (
                  <g key={edge.id} opacity={dimmed ? 0.28 : 1}>
                    <line
                      x1={s.x}
                      y1={s.y}
                      x2={t.x}
                      y2={t.y}
                      stroke={isConnected ? "var(--accent)" : "var(--svg-edge)"}
                      strokeWidth={isConnected ? 2 : 1.3}
                      markerEnd={
                        isConnected ? "url(#mem-arrow-active)" : "url(#mem-arrow)"
                      }
                    />
                    <g transform={`translate(${midX}, ${midY})`}>
                      <rect
                        x={-Math.max(30, edge.relation.length * 3.4 + 8)}
                        y={-9}
                        width={Math.max(60, edge.relation.length * 6.8 + 16)}
                        height={18}
                        rx={9}
                        fill="var(--bg-surface)"
                        stroke={isConnected ? "var(--accent)" : "var(--border-hairline)"}
                        strokeWidth={1}
                      />
                      <text
                        textAnchor="middle"
                        dominantBaseline="central"
                        fontSize="9.5"
                        fontFamily="JetBrains Mono, ui-monospace, monospace"
                        fill="var(--text-secondary)"
                      >
                        {edge.relation}
                      </text>
                    </g>
                  </g>
                );
              })}

              {/* Memory Nodes */}
              {points.map(({ node, x, y }) => {
                const color = NAMESPACE_COLORS[node.namespace]?.stroke ?? "#64748b";
                const isSelected = selectedNodeId === node.id;
                const isNeighbor = connectedNeighborIds.has(node.id);
                const dimmed = selectedNodeId !== null && !isNeighbor;
                const shortTitle =
                  node.title.length > 22 ? `${node.title.slice(0, 21)}...` : node.title;

                return (
                  <g
                    key={node.id}
                    transform={`translate(${x}, ${y})`}
                    onClick={() => setSelectedNodeId(node.id)}
                    className="cursor-pointer"
                    opacity={dimmed ? 0.35 : 1}
                  >
                    <circle
                      r={isSelected ? 22 : 17}
                      fill="var(--bg-surface)"
                      stroke={color}
                      strokeWidth={isSelected ? 3 : 2}
                    />
                    <circle r={6} fill={color} />
                    <rect
                      x={-72}
                      y={24}
                      width={144}
                      height={22}
                      rx={6}
                      fill="var(--bg-surface)"
                      stroke={isSelected ? "var(--accent)" : "var(--border-hairline)"}
                      strokeWidth={1}
                    />
                    <text
                      y={35}
                      textAnchor="middle"
                      dominantBaseline="central"
                      fontSize="10"
                      fontWeight={isSelected ? "600" : "500"}
                      fill="var(--text-primary)"
                    >
                      {shortTitle}
                    </text>
                  </g>
                );
              })}
            </svg>
          </div>
        </div>

        {/* Selected Memory Node Inspector */}
        <div className="xl:col-span-4 nexus-card p-4 space-y-4 overflow-y-auto max-h-[472px]">
          {selectedNode ? (
            <>
              <div className="flex items-start justify-between gap-2 border-b border-hairline pb-3">
                <div className="space-y-1 min-w-0">
                  <div className="flex items-center gap-2">
                    <span
                      className="w-2.5 h-2.5 rounded-full shrink-0"
                      style={{
                        backgroundColor:
                          NAMESPACE_COLORS[selectedNode.namespace]?.stroke ?? "#64748b",
                      }}
                    />
                    <span className="font-mono text-[11px] uppercase text-ink-muted">
                      {selectedNode.namespace}
                    </span>
                    <span className="font-mono text-[11px] text-ink-muted">
                      imp {selectedNode.importance.toFixed(2)}
                    </span>
                  </div>
                  <h3 className="text-sm font-semibold text-ink-primary">
                    {selectedNode.title}
                  </h3>
                  <div className="font-mono text-[10px] text-ink-muted">
                    {selectedNode.id}
                  </div>
                </div>
                <button
                  type="button"
                  onClick={() =>
                    handleDeleteMemory(selectedNode.id, selectedNode.title)
                  }
                  className="nexus-btn-danger p-1.5 shrink-0"
                  title="Delete memory"
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
              </div>

              <p className="text-xs text-ink-secondary leading-relaxed whitespace-pre-wrap">
                {selectedNode.content}
              </p>

              {selectedNode.tags.length > 0 && (
                <div className="flex items-center gap-1.5 flex-wrap">
                  {selectedNode.tags.map((t) => (
                    <span
                      key={t}
                      className="text-[11px] px-2 py-0.5 rounded-full bg-elevated border border-hairline text-ink-secondary"
                    >
                      {t}
                    </span>
                  ))}
                </div>
              )}

              <div className="space-y-2 pt-2 border-t border-hairline">
                <div className="text-[11px] font-semibold uppercase tracking-wider text-ink-muted">
                  Connected Graph Relations ({connectedEdges.length})
                </div>
                {connectedEdges.length > 0 ? (
                  <div className="space-y-1.5">
                    {connectedEdges.map((edge) => {
                      const outgoing = edge.source_id === selectedNode.id;
                      const otherId = outgoing ? edge.target_id : edge.source_id;
                      return (
                        <button
                          key={edge.id}
                          type="button"
                          onClick={() => setSelectedNodeId(otherId)}
                          className="w-full text-left p-2 rounded-lg bg-elevated border border-hairline hover:border-strong text-xs space-y-0.5"
                        >
                          <div className="font-mono text-[10px] text-accent">
                            {outgoing ? `--[${edge.relation}]-->` : `<--[${edge.relation}]--`}
                          </div>
                          <div className="text-ink-primary font-medium truncate">
                            {nodeTitleById[otherId] ?? otherId}
                          </div>
                        </button>
                      );
                    })}
                  </div>
                ) : (
                  <div className="text-xs text-ink-muted">
                    No edges connected to this memory yet.
                  </div>
                )}
              </div>

              <div className="text-[11px] text-ink-muted pt-1">
                Updated {formatShortTime(selectedNode.updated_at)}
              </div>
            </>
          ) : (
            <div className="py-12 text-center text-xs text-ink-muted">
              Click any node on the graph canvas to inspect content and highlight connected neighbors.
            </div>
          )}
        </div>
      </div>

      {/* Link Two Memories Modal */}
      {showLinkModal && (
        <div className="fixed inset-0 z-50 bg-black/45 backdrop-blur-[1px] flex items-center justify-center p-4">
          <form
            onSubmit={handleLinkMemories}
            className="nexus-card w-full max-w-lg p-5 space-y-4 shadow-xl"
          >
            <div className="flex items-center justify-between border-b border-hairline pb-3">
              <h2 className="text-sm font-semibold text-ink-primary">
                Link Two Memories in Knowledge Graph
              </h2>
              <button
                type="button"
                onClick={() => setShowLinkModal(false)}
                className="nexus-btn-secondary p-1"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <div className="space-y-3">
              <div className="space-y-1">
                <label className="block text-xs font-medium text-ink-primary">
                  Source Memory
                </label>
                <select
                  value={linkSourceId}
                  onChange={(e) => setLinkSourceId(e.target.value)}
                  className="nexus-input w-full px-3 py-2 text-xs"
                >
                  {nodes.map((n) => (
                    <option key={n.id} value={n.id}>
                      [{n.namespace}] {n.title}
                    </option>
                  ))}
                </select>
              </div>

              <div className="grid grid-cols-3 gap-3">
                <div className="col-span-2 space-y-1">
                  <label className="block text-xs font-medium text-ink-primary">
                    Relation Label
                  </label>
                  <input
                    type="text"
                    value={linkRelation}
                    onChange={(e) => setLinkRelation(e.target.value)}
                    list="relation-presets"
                    className="nexus-input w-full px-3 py-2 font-mono text-xs"
                  />
                  <datalist id="relation-presets">
                    {RELATION_PRESETS.map((r) => (
                      <option key={r} value={r} />
                    ))}
                  </datalist>
                </div>
                <div className="space-y-1">
                  <label className="block text-xs font-medium text-ink-primary">
                    Weight
                  </label>
                  <input
                    type="number"
                    min={0.1}
                    max={10}
                    step={0.1}
                    value={linkWeight}
                    onChange={(e) => setLinkWeight(Number(e.target.value))}
                    className="nexus-input w-full px-3 py-2 font-mono text-xs"
                  />
                </div>
              </div>

              <div className="space-y-1">
                <label className="block text-xs font-medium text-ink-primary">
                  Target Memory
                </label>
                <select
                  value={linkTargetId}
                  onChange={(e) => setLinkTargetId(e.target.value)}
                  className="nexus-input w-full px-3 py-2 text-xs"
                >
                  {nodes.map((n) => (
                    <option key={n.id} value={n.id}>
                      [{n.namespace}] {n.title}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            <div className="flex items-center justify-end gap-2 pt-2 border-t border-hairline">
              <button
                type="button"
                onClick={() => setShowLinkModal(false)}
                className="nexus-btn-secondary px-3.5 py-1.5"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={linking || linkSourceId === linkTargetId}
                className="nexus-btn-primary px-4 py-1.5"
              >
                {linking ? "Linking..." : "Create Edge"}
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
}
