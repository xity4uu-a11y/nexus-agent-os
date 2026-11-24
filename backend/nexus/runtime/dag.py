"""DAG topological validation, reachability graph helpers, and safe dot-path template rendering."""

from __future__ import annotations

import json
import re
from collections import defaultdict, deque
from typing import Any

VALID_NODE_TYPES = {
    "trigger",
    "llm",
    "agent",
    "tool",
    "router",
    "parallel_map",
    "human_approval",
    "memory_op",
}

_TEMPLATE_VAR_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_.\-\[\]]+)\s*\}\}")


def validate_dag(dag: dict[str, Any]) -> dict[str, Any]:
    """Validate workflow DAG structure, node types, edge integrity, and acyclicity via Kahn's algorithm."""
    errors: list[str] = []
    warnings: list[str] = []

    if not isinstance(dag, dict):
        return {
            "valid": False,
            "errors": ["DAG must be a mapping with 'nodes' and 'edges'"],
            "warnings": [],
            "topological_order": [],
            "node_count": 0,
            "edge_count": 0,
        }

    nodes = dag.get("nodes", [])
    edges = dag.get("edges", [])

    if not isinstance(nodes, list) or len(nodes) == 0:
        errors.append("DAG must contain at least one node")
        return {
            "valid": False,
            "errors": errors,
            "warnings": warnings,
            "topological_order": [],
            "node_count": 0,
            "edge_count": len(edges) if isinstance(edges, list) else 0,
        }

    if not isinstance(edges, list):
        errors.append("DAG 'edges' must be a list")
        edges = []

    node_ids: list[str] = []
    seen_ids: set[str] = set()
    for idx, node in enumerate(nodes):
        if not isinstance(node, dict):
            errors.append(f"Node at index {idx} must be an object")
            continue
        nid = str(node.get("id", "")).strip()
        ntype = str(node.get("type", "")).strip()
        if not nid:
            errors.append(f"Node at index {idx} is missing a non-empty 'id'")
            continue
        if nid in seen_ids:
            errors.append(f"Duplicate node id '{nid}'")
            continue
        seen_ids.add(nid)
        node_ids.append(nid)
        if ntype not in VALID_NODE_TYPES:
            errors.append(f"Node '{nid}' has invalid type '{ntype}'; expected one of {sorted(VALID_NODE_TYPES)}")

    adj: dict[str, list[str]] = defaultdict(list)
    in_degree: dict[str, int] = {nid: 0 for nid in node_ids}

    for idx, edge in enumerate(edges):
        if not isinstance(edge, dict):
            errors.append(f"Edge at index {idx} must be an object")
            continue
        src = str(edge.get("source", "")).strip()
        tgt = str(edge.get("target", "")).strip()
        if src not in seen_ids:
            errors.append(f"Edge {idx} references unknown source node '{src}'")
            continue
        if tgt not in seen_ids:
            errors.append(f"Edge {idx} references unknown target node '{tgt}'")
            continue
        if src == tgt:
            errors.append(f"Self-loop edge detected on node '{src}'")
            continue
        adj[src].append(tgt)
        in_degree[tgt] += 1

    # Kahn's topological sort (deterministic insertion order tie-breaking)
    node_order_index = {nid: i for i, nid in enumerate(node_ids)}
    ready = deque(sorted((nid for nid, deg in in_degree.items() if deg == 0), key=lambda x: node_order_index[x]))
    topo: list[str] = []

    while ready:
        current = ready.popleft()
        topo.append(current)
        next_ready: list[str] = []
        for nxt in adj.get(current, []):
            in_degree[nxt] -= 1
            if in_degree[nxt] == 0:
                next_ready.append(nxt)
        for nr in sorted(next_ready, key=lambda x: node_order_index[x]):
            ready.append(nr)

    if len(topo) != len(node_ids):
        cycled = [nid for nid in node_ids if nid not in set(topo)]
        errors.append(f"Cycle detected in workflow DAG involving nodes: {cycled}")

    if len(node_ids) > 1 and len(edges) == 0:
        warnings.append("Workflow has multiple nodes with zero connecting edges")

    budget = dag.get("budget_usd")
    if budget is not None:
        try:
            if float(budget) < 0:
                errors.append("DAG 'budget_usd' must be >= 0")
        except (TypeError, ValueError):
            errors.append("DAG 'budget_usd' must be numeric")

    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "topological_order": topo if len(errors) == 0 else [],
        "node_count": len(node_ids),
        "edge_count": len(edges),
    }


def get_downstream_nodes(dag: dict[str, Any], start_node_id: str) -> set[str]:
    """Return start_node_id plus every node reachable downstream along directed edges."""
    adj: dict[str, list[str]] = defaultdict(list)
    for edge in dag.get("edges", []):
        adj[edge["source"]].append(edge["target"])

    visited: set[str] = {start_node_id}
    queue: deque[str] = deque([start_node_id])
    while queue:
        cur = queue.popleft()
        for nxt in adj.get(cur, []):
            if nxt not in visited:
                visited.add(nxt)
                queue.append(nxt)
    return visited


def resolve_path(context: dict[str, Any], path: str) -> Any:
    """Safely resolve a dot/bracket path like 'step1.output.items[0].name' against context without eval()."""
    if not path:
        return None
    # Split on dots while supporting integer index suffixes like items[0]
    parts = path.split(".")
    current: Any = context
    index_re = re.compile(r"^([^\[]+)(?:\[(\d+)\])+$")
    bracket_re = re.compile(r"\[(\d+)\]")

    for part in parts:
        if current is None:
            return None
        if "[" in part and "]" in part:
            m = index_re.match(part)
            if not m:
                return None
            base_key = m.group(1)
            if isinstance(current, dict):
                current = current.get(base_key)
            else:
                return None
            for idx_str in bracket_re.findall(part):
                idx = int(idx_str)
                if isinstance(current, list) and 0 <= idx < len(current):
                    current = current[idx]
                else:
                    return None
        else:
            if isinstance(current, dict):
                if part in current:
                    current = current[part]
                else:
                    return None
            elif isinstance(current, list) and part.isdigit():
                idx = int(part)
                current = current[idx] if 0 <= idx < len(current) else None
            else:
                return None
    return current


def render_template(value: Any, context: dict[str, Any], *, preserve_types: bool = True) -> Any:
    """Recursively render {{dot.path}} expressions safely against context."""
    if isinstance(value, str):
        full_match = re.fullmatch(r"\{\{\s*([a-zA-Z0-9_.\-\[\]]+)\s*\}\}", value.strip())
        if preserve_types and full_match:
            resolved = resolve_path(context, full_match.group(1))
            if resolved is not None:
                return resolved

        def _replace(match: re.Match[str]) -> str:
            resolved = resolve_path(context, match.group(1))
            if resolved is None:
                return ""
            if isinstance(resolved, (dict, list)):
                return json.dumps(resolved, ensure_ascii=False)
            return str(resolved)

        return _TEMPLATE_VAR_RE.sub(_replace, value)

    if isinstance(value, list):
        return [render_template(item, context, preserve_types=preserve_types) for item in value]

    if isinstance(value, dict):
        return {k: render_template(v, context, preserve_types=preserve_types) for k, v in value.items()}

    return value
