# Contributing to Nexus Agent OS

Thank you for contributing to **Nexus Agent OS**. We maintain strict engineering, security, and visual minimalism standards across both the Python FastAPI/MCP runtime and the Next.js Visual Studio.

## Local Development Setup

### Backend (Python 3.11+)

```bash
cd backend
python -m venv .venv

# Windows (PowerShell)
.\.venv\Scripts\pip.exe install -r requirements.txt
.\.venv\Scripts\pip.exe install --no-deps -e .

# macOS / Linux
source .venv/bin/activate
pip install -r requirements.txt
pip install --no-deps -e .
```

Run the backend control plane:

```bash
nexus serve --host 127.0.0.1 --port 8000 --reload
```

### Frontend Visual Studio (Node.js 22+)

```bash
cd frontend
npm ci
npm run dev
```

## Quality Gates Required Before Opening a Pull Request

All pull requests are verified by GitHub Actions (`.github/workflows/ci.yml`). Please run the full verification suite locally before pushing:

1. **Backend End-to-End Tests:**
   ```bash
   pytest -v backend/tests/test_nexus_e2e.py
   ```
2. **Diagnostics & Benchmarks:**
   ```bash
   nexus doctor
   nexus benchmark
   ```
3. **Frontend Typecheck & Production Build:**
   ```bash
   cd frontend
   npm run typecheck
   npm run build
   ```
4. **Security & Hygiene Checks:**
   - Never commit `.env`, SQLite `.db` files, `.key` files, or API keys.
   - Ensure all secrets stored in the local Vault are encrypted using `nexus.security.vault.set_secret` and masked in API responses.
   - Keep UI, logs, documentation, and commit messages clean and free of decorative emojis.

## Pull Request Guidelines

- Follow Conventional Commits (`feat:`, `fix:`, `docs:`, `test:`, `refactor:`, `chore:`).
- Add deterministic unit or integration tests in `backend/tests/` for every new runtime capability, guardrail rule, MCP tool, or grader.
- Update `skills/nexus-agent-os/SKILL.md` and `README.md` if adding or modifying native MCP tools or CLI flags.
