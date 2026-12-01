from __future__ import annotations

from pathlib import Path
import zipfile

import pytest
from fastapi.testclient import TestClient

from lineviewer.auth import hash_password
from lineviewer.config import get_settings
from lineviewer.main import app


PASSWORD = "fixture-password-only"
USERNAME = "fixture-viewer"


def _message(
    message_id: str | None,
    timestamp: str,
    sender: str,
    text: str = "",
    media: str | None = None,
) -> str:
    identity = (
        f"<!-- linebot: event_id=event-{message_id} "
        f"message_id={message_id} type=text -->\n"
        if message_id
        else ""
    )
    content = f"Media (image): `{message_id}`" if media else ""
    row = f"{timestamp} | {sender} | {content}"
    attachment = f"\n![[{media}]]" if media else ""
    body = f"\n\n```text\n{text}\n```" if text else ""
    return f"{identity}{row}{attachment}{body}\n\n"


@pytest.fixture
def archive_root(tmp_path: Path) -> Path:
    group = tmp_path / "Group1"
    group.mkdir()
    (tmp_path / "Group-not-a-valid-key").mkdir()

    loose_messages = "".join(
        [
            _message(
                "m1",
                "2026-11-29 23:59:00.000",
                "Alice",
                "<script>alert(1)</script>",
            ),
            _message(
                "m5",
                "2026-11-29 23:59:00.000",
                "Alice",
                "<script>alert(1)</script>",
            ),
            _message(
                "m2",
                "2026-11-30 08:15:00.000",
                "Bob",
                "needle in text",
                "LINE_20261130/pic/m2.jpg",
            ),
            _message(
                "m4",
                "2026-11-30 09:00:00.000",
                "Carol",
                media="LINE_20261130/pic/missing.jpg",
            ),
        ]
    )
    (group / "LINE_20261130.md").write_text(
        "# LINE Chat - 2026-11-30\n\n"
        "<!-- linebot-archive-managed: v1 -->\n"
        "Group: Group1\n"
        "Group name: Factory Team\n\n"
        f"{loose_messages}",
        encoding="utf-8",
    )
    loose_image = group / "LINE_20261130" / "pic"
    loose_image.mkdir(parents=True)
    (loose_image / "m2.jpg").write_bytes(b"loose-image")

    zip_messages = "".join(
        [
            _message(
                "m1",
                "2026-11-29 23:59:00.000",
                "Alice",
                "<script>alert(1)</script>",
            ),
            _message(
                "m2",
                "2026-11-30 08:15:00.000",
                "Bob",
                "needle in text",
                "LINE_20261130/pic/m2.jpg",
            ),
            _message(
                "m3",
                "2026-11-30 08:30:00.000",
                "Dara",
                "zip image",
                "LINE_20261130/pic/m3.jpg",
            ),
        ]
    )
    with zipfile.ZipFile(group / "LINE_20261130.zip", "w") as archive:
        archive.writestr(
            "LINE_20261130.md",
            "# LINE Chat - 2026-11-30\n\n"
            "Group: Group1\n"
            "Group name: Factory Team\n\n"
            f"{zip_messages}",
        )
        archive.writestr("LINE_20261130/pic/m2.jpg", b"zip-image")
        archive.writestr("LINE_20261130/pic/m3.jpg", b"zip-image")

    many_group = tmp_path / "Group2"
    many_group.mkdir()
    many = "".join(
        _message(
            f"page-{index}",
            f"2026-11-30 10:{index:02d}:00.000",
            "Pager",
            f"entry {index}",
        )
        for index in range(26)
    )
    (many_group / "LINE_20261130.md").write_text(
        "# LINE Chat - 2026-11-30\n\n" + many,
        encoding="utf-8",
    )
    return tmp_path


@pytest.fixture
def client(archive_root: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("HOST", "127.0.0.1")
    monkeypatch.setenv("PORT", "1836")
    monkeypatch.setenv("ARCHIVE_ROOT", str(archive_root))
    monkeypatch.setenv("ARCHIVE_VIEWER_USERNAME", USERNAME)
    monkeypatch.setenv("ARCHIVE_VIEWER_PASSWORD_HASH", hash_password(PASSWORD))
    monkeypatch.setenv("ARCHIVE_SESSION_SECRET", "fixture-session-secret-" * 3)
    monkeypatch.setenv("ARCHIVE_SESSION_TTL_SECONDS", "3600")
    monkeypatch.setenv("ARCHIVE_COOKIE_SECURE", "false")
    get_settings.cache_clear()
    with TestClient(app) as test_client:
        yield test_client
    get_settings.cache_clear()


@pytest.fixture
def authenticated_client(client: TestClient) -> TestClient:
    response = client.post(
        "/archive/login",
        data={"username": USERNAME, "password": PASSWORD},
        follow_redirects=False,
    )
    assert response.status_code == 303
    return client
