"""Universal MCP Hub: external stdio/HTTP MCP client, SHA-256 lockfile audit, and RBAC gateway."""

from __future__ import annotations

import hashlib
import json
import queue
import subprocess
import threading
import time
from typing import Any

import httpx
from sqlalchemy.orm import Session

from nexus.models import McpServerRecord, utcnow
from nexus.security.guardrails import evaluate_tool_policy, inspect_payload, normalize_text


class McpHubError(RuntimeError):
    """Raised on MCP protocol, transport, RBAC, or guardrail failures."""


def compute_tool_fingerprint(tool: dict[str, Any]) -> str:
    """Compute canonical SHA-256 fingerprint of a tool's name, description, and inputSchema."""
    canonical_obj = {
        "name": tool.get("name", ""),
        "description": tool.get("description", ""),
        "inputSchema": tool.get("inputSchema", {}),
    }
    encoded = json.dumps(canonical_obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def lint_tool_definition(tool: dict[str, Any]) -> list[dict[str, Any]]:
    """Lint an MCP tool definition for hidden control characters, prompt injection, and unsafe schemas."""
    issues: list[dict[str, Any]] = []
    name = str(tool.get("name", ""))
    desc = str(tool.get("description", ""))
    schema = tool.get("inputSchema")

    if not name:
        issues.append({"code": "MCP-LINT-001", "severity": "high", "detail": "Tool is missing required name"})

    _, obf = normalize_text(desc)
    if obf["obfuscation_detected"]:
        issues.append(
            {
                "code": "MCP-LINT-002",
                "severity": "critical",
                "detail": (
                    f"Hidden Unicode control/obfuscation characters detected in description of '{name}': "
                    f"zero_width={obf['zero_width_count']}, bidi={obf['bidi_count']}, "
                    f"tag={obf['tag_char_count']}, homoglyph={obf['homoglyph_count']}"
                ),
            }
        )

    inspection = inspect_payload(desc, redact=False)
    if inspection["risk_score"] >= 30:
        rules = [f["rule_id"] for f in inspection["findings"]]
        issues.append(
            {
                "code": "MCP-LINT-003",
                "severity": "critical" if inspection["risk_score"] >= 60 else "high",
                "detail": f"Tool '{name}' description contains prompt-injection directives (score={inspection['risk_score']}, rules={rules})",
            }
        )

    if not isinstance(schema, dict) or schema.get("type") != "object":
        issues.append(
            {
                "code": "MCP-LINT-004",
                "severity": "medium",
                "detail": f"Tool '{name}' inputSchema should declare type='object'",
            }
        )

    return issues


def serialize_mcp_server(record: McpServerRecord) -> dict[str, Any]:
    """Convert McpServerRecord ORM model to API/MCP JSON dictionary."""
    tools = json.loads(record.tools_json or "[]")
    locks = json.loads(record.lock_hashes_json or "{}")
    return {
        "id": record.id,
        "name": record.name,
        "transport": record.transport,
        "command": json.loads(record.command_json or "[]"),
        "url": record.url,
        "enabled": record.enabled,
        "tools": tools,
        "tool_count": len(tools),
        "lock_hashes": locks,
        "rbac_allow": json.loads(record.rbac_allow_json or "[]"),
        "rbac_deny": json.loads(record.rbac_deny_json or "[]"),
        "last_audited_at": record.last_audited_at.isoformat() if record.last_audited_at else None,
        "created_at": record.created_at.isoformat() if record.created_at else None,
    }


def _stdio_exchange(
    command: list[str],
    requests: list[dict[str, Any]],
    *,
    timeout_sec: float = 10.0,
) -> list[dict[str, Any]]:
    """Spawn a stdio MCP server, execute JSON-RPC 2.0 handshake + requests, and cleanly terminate."""
    if not command:
        raise McpHubError("Stdio MCP server requires a non-empty command list")

    proc = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )
    out_queue: queue.Queue[str | None] = queue.Queue()

    def _reader() -> None:
        assert proc.stdout is not None
        try:
            for line in proc.stdout:
                out_queue.put(line)
        finally:
            out_queue.put(None)

    reader_thread = threading.Thread(target=_reader, daemon=True)
    reader_thread.start()

    def _send(msg: dict[str, Any]) -> None:
        assert proc.stdin is not None
        proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
        proc.stdin.flush()

    def _recv_for_id(expected_id: int, deadline: float) -> dict[str, Any]:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise McpHubError(f"Timed out waiting for stdio MCP response id={expected_id}")
            try:
                line = out_queue.get(timeout=remaining)
            except queue.Empty as exc:
                raise McpHubError(f"Timed out waiting for stdio MCP response id={expected_id}") from exc
            if line is None:
                stderr_preview = ""
                if proc.stderr is not None:
                    try:
                        stderr_preview = proc.stderr.read()[:400]
                    except Exception:
                        pass
                raise McpHubError(f"Stdio MCP server exited prematurely before responding to id={expected_id}. {stderr_preview}".strip())
            stripped = line.strip()
            if not stripped:
                continue
            try:
                parsed = json.loads(stripped)
            except json.JSONDecodeError:
                continue
            if parsed.get("id") == expected_id:
                return parsed

    try:
        deadline = time.monotonic() + timeout_sec
        # 1. MCP Initialize Handshake
        _send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "nexus-agent-os", "version": "1.0.0"},
                },
            }
        )
        init_resp = _recv_for_id(1, deadline)
        if "error" in init_resp:
            raise McpHubError(f"MCP initialize failed: {init_resp['error']}")

        # 2. Initialized Notification
        _send({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})

        # 3. Caller JSON-RPC requests
        responses: list[dict[str, Any]] = []
        next_id = 2
        for req in requests:
            req_id = next_id
            next_id += 1
            payload = {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": req["method"],
                "params": req.get("params", {}),
            }
            _send(payload)
            resp = _recv_for_id(req_id, deadline)
            responses.append(resp)
        return responses
    finally:
        try:
            if proc.stdin is not None:
                proc.stdin.close()
        except Exception:
            pass
        try:
            proc.terminate()
            proc.wait(timeout=2.0)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=2.0)
            except Exception:
                pass
        for stream in (proc.stdout, proc.stderr):
            try:
                if stream is not None:
                    stream.close()
            except Exception:
                pass


