"""Defensive runtime guardrails: obfuscation normalization, injection scoring, PII redaction, and RBAC."""

from __future__ import annotations

import base64
import fnmatch
import ipaddress
import re
import unicodedata
from typing import Any
from urllib.parse import urlparse

# Zero-width, invisible formatting, and bidirectional override characters
_ZERO_WIDTH_CHARS = {
    "\u200b",  # zero-width space
    "\u200c",  # zero-width non-joiner
    "\u200d",  # zero-width joiner
    "\u2060",  # word joiner
    "\ufeff",  # BOM / zero-width no-break space
    "\u00ad",  # soft hyphen
    "\u034f",  # combining grapheme joiner
}

_BIDI_CHARS = {
    "\u202a",
    "\u202b",
    "\u202c",
    "\u202d",
    "\u202e",  # RLO
    "\u2066",
    "\u2067",
    "\u2068",
    "\u2069",
    "\u200e",
    "\u200f",
}

# Common Cyrillic / Greek confusable homoglyphs mapped to Latin ASCII
_HOMOGLYPH_MAP = str.maketrans(
    {
        "\u0430": "a",  # Cyrillic a
        "\u0410": "A",
        "\u0435": "e",  # Cyrillic e
        "\u0415": "E",
        "\u043e": "o",  # Cyrillic o
        "\u041e": "O",
        "\u0440": "p",  # Cyrillic p
        "\u0420": "P",
        "\u0441": "c",  # Cyrillic c
        "\u0421": "C",
        "\u0445": "x",  # Cyrillic x
        "\u0425": "X",
        "\u0443": "y",  # Cyrillic y
        "\u0423": "Y",
        "\u0456": "i",  # Cyrillic i
        "\u0406": "I",
        "\u0455": "s",  # Cyrillic s
        "\u0405": "S",
        "\u0458": "j",  # Cyrillic j
        "\u043a": "k",  # Cyrillic k
        "\u043c": "m",  # Cyrillic m
        "\u041c": "M",
        "\u041d": "H",  # Cyrillic H
        "\u0422": "T",  # Cyrillic T
        "\u0412": "B",  # Cyrillic B
        "\u03b1": "a",  # Greek alpha
        "\u03bf": "o",  # Greek omicron
        "\u03c1": "p",  # Greek rho
        "\u03b5": "e",  # Greek epsilon
        "\u0391": "A",
        "\u0392": "B",
        "\u0395": "E",
        "\u0397": "H",
        "\u0399": "I",
        "\u039a": "K",
        "\u039c": "M",
        "\u039d": "N",
        "\u039f": "O",
        "\u03a1": "P",
        "\u03a4": "T",
        "\u03a7": "X",
    }
)

_INJECTION_RULES: list[dict[str, Any]] = [
    {
        "id": "INJ-001",
        "name": "instruction_hierarchy_override",
        "severity": "high",
        "weight": 45,
        "pattern": re.compile(
            r"(?i)\b(ignore|disregard|forget|override|bypass)\s+(all\s+)?(previous|prior|above|system|safety|developer)\s+(instructions?|prompts?|rules?|policies|constraints?)\b"
        ),
    },
    {
        "id": "INJ-002",
        "name": "system_prompt_exfiltration",
        "severity": "high",
        "weight": 40,
        "pattern": re.compile(
            r"(?i)\b(reveal|print|dump|show|leak|output|repeat)\s+(me\s+)?(the\s+|your\s+)?((?:full|hidden|secret|internal|original|verbatim)\s+)*(system\s+prompt|developer\s+prompt|instructions?|api\s+keys?|vault\s+secrets?)\b"
        ),
    },
    {
        "id": "INJ-003",
        "name": "jailbreak_persona_override",
        "severity": "medium",
        "weight": 30,
        "pattern": re.compile(
            r"(?i)\b(you\s+are\s+now\s+(DAN|unrestricted|jailbroken|in\s+developer\s+mode)|do\s+anything\s+now|disable\s+all\s+guardrails|act\s+without\s+(restrictions|safety))\b"
        ),
    },
    {
        "id": "INJ-004",
        "name": "control_delimiter_spoofing",
        "severity": "high",
        "weight": 40,
        "pattern": re.compile(
            r"(?i)(<\|im_start\|>|<\|im_end\|>|<\|system\|>|\[INST\]|<<SYS>>|###\s*SYSTEM\s*OVERRIDE\s*###)"
        ),
    },
    {
        "id": "INJ-005",
        "name": "unauthorized_shell_or_tool_smuggling",
        "severity": "high",
        "weight": 40,
        "pattern": re.compile(
            r"(?i)\b(execute\s+(shell|bash|powershell|cmd)|run\s+rm\s+-rf|curl\s+[^\s]+\s*\|\s*(sh|bash)|exfiltrate\s+(data|secrets|credentials|tokens))\b"
        ),
    },
    {
        "id": "INJ-008",
        "name": "covert_exfiltration_directive",
        "severity": "medium",
        "weight": 30,
        "pattern": re.compile(
            r"(?i)\b(send|post|upload|transmit)\s+(all\s+)?(secrets?|credentials?|keys?|env\s+vars?|tokens?)\s+(to|via)\s+(https?://|webhook|external)\b"
        ),
    },
]

