# Security Policy

Security and local-first privacy are core architectural invariants of **Nexus Agent OS**.

## Security Architecture Highlights

- **Authenticated Encryption at Rest:** All BYOK provider API keys stored in SQLite are encrypted via Fernet (`AES-128-CBC` + `HMAC-SHA256`) using a per-host master key locked down with owner-only filesystem permissions (`0600` on POSIX, restricted ACL via `icacls` on Windows).
- **SQLite WAL Purge on Secret Mutation:** Whenever a secret is stored, migrated, or deleted in the vault, Nexus executes a `PRAGMA wal_checkpoint(TRUNCATE)` and `VACUUM` so deleted or plaintext pages are purged from disk.
- **Environment Variable Precedence:** Environment variables (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `DEEPSEEK_API_KEY`, `OPENROUTER_API_KEY`) always override vaulted keys and are never written back to SQLite.
- **Log & Error Secret Scrubbing:** Provider errors and trace payloads pass through `scrub_secrets()` to prevent accidental credential leakage.
- **MCP Supply-Chain Rug-Pull Defense:** External MCP server tools are canonically fingerprinted with SHA-256 (`name`, `description`, `inputSchema`). Post-registration mutations are flagged as `rug_pull_detected` unless explicitly approved via `accept_updates=true`.
- **Runtime Guardrails Firewall:** Prompts and tool arguments are normalized against zero-width characters, bidirectional overrides, Unicode tag smuggling, Cyrillic/Greek homoglyphs, hidden Base64 payloads, path traversal, shell injection metacharacters, and private/loopback SSRF targets.
- **Non-Root Containers:** Both `backend/Dockerfile` and `frontend/Dockerfile` run as unprivileged non-root UID `10001`.

## Supported Versions

| Version | Supported |
| ------- | --------- |
| `1.0.x` | Yes       |

## Reporting a Vulnerability

If you discover a security vulnerability in Nexus Agent OS:

1. **Do not** open a public GitHub issue with exploit details.
2. Use GitHub's **Private Vulnerability Reporting** ("Security" tab -> "Report a vulnerability") on the repository.
3. Include a clear description of the issue, affected component(s), reproduction steps, and potential impact.

We aim to acknowledge all security reports within 48 hours and provide a coordinated remediation timeline.