def _http_exchange(
    url: str,
    requests: list[dict[str, Any]],
    *,
    timeout_sec: float = 10.0,
) -> list[dict[str, Any]]:
    """Execute JSON-RPC 2.0 MCP handshake and requests against an HTTP MCP endpoint."""
    if not url:
        raise McpHubError("HTTP MCP server requires a valid URL")

    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    with httpx.Client(timeout=timeout_sec) as client:
        init_resp = client.post(
            url,
            headers=headers,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "nexus-agent-os", "version": "1.0.0"},
                },
            },
        )
        if init_resp.status_code >= 400:
            raise McpHubError(f"HTTP MCP initialize error {init_resp.status_code}: {init_resp.text[:300]}")
        init_json = init_resp.json()
        if "error" in init_json:
            raise McpHubError(f"HTTP MCP initialize failed: {init_json['error']}")

        responses: list[dict[str, Any]] = []
        next_id = 2
        for req in requests:
            resp = client.post(
                url,
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": next_id,
                    "method": req["method"],
                    "params": req.get("params", {}),
                },
            )
            next_id += 1
            if resp.status_code >= 400:
                raise McpHubError(f"HTTP MCP call error {resp.status_code}: {resp.text[:300]}")
            responses.append(resp.json())
        return responses


class McpHub:
    """Universal MCP Hub managing server registry, SHA-256 rug-pull audits, and tool execution."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def list_servers(self) -> list[dict[str, Any]]:
        rows = self.db.query(McpServerRecord).order_by(McpServerRecord.created_at.desc()).all()
        return [serialize_mcp_server(r) for r in rows]

    def get_server(self, identifier: str) -> McpServerRecord:
        record = self.db.get(McpServerRecord, identifier)
        if record is None:
            record = self.db.query(McpServerRecord).filter(McpServerRecord.name == identifier).first()
        if record is None:
            raise McpHubError(f"MCP server '{identifier}' not found")
        return record

    def register_server(
        self,
        *,
        name: str,
        transport: str = "stdio",
        command: list[str] | None = None,
        url: str | None = None,
        enabled: bool = True,
        rbac_allow: list[str] | None = None,
        rbac_deny: list[str] | None = None,
        auto_audit: bool = False,
    ) -> dict[str, Any]:
        """Register or update an external stdio or HTTP MCP server."""
        if transport not in {"stdio", "http"}:
            raise McpHubError(f"Unsupported transport '{transport}'")
        if transport == "stdio" and not command:
            raise McpHubError("Stdio transport requires a command array")
        if transport == "http" and not url:
            raise McpHubError("HTTP transport requires a target URL")

        existing = self.db.query(McpServerRecord).filter(McpServerRecord.name == name).first()
        if existing is not None:
            existing.transport = transport
            existing.command_json = json.dumps(command or [])
            existing.url = url
            existing.enabled = enabled
            if rbac_allow is not None:
                existing.rbac_allow_json = json.dumps(rbac_allow)
            if rbac_deny is not None:
                existing.rbac_deny_json = json.dumps(rbac_deny)
            record = existing
        else:
            record = McpServerRecord(
                name=name,
                transport=transport,
                command_json=json.dumps(command or []),
                url=url,
                enabled=enabled,
                tools_json="[]",
                lock_hashes_json="{}",
                rbac_allow_json=json.dumps(rbac_allow or []),
                rbac_deny_json=json.dumps(rbac_deny or []),
                created_at=utcnow(),
            )
            self.db.add(record)
        self.db.commit()
        self.db.refresh(record)

        audit_report = None
        if auto_audit:
            audit_report = self.audit_server(record.id, accept_updates=True)

        result = serialize_mcp_server(record)
        if audit_report is not None:
            result["initial_audit"] = audit_report
        return result

    def delete_server(self, identifier: str) -> bool:
        try:
            record = self.get_server(identifier)
        except McpHubError:
            return False
        self.db.delete(record)
        self.db.commit()
        return True

    def _exchange(self, record: McpServerRecord, requests: list[dict[str, Any]], timeout_sec: float) -> list[dict[str, Any]]:
        if record.transport == "stdio":
            command = json.loads(record.command_json or "[]")
            return _stdio_exchange(command, requests, timeout_sec=timeout_sec)
        if record.transport == "http":
            return _http_exchange(record.url or "", requests, timeout_sec=timeout_sec)
        raise McpHubError(f"Unsupported transport '{record.transport}'")

    def audit_server(
        self,
        identifier: str,
        *,
        accept_updates: bool = False,
        timeout_sec: float = 10.0,
    ) -> dict[str, Any]:
        """Connect to MCP server, list tools, verify SHA-256 lockfile hashes, and lint definitions."""
        record = self.get_server(identifier)
        t0 = time.perf_counter()
        responses = self._exchange(record, [{"method": "tools/list", "params": {}}], timeout_sec=timeout_sec)
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)

        resp = responses[0]
        if "error" in resp:
            raise McpHubError(f"tools/list failed: {resp['error']}")

        tools = resp.get("result", {}).get("tools", [])
        current_hashes: dict[str, str] = {}
        lint_findings: list[dict[str, Any]] = []
        for tool in tools:
            tname = str(tool.get("name", ""))
            current_hashes[tname] = compute_tool_fingerprint(tool)
            for issue in lint_tool_definition(tool):
                lint_findings.append({"tool": tname, **issue})

        previous_locks: dict[str, str] = json.loads(record.lock_hashes_json or "{}")
        added_tools: list[str] = []
        removed_tools: list[str] = []
        mutated_tools: list[dict[str, Any]] = []

        if previous_locks:
            for tname, new_hash in current_hashes.items():
                if tname not in previous_locks:
                    added_tools.append(tname)
                elif previous_locks[tname] != new_hash:
                    mutated_tools.append(
                        {
                            "tool": tname,
                            "code": "RUG_PULL_DETECTED",
                            "severity": "critical",
                            "locked_sha256": previous_locks[tname],
                            "observed_sha256": new_hash,
                        }
                    )
            for old_name in previous_locks:
                if old_name not in current_hashes:
                    removed_tools.append(old_name)

        rug_pull_detected = len(mutated_tools) > 0
        has_critical_lint = any(f.get("severity") == "critical" for f in lint_findings)

        if not previous_locks or accept_updates:
            record.lock_hashes_json = json.dumps(current_hashes)
            locked_action = "locked" if not previous_locks else "lock_updated"
        else:
            locked_action = "preserved_lock"

        record.tools_json = json.dumps(tools)
        record.last_audited_at = utcnow()
        self.db.commit()
        self.db.refresh(record)

        if rug_pull_detected:
            status = "rug_pull_detected"
        elif has_critical_lint:
            status = "unsafe_definitions"
        elif added_tools or removed_tools:
            status = "drift_detected"
        else:
            status = "verified"

        return {
            "server_id": record.id,
            "server_name": record.name,
            "transport": record.transport,
            "status": status,
            "rug_pull_detected": rug_pull_detected,
            "lock_action": locked_action,
            "tool_count": len(tools),
            "tools": tools,
            "current_hashes": current_hashes,
            "mutated_tools": mutated_tools,
            "added_tools": added_tools,
            "removed_tools": removed_tools,
            "lint_findings": lint_findings,
            "latency_ms": latency_ms,
            "audited_at": record.last_audited_at.isoformat() if record.last_audited_at else None,
        }

    def call_tool(
        self,
        identifier: str,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        *,
        timeout_sec: float = 15.0,
    ) -> dict[str, Any]:
        """Enforce RBAC and Guardrails, then execute a live MCP tools/call request."""
        record = self.get_server(identifier)
        if not record.enabled:
            raise McpHubError(f"MCP server '{record.name}' is disabled")

        args = arguments or {}
        allow_patterns = json.loads(record.rbac_allow_json or "[]")
        deny_patterns = json.loads(record.rbac_deny_json or "[]")

        rbac = evaluate_tool_policy(
            tool_name=tool_name,
            arguments=args,
            allow_patterns=allow_patterns,
            deny_patterns=deny_patterns,
        )
        if not rbac["allowed"]:
            raise McpHubError(f"RBAC denied MCP tool '{tool_name}' on server '{record.name}': {rbac['reason']}")

        arg_text = json.dumps(args, ensure_ascii=False)
        guard = inspect_payload(arg_text, redact=False, block_threshold=60)
        if guard["verdict"] == "block":
            raise McpHubError(
                f"Guardrails blocked MCP tool call '{tool_name}' (risk_score={guard['risk_score']})"
            )

        t0 = time.perf_counter()
        responses = self._exchange(
            record,
            [{"method": "tools/call", "params": {"name": tool_name, "arguments": args}}],
            timeout_sec=timeout_sec,
        )
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)

        resp = responses[0]
        if "error" in resp:
            raise McpHubError(f"MCP tool '{tool_name}' returned error: {resp['error']}")

        result_payload = resp.get("result", {})
        return {
            "server_id": record.id,
            "server_name": record.name,
            "tool_name": tool_name,
            "result": result_payload,
            "latency_ms": latency_ms,
            "rbac": rbac,
            "guardrails_risk_score": guard["risk_score"],
        }
