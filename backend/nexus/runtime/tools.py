"""Built-in deterministic safe workflow tools and dynamic MCP tool dispatcher."""

from __future__ import annotations

import ast
import hashlib
import ipaddress
import math
import operator
import re
import socket
from typing import Any
from urllib.parse import urlparse

import httpx
from sqlalchemy.orm import Session

from nexus.mcp_hub.hub import McpHub
from nexus.runtime.dag import render_template, resolve_path


class ToolExecutionError(RuntimeError):
    """Raised when a built-in or MCP tool execution fails or violates safety guards."""


_SAFE_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}

_SAFE_UNARY_OPS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}

_SAFE_MATH_FUNCS = {
    "abs": abs,
    "round": round,
    "min": min,
    "max": max,
    "sqrt": math.sqrt,
    "ceil": math.ceil,
    "floor": math.floor,
    "pow": pow,
}


def math_eval_safe(expression: str) -> dict[str, Any]:
    """Safely evaluate arithmetic expressions using a strict Python AST allow-list."""
    if not isinstance(expression, str) or len(expression) > 256:
        raise ToolExecutionError("math_eval_safe requires a string expression up to 256 characters")

    try:
        tree = ast.parse(expression.strip(), mode="eval")
    except SyntaxError as exc:
        raise ToolExecutionError(f"Invalid arithmetic syntax: {exc}") from exc

    def _eval(node: ast.AST) -> float | int:
        if isinstance(node, ast.Expression):
            return _eval(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return node.value
        if isinstance(node, ast.UnaryOp) and type(node.op) in _SAFE_UNARY_OPS:
            return _SAFE_UNARY_OPS[type(node.op)](_eval(node.operand))
        if isinstance(node, ast.BinOp) and type(node.op) in _SAFE_BIN_OPS:
            left = _eval(node.left)
            right = _eval(node.right)
            if isinstance(node.op, ast.Pow) and abs(right) > 100:
                raise ToolExecutionError("Exponent out of safe bounds (|exp| <= 100)")
            return _SAFE_BIN_OPS[type(node.op)](left, right)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _SAFE_MATH_FUNCS:
            if node.keywords:
                raise ToolExecutionError("Keyword arguments are not permitted in math_eval_safe")
            args = [_eval(a) for a in node.args]
            return _SAFE_MATH_FUNCS[node.func.id](*args)
        raise ToolExecutionError(f"Disallowed AST node in arithmetic expression: {type(node).__name__}")

    result = _eval(tree)
    return {"expression": expression.strip(), "result": result}


def json_extract(data: Any, path: str) -> dict[str, Any]:
    """Extract a value from structured JSON data using dot/bracket paths."""
    if isinstance(data, str):
        import json

        data = json.loads(data)
    if not isinstance(data, (dict, list)):
        raise ToolExecutionError("json_extract requires a dict, list, or JSON string")
    value = resolve_path({"root": data}, f"root.{path}" if path else "root")
    return {"path": path, "value": value, "found": value is not None}


def text_transform(text: str, operation: str = "strip", max_length: int = 200) -> dict[str, Any]:
    """Apply deterministic text transformations."""
    s = str(text)
    op = operation.strip().lower()
    if op == "upper":
        out: Any = s.upper()
    elif op == "lower":
        out = s.lower()
    elif op == "strip":
        out = s.strip()
    elif op == "word_count":
        out = len(re.findall(r"\S+", s))
    elif op == "char_count":
        out = len(s)
    elif op == "lines":
        out = [ln for ln in s.splitlines() if ln.strip()]
    elif op == "slugify":
        out = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")
    elif op == "truncate":
        out = s[: max(1, int(max_length))]
    elif op == "sha256":
        out = hashlib.sha256(s.encode("utf-8")).hexdigest()
    else:
        raise ToolExecutionError(f"Unsupported text_transform operation: '{operation}'")
    return {"operation": op, "result": out}


def regex_extract(text: str, pattern: str, group: int = 0, find_all: bool = False) -> dict[str, Any]:
    """Extract matches from text using Python regular expressions."""
    if len(pattern) > 512:
        raise ToolExecutionError("Regex pattern exceeds maximum allowed length (512)")
    compiled = re.compile(pattern)
    s = str(text)
    if find_all:
        matches = compiled.findall(s)
        return {"matched": len(matches) > 0, "count": len(matches), "matches": matches}
    m = compiled.search(s)
    if not m:
        return {"matched": False, "match": None}
    return {"matched": True, "match": m.group(int(group))}


def template_render_tool(template: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
    """Render a {{var.path}} template safely."""
    rendered = render_template(template, variables or {}, preserve_types=False)
    return {"rendered": rendered}


def _assert_public_url(url: str) -> None:
    """Enforce strict SSRF protection rejecting private, loopback, link-local, and metadata IPs."""
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise ToolExecutionError(f"SSRF guard blocked unsupported URL scheme: '{parsed.scheme}'")
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ToolExecutionError("SSRF guard blocked URL with empty hostname")
    if host in {"localhost", "localhost.localdomain", "metadata.google.internal"}:
        raise ToolExecutionError(f"SSRF guard blocked disallowed host: '{host}'")

    # Direct IP check
    try:
        ip_obj = ipaddress.ip_address(host)
        if not ip_obj.is_global:
            raise ToolExecutionError(f"SSRF guard blocked non-public IP: '{host}'")
        return
    except ValueError:
        pass

    # DNS resolution check
    try:
        addr_info = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise ToolExecutionError(f"DNS lookup failed for host '{host}': {exc}") from exc

    for item in addr_info:
        ip_str = item[4][0]
        ip_obj = ipaddress.ip_address(ip_str)
        if not ip_obj.is_global:
            raise ToolExecutionError(f"SSRF guard blocked hostname '{host}' resolving to non-public IP '{ip_str}'")


def http_get_safe(url: str, timeout: float = 5.0, max_bytes: int = 65536) -> dict[str, Any]:
    """Perform an SSRF-guarded HTTP GET request with bounded body size."""
    _assert_public_url(url)
    bounded_timeout = max(0.5, min(20.0, float(timeout)))
    with httpx.Client(timeout=bounded_timeout, follow_redirects=False) as client:
        resp = client.get(url)
    body = resp.content[:max_bytes].decode("utf-8", errors="replace")
    return {
        "url": url,
        "status_code": resp.status_code,
        "content_type": resp.headers.get("content-type", ""),
        "body": body,
        "truncated": len(resp.content) > max_bytes,
    }


BUILTIN_TOOL_REGISTRY: dict[str, dict[str, Any]] = {
    "json_extract": {
        "description": "Extract a nested value from JSON data via dot/index path.",
        "fn": lambda args: json_extract(args.get("data"), str(args.get("path", ""))),
    },
    "text_transform": {
        "description": "Deterministic string transforms (upper, lower, strip, word_count, char_count, lines, slugify, truncate, sha256).",
        "fn": lambda args: text_transform(
            str(args.get("text", "")),
            str(args.get("operation", "strip")),
            int(args.get("max_length", 200)),
        ),
    },
    "regex_extract": {
        "description": "Extract regex match(es) from text.",
        "fn": lambda args: regex_extract(
            str(args.get("text", "")),
            str(args.get("pattern", "")),
            int(args.get("group", 0)),
            bool(args.get("find_all", False)),
        ),
    },
    "math_eval_safe": {
        "description": "Safely evaluate arithmetic expressions using an AST allow-list.",
        "fn": lambda args: math_eval_safe(str(args.get("expression", "0"))),
    },
    "template_render": {
        "description": "Render safe {{dot.path}} templates with variable dictionaries.",
        "fn": lambda args: template_render_tool(str(args.get("template", "")), args.get("variables") or {}),
    },
    "http_get_safe": {
        "description": "SSRF-protected HTTP GET returning status and bounded body.",
        "fn": lambda args: http_get_safe(
            str(args.get("url", "")),
            float(args.get("timeout", 5.0)),
            int(args.get("max_bytes", 65536)),
        ),
    },
}


def list_builtin_tools() -> list[dict[str, str]]:
    """Return metadata for built-in workflow runtime tools."""
    return [{"name": k, "description": v["description"]} for k, v in BUILTIN_TOOL_REGISTRY.items()]


def execute_tool(db: Session, tool_name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """Dispatch a built-in deterministic tool or a live 'mcp::<server>::<tool>' call."""
    args = arguments or {}
    if tool_name.startswith("mcp::"):
        parts = tool_name.split("::", 2)
        if len(parts) != 3 or not parts[1] or not parts[2]:
            raise ToolExecutionError(f"Malformed MCP tool identifier '{tool_name}'; expected 'mcp::<server>::<tool>'")
        server_ref, remote_tool = parts[1], parts[2]
        hub = McpHub(db)
        return hub.call_tool(server_ref, remote_tool, args)

    spec = BUILTIN_TOOL_REGISTRY.get(tool_name)
    if spec is None:
        raise ToolExecutionError(f"Unknown tool '{tool_name}'")
    return spec["fn"](args)
