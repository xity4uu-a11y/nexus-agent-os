"""Authenticated Fernet secret vault with env-var precedence and WAL purge."""

from __future__ import annotations

import getpass
import json
import os
import platform
import re
import subprocess
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.orm import Session

from nexus.config import get_db_path, get_keys_dir
from nexus.database import checkpoint_and_vacuum
from nexus.models import VaultSetting, utcnow

ENC_PREFIX = "enc:fernet:v1:"

PROVIDER_KEY_MAP: dict[str, dict[str, str]] = {
    "openai": {"vault_key": "openai_api_key", "env_var": "OPENAI_API_KEY"},
    "anthropic": {"vault_key": "anthropic_api_key", "env_var": "ANTHROPIC_API_KEY"},
    "gemini": {"vault_key": "gemini_api_key", "env_var": "GEMINI_API_KEY"},
    "deepseek": {"vault_key": "deepseek_api_key", "env_var": "DEEPSEEK_API_KEY"},
    "openrouter": {"vault_key": "openrouter_api_key", "env_var": "OPENROUTER_API_KEY"},
    "ollama": {"vault_key": "ollama_base_url", "env_var": "OLLAMA_BASE_URL"},
}

SECRET_KEY_SUFFIXES = ("_api_key", "_secret", "_token", "_password")

_SCRUB_PATTERNS = [
    re.compile(r"sk-ant-[A-Za-z0-9_-]{12,}"),
    re.compile(r"sk-proj-[A-Za-z0-9_-]{12,}"),
    re.compile(r"sk-[A-Za-z0-9_-]{16,}"),
    re.compile(r"AIza[0-9A-Za-z_-]{20,}"),
    re.compile(r"ghp_[A-Za-z0-9]{20,}"),
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"Bearer\s+[A-Za-z0-9._\-]{16,}"),
    re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
]


def _harden_key_permissions(key_path: Path) -> None:
    """Restrict key file permissions to current user on POSIX and Windows."""
    try:
        if platform.system() == "Windows":
            username = getpass.getuser()
            subprocess.run(
                [
                    "icacls",
                    str(key_path),
                    "/inheritance:r",
                    "/grant:r",
                    f"{username}:F",
                ],
                capture_output=True,
                check=False,
                timeout=5,
            )
        else:
            os.chmod(key_path, 0o600)
    except OSError:
        # Best-effort in restricted container filesystems.
        pass


def get_vault_key_path() -> Path:
    """Return path to the local Fernet master key file."""
    return get_keys_dir() / "vault.key"


def load_or_create_master_key() -> bytes:
    """Load existing Fernet key or generate and lock down a new one."""
    key_path = get_vault_key_path()
    key_path.parent.mkdir(parents=True, exist_ok=True)
    if key_path.exists():
        raw = key_path.read_bytes().strip()
        # Validate key integrity
        Fernet(raw)
        return raw

    key = Fernet.generate_key()
    key_path.write_bytes(key + b"\n")
    _harden_key_permissions(key_path)
    return key


def get_fernet() -> Fernet:
    """Return initialized Fernet cipher backed by the local master key."""
    return Fernet(load_or_create_master_key())


def encrypt_value(plaintext: str) -> str:
    """Encrypt a plaintext string into an authenticated enc:fernet:v1: envelope."""
    if plaintext.startswith(ENC_PREFIX):
        return plaintext
    token = get_fernet().encrypt(plaintext.encode("utf-8")).decode("ascii")
    return f"{ENC_PREFIX}{token}"


def decrypt_value(stored: str) -> str:
    """Decrypt an enc:fernet:v1: value, or return plaintext if unencrypted."""
    if not stored:
        return ""
    if not stored.startswith(ENC_PREFIX):
        return stored
    token = stored[len(ENC_PREFIX) :].encode("ascii")
    try:
        return get_fernet().decrypt(token).decode("utf-8")
    except InvalidToken as exc:
        raise ValueError("Failed to decrypt vault secret with active master key") from exc


def is_secret_key_name(key: str) -> bool:
    """Return True if a setting key represents sensitive material."""
    lowered = key.lower()
    return any(lowered.endswith(suffix) for suffix in SECRET_KEY_SUFFIXES)


def mask_secret(value: str | None) -> str:
    """Return a masked representation safe for API responses and logs."""
    if not value:
        return ""
    length = len(value)
    if length <= 8:
        return "****"
    if length <= 14:
        return f"{value[:2]}****{value[-2:]}"
    return f"{value[:4]}****...{value[-4:]}"


