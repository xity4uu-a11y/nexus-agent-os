"""Bootstrap seeder loading production workflow templates and starter knowledge graph memories."""

from __future__ import annotations

import json
from sqlalchemy.orm import Session

from nexus.config import get_templates_dir
from nexus.memory.store import HybridMemoryStore
from nexus.models import MemoryItem, Workflow, utcnow
from nexus.runtime.engine import parse_workflow_yaml, workflow_to_yaml

TEMPLATE_FILES = [
    "deep-research-dossier.yaml",
    "pr-security-gate-hitl.yaml",
    "incident-triage-swarm.yaml",
]

STARTER_MEMORIES = [
    {
        "key": "mem_db_pool",
        "namespace": "procedural",
        "title": "Runbook: Checkout API Database Pool Saturation",
        "content": (
            "When checkout-api exhibits P0 latency spikes and HTTP 500 errors due to connection pool saturation, "
            "verify active PgBouncer pools, shed non-critical background jobs, roll back recent ORM migrations, "
            "and temporarily raise pool_max_conn while monitoring read-replica lag."
        ),
        "tags": ["checkout-api", "database", "runbook", "p0"],
        "importance": 0.92,
    },
    {
        "key": "mem_zero_trust",
        "namespace": "semantic",
        "title": "Zero-Trust Multi-Agent Execution Principles",
        "content": (
            "Every multi-agent runtime must enforce least-privilege RBAC tool globs, runtime prompt-injection "
            "inspection with Unicode obfuscation normalization, authenticated secret encryption at rest, "
            "and Human-in-the-Loop checkpoints before high-impact production mutations."
        ),
        "tags": ["security", "zero-trust", "architecture", "guardrails"],
        "importance": 0.90,
    },
    {
        "key": "mem_hybrid_rrf",
        "namespace": "semantic",
        "title": "Hybrid Retrieval with SQLite FTS5 BM25 and Dense Vector RRF",
        "content": (
            "Combining SQLite FTS5 BM25 lexical precision with dense subword cosine similarity via Reciprocal "
            "Rank Fusion (RRF, k=60) outperforms single-mode retrieval across exact identifiers, error codes, "
            "and semantic concept queries without requiring an external vector database."
        ),
        "tags": ["memory", "sqlite", "fts5", "rrf", "retrieval"],
        "importance": 0.88,
    },
    {
        "key": "mem_mcp_lockfile",
        "namespace": "procedural",
        "title": "MCP Supply-Chain Rug-Pull Verification Policy",
        "content": (
            "Lock canonical SHA-256 fingerprints of external MCP tool names, descriptions, and JSON schemas. "
            "Reject silent post-registration tool definition mutations and lint descriptions for hidden "
            "zero-width characters or instruction-override directives before enabling automated agent calls."
        ),
        "tags": ["mcp", "security", "audit", "supply-chain"],
        "importance": 0.86,
    },
    {
        "key": "mem_inc_prev",
        "namespace": "episodic",
        "title": "Postmortem INC-8402: Checkout Pool Exhaustion During Flash Sale",
        "content": (
            "Previous checkout-api outage traced to unindexed lookup queries exhausting all 100 pool connections "
            "within 90 seconds. Resolved by deploying composite index and applying circuit-breaker timeouts."
        ),
        "tags": ["checkout-api", "incident", "postmortem"],
        "importance": 0.82,
    },
]

STARTER_EDGES = [
    ("mem_inc_prev", "mem_db_pool", "mitigated_by", 1.0),
    ("mem_zero_trust", "mem_mcp_lockfile", "enforced_by", 0.95),
    ("mem_zero_trust", "mem_hybrid_rrf", "complements", 0.75),
]


def seed_initial_data(db: Session) -> dict[str, int]:
    """Idempotently seed production YAML workflows and starter knowledge graph memories."""
    templates_dir = get_templates_dir()
    seeded_workflows = 0
    for fname in TEMPLATE_FILES:
        fpath = templates_dir / fname
        if not fpath.exists():
            continue
        raw_yaml = fpath.read_text(encoding="utf-8")
        parsed = parse_workflow_yaml(raw_yaml)
        slug = parsed["slug"] or fpath.stem
        existing = db.query(Workflow).filter(Workflow.slug == slug).first()
        if existing is None:
            wf = Workflow(
                slug=slug,
                name=parsed["name"],
                description=parsed["description"],
                version=parsed["version"],
                tags_json=json.dumps(parsed["tags"]),
                dag_json=json.dumps(parsed["dag"]),
                yaml_source=raw_yaml,
                created_at=utcnow(),
                updated_at=utcnow(),
            )
            db.add(wf)
            seeded_workflows += 1
    if seeded_workflows:
        db.commit()

    seeded_memories = 0
    seeded_edges = 0
    if db.query(MemoryItem).count() == 0:
        store = HybridMemoryStore(db)
        key_to_id: dict[str, str] = {}
        for item in STARTER_MEMORIES:
            created = store.write(
                namespace=item["namespace"],
                title=item["title"],
                content=item["content"],
                tags=item["tags"],
                importance=item["importance"],
                metadata={"seeded": True},
            )
            key_to_id[item["key"]] = created["id"]
            seeded_memories += 1
        for src_k, tgt_k, rel, weight in STARTER_EDGES:
            if src_k in key_to_id and tgt_k in key_to_id:
                store.link_memories(
                    source_id=key_to_id[src_k],
                    target_id=key_to_id[tgt_k],
                    relation=rel,
                    weight=weight,
                )
                seeded_edges += 1

    return {
        "seeded_workflows": seeded_workflows,
        "seeded_memories": seeded_memories,
        "seeded_edges": seeded_edges,
    }
