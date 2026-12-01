from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import dataclass

PASSWORD_ITERATIONS = 310_000
MIN_PASSWORD_ITERATIONS = 100_000
MAX_PASSWORD_ITERATIONS = 600_000
SESSION_COOKIE_NAME = "lineviewer_session"
MAX_SESSION_COOKIE_LENGTH = 2048


@dataclass(frozen=True)
class ViewerSession:
    subject: str
    expires_at: int
    csrf_token: str


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PASSWORD_ITERATIONS
    )
    return "$".join(
        (
            "pbkdf2_sha256",
            str(PASSWORD_ITERATIONS),
            _encode(salt),
            _encode(digest),
        )
    )


def is_valid_password_hash(encoded: str | None) -> bool:
    if not encoded:
        return False
    try:
        scheme, iterations_text, salt_text, digest_text = encoded.split("$")
        iterations = int(iterations_text)
        salt = _decode(salt_text)
        digest = _decode(digest_text)
    except (ValueError, TypeError, binascii.Error):
        return False
    return (
        scheme == "pbkdf2_sha256"
        and MIN_PASSWORD_ITERATIONS <= iterations <= MAX_PASSWORD_ITERATIONS
        and len(salt) >= 16
        and len(digest) == hashlib.sha256().digest_size
    )


def verify_password(password: str, encoded: str | None) -> bool:
    if not is_valid_password_hash(encoded):
        return False
    assert encoded is not None
    _, iterations_text, salt_text, expected_text = encoded.split("$")
    actual = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        _decode(salt_text),
        int(iterations_text),
    )
    return hmac.compare_digest(actual, _decode(expected_text))


def create_session(
    subject: str,
    session_secret: str,
    ttl_seconds: int,
    *,
    now: int | None = None,
) -> tuple[str, ViewerSession]:
    issued_at = int(time.time()) if now is None else now
    session = ViewerSession(
        subject=subject,
        expires_at=issued_at + ttl_seconds,
        csrf_token=secrets.token_urlsafe(24),
    )
    payload = json.dumps(
        {
            "sub": session.subject,
            "exp": session.expires_at,
            "csrf": session.csrf_token,
        },
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    encoded_payload = _encode(payload)
    signature = hmac.new(
        session_secret.encode("utf-8"),
        encoded_payload.encode("ascii"),
        hashlib.sha256,
    ).digest()
    return f"{encoded_payload}.{_encode(signature)}", session


def read_session(
    token: str | None,
    session_secret: str | None,
    expected_subject: str | None,
    *,
    now: int | None = None,
) -> ViewerSession | None:
    if (
        token is None
        or len(token) > MAX_SESSION_COOKIE_LENGTH
        or not session_secret
        or not expected_subject
    ):
        return None
    try:
        encoded_payload, encoded_signature = token.split(".")
        signature = _decode(encoded_signature)
        expected_signature = hmac.new(
            session_secret.encode("utf-8"),
            encoded_payload.encode("ascii"),
            hashlib.sha256,
        ).digest()
        if not hmac.compare_digest(signature, expected_signature):
            return None
        payload = json.loads(_decode(encoded_payload))
        subject = payload["sub"]
        expires_at = payload["exp"]
        csrf_token = payload["csrf"]
        current_time = int(time.time()) if now is None else now
        if (
            not isinstance(subject, str)
            or not hmac.compare_digest(subject, expected_subject)
            or not isinstance(expires_at, int)
            or isinstance(expires_at, bool)
            or expires_at <= current_time
            or not isinstance(csrf_token, str)
            or len(csrf_token) < 24
        ):
            return None
        return ViewerSession(subject, expires_at, csrf_token)
    except (
        ValueError,
        TypeError,
        KeyError,
        UnicodeDecodeError,
        binascii.Error,
        json.JSONDecodeError,
    ):
        return None


def _encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.b64decode(value + padding, altchars=b"-_", validate=True)