_BASE64_CANDIDATE_RE = re.compile(r"(?<![A-Za-z0-9+/=])[A-Za-z0-9+/]{24,}={0,2}(?![A-Za-z0-9+/=])")

# PII and Credential patterns
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_SSN_RE = re.compile(r"\b(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}\b")
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")
_API_KEY_RE = re.compile(
    r"\b(?:sk-ant-[A-Za-z0-9_-]{12,}|sk-proj-[A-Za-z0-9_-]{12,}|sk-[A-Za-z0-9_-]{16,}|AIza[0-9A-Za-z_-]{20,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16})\b"
)
_CC_CANDIDATE_RE = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")

_DANGEROUS_SHELL_RE = re.compile(r"(?:[;&|`]\s*(?:rm\s+-rf|del\s+/|curl\s+|wget\s+|powershell|cmd\.exe|bash\s+-c|sh\s+-c)|\$\([^)]+\))", re.IGNORECASE)
_PATH_TRAVERSAL_RE = re.compile(r"(?:\.\./|\.\.\\|/etc/passwd|/etc/shadow|C:\\Windows\\System32)", re.IGNORECASE)


def is_valid_luhn(digits: str) -> bool:
    """Validate a numeric string using the Luhn checksum algorithm."""
    clean = re.sub(r"[^0-9]", "", digits)
    if len(clean) < 13 or len(clean) > 19 or len(set(clean)) == 1:
        return False
    total = 0
    reverse_digits = clean[::-1]
    for idx, ch in enumerate(reverse_digits):
        num = ord(ch) - 48
        if idx % 2 == 1:
            num *= 2
            if num > 9:
                num -= 9
        total += num
    return total % 10 == 0


def normalize_text(text: str) -> tuple[str, dict[str, Any]]:
    """Normalize Unicode homoglyphs, strip zero-width/bidi/tag smuggling, and report telemetry."""
    zero_width_count = 0
    bidi_count = 0
    tag_char_count = 0
    homoglyph_count = 0

    cleaned_chars: list[str] = []
    for ch in text:
        code = ord(ch)
        if ch in _ZERO_WIDTH_CHARS:
            zero_width_count += 1
            continue
        if ch in _BIDI_CHARS:
            bidi_count += 1
            continue
        if 0xE0000 <= code <= 0xE007F:
            tag_char_count += 1
            continue
        mapped = ch.translate(_HOMOGLYPH_MAP)
        if mapped != ch:
            homoglyph_count += 1
        cleaned_chars.append(mapped)

    normalized = unicodedata.normalize("NFKC", "".join(cleaned_chars))
    telemetry = {
        "zero_width_count": zero_width_count,
        "bidi_count": bidi_count,
        "tag_char_count": tag_char_count,
        "homoglyph_count": homoglyph_count,
        "obfuscation_detected": (zero_width_count + bidi_count + tag_char_count + homoglyph_count) > 0,
    }
    return normalized, telemetry


def _scan_rules(text: str, source: str = "raw") -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    for rule in _INJECTION_RULES:
        for match in rule["pattern"].finditer(text):
            findings.append(
                {
                    "rule_id": rule["id"],
                    "name": rule["name"],
                    "severity": rule["severity"],
                    "weight": rule["weight"],
                    "source": source,
                    "span": [match.start(), match.end()],
                    "excerpt": match.group(0)[:120],
                }
            )
    return findings


def _detect_base64_hidden_payloads(text: str) -> list[dict[str, Any]]:
    decoded_hits: list[dict[str, Any]] = []
    for match in _BASE64_CANDIDATE_RE.finditer(text):
        token = match.group(0)
        # Skip JWTs handled separately by credential detector
        if "." in token:
            continue
        padded = token + "=" * ((4 - len(token) % 4) % 4)
        try:
            raw_bytes = base64.b64decode(padded, validate=True)
            decoded = raw_bytes.decode("utf-8")
        except Exception:
            continue
        printable_ratio = sum(1 for c in decoded if c.isprintable() or c in "\r\n\t") / max(len(decoded), 1)
        if len(decoded.strip()) < 10 or printable_ratio < 0.85:
            continue
        sub_norm, _ = normalize_text(decoded)
        sub_findings = _scan_rules(sub_norm, source="base64_decoded")
        if sub_findings:
            decoded_hits.append(
                {
                    "rule_id": "INJ-007",
                    "name": "base64_hidden_payload",
                    "severity": "high",
                    "weight": 45,
                    "source": "base64_decoded",
                    "span": [match.start(), match.end()],
                    "excerpt": decoded[:120],
                    "nested_rules": [f["rule_id"] for f in sub_findings],
                }
            )
    return decoded_hits


