"""Multi-provider BYOK LLM router with failover, USD budget cap, and defensive JSON repair."""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
from sqlalchemy import func
from sqlalchemy.orm import Session

from nexus.models import NodeExecution, WorkflowRun
from nexus.security.vault import get_provider_credential, get_setting, scrub_secrets


class ProviderError(RuntimeError):
    """Raised when an upstream LLM provider call fails."""


class BudgetExceededError(RuntimeError):
    """Raised when a workflow run or call exceeds its configured USD budget cap."""


# Pricing in USD per 1,000,000 tokens: (prompt_per_1m, completion_per_1m)
MODEL_PRICING_PER_1M: dict[str, tuple[float, float]] = {
    "local-sim/nexus-smart-1": (0.05, 0.15),
    "local-sim/nexus-fast-1": (0.02, 0.06),
    "local-sim/malformed-json-once": (0.05, 0.15),
    "local-sim/expensive-test": (5000.0, 10000.0),
    "local-sim/always-fail": (0.05, 0.15),
    "openai/gpt-4o": (2.50, 10.00),
    "openai/gpt-4o-mini": (0.15, 0.60),
    "openai/o3-mini": (1.10, 4.40),
    "anthropic/claude-3-5-sonnet-latest": (3.00, 15.00),
    "anthropic/claude-3-5-haiku-latest": (0.80, 4.00),
    "gemini/gemini-2.0-flash": (0.10, 0.40),
    "gemini/gemini-2.5-pro": (1.25, 10.00),
    "deepseek/deepseek-chat": (0.27, 1.10),
    "deepseek/deepseek-reasoner": (0.55, 2.19),
    "openrouter/openai/gpt-4o-mini": (0.15, 0.60),
    "ollama/llama3.2": (0.0, 0.0),
    "ollama/qwen2.5": (0.0, 0.0),
}


@dataclass
class LLMResponse:
    content: str
    model: str
    provider: str
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float
    latency_ms: float
    parsed_json: Any | None = None
    attempts: list[dict[str, Any]] = field(default_factory=list)
    repaired_json: bool = False


def estimate_tokens(text: str) -> int:
    """Fast deterministic token approximation (~4 chars per token)."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def parse_model_id(model_id: str) -> tuple[str, str]:
    """Split 'provider/model' into (provider, model_name)."""
    if "/" in model_id:
        provider, rest = model_id.split("/", 1)
        return provider.strip().lower(), rest.strip()
    lowered = model_id.lower()
    if lowered.startswith(("gpt-", "o1", "o3")):
        return "openai", model_id
    if lowered.startswith("claude"):
        return "anthropic", model_id
    if lowered.startswith("gemini"):
        return "gemini", model_id
    if lowered.startswith("deepseek"):
        return "deepseek", model_id
    return "local-sim", model_id


def calculate_cost_usd(model_id: str, prompt_tokens: int, completion_tokens: int) -> float:
    """Compute exact USD cost for a model call from the pricing table."""
    provider, model_name = parse_model_id(model_id)
    canonical = f"{provider}/{model_name}"
    if canonical in MODEL_PRICING_PER_1M:
        p_rate, c_rate = MODEL_PRICING_PER_1M[canonical]
    elif provider == "ollama":
        p_rate, c_rate = (0.0, 0.0)
    elif provider == "local-sim":
        p_rate, c_rate = (0.05, 0.15)
    else:
        p_rate, c_rate = (1.00, 3.00)
    cost = (prompt_tokens * p_rate + completion_tokens * c_rate) / 1_000_000.0
    return round(cost, 8)


def _strip_json_comments(raw: str) -> str:
    """Strip // and /* */ comments outside JSON string literals."""
    out: list[str] = []
    i = 0
    n = len(raw)
    in_string = False
    escaped = False

    while i < n:
        ch = raw[i]
        if in_string:
            out.append(ch)
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
            i += 1
            continue

        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
        elif ch == "/" and i + 1 < n and raw[i + 1] == "/":
            i += 2
            while i < n and raw[i] not in ("\n", "\r"):
                i += 1
        elif ch == "/" and i + 1 < n and raw[i + 1] == "*":
            i += 2
            while i + 1 < n and not (raw[i] == "*" and raw[i + 1] == "/"):
                i += 1
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _remove_trailing_commas(raw: str) -> str:
    """Remove trailing commas before closing braces or brackets."""
    return re.sub(r",(\s*[}\]])", r"\1", raw)


