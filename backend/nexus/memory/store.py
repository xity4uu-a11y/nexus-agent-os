"""Persistent SQLite FTS5 BM25 + NumPy Dense Vector + RRF Hybrid Memory and Knowledge Graph."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import deque
from typing import Any

import numpy as np
from sqlalchemy import func, text
from sqlalchemy.orm import Session

from nexus.models import MemoryEdge, MemoryItem, utcnow

EMBEDDING_DIM = 256
_TOKEN_RE = re.compile(r"[a-z0-9][a-z0-9_\-]{1,}")
_STOPWORDS = {
    "the", "and", "for", "that", "with", "this", "from", "are", "was", "were",
    "have", "has", "had", "not", "but", "you", "your", "our", "their", "into",
    "about", "over", "under", "then", "than", "when", "where", "which", "while",
}


def _hash_feature(feature: str) -> tuple[int, float]:
    """Deterministically hash a lexical/subword feature to a signed vector bucket."""
    digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
    raw_int = int.from_bytes(digest, "little")
    bucket = raw_int % EMBEDDING_DIM
    sign = 1.0 if ((raw_int >> 16) & 1) == 0 else -1.0
    return bucket, sign


def _extract_tokens(text_value: str) -> list[str]:
    return [tok for tok in _TOKEN_RE.findall(text_value.lower()) if tok not in _STOPWORDS]


def compute_embedding(title: str, content: str, tags: list[str] | None = None) -> list[float]:
    """Compute a 256-dim L2-normalized dense embedding using word n-grams and character subwords."""
    vec = np.zeros(EMBEDDING_DIM, dtype=np.float32)

    title_tokens = _extract_tokens(title)
    body_tokens = _extract_tokens(content)
    tag_tokens = _extract_tokens(" ".join(tags or []))

    # Weighted term frequencies (title 2.2x, tags 1.8x, content 1.0x)
    tf: dict[str, float] = {}
    for tok in title_tokens:
        tf[f"w:{tok}"] = tf.get(f"w:{tok}", 0.0) + 2.2
    for tok in tag_tokens:
        tf[f"w:{tok}"] = tf.get(f"w:{tok}", 0.0) + 1.8
    for tok in body_tokens:
        tf[f"w:{tok}"] = tf.get(f"w:{tok}", 0.0) + 1.0

    # Word bigrams capture phrase semantics
    all_words = title_tokens + body_tokens
    for i in range(len(all_words) - 1):
        bg = f"bg:{all_words[i]}_{all_words[i + 1]}"
        tf[bg] = tf.get(bg, 0.0) + 1.25

    # Character 3-5 subword n-grams capture stems, prefixes, and morphological variants
    unique_words = set(title_tokens + tag_tokens + body_tokens[:120])
    for word in unique_words:
        padded = f"<{word}>"
        wlen = len(padded)
        for n in (3, 4, 5):
            if wlen >= n:
                for idx in range(wlen - n + 1):
                    sub = f"c{n}:{padded[idx : idx + n]}"
                    tf[sub] = tf.get(sub, 0.0) + 0.35

    for feature, count in tf.items():
        # Sublinear TF scaling: 1 + log(tf)
        weight = 1.0 + math.log1p(count)
        bucket, sign = _hash_feature(feature)
        vec[bucket] += sign * weight

    norm = float(np.linalg.norm(vec))
    if norm > 1e-12:
        vec /= norm
    return [round(float(x), 6) for x in vec.tolist()]


def compute_content_hash(namespace: str, title: str, content: str) -> str:
    """Compute canonical SHA-256 hash for memory deduplication."""
    canonical = f"{namespace.strip().lower()}::{title.strip().lower()}::{content.strip()}"
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def serialize_memory(item: MemoryItem) -> dict[str, Any]:
    """Convert MemoryItem ORM model to API/MCP JSON dictionary."""
    return {
        "id": item.id,
        "namespace": item.namespace,
        "title": item.title,
        "content": item.content,
        "tags": json.loads(item.tags_json or "[]"),
        "metadata": json.loads(item.metadata_json or "{}"),
        "importance": item.importance,
        "content_hash": item.content_hash,
        "created_at": item.created_at.isoformat() if item.created_at else None,
        "updated_at": item.updated_at.isoformat() if item.updated_at else None,
    }


def serialize_edge(edge: MemoryEdge) -> dict[str, Any]:
    """Convert MemoryEdge ORM model to API/MCP JSON dictionary."""
    return {
        "id": edge.id,
        "source_id": edge.source_id,
        "target_id": edge.target_id,
        "relation": edge.relation,
        "weight": edge.weight,
        "created_at": edge.created_at.isoformat() if edge.created_at else None,
    }


def _build_fts_query(raw_query: str) -> str:
    """Sanitize arbitrary user query text into a safe SQLite FTS5 MATCH expression."""
    tokens = _TOKEN_RE.findall(raw_query.lower())
    if not tokens:
        return ""
    # Use prefix matching on tokens >= 3 chars for higher recall alongside BM25 precision
    parts = []
    seen = set()
    for tok in tokens[:16]:
        if tok in seen:
            continue
        seen.add(tok)
        clean = tok.replace('"', "")
        if len(clean) >= 3:
            parts.append(f'"{clean}"*')
        else:
            parts.append(f'"{clean}"')
    return " OR ".join(parts)


class HybridMemoryStore:
    """Service layer managing episodic/semantic/procedural memory, RRF search, and Knowledge Graph."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def _sync_fts_row(self, item: MemoryItem) -> None:
        """Upsert a single item in the SQLite FTS5 virtual table."""
        tags_text = " ".join(json.loads(item.tags_json or "[]"))
        self.db.execute(
            text("DELETE FROM memory_fts WHERE memory_id = :mid"),
            {"mid": item.id},
        )
        self.db.execute(
            text(
                """
                INSERT INTO memory_fts (memory_id, namespace, title, content, tags)
                VALUES (:mid, :ns, :title, :content, :tags)
                """
            ),
            {
                "mid": item.id,
                "ns": item.namespace,
                "title": item.title,
                "content": item.content,
                "tags": tags_text,
            },
        )

    def write(
        self,
        *,
        namespace: str,
        title: str,
        content: str,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        importance: float = 0.5,
    ) -> dict[str, Any]:
        """Store or deduplicate a memory item, computing its dense embedding and syncing FTS5."""
        if namespace not in {"episodic", "semantic", "procedural"}:
            raise ValueError(f"Invalid memory namespace: '{namespace}'")
        tags_clean = sorted({t.strip() for t in (tags or []) if t and t.strip()})
        meta_clean = metadata or {}
        imp_clamped = max(0.0, min(1.0, float(importance)))
        chash = compute_content_hash(namespace, title, content)

        existing = self.db.query(MemoryItem).filter(MemoryItem.content_hash == chash).first()
        if existing is not None:
            merged_tags = sorted(set(json.loads(existing.tags_json or "[]")) | set(tags_clean))
            merged_meta = json.loads(existing.metadata_json or "{}")
            merged_meta.update(meta_clean)
            existing.tags_json = json.dumps(merged_tags)
            existing.metadata_json = json.dumps(merged_meta)
            existing.importance = max(existing.importance, imp_clamped)
            existing.embedding_json = json.dumps(compute_embedding(existing.title, existing.content, merged_tags))
            existing.updated_at = utcnow()
            self._sync_fts_row(existing)
            self.db.commit()
            self.db.refresh(existing)
            data = serialize_memory(existing)
            data["deduplicated"] = True
            return data

        embedding = compute_embedding(title, content, tags_clean)
        item = MemoryItem(
            namespace=namespace,
            title=title.strip(),
            content=content.strip(),
            tags_json=json.dumps(tags_clean),
            metadata_json=json.dumps(meta_clean),
            importance=imp_clamped,
            embedding_json=json.dumps(embedding),
            content_hash=chash,
            created_at=utcnow(),
            updated_at=utcnow(),
        )
        self.db.add(item)
        self.db.flush()
        self._sync_fts_row(item)
        self.db.commit()
        self.db.refresh(item)
        data = serialize_memory(item)
        data["deduplicated"] = False
        return data

    def list_memories(self, namespace: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        """List stored memories ordered by recency."""
        q = self.db.query(MemoryItem)
        if namespace:
            q = q.filter(MemoryItem.namespace == namespace)
        rows = q.order_by(MemoryItem.updated_at.desc()).limit(limit).all()
        return [serialize_memory(r) for r in rows]

    def delete_memory(self, memory_id: str) -> bool:
        """Delete a memory item from SQLite, FTS5, and cascade its edges."""
        item = self.db.get(MemoryItem, memory_id)
        if item is None:
            return False
        self.db.execute(text("DELETE FROM memory_fts WHERE memory_id = :mid"), {"mid": memory_id})
        self.db.delete(item)
        self.db.commit()
        return True

    def search_hybrid(
        self,
        query: str,
        *,
        namespace: str | None = None,
        top_k: int = 10,
        alpha: float = 0.5,
        rrf_k: int = 60,
    ) -> list[dict[str, Any]]:
        """Execute SQLite FTS5 BM25 + NumPy Dense Cosine Vector + Reciprocal Rank Fusion (RRF)."""
        alpha_clamped = max(0.0, min(1.0, float(alpha)))

        # 1. SQLite FTS5 BM25 lexical ranking
        bm25_ranks: dict[str, int] = {}
        fts_query = _build_fts_query(query)
        if fts_query:
            if namespace:
                sql = text(
                    """
                    SELECT memory_id, bm25(memory_fts, 0.0, 0.0, 2.0, 1.0, 1.5) AS score
                    FROM memory_fts
                    WHERE memory_fts MATCH :q AND namespace = :ns
                    ORDER BY score ASC
                    LIMIT :lim
                    """
                )
                fts_rows = self.db.execute(sql, {"q": fts_query, "ns": namespace, "lim": max(top_k * 5, 50)}).fetchall()
            else:
                sql = text(
                    """
                    SELECT memory_id, bm25(memory_fts, 0.0, 0.0, 2.0, 1.0, 1.5) AS score
                    FROM memory_fts
                    WHERE memory_fts MATCH :q
                    ORDER BY score ASC
                    LIMIT :lim
                    """
                )
                fts_rows = self.db.execute(sql, {"q": fts_query, "lim": max(top_k * 5, 50)}).fetchall()
            for rank_idx, row in enumerate(fts_rows, start=1):
                bm25_ranks[str(row[0])] = rank_idx

        # 2. NumPy Dense Subword/N-gram Cosine Vector ranking
        q_items = self.db.query(MemoryItem)
        if namespace:
            q_items = q_items.filter(MemoryItem.namespace == namespace)
        all_items = q_items.all()
        if not all_items:
            return []

        items_by_id = {item.id: item for item in all_items}
        query_vec = np.asarray(compute_embedding(query, query, []), dtype=np.float32)

        matrix = np.zeros((len(all_items), EMBEDDING_DIM), dtype=np.float32)
        for idx, item in enumerate(all_items):
            emb = json.loads(item.embedding_json or "[]")
            if len(emb) == EMBEDDING_DIM:
                matrix[idx] = np.asarray(emb, dtype=np.float32)
        similarities = matrix @ query_vec

        scored_vec = [
            (all_items[idx].id, float(similarities[idx]))
            for idx in range(len(all_items))
            if float(similarities[idx]) > 0.0
        ]
        scored_vec.sort(key=lambda pair: pair[1], reverse=True)
        vector_ranks: dict[str, int] = {}
        vector_scores: dict[str, float] = {}
        for rank_idx, (mid, sim) in enumerate(scored_vec, start=1):
            vector_ranks[mid] = rank_idx
            vector_scores[mid] = round(sim, 6)

        # 3. Weighted Reciprocal Rank Fusion (RRF)
        candidate_ids = set(bm25_ranks.keys()) | set(vector_ranks.keys())
        fused_hits: list[dict[str, Any]] = []
        for mid in candidate_ids:
            item = items_by_id.get(mid)
            if item is None:
                continue
            b_rank = bm25_ranks.get(mid)
            v_rank = vector_ranks.get(mid)
            rrf = 0.0
            if b_rank is not None:
                rrf += (1.0 - alpha_clamped) * (1.0 / (rrf_k + b_rank))
            if v_rank is not None:
                rrf += alpha_clamped * (1.0 / (rrf_k + v_rank))
            # Mild deterministic tie-break boost from memory importance
            rrf_final = round(rrf * (1.0 + 0.05 * float(item.importance)), 8)
            fused_hits.append(
                {
                    "memory": serialize_memory(item),
                    "bm25_rank": b_rank,
                    "vector_rank": v_rank,
                    "vector_score": vector_scores.get(mid, 0.0),
                    "rrf_score": rrf_final,
                }
            )

        fused_hits.sort(
            key=lambda h: (h["rrf_score"], h["vector_score"], -(h["bm25_rank"] or 999999)),
            reverse=True,
        )
        return fused_hits[:top_k]

    def link_memories(
        self,
        *,
        source_id: str,
        target_id: str,
        relation: str,
        weight: float = 1.0,
    ) -> dict[str, Any]:
        """Create or update a typed edge between two memories in the Knowledge Graph."""
        if source_id == target_id:
            raise ValueError("Cannot link a memory item to itself")
        if self.db.get(MemoryItem, source_id) is None:
            raise ValueError(f"Source memory '{source_id}' not found")
        if self.db.get(MemoryItem, target_id) is None:
            raise ValueError(f"Target memory '{target_id}' not found")

        rel_clean = relation.strip()
        existing = (
            self.db.query(MemoryEdge)
            .filter(
                MemoryEdge.source_id == source_id,
                MemoryEdge.target_id == target_id,
                MemoryEdge.relation == rel_clean,
            )
            .first()
        )
        if existing is not None:
            existing.weight = float(weight)
            self.db.commit()
            self.db.refresh(existing)
            return serialize_edge(existing)

        edge = MemoryEdge(
            source_id=source_id,
            target_id=target_id,
            relation=rel_clean,
            weight=float(weight),
            created_at=utcnow(),
        )
        self.db.add(edge)
        self.db.commit()
        self.db.refresh(edge)
        return serialize_edge(edge)

    def get_neighbors(self, memory_id: str, depth: int = 2) -> dict[str, Any]:
        """Multi-hop BFS traversal across the Knowledge Graph starting from memory_id."""
        root = self.db.get(MemoryItem, memory_id)
        if root is None:
            raise ValueError(f"Memory '{memory_id}' not found")

        max_depth = max(1, min(5, int(depth)))
        visited_hop: dict[str, int] = {memory_id: 0}
        queue: deque[tuple[str, int]] = deque([(memory_id, 0)])
        discovered_edges: dict[str, MemoryEdge] = {}

        while queue:
            current_id, hop = queue.popleft()
            if hop >= max_depth:
                continue
            edges = (
                self.db.query(MemoryEdge)
                .filter((MemoryEdge.source_id == current_id) | (MemoryEdge.target_id == current_id))
                .all()
            )
            for edge in edges:
                discovered_edges[edge.id] = edge
                neighbor_id = edge.target_id if edge.source_id == current_id else edge.source_id
                if neighbor_id not in visited_hop:
                    visited_hop[neighbor_id] = hop + 1
                    queue.append((neighbor_id, hop + 1))

        node_rows = self.db.query(MemoryItem).filter(MemoryItem.id.in_(list(visited_hop.keys()))).all()
        nodes = []
        for row in node_rows:
            d = serialize_memory(row)
            d["hop"] = visited_hop[row.id]
            nodes.append(d)
        nodes.sort(key=lambda n: (n["hop"], n["title"]))

        return {
            "root_id": memory_id,
            "depth": max_depth,
            "node_count": len(nodes),
            "edge_count": len(discovered_edges),
            "nodes": nodes,
            "edges": [serialize_edge(e) for e in discovered_edges.values()],
        }

    def get_graph_snapshot(self, namespace: str | None = None, limit: int = 200) -> dict[str, Any]:
        """Return a graph snapshot of nodes and connecting edges for visualization."""
        q = self.db.query(MemoryItem)
        if namespace:
            q = q.filter(MemoryItem.namespace == namespace)
        items = q.order_by(MemoryItem.importance.desc(), MemoryItem.updated_at.desc()).limit(limit).all()
        ids = {item.id for item in items}
        edges = []
        if ids:
            edge_rows = (
                self.db.query(MemoryEdge)
                .filter(MemoryEdge.source_id.in_(ids) & MemoryEdge.target_id.in_(ids))
                .all()
            )
            edges = [serialize_edge(e) for e in edge_rows]
        return {
            "nodes": [serialize_memory(i) for i in items],
            "edges": edges,
            "stats": self.get_stats(),
        }

    def get_stats(self) -> dict[str, Any]:
        """Return counts per namespace, edges, and FTS5 index status."""
        ns_rows = (
            self.db.query(MemoryItem.namespace, func.count(MemoryItem.id))
            .group_by(MemoryItem.namespace)
            .all()
        )
        by_namespace = {"episodic": 0, "semantic": 0, "procedural": 0}
        for ns, count in ns_rows:
            by_namespace[str(ns)] = int(count)
        total_memories = sum(by_namespace.values())
        total_edges = int(self.db.query(func.count(MemoryEdge.id)).scalar() or 0)
        fts_count = int(self.db.execute(text("SELECT count(*) FROM memory_fts")).scalar() or 0)
        return {
            "total_memories": total_memories,
            "total_edges": total_edges,
            "fts_indexed_rows": fts_count,
            "embedding_dim": EMBEDDING_DIM,
            "by_namespace": by_namespace,
        }
