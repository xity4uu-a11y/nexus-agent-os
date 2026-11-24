"""Typer CLI entrypoint (`nexus`) for Nexus Agent OS."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Optional

import typer
import uvicorn

from nexus import __version__
from nexus.config import get_data_dir, get_db_path, get_keys_dir, get_templates_dir
from nexus.database import init_db, session_scope
from nexus.evals.arena import EvalArena, run_self_benchmark
from nexus.mcp_server.server import NexusMcpServer, TOOL_DEFINITIONS
from nexus.memory.store import HybridMemoryStore
from nexus.runtime.engine import WorkflowEngine
from nexus.security.vault import get_vault_status
from nexus.seed import seed_initial_data

app = typer.Typer(
    name="nexus",
    help="Nexus Agent OS — Local-first Durable Multi-Agent Operating System & Native 28-Tool MCP Server.",
    no_args_is_help=True,
)
memory_app = typer.Typer(help="Hybrid SQLite FTS5 + Vector RRF Long-Term Memory commands.")
app.add_typer(memory_app, name="memory")


def _bootstrap() -> None:
    init_db()
    with session_scope() as db:
        seed_initial_data(db)


@app.command("serve")
def serve_cmd(
    host: str = typer.Option("127.0.0.1", "--host", help="Bind address"),
    port: int = typer.Option(8000, "--port", help="Bind port"),
    reload: bool = typer.Option(False, "--reload", help="Enable auto-reload for development"),
) -> None:
    """Start the FastAPI Control Plane (REST, SSE, and HTTP /mcp endpoint)."""
    _bootstrap()
    typer.echo(f"Starting Nexus Agent OS v{__version__} Control Plane on http://{host}:{port}")
    uvicorn.run("nexus.api:app", host=host, port=port, reload=reload, log_level="info")


@app.command("mcp")
def mcp_cmd() -> None:
    """Run the native 28-tool MCP JSON-RPC 2.0 server over stdio."""
    server = NexusMcpServer()
    server.serve_stdio()


@app.command("run")
def run_cmd(
    workflow: str = typer.Argument(..., help="Workflow ID or slug"),
    input_json: str = typer.Option("{}", "--input", "-i", help="JSON object passed to the trigger node"),
    budget_usd: Optional[float] = typer.Option(None, "--budget-usd", help="Override USD budget circuit-breaker cap"),
) -> None:
    """Execute a durable DAG workflow and print the structured trace summary."""
    _bootstrap()
    try:
        parsed_input = json.loads(input_json)
        if not isinstance(parsed_input, dict):
            raise ValueError("--input must be a JSON object")
    except Exception as exc:
        typer.echo(f"Invalid --input JSON: {exc}", err=True)
        raise typer.Exit(code=2) from exc

    with session_scope() as db:
        trace = WorkflowEngine(db).run_workflow(
            workflow,
            input_data=parsed_input,
            trigger_source="cli",
            budget_usd=budget_usd,
        )
    typer.echo(json.dumps(trace, indent=2, default=str))


@app.command("approve")
def approve_cmd(
    approval_id: str = typer.Argument(..., help="Pending ApprovalRequest ID"),
    note: str = typer.Option("Approved via CLI", "--note", "-n", help="Reviewer audit note"),
) -> None:
    """Approve a pending HITL checkpoint and resume workflow execution."""
    _bootstrap()
    with session_scope() as db:
        trace = WorkflowEngine(db).resolve_approval(approval_id, decision="approved", reviewer_note=note)
    typer.echo(json.dumps(trace, indent=2, default=str))


@app.command("reject")
def reject_cmd(
    approval_id: str = typer.Argument(..., help="Pending ApprovalRequest ID"),
    note: str = typer.Option("Rejected via CLI", "--note", "-n", help="Reviewer audit note"),
) -> None:
    """Reject a pending HITL checkpoint."""
    _bootstrap()
    with session_scope() as db:
        trace = WorkflowEngine(db).resolve_approval(approval_id, decision="rejected", reviewer_note=note)
    typer.echo(json.dumps(trace, indent=2, default=str))


@memory_app.command("write")
def memory_write_cmd(
    title: str = typer.Option(..., "--title", "-t", help="Memory title"),
    content: str = typer.Option(..., "--content", "-c", help="Memory content"),
    namespace: str = typer.Option("semantic", "--namespace", "-ns", help="episodic | semantic | procedural"),
    tags: str = typer.Option("", "--tags", help="Comma-separated tags"),
    importance: float = typer.Option(0.6, "--importance", help="Importance score in [0.0, 1.0]"),
) -> None:
    """Write and index a memory into SQLite FTS5 + dense vector store."""
    _bootstrap()
    tag_list = [t.strip() for t in tags.split(",") if t.strip()]
    with session_scope() as db:
        result = HybridMemoryStore(db).write(
            namespace=namespace,
            title=title,
            content=content,
            tags=tag_list,
            importance=importance,
        )
    typer.echo(json.dumps(result, indent=2))


@memory_app.command("search")
def memory_search_cmd(
    query: str = typer.Argument(..., help="Hybrid BM25 + Vector RRF search query"),
    namespace: Optional[str] = typer.Option(None, "--namespace", "-ns", help="Optional namespace filter"),
    top_k: int = typer.Option(5, "--top-k", "-k", help="Maximum results"),
    alpha: float = typer.Option(0.5, "--alpha", help="Vector weight in [0.0, 1.0]"),
) -> None:
    """Search long-term memory using Hybrid FTS5 BM25 + Dense Vector RRF."""
    _bootstrap()
    with session_scope() as db:
        hits = HybridMemoryStore(db).search_hybrid(query, namespace=namespace, top_k=top_k, alpha=alpha)
    typer.echo(json.dumps({"query": query, "count": len(hits), "hits": hits}, indent=2))


@memory_app.command("stats")
def memory_stats_cmd() -> None:
    """Display memory namespace counts, FTS5 sync totals, and Knowledge Graph stats."""
    _bootstrap()
    with session_scope() as db:
        stats = HybridMemoryStore(db).get_stats()
    typer.echo(json.dumps(stats, indent=2))


@app.command("eval")
def eval_cmd(
    suite_file: Optional[Path] = typer.Option(None, "--suite", "-s", help="Path to eval YAML suite"),
    model: Optional[str] = typer.Option(None, "--model", "-m", help="Override target model"),
    trials: int = typer.Option(1, "--trials", "-t", help="Trials per case for pass@k and pass^k"),
    seed: int = typer.Option(42, "--seed", help="Deterministic bootstrap seed"),
) -> None:
    """Run an Eval Arena reliability suite with pass@k, pass^k, and 95% bootstrap CI."""
    _bootstrap()
    suite_yaml = suite_file.read_text(encoding="utf-8") if suite_file else None
    with session_scope() as db:
        result = EvalArena(db).run_suite(
            suite_yaml=suite_yaml,
            model_override=model,
            trials=trials,
            seed=seed,
        )
    typer.echo(json.dumps(result, indent=2))


@app.command("benchmark")
def benchmark_cmd(
    dag_iterations: int = typer.Option(25, "--dag-iterations", help="DAG runs to benchmark"),
    memory_docs: int = typer.Option(100, "--memory-docs", help="Memory documents to index"),
    memory_queries: int = typer.Option(50, "--memory-queries", help="Hybrid RRF queries to time"),
    guardrails_scans: int = typer.Option(200, "--guardrails-scans", help="Guardrails inspections to time"),
    mcp_calls: int = typer.Option(100, "--mcp-calls", help="MCP JSON-RPC calls to time"),
) -> None:
    """Run isolated real-time micro-benchmarks across all core Nexus Agent OS subsystems."""
    report = run_self_benchmark(
        dag_iterations=dag_iterations,
        memory_docs=memory_docs,
        memory_queries=memory_queries,
        guardrails_scans=guardrails_scans,
        mcp_calls=mcp_calls,
    )
    typer.echo(json.dumps(report, indent=2))


@app.command("doctor")
def doctor_cmd() -> None:
    """Run diagnostic verification of SQLite WAL, FTS5, Fernet vault, templates, and 28-tool MCP server."""
    _bootstrap()
    with session_scope() as db:
        from nexus.models import Workflow

        vault = get_vault_status(db)
        mem_stats = HybridMemoryStore(db).get_stats()
        wf_total = db.query(Workflow).count()

    report = {
        "status": "healthy",
        "version": __version__,
        "python": sys.version.split()[0],
        "paths": {
            "data_dir": str(get_data_dir()),
            "db_path": str(get_db_path()),
            "keys_dir": str(get_keys_dir()),
            "templates_dir": str(get_templates_dir()),
        },
        "database": {
            "sqlite_wal_ready": get_db_path().exists(),
            "workflows_seeded": wf_total,
            "memory_stats": mem_stats,
        },
        "vault": vault,
        "mcp_server": {
            "native_tool_count": len(TOOL_DEFINITIONS),
            "transports": ["stdio", "http"],
        },
    }
    typer.echo(json.dumps(report, indent=2))


def cli_main() -> None:
    app()


if __name__ == "__main__":
    cli_main()