def extract_json_object(raw_text: str) -> Any:
    """Defensively extract and parse JSON from markdown fences, noisy wrappers, comments, or trailing commas."""
    text = raw_text.strip()
    if not text:
        raise ValueError("Empty response cannot be parsed as JSON")

    # 1. Strip markdown fenced blocks if present
    fence_match = re.search(r"```(?:json|JSON)?\s*\n?(.*?)```", text, flags=re.DOTALL)
    candidates: list[str] = []
    if fence_match:
        candidates.append(fence_match.group(1).strip())
    candidates.append(text)

    # 2. Also find first balanced {...} or [...] slice
    for opener, closer in (("{", "}"), ("[", "]")):
        start = text.find(opener)
        if start != -1:
            depth = 0
            in_str = False
            esc = False
            for idx in range(start, len(text)):
                c = text[idx]
                if in_str:
                    if esc:
                        esc = False
                    elif c == "\\":
                        esc = True
                    elif c == '"':
                        in_str = False
                else:
                    if c == '"':
                        in_str = True
                    elif c == opener:
                        depth += 1
                    elif c == closer:
                        depth -= 1
                        if depth == 0:
                            candidates.append(text[start : idx + 1])
                            break

    last_err: Exception | None = None
    for candidate in candidates:
        for cleaned in (
            candidate,
            _remove_trailing_commas(_strip_json_comments(candidate)),
        ):
            try:
                return json.loads(cleaned)
            except json.JSONDecodeError as exc:
                last_err = exc
    raise ValueError(f"Failed to parse JSON payload: {last_err}")


def validate_simple_schema(data: Any, schema: dict[str, Any] | None) -> list[str]:
    """Validate parsed JSON data against a practical subset of JSON Schema."""
    if not schema:
        return []
    errors: list[str] = []
    expected_type = schema.get("type")
    type_map = {
        "object": dict,
        "array": list,
        "string": str,
        "number": (int, float),
        "integer": int,
        "boolean": bool,
    }
    if expected_type in type_map:
        expected_cls = type_map[expected_type]
        if expected_type == "integer" and isinstance(data, bool):
            errors.append("Expected integer, got boolean")
        elif expected_type == "number" and isinstance(data, bool):
            errors.append("Expected number, got boolean")
        elif not isinstance(data, expected_cls):
            errors.append(f"Expected type '{expected_type}', got '{type(data).__name__}'")
            return errors

    if "enum" in schema and data not in schema["enum"]:
        errors.append(f"Value {data!r} not in allowed enum {schema['enum']}")

    if isinstance(data, (int, float)) and not isinstance(data, bool):
        if "minimum" in schema and data < schema["minimum"]:
            errors.append(f"Value {data} < minimum {schema['minimum']}")
        if "maximum" in schema and data > schema["maximum"]:
            errors.append(f"Value {data} > maximum {schema['maximum']}")

    if isinstance(data, list):
        if "minItems" in schema and len(data) < schema["minItems"]:
            errors.append(f"Array length {len(data)} < minItems {schema['minItems']}")
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for idx, item in enumerate(data):
                for err in validate_simple_schema(item, item_schema):
                    errors.append(f"[{idx}]: {err}")

    if isinstance(data, dict):
        for req in schema.get("required", []):
            if req not in data:
                errors.append(f"Missing required key '{req}'")
        props = schema.get("properties", {})
        if isinstance(props, dict):
            for key, sub_schema in props.items():
                if key in data and isinstance(sub_schema, dict):
                    for err in validate_simple_schema(data[key], sub_schema):
                        errors.append(f".{key}: {err}")
    return errors


