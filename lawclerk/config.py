"""Settings from the environment. See README.md for what each one does."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from cryptography.fernet import Fernet


@dataclass
class Config:
    local: bool
    session_secret: str
    encryption_key: str
    google_client_id: str = ""
    allowed_emails: frozenset[str] = frozenset()
    project: str | None = None
    bucket: str = ""
    data_dir: Path = field(default_factory=lambda: Path(".data"))


def from_environment() -> Config:
    if os.environ.get("LAWCLERK_LOCAL") == "1":
        return _local()

    def need(name: str) -> str:
        value = os.environ.get(name, "").strip()
        if not value:
            raise RuntimeError(f"Set {name}, or set LAWCLERK_LOCAL=1 to run on your own machine.")
        return value

    emails = frozenset(e.strip().lower() for e in need("ALLOWED_EMAILS").split(",") if e.strip())
    return Config(
        local=False,
        session_secret=need("SESSION_SECRET"),
        encryption_key=need("ENCRYPTION_KEY"),
        google_client_id=need("GOOGLE_CLIENT_ID"),
        allowed_emails=emails,
        project=os.environ.get("GOOGLE_CLOUD_PROJECT") or None,
        bucket=need("CACHE_BUCKET"),
    )


def _local() -> Config:
    """No sign-in, data in a folder. Cloud Run sets K_SERVICE, and this mode refuses to run there."""
    if os.environ.get("K_SERVICE"):
        raise RuntimeError("LAWCLERK_LOCAL has no sign-in, so it cannot be used on Cloud Run.")
    folder = Path(os.environ.get("LAWCLERK_DATA", ".data"))
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    secret = folder / "secret.key"
    if not secret.exists():
        secret.write_bytes(Fernet.generate_key())
        secret.chmod(0o600)
    key = secret.read_text().strip()
    return Config(local=True, session_secret=key, encryption_key=key, data_dir=folder)