def scrub_secrets(text: str, extra_secrets: list[str] | None = None) -> str:
    """Scrub explicit secrets and well-known credential patterns from arbitrary text."""
    if not text:
        return text
    result = text
    if extra_secrets:
        for secret in sorted((s for s in extra_secrets if s and len(s) >= 6), key=len, reverse=True):
            result = result.replace(secret, "[SCRUBBED_SECRET]")
    for pattern in _SCRUB_PATTERNS:
        result = pattern.sub("[SCRUBBED_SECRET]", result)
    return result


def set_secret(db: Session, key: str, plaintext: str) -> None:
    """Encrypt and persist a secret, then checkpoint and vacuum SQLite/WAL."""
    encrypted = encrypt_value(plaintext)
    existing = db.get(VaultSetting, key)
    if existing is None:
        db.add(VaultSetting(key=key, value=encrypted, updated_at=utcnow()))
    else:
        existing.value = encrypted
        existing.updated_at = utcnow()
    db.commit()
    checkpoint_and_vacuum(get_db_path())


def delete_secret(db: Session, key: str) -> bool:
    """Delete a stored secret and purge residual SQLite/WAL pages."""
    existing = db.get(VaultSetting, key)
    if existing is None:
        return False
    db.delete(existing)
    db.commit()
    checkpoint_and_vacuum(get_db_path())
    return True


def set_setting(db: Session, key: str, value: Any) -> None:
    """Persist a non-secret configuration setting in VaultSetting."""
    serialized = value if isinstance(value, str) else json.dumps(value)
    existing = db.get(VaultSetting, key)
    if existing is None:
        db.add(VaultSetting(key=key, value=serialized, updated_at=utcnow()))
    else:
        existing.value = serialized
        existing.updated_at = utcnow()
    db.commit()


def get_setting(db: Session, key: str, default: Any = None) -> Any:
    """Retrieve a non-secret configuration setting from VaultSetting."""
    row = db.get(VaultSetting, key)
    if row is None:
        return default
    raw = row.value
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return raw


def migrate_plaintext_secrets(db: Session) -> int:
    """Encrypt any unencrypted secret rows in VaultSetting and purge SQLite/WAL."""
    rows = db.query(VaultSetting).all()
    migrated = 0
    for row in rows:
        if is_secret_key_name(row.key) and row.value and not row.value.startswith(ENC_PREFIX):
            row.value = encrypt_value(row.value)
            row.updated_at = utcnow()
            migrated += 1
    if migrated > 0:
        db.commit()
        checkpoint_and_vacuum(get_db_path())
    return migrated


def get_provider_credential(db: Session, provider: str) -> tuple[str | None, str]:
    """Resolve provider credential with strict environment-variable precedence.

    Returns:
        (credential_value_or_none, source) where source is 'env', 'vault', or 'none'.
    """
    spec = PROVIDER_KEY_MAP.get(provider.lower())
    if not spec:
        return None, "none"

    env_val = os.environ.get(spec["env_var"], "").strip()
    if env_val:
        return env_val, "env"

    row = db.get(VaultSetting, spec["vault_key"])
    if row is not None and row.value:
        if provider.lower() == "ollama":
            val = decrypt_value(row.value) if row.value.startswith(ENC_PREFIX) else row.value
            return val.strip() or None, "vault"
        decrypted = decrypt_value(row.value).strip()
        if decrypted:
            return decrypted, "vault"

    if provider.lower() == "ollama":
        return "http://127.0.0.1:11434", "default"
    return None, "none"


def get_vault_status(db: Session) -> dict[str, Any]:
    """Return masked status of all providers and vault encryption metadata."""
    key_path = get_vault_key_path()
    providers: dict[str, dict[str, Any]] = {}
    for provider, spec in PROVIDER_KEY_MAP.items():
        val, source = get_provider_credential(db, provider)
        if provider == "ollama":
            providers[provider] = {
                "configured": bool(val),
                "source": source,
                "env_var": spec["env_var"],
                "value": val or "http://127.0.0.1:11434",
            }
        else:
            providers[provider] = {
                "configured": bool(val),
                "source": source,
                "env_var": spec["env_var"],
                "masked": mask_secret(val) if val else "",
            }

    encrypted_rows = (
        db.query(VaultSetting)
        .filter(VaultSetting.value.like(f"{ENC_PREFIX}%"))
        .count()
    )
    return {
        "encryption": "fernet-aes128-hmac-sha256",
        "key_file_present": key_path.exists(),
        "key_path_name": key_path.name,
        "encrypted_secret_count": encrypted_rows,
        "providers": providers,
    }