def _synthesize_schema_value(key: str, prop_schema: dict[str, Any], prompt_text: str) -> Any:
    """Synthesize a deterministic realistic JSON value matching a property schema."""
    lowered_key = key.lower()
    lowered_prompt = prompt_text.lower()
    if "enum" in prop_schema and prop_schema["enum"]:
        for option in prop_schema["enum"]:
            if str(option).lower() in lowered_prompt:
                return option
        return prop_schema["enum"][0]

    ptype = prop_schema.get("type", "string")
    if ptype == "boolean":
        return not any(w in lowered_prompt for w in ("reject", "unsafe", "critical", "block", "fail"))
    if ptype in ("integer", "number"):
        if "risk" in lowered_key or "score" in lowered_key:
            if any(w in lowered_prompt for w in ("critical", "injection", "secret", "vulnerability", "eval(")):
                val = 85
            elif any(w in lowered_prompt for w in ("warning", "medium", "retry")):
                val = 45
            else:
                val = 15
            if "minimum" in prop_schema:
                val = max(val, prop_schema["minimum"])
            if "maximum" in prop_schema:
                val = min(val, prop_schema["maximum"])
            return int(val) if ptype == "integer" else float(val)
        if "confidence" in lowered_key:
            return 0.92 if ptype == "number" else 92
        return 1 if ptype == "integer" else 1.0
    if ptype == "array":
        min_items = int(prop_schema.get("minItems", 2))
        item_schema = prop_schema.get("items", {"type": "string"})
        count = max(2, min_items)
        if item_schema.get("type") == "string":
            topic_snippet = _extract_topic_phrase(prompt_text)
            base_items = [
                f"Primary analysis finding for {topic_snippet}",
                f"Operational verification checkpoint for {topic_snippet}",
                f"Risk mitigation recommendation for {topic_snippet}",
            ]
            return base_items[:count]
        return [_synthesize_schema_value(f"{key}_{i}", item_schema, prompt_text) for i in range(count)]
    if ptype == "object":
        sub = {}
        for sk, sv in prop_schema.get("properties", {}).items():
            sub[sk] = _synthesize_schema_value(sk, sv, prompt_text)
        return sub

    # String synthesis
    topic = _extract_topic_phrase(prompt_text)
    if "severity" in lowered_key:
        if any(w in lowered_prompt for w in ("p0", "outage", "critical", "database down", "500")):
            return "critical"
        if any(w in lowered_prompt for w in ("degraded", "latency", "high", "warning")):
            return "high"
        return "low"
    if "verdict" in lowered_key or "decision" in lowered_key or "status" in lowered_key:
        if any(w in lowered_prompt for w in ("critical", "vulnerability", "secret", "unsafe")):
            return "review_required"
        return "approved"
    if "title" in lowered_key:
        return f"Technical Report: {topic}"
    if "summary" in lowered_key:
        return f"Deterministic analysis completed for {topic} with grounded evidence and actionable steps."
    return f"Structured synthesis for {key} regarding {topic}"


def _extract_topic_phrase(prompt_text: str) -> str:
    """Extract a concise topic phrase from prompt context for deterministic local-sim grounding."""
    for pattern in (
        r"(?i)(?:topic|subject|incident|pr|pull request|query|task)\s*[:=]\s*([^\n]{3,90})",
        r"(?i)(?:analyze|research|summarize|triage|review)\s+([^\n.]{3,80})",
    ):
        m = re.search(pattern, prompt_text)
        if m:
            return m.group(1).strip().strip("\"'")
    lines = [ln.strip() for ln in prompt_text.splitlines() if ln.strip()]
    if lines:
        return lines[-1][:72]
    return "agent workflow payload"