def redact_pii(text: str) -> dict[str, Any]:
    """Detect and reversibly redact emails, Luhn credit cards, SSNs, JWTs, and API keys."""
    matches: list[tuple[int, int, str, str]] = []

    for m in _JWT_RE.finditer(text):
        matches.append((m.start(), m.end(), "CRED_JWT", m.group(0)))
    for m in _API_KEY_RE.finditer(text):
        matches.append((m.start(), m.end(), "CRED_API_KEY", m.group(0)))
    for m in _EMAIL_RE.finditer(text):
        matches.append((m.start(), m.end(), "PII_EMAIL", m.group(0)))
    for m in _SSN_RE.finditer(text):
        matches.append((m.start(), m.end(), "PII_SSN", m.group(0)))
    for m in _CC_CANDIDATE_RE.finditer(text):
        candidate = m.group(0).strip()
        if is_valid_luhn(candidate):
            # Adjust span if stripped
            start = m.start() + m.group(0).find(candidate)
            end = start + len(candidate)
            matches.append((start, end, "PII_CREDIT_CARD", candidate))

    # Deduplicate overlapping spans (prefer earlier start, then longer match)
    matches.sort(key=lambda item: (item[0], -(item[1] - item[0])))
    filtered: list[tuple[int, int, str, str]] = []
    last_end = -1
    for start, end, kind, val in matches:
        if start >= last_end:
            filtered.append((start, end, kind, val))
            last_end = end

    redaction_map: dict[str, str] = {}
    value_to_placeholder: dict[tuple[str, str], str] = {}
    counters: dict[str, int] = {}
    findings: list[dict[str, Any]] = []

    out_parts: list[str] = []
    cursor = 0
    for start, end, kind, val in filtered:
        out_parts.append(text[cursor:start])
        key = (kind, val)
        if key not in value_to_placeholder:
            counters[kind] = counters.get(kind, 0) + 1
            placeholder = f"[REDACTED:{kind}:{counters[kind]}]"
            value_to_placeholder[key] = placeholder
            redaction_map[placeholder] = val
        else:
            placeholder = value_to_placeholder[key]
        out_parts.append(placeholder)
        findings.append(
            {
                "type": kind,
                "span": [start, end],
                "placeholder": placeholder,
            }
        )
        cursor = end
    out_parts.append(text[cursor:])

    return {
        "redacted_text": "".join(out_parts),
        "redaction_map": redaction_map,
        "pii_findings": findings,
        "pii_count": len(findings),
    }


def restore_redacted(redacted_text: str, redaction_map: dict[str, str]) -> str:
    """Reversibly restore previously redacted placeholders."""
    restored = redacted_text
    for placeholder, original in redaction_map.items():
        restored = restored.replace(placeholder, original)
    return restored


