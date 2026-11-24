"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  Activity,
  BarChart3,
  Database,
  LayoutDashboard,
  Moon,
  RefreshCw,
  Shield,
  Sun,
  Workflow,
} from "lucide-react";
import { fetchHealth, fetchOverview, fetchWorkflows } from "@/lib/api";
import type { HealthResponse, OverviewResponse, WorkflowRecord } from "@/lib/types";
import { EvalArenaVaultView } from "./EvalArenaVaultView";
import { McpHubGuardrailsView } from "./McpHubGuardrailsView";
import { MemoryGraphView } from "./MemoryGraphView";
import { OverviewView } from "./OverviewView";
import { TracesApprovalsView } from "./TracesApprovalsView";
import { WorkflowStudioView } from "./WorkflowStudioView";
import { ErrorBanner } from "./ui";

type StudioTab =
  | "overview"
  | "studio"
  | "traces"
  | "mcp-guardrails"
  | "memory"
  | "evals-vault";

const NAV_ITEMS: Array<{
  id: StudioTab;
  label: string;
  shortLabel: string;
  icon: React.ComponentType<{ className?: string }>;
}> = [
  { id: "overview", label: "Command Center", shortLabel: "Overview", icon: LayoutDashboard },
  { id: "studio", label: "Visual DAG Studio", shortLabel: "DAG Studio", icon: Workflow },
  { id: "traces", label: "Traces & Approvals", shortLabel: "Traces", icon: Activity },
  { id: "mcp-guardrails", label: "MCP Hub & Guardrails", shortLabel: "MCP Hub", icon: Shield },
  { id: "memory", label: "Memory & Graph", shortLabel: "Memory", icon: Database },
  { id: "evals-vault", label: "Eval Arena & Vault", shortLabel: "Evals", icon: BarChart3 },
];