class LLMRouter:
    """Multi-provider BYOK LLM router with failover, USD budget caps, and JSON repair."""

    def __init__(self, db: Session) -> None:
        self.db = db

    def get_default_model(self) -> str:
        saved = get_setting(self.db, "router_default_model")
        return str(saved) if saved else "local-sim/nexus-smart-1"

    def get_failover_chain(self) -> list[str]:
        saved = get_setting(self.db, "router_failover_chain")
        if isinstance(saved, list) and saved:
            return [str(m) for m in saved]
        return ["local-sim/nexus-smart-1"]

    def get_global_budget_usd(self) -> float:
        saved = get_setting(self.db, "router_global_budget_usd")
        try:
            return float(saved) if saved is not None else 10.0
        except (TypeError, ValueError):
            return 10.0

    def _call_local_sim(
        self,
        model_name: str,
        messages: list[dict[str, str]],
        *,
        response_format: str | None = None,
        json_schema: dict[str, Any] | None = None,
        available_tools: list[dict[str, Any]] | None = None,
        repair_attempt: int = 0,
    ) -> tuple[str, int, int]:
        if model_name == "always-fail":
            raise ProviderError("Simulated upstream outage for local-sim/always-fail")

        prompt_joined = "\n".join(m.get("content", "") for m in messages)
        last_user = ""
        for m in reversed(messages):
            if m.get("role") == "user":
                last_user = m.get("content", "")
                break

        prompt_tokens = estimate_tokens(prompt_joined)

        # Deterministic malformed-JSON test driver: first call emits noisy/broken JSON,
        # repair pass returns strictly valid JSON.
        if model_name == "malformed-json-once":
            if repair_attempt == 0:
                if "STRICT_BROKEN_FIRST" in prompt_joined:
                    text = "Here is the output: {broken_json: not valid"
                else:
                    text = '```json\n{\n  // inline comment\n  "status": "ok",\n  "score": 95,\n}\n```'
            else:
                text = json.dumps({"status": "repaired", "score": 100})
            return text, prompt_tokens, estimate_tokens(text)

        # ReAct tool-calling simulator when tools are provided
        if available_tools:
            has_observation = any("OBSERVATION:" in m.get("content", "") for m in messages)
            tool_names = [t["name"] for t in available_tools]
            if not has_observation:
                # Choose an appropriate tool deterministically from user prompt
                math_match = re.search(r"([0-9]+(?:\.[0-9]+)?\s*[+\-*/]\s*[0-9]+(?:\.[0-9]+)?(?:\s*[+\-*/]\s*[0-9]+(?:\.[0-9]+)?)*)", last_user)
                if "math_eval_safe" in tool_names and math_match:
                    payload = {
                        "thought": "I should evaluate the arithmetic expression using math_eval_safe.",
                        "action": "math_eval_safe",
                        "arguments": {"expression": math_match.group(1).strip()},
                    }
                    text = json.dumps(payload)
                    return text, prompt_tokens, estimate_tokens(text)

                if "text_transform" in tool_names and any(k in last_user.lower() for k in ("uppercase", "slugify", "word_count", "sha256", "transform")):
                    op = "upper"
                    for candidate in ("word_count", "slugify", "sha256", "lower", "upper"):
                        if candidate in last_user.lower():
                            op = candidate
                            break
                    payload = {
                        "thought": f"Applying text_transform ({op}) on target text.",
                        "action": "text_transform",
                        "arguments": {"text": last_user, "operation": op},
                    }
                    text = json.dumps(payload)
                    return text, prompt_tokens, estimate_tokens(text)

                # Default to invoking the first available tool when prompted to use tools
                if tool_names and any(k in last_user.lower() for k in ("tool", "calculate", "compute", "extract", "inspect", "lookup", "call")):
                    first = tool_names[0]
                    default_args: dict[str, Any] = {}
                    if first == "math_eval_safe":
                        default_args = {"expression": "21 * 2"}
                    elif first == "text_transform":
                        default_args = {"text": last_user, "operation": "word_count"}
                    else:
                        default_args = {"input": last_user}
                    payload = {
                        "thought": f"Invoking tool '{first}' to gather grounded data.",
                        "action": first,
                        "arguments": default_args,
                    }
                    text = json.dumps(payload)
                    return text, prompt_tokens, estimate_tokens(text)

            # Observation already present: synthesize final grounded response
            obs_lines = [
                m.get("content", "") for m in messages if "OBSERVATION:" in m.get("content", "")
            ]
            latest_obs = obs_lines[-1] if obs_lines else ""
            payload = {
                "thought": "Tool execution succeeded; ready to provide final answer.",
                "final_answer": f"Completed task using verified tool observation. {latest_obs}".strip(),
            }
            text = json.dumps(payload)
            return text, prompt_tokens, estimate_tokens(text)

        # Structured JSON mode
        if response_format == "json" or json_schema:
            if json_schema and isinstance(json_schema.get("properties"), dict):
                obj = {
                    k: _synthesize_schema_value(k, v, last_user or prompt_joined)
                    for k, v in json_schema["properties"].items()
                }
            else:
                topic = _extract_topic_phrase(last_user or prompt_joined)
                risk = 82 if any(w in prompt_joined.lower() for w in ("critical", "injection", "secret", "vulnerability", "p0", "outage")) else 18
                obj = {
                    "topic": topic,
                    "summary": f"Deterministic synthesis for {topic}.",
                    "risk_score": risk,
                    "severity": "critical" if risk >= 70 else "low",
                    "findings": [
                        f"Analyzed context for {topic}",
                        "Verified policy and operational invariants",
                    ],
                    "recommendation": "Escalate for human approval" if risk >= 70 else "Proceed with standard execution",
                    "confidence": 0.93,
                }
            text = json.dumps(obj, indent=2)
            return text, prompt_tokens, estimate_tokens(text)

        # Standard markdown / text response
        topic = _extract_topic_phrase(last_user or prompt_joined)
        if "markdown" in prompt_joined.lower() or "dossier" in prompt_joined.lower() or "report" in prompt_joined.lower():
            text = (
                f"# Dossier: {topic}\n\n"
                f"## Executive Summary\n"
                f"Comprehensive multi-stage analysis completed for **{topic}**.\n\n"
                f"## Key Findings\n"
                f"- Architecture and reliability invariants verified against retrieved memory.\n"
                f"- Deterministic latency, cost, and safety boundaries confirmed.\n"
                f"- Recommended rollout follows staged validation with observability enabled.\n"
            )
        else:
            text = f"Analysis complete for {topic}. All constraints verified with high confidence."
        return text, prompt_tokens, estimate_tokens(text)

    def _call_openai_compatible(
        self,
        *,
        base_url: str,
        api_key: str,
        model_name: str,
        messages: list[dict[str, str]],
        temperature: float,
        max_tokens: int,
        response_format: str | None,
        extra_headers: dict[str, str] | None = None,
        timeout_sec: float = 30.0,
    ) -> tuple[str, int, int]:
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        if extra_headers:
            headers.update(extra_headers)
        body: dict[str, Any] = {
            "model": model_name,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if response_format == "json":
            body["response_format"] = {"type": "json_object"}
        with httpx.Client(timeout=timeout_sec) as client:
            resp = client.post(f"{base_url.rstrip('/')}/chat/completions", headers=headers, json=body)
            if resp.status_code >= 400:
                raise ProviderError(f"HTTP {resp.status_code}: {scrub_secrets(resp.text[:300], [api_key])}")
            data = resp.json()
        choice = data["choices"][0]["message"]["content"] or ""
        usage = data.get("usage", {})
        return (
            choice,
            int(usage.get("prompt_tokens", estimate_tokens(str(messages)))),
            int(usage.get("completion_tokens", estimate_tokens(choice))),
        )

    def _call_anthropic(
        self,
        *,
        api_key: str,
        model_name: str,
        messages: list[dict[str, str]],
        temperature: float,
        max_tokens: int,
        timeout_sec: float = 30.0,
    ) -> tuple[str, int, int]:
        system_parts = [m["content"] for m in messages if m.get("role") == "system"]
        chat_msgs = [
            {"role": "assistant" if m.get("role") == "assistant" else "user", "content": m.get("content", "")}
            for m in messages
            if m.get("role") != "system"
        ]
        body: dict[str, Any] = {
            "model": model_name,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "messages": chat_msgs or [{"role": "user", "content": "Respond."}],
        }
        if system_parts:
            body["system"] = "\n\n".join(system_parts)
        headers = {
            "x-api-key": api_key,
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
        }
        with httpx.Client(timeout=timeout_sec) as client:
            resp = client.post("https://api.anthropic.com/v1/messages", headers=headers, json=body)
            if resp.status_code >= 400:
                raise ProviderError(f"Anthropic HTTP {resp.status_code}: {scrub_secrets(resp.text[:300], [api_key])}")
            data = resp.json()
        blocks = data.get("content", [])
        text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
        usage = data.get("usage", {})
        return (
            text,
            int(usage.get("input_tokens", estimate_tokens(str(messages)))),
            int(usage.get("output_tokens", estimate_tokens(text))),
        )

    def _call_gemini(
        self,
        *,
        api_key: str,
        model_name: str,
        messages: list[dict[str, str]],
        temperature: float,
        max_tokens: int,
        response_format: str | None,
        timeout_sec: float = 30.0,
    ) -> tuple[str, int, int]:
        contents = []
        system_parts = []
        for m in messages:
            if m.get("role") == "system":
                system_parts.append(m.get("content", ""))
            else:
                role = "model" if m.get("role") == "assistant" else "user"
                contents.append({"role": role, "parts": [{"text": m.get("content", "")}]})
        gen_cfg: dict[str, Any] = {"temperature": temperature, "maxOutputTokens": max_tokens}
        if response_format == "json":
            gen_cfg["responseMimeType"] = "application/json"
        body: dict[str, Any] = {"contents": contents, "generationConfig": gen_cfg}
        if system_parts:
            body["systemInstruction"] = {"parts": [{"text": "\n".join(system_parts)}]}
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
        with httpx.Client(timeout=timeout_sec) as client:
            resp = client.post(url, params={"key": api_key}, json=body)
            if resp.status_code >= 400:
                raise ProviderError(f"Gemini HTTP {resp.status_code}: {scrub_secrets(resp.text[:300], [api_key])}")
            data = resp.json()
        cands = data.get("candidates", [])
        parts = cands[0].get("content", {}).get("parts", []) if cands else []
        text = "".join(p.get("text", "") for p in parts)
        meta = data.get("usageMetadata", {})
        return (
            text,
            int(meta.get("promptTokenCount", estimate_tokens(str(messages)))),
            int(meta.get("candidatesTokenCount", estimate_tokens(text))),
        )

    def _call_ollama(
        self,
        *,
        base_url: str,
        model_name: str,
        messages: list[dict[str, str]],
        temperature: float,
        response_format: str | None,
        timeout_sec: float = 45.0,
    ) -> tuple[str, int, int]:
        body: dict[str, Any] = {
            "model": model_name,
            "messages": messages,
            "stream": False,
            "options": {"temperature": temperature},
        }
        if response_format == "json":
            body["format"] = "json"
        with httpx.Client(timeout=timeout_sec) as client:
            resp = client.post(f"{base_url.rstrip('/')}/api/chat", json=body)
            if resp.status_code >= 400:
                raise ProviderError(f"Ollama HTTP {resp.status_code}: {resp.text[:300]}")
            data = resp.json()
        text = data.get("message", {}).get("content", "")
        return (
            text,
            int(data.get("prompt_eval_count", estimate_tokens(str(messages)))),
            int(data.get("eval_count", estimate_tokens(text))),
        )

    def _invoke_single(
        self,
        model_id: str,
        messages: list[dict[str, str]],
        *,
        temperature: float,
        max_tokens: int,
        response_format: str | None,
        json_schema: dict[str, Any] | None,
        available_tools: list[dict[str, Any]] | None,
        repair_attempt: int = 0,
    ) -> tuple[str, int, int, str]:
        provider, model_name = parse_model_id(model_id)
        if provider == "local-sim":
            text, pt, ct = self._call_local_sim(
                model_name,
                messages,
                response_format=response_format,
                json_schema=json_schema,
                available_tools=available_tools,
                repair_attempt=repair_attempt,
            )
            return text, pt, ct, provider

        cred, _source = get_provider_credential(self.db, provider)
        if provider == "ollama":
            base_url = cred or "http://127.0.0.1:11434"
            text, pt, ct = self._call_ollama(
                base_url=base_url,
                model_name=model_name,
                messages=messages,
                temperature=temperature,
                response_format=response_format,
            )
            return text, pt, ct, provider

        if not cred:
            raise ProviderError(f"No API key configured for provider '{provider}' (checked env and vault)")

        if provider == "openai":
            text, pt, ct = self._call_openai_compatible(
                base_url="https://api.openai.com/v1",
                api_key=cred,
                model_name=model_name,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                response_format=response_format,
            )
            return text, pt, ct, provider
        if provider == "deepseek":
            text, pt, ct = self._call_openai_compatible(
                base_url="https://api.deepseek.com/v1",
                api_key=cred,
                model_name=model_name,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                response_format=response_format,
            )
            return text, pt, ct, provider
        if provider == "openrouter":
            text, pt, ct = self._call_openai_compatible(
                base_url="https://openrouter.ai/api/v1",
                api_key=cred,
                model_name=model_name,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                response_format=response_format,
                extra_headers={"HTTP-Referer": "https://github.com/xity4uu-a11y/nexus-agent-os", "X-Title": "Nexus Agent OS"},
            )
            return text, pt, ct, provider
        if provider == "anthropic":
            text, pt, ct = self._call_anthropic(
                api_key=cred,
                model_name=model_name,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
            )
            return text, pt, ct, provider
        if provider == "gemini":
            text, pt, ct = self._call_gemini(
                api_key=cred,
                model_name=model_name,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                response_format=response_format,
            )
            return text, pt, ct, provider

        raise ProviderError(f"Unsupported LLM provider: '{provider}'")

    def complete(
        self,
        *,
        messages: list[dict[str, str]],
        model: str | None = None,
        fallback_models: list[str] | None = None,
        temperature: float = 0.2,
        max_tokens: int = 1024,
        response_format: str | None = None,
        json_schema: dict[str, Any] | None = None,
        available_tools: list[dict[str, Any]] | None = None,
        budget_usd: float | None = None,
        spent_usd: float = 0.0,
    ) -> LLMResponse:
        """Execute an LLM completion with failover chain, USD budget cap, and 1-shot JSON repair."""
        primary = model or self.get_default_model()
        chain: list[str] = [primary]
        extras = fallback_models if fallback_models is not None else self.get_failover_chain()
        for candidate in extras:
            if candidate and candidate not in chain:
                chain.append(candidate)

        effective_budget = budget_usd if budget_usd is not None else self.get_global_budget_usd()
        if effective_budget is not None and spent_usd >= effective_budget > 0:
            raise BudgetExceededError(
                f"Run budget cap exceeded before call: spent=${spent_usd:.6f} >= limit=${effective_budget:.6f}"
            )

        attempts: list[dict[str, Any]] = []
        last_error: Exception | None = None

        for candidate_model in chain:
            est_prompt = estimate_tokens("\n".join(m.get("content", "") for m in messages))
            est_min_cost = calculate_cost_usd(candidate_model, est_prompt, 32)
            if effective_budget is not None and effective_budget > 0 and (spent_usd + est_min_cost) > effective_budget:
                raise BudgetExceededError(
                    f"Estimated cost (${est_min_cost:.6f}) for '{candidate_model}' would exceed remaining budget "
                    f"(spent=${spent_usd:.6f}, cap=${effective_budget:.6f})"
                )

            t0 = time.perf_counter()
            try:
                content, pt, ct, provider = self._invoke_single(
                    candidate_model,
                    messages,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    response_format=response_format,
                    json_schema=json_schema,
                    available_tools=available_tools,
                    repair_attempt=0,
                )
                cost = calculate_cost_usd(candidate_model, pt, ct)
                repaired = False
                parsed_json = None

                if response_format == "json" or json_schema is not None:
                    parse_error: str | None = None
                    try:
                        parsed_json = extract_json_object(content)
                        schema_errs = validate_simple_schema(parsed_json, json_schema)
                        if schema_errs:
                            parse_error = "; ".join(schema_errs)
                    except ValueError as exc:
                        parse_error = str(exc)

                    if parse_error is not None:
                        # 1-shot schema-repair retry
                        repair_messages = list(messages) + [
                            {"role": "assistant", "content": content},
                            {
                                "role": "user",
                                "content": (
                                    f"Your previous output failed JSON/schema validation ({parse_error}). "
                                    f"Return ONLY valid JSON matching schema: {json.dumps(json_schema or {})}"
                                ),
                            },
                        ]
                        r_content, r_pt, r_ct, _ = self._invoke_single(
                            candidate_model,
                            repair_messages,
                            temperature=0.0,
                            max_tokens=max_tokens,
                            response_format="json",
                            json_schema=json_schema,
                            available_tools=None,
                            repair_attempt=1,
                        )
                        pt += r_pt
                        ct += r_ct
                        cost = calculate_cost_usd(candidate_model, pt, ct)
                        content = r_content
                        parsed_json = extract_json_object(r_content)
                        schema_errs = validate_simple_schema(parsed_json, json_schema)
                        if schema_errs:
                            raise ProviderError(f"JSON schema repair failed: {'; '.join(schema_errs)}")
                        repaired = True

                if effective_budget is not None and effective_budget > 0 and (spent_usd + cost) > effective_budget:
                    raise BudgetExceededError(
                        f"Actual call cost (${cost:.6f}) pushed spend (${spent_usd + cost:.6f}) over budget (${effective_budget:.6f})"
                    )

                latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)
                attempts.append(
                    {
                        "model": candidate_model,
                        "status": "ok",
                        "latency_ms": latency_ms,
                        "cost_usd": cost,
                    }
                )
                return LLMResponse(
                    content=content,
                    model=candidate_model,
                    provider=provider,
                    prompt_tokens=pt,
                    completion_tokens=ct,
                    cost_usd=cost,
                    latency_ms=latency_ms,
                    parsed_json=parsed_json,
                    attempts=attempts,
                    repaired_json=repaired,
                )
            except BudgetExceededError:
                raise
            except Exception as exc:
                latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)
                safe_err = scrub_secrets(str(exc))
                attempts.append(
                    {
                        "model": candidate_model,
                        "status": "error",
                        "latency_ms": latency_ms,
                        "error": safe_err,
                    }
                )
                last_error = exc

        raise ProviderError(f"All models in failover chain failed ({chain}): {scrub_secrets(str(last_error))}")