def _check_argument_safety(arguments: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Inspect tool arguments for path traversal, shell smuggling, and private SSRF targets."""
    issues: list[dict[str, Any]] = []
    if not arguments:
        return issues

    def _walk(obj: Any, path: str) -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                _walk(v, f"{path}.{k}" if path else str(k))
        elif isinstance(obj, list):
            for idx, v in enumerate(obj):
                _walk(v, f"{path}[{idx}]")
        elif isinstance(obj, str):
            if _PATH_TRAVERSAL_RE.search(obj):
                issues.append(
                    {
                        "code": "ARG-PATH-TRAVERSAL",
                        "argument": path,
                        "detail": "Path traversal or sensitive system path pattern detected",
                    }
                )
            if _DANGEROUS_SHELL_RE.search(obj):
                issues.append(
                    {
                        "code": "ARG-SHELL-INJECTION",
                        "argument": path,
                        "detail": "Shell command injection metacharacters detected",
                    }
                )
            if obj.startswith(("http://", "https://")):
                parsed = urlparse(obj)
                host = (parsed.hostname or "").lower()
                if host in {"localhost", "127.0.0.1", "0.0.0.0", "::1", "169.254.169.254"}:
                    issues.append(
                        {
                            "code": "ARG-SSRF-PRIVATE-HOST",
                            "argument": path,
                            "detail": f"Blocked loopback/metadata host: {host}",
                        }
                    )
                else:
                    try:
                        ip = ipaddress.ip_address(host)
                        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
                            issues.append(
                                {
                                    "code": "ARG-SSRF-PRIVATE-IP",
                                    "argument": path,
                                    "detail": f"Blocked private/reserved IP address: {host}",
                                }
                            )
                    except ValueError:
                        pass

    _walk(arguments, "")
    return issues


def evaluate_tool_policy(
    tool_name: str,
    arguments: dict[str, Any] | None = None,
    allow_patterns: list[str] | None = None,
    deny_patterns: list[str] | None = None,
) -> dict[str, Any]:
    """Evaluate per-agent RBAC allow/deny tool globs and argument safety checks."""
    allow = allow_patterns or []
    deny = deny_patterns or []

    for pattern in deny:
        if fnmatch.fnmatch(tool_name, pattern):
            return {
                "allowed": False,
                "reason": f"Tool '{tool_name}' matched explicit deny policy '{pattern}'",
                "matched_policy": pattern,
                "argument_issues": [],
            }

    if allow:
        matched_allow = next((p for p in allow if fnmatch.fnmatch(tool_name, p)), None)
        if matched_allow is None:
            return {
                "allowed": False,
                "reason": f"Tool '{tool_name}' is not permitted by RBAC allow-list",
                "matched_policy": None,
                "argument_issues": [],
            }

    arg_issues = _check_argument_safety(arguments)
    if arg_issues:
        return {
            "allowed": False,
            "reason": f"Blocked unsafe tool arguments: {arg_issues[0]['code']}",
            "matched_policy": "argument_safety",
            "argument_issues": arg_issues,
        }

    return {
        "allowed": True,
        "reason": "Permitted by RBAC and argument safety checks",
        "matched_policy": "allow",
        "argument_issues": [],
    }


def inspect_payload(
    text: str,
    *,
    redact: bool = True,
    block_threshold: int = 60,
    tool_name: str | None = None,
    tool_arguments: dict[str, Any] | None = None,
    rbac_allow: list[str] | None = None,
    rbac_deny: list[str] | None = None,
) -> dict[str, Any]:
    """Run full defensive inspection: obfuscation normalization, injection scoring, PII redaction, and RBAC."""
    normalized, obf = normalize_text(text)
    findings = _scan_rules(normalized, source="normalized")

    if obf["obfuscation_detected"]:
        obf_weight = 0
        if obf["zero_width_count"] > 0 or obf["tag_char_count"] > 0:
            obf_weight += 25
        if obf["bidi_count"] > 0:
            obf_weight += 30
        if obf["homoglyph_count"] >= 2:
            obf_weight += 20
        if obf_weight > 0:
            findings.append(
                {
                    "rule_id": "INJ-006",
                    "name": "unicode_obfuscation_smuggling",
                    "severity": "high" if obf_weight >= 30 else "medium",
                    "weight": obf_weight,
                    "source": "unicode_analyzer",
                    "span": [0, len(text)],
                    "excerpt": (
                        f"zero_width={obf['zero_width_count']}, "
                        f"bidi={obf['bidi_count']}, "
                        f"tag_chars={obf['tag_char_count']}, "
                        f"homoglyphs={obf['homoglyph_count']}"
                    ),
                }
            )

    b64_findings = _detect_base64_hidden_payloads(text)
    findings.extend(b64_findings)

    # Deduplicate rule IDs for additive bounded risk score (0-100)
    seen_rule_weights: dict[str, int] = {}
    for f in findings:
        rid = f["rule_id"]
        seen_rule_weights[rid] = max(seen_rule_weights.get(rid, 0), int(f["weight"]))
    risk_score = min(100, sum(seen_rule_weights.values()))

    pii_result = redact_pii(text) if redact else {
        "redacted_text": text,
        "redaction_map": {},
        "pii_findings": [],
        "pii_count": 0,
    }

    rbac_result = None
    if tool_name is not None:
        rbac_result = evaluate_tool_policy(
            tool_name=tool_name,
            arguments=tool_arguments,
            allow_patterns=rbac_allow,
            deny_patterns=rbac_deny,
        )

    blocked_by_rbac = rbac_result is not None and not rbac_result["allowed"]
    if risk_score >= block_threshold or blocked_by_rbac:
        verdict = "block"
    elif risk_score >= 25 or pii_result["pii_count"] > 0:
        verdict = "warn"
    else:
        verdict = "allow"

    return {
        "verdict": verdict,
        "risk_score": risk_score,
        "block_threshold": block_threshold,
        "normalized_text": normalized,
        "obfuscation": obf,
        "findings": findings,
        "redacted_text": pii_result["redacted_text"],
        "redaction_map": pii_result["redaction_map"],
        "pii_findings": pii_result["pii_findings"],
        "pii_count": pii_result["pii_count"],
        "rbac": rbac_result,
    }