export function AppShell() {
  const [activeTab, setActiveTab] = useState<StudioTab>("overview");
  const [theme, setTheme] = useState<"light" | "dark">("light");

  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [overview, setOverview] = useState<OverviewResponse | null>(null);
  const [workflows, setWorkflows] = useState<WorkflowRecord[]>([]);

  const [selectedWorkflowId, setSelectedWorkflowId] = useState<string | null>(null);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);

  const [loading, setLoading] = useState<boolean>(true);
  const [connectionError, setConnectionError] = useState<string | null>(null);

  // Hydrate theme preference from localStorage
  useEffect(() => {
    try {
      const saved = window.localStorage.getItem("nexus-studio-theme");
      const preferred: "light" | "dark" =
        saved === "dark" || saved === "light"
          ? saved
          : window.matchMedia("(prefers-color-scheme: dark)").matches
          ? "dark"
          : "light";
      setTheme(preferred);
      document.documentElement.setAttribute("data-theme", preferred);
    } catch {
      // Ignore storage failures
    }
  }, []);

  const toggleTheme = () => {
    const next = theme === "light" ? "dark" : "light";
    setTheme(next);
    document.documentElement.setAttribute("data-theme", next);
    try {
      window.localStorage.setItem("nexus-studio-theme", next);
    } catch {
      // Ignore storage failures
    }
  };

  const refreshCoreData = useCallback(async () => {
    setLoading(true);
    try {
      const [h, ov, wf] = await Promise.all([
        fetchHealth(),
        fetchOverview(),
        fetchWorkflows(),
      ]);
      setHealth(h);
      setOverview(ov);
      setWorkflows(wf.workflows);
      setSelectedWorkflowId((prev) =>
        wf.workflows.some((w) => w.id === prev)
          ? prev
          : wf.workflows[0]?.id ?? null
      );
      setConnectionError(null);
    } catch (err) {
      setHealth(null);
      setConnectionError(
        err instanceof Error
          ? `Control plane unreachable: ${err.message}. Start backend with: nexus serve --port 8000`
          : "Unable to reach Nexus Agent OS Control Plane."
      );
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    refreshCoreData();
  }, [refreshCoreData]);

  const handleOpenRun = (runId: string) => {
    setSelectedRunId(runId);
    setActiveTab("traces");
  };

  const handleOpenWorkflow = (workflowId: string) => {
    setSelectedWorkflowId(workflowId);
    setActiveTab("studio");
  };

  const pendingApprovalsCount = overview?.counts.pending_approvals ?? 0;

  return (
    <div className="min-h-screen flex flex-col bg-canvas text-ink-primary">
      {/* Minimalist Top Bar */}
      <header className="sticky top-0 z-30 h-14 bg-surface/95 backdrop-blur border-b border-hairline px-4 lg:px-6 flex items-center justify-between gap-4">
        <div className="flex items-center gap-3 min-w-0">
          {/* Geometric Nexus Brand Mark */}
          <div className="w-7 h-7 rounded-lg bg-ink-primary flex items-center justify-center shrink-0">
            <svg width="16" height="16" viewBox="0 0 32 32" fill="none" aria-hidden="true">
              <circle cx="9.5" cy="10.5" r="2.6" fill="var(--bg-surface)" />
              <circle cx="22.5" cy="10.5" r="2.6" fill="var(--bg-surface)" opacity="0.7" />
              <circle cx="16" cy="22" r="2.6" fill="var(--accent)" />
              <path
                d="M11.3 12.2L14.7 19.6M20.7 12.2L17.3 19.6M12.1 10.5H19.9"
                stroke="var(--bg-surface)"
                strokeOpacity="0.65"
                strokeWidth="1.8"
                strokeLinecap="round"
              />
            </svg>
          </div>
          <div className="flex items-center gap-2 min-w-0">
            <span className="text-sm font-semibold tracking-tight text-ink-primary truncate">
              Nexus Agent OS
            </span>
            <span className="hidden sm:inline-block font-mono text-[11px] px-1.5 py-0.5 rounded bg-elevated border border-hairline text-ink-muted">
              v{health?.version ?? "1.0.0"}
            </span>
          </div>
        </div>

        {/* Center Navigation Pills (Desktop) */}
        <nav className="hidden xl:flex items-center gap-1 p-1 rounded-lg bg-elevated border border-hairline">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const active = activeTab === item.id;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => setActiveTab(item.id)}
                className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md text-xs font-medium transition-colors whitespace-nowrap ${
                  active
                    ? "bg-surface text-ink-primary border border-hairline shadow-hairline"
                    : "text-ink-secondary hover:text-ink-primary"
                }`}
              >
                <Icon className="w-3.5 h-3.5" />
                <span>{item.label}</span>
                {item.id === "traces" && pendingApprovalsCount > 0 && (
                  <span
                    style={{
                      color: "var(--warn-fg)",
                      backgroundColor: "var(--warn-bg)",
                      borderColor: "var(--warn-border)",
                    }}
                    className="font-mono text-[10px] px-1.5 py-0.2 rounded-full border"
                  >
                    {pendingApprovalsCount}
                  </span>
                )}
              </button>
            );
          })}
        </nav>

        {/* Right Status & Controls */}
        <div className="flex items-center gap-2 shrink-0">
          <div className="hidden md:flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-elevated border border-hairline text-[11px] font-mono text-ink-secondary">
            <span
              className="w-2 h-2 rounded-full"
              style={{
                backgroundColor: health ? "var(--pass-fg)" : "var(--fail-fg)",
              }}
            />
            <span>
              {health ? `Online · ${health.mcp_tool_count} MCP` : "Offline"}
            </span>
          </div>

          <button
            type="button"
            onClick={() => refreshCoreData()}
            title="Refresh control plane state"
            className="nexus-btn-secondary p-1.5"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? "animate-spin" : ""}`} />
          </button>

          <button
            type="button"
            onClick={toggleTheme}
            title={theme === "light" ? "Switch to dark theme" : "Switch to light theme"}
            className="nexus-btn-secondary p-1.5"
          >
            {theme === "light" ? (
              <Moon className="w-3.5 h-3.5" />
            ) : (
              <Sun className="w-3.5 h-3.5" />
            )}
          </button>
        </div>
      </header>

      {/* Secondary Responsive Tab Bar (Tablet/Mobile) */}
      <div className="xl:hidden border-b border-hairline bg-surface px-4 py-2 overflow-x-auto">
        <div className="flex items-center gap-1.5">
          {NAV_ITEMS.map((item) => {
            const Icon = item.icon;
            const active = activeTab === item.id;
            return (
              <button
                key={item.id}
                type="button"
                onClick={() => setActiveTab(item.id)}
                className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-md text-xs font-medium whitespace-nowrap border transition-colors ${
                  active
                    ? "bg-elevated border-strong text-ink-primary"
                    : "bg-surface border-transparent text-ink-secondary hover:text-ink-primary"
                }`}
              >
                <Icon className="w-3.5 h-3.5" />
                <span>{item.shortLabel}</span>
                {item.id === "traces" && pendingApprovalsCount > 0 && (
                  <span className="font-mono text-[10px] px-1 rounded bg-subtle">
                    {pendingApprovalsCount}
                  </span>
                )}
              </button>
            );
          })}
        </div>
      </div>

      {/* Main Content Container */}
      <main className="flex-1 w-full max-w-[1440px] mx-auto px-4 lg:px-6 py-6 space-y-5">
        <ErrorBanner
          message={connectionError}
          onDismiss={() => setConnectionError(null)}
        />

        {activeTab === "overview" && (
          <OverviewView
            overview={overview}
            workflows={workflows}
            onRefresh={refreshCoreData}
            onOpenRun={handleOpenRun}
            onOpenWorkflow={handleOpenWorkflow}
            onNavigateApprovals={() => setActiveTab("traces")}
          />
        )}

        {activeTab === "studio" && (
          <WorkflowStudioView
            workflows={workflows}
            selectedWorkflowId={selectedWorkflowId}
            onSelectWorkflow={setSelectedWorkflowId}
            onRefresh={refreshCoreData}
            onOpenRun={handleOpenRun}
          />
        )}

        {activeTab === "traces" && (
          <TracesApprovalsView
            workflows={workflows}
            selectedRunId={selectedRunId}
            onSelectRun={setSelectedRunId}
            onRefreshOverview={refreshCoreData}
          />
        )}

        {activeTab === "mcp-guardrails" && (
          <McpHubGuardrailsView onRefreshOverview={refreshCoreData} />
        )}

        {activeTab === "memory" && (
          <MemoryGraphView onRefreshOverview={refreshCoreData} />
        )}

        {activeTab === "evals-vault" && (
          <EvalArenaVaultView onRefreshOverview={refreshCoreData} />
        )}
      </main>
    </div>
  );
}