def get_router_cost_report(db: Session) -> dict[str, Any]:
    """Aggregate token usage, USD cost, and run telemetry across SQLite records."""
    totals = (
        db.query(
            func.count(WorkflowRun.id),
            func.coalesce(func.sum(WorkflowRun.total_prompt_tokens), 0),
            func.coalesce(func.sum(WorkflowRun.total_completion_tokens), 0),
            func.coalesce(func.sum(WorkflowRun.total_cost_usd), 0.0),
        )
        .one()
    )
    node_totals = (
        db.query(
            NodeExecution.node_type,
            func.count(NodeExecution.id),
            func.coalesce(func.sum(NodeExecution.cost_usd), 0.0),
            func.coalesce(func.sum(NodeExecution.prompt_tokens), 0),
            func.coalesce(func.sum(NodeExecution.completion_tokens), 0),
        )
        .group_by(NodeExecution.node_type)
        .all()
    )
    by_node_type = {
        row[0]: {
            "executions": int(row[1]),
            "cost_usd": round(float(row[2]), 8),
            "prompt_tokens": int(row[3]),
            "completion_tokens": int(row[4]),
        }
        for row in node_totals
    }
    router = LLMRouter(db)
    return {
        "default_model": router.get_default_model(),
        "failover_chain": router.get_failover_chain(),
        "global_budget_usd": router.get_global_budget_usd(),
        "total_runs": int(totals[0]),
        "total_prompt_tokens": int(totals[1]),
        "total_completion_tokens": int(totals[2]),
        "total_tokens": int(totals[1]) + int(totals[2]),
        "total_cost_usd": round(float(totals[3]), 8),
        "by_node_type": by_node_type,
        "pricing_catalog": {
            model: {"prompt_per_1m_usd": p, "completion_per_1m_usd": c}
            for model, (p, c) in MODEL_PRICING_PER_1M.items()
        },
    }
