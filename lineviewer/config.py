from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

from lineviewer.auth import is_valid_password_hash

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env")


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    archive_root: Path
    viewer_username: str
    viewer_password_hash: str
    session_secret: str
    session_ttl_seconds: int
    cookie_secure: bool


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    try:
        port = int(os.getenv("PORT", "1836"))
        ttl = int(os.getenv("ARCHIVE_SESSION_TTL_SECONDS", "28800"))
    except ValueError as exc:
        raise ValueError("PORT and ARCHIVE_SESSION_TTL_SECONDS must be integers") from exc

    host = os.getenv("HOST", "127.0.0.1").strip()
    archive_root_value = os.getenv("ARCHIVE_ROOT", "").strip()
    username = os.getenv("ARCHIVE_VIEWER_USERNAME", "").strip()
    password_hash = os.getenv("ARCHIVE_VIEWER_PASSWORD_HASH", "").strip()
    session_secret = os.getenv("ARCHIVE_SESSION_SECRET", "")
    cookie_secure = os.getenv("ARCHIVE_COOKIE_SECURE", "false").strip().lower()

    if not host or not 1 <= port <= 65535:
        raise ValueError("HOST must be set and PORT must be between 1 and 65535")
    if not archive_root_value:
        raise ValueError("ARCHIVE_ROOT must be configured")
    if not username or not password_hash or len(session_secret) < 32:
        raise ValueError(
            "Configure ARCHIVE_VIEWER_USERNAME, "
            "ARCHIVE_VIEWER_PASSWORD_HASH, and a 32-character "
            "ARCHIVE_SESSION_SECRET"
        )
    if not is_valid_password_hash(password_hash):
        raise ValueError("ARCHIVE_VIEWER_PASSWORD_HASH is not a supported PBKDF2 hash")
    if ttl <= 0:
        raise ValueError("ARCHIVE_SESSION_TTL_SECONDS must be positive")
    if cookie_secure not in {"true", "false"}:
        raise ValueError("ARCHIVE_COOKIE_SECURE must be true or false")

    archive_root = Path(archive_root_value).expanduser()
    if not archive_root.is_absolute():
        raise ValueError("ARCHIVE_ROOT must be an absolute path")

    return Settings(
        host=host,
        port=port,
        archive_root=archive_root,
        viewer_username=username,
        viewer_password_hash=password_hash,
        session_secret=session_secret,
        session_ttl_seconds=ttl,
        cookie_secure=cookie_secure == "true",
    )
