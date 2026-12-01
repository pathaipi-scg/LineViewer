from __future__ import annotations

from pathlib import Path
import re
from urllib.parse import parse_qs, urlparse
import zipfile

from fastapi.testclient import TestClient

from lineviewer.auth import SESSION_COOKIE_NAME, read_session


def test_login_group_discovery_and_safe_message_rendering(
    client: TestClient,
) -> None:
    login = client.post(
        "/archive/login",
        data={"username": "fixture-viewer", "password": "fixture-password-only"},
        follow_redirects=False,
    )

    assert login.status_code == 303
    assert login.headers["location"] == "/archive"
    assert SESSION_COOKIE_NAME in client.cookies

    page = client.get("/archive")
    assert page.status_code == 200
    assert "Factory Team" in page.text
    assert "Group1" in page.text
    assert "Group2" in page.text
    assert "Group2</span>" in page.text
    assert "Select a group" in page.text
    assert "<script>alert(1)</script>" not in page.text

    messages = client.get("/archive", params={"group": "Group1"})
    assert messages.status_code == 200
    assert "Factory Team" in messages.text
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in messages.text


def test_search_date_filter_pagination_and_media_loading(
    authenticated_client: TestClient,
) -> None:
    client = authenticated_client

    search = client.get(
        "/archive",
        params={"group": "Group1", "search": "needle"},
    )
    assert search.status_code == 200
    assert "needle in text" in search.text
    assert "zip image" not in search.text

    date_filter = client.get(
        "/archive",
        params={
            "group": "Group1",
            "from_date": "2026-11-30",
            "to_date": "2026-11-30",
        },
    )
    assert "previous production day" not in date_filter.text
    assert "current production day" in date_filter.text
    assert "Bob" in date_filter.text

    first_page = client.get(
        "/archive",
        params={"group": "Group2", "page_size": 25},
    )
    assert first_page.status_code == 200
    assert "Page 1 of 2" in first_page.text
    assert "Next" in first_page.text
    first_chat = first_page.text.split('<section class="chat"', 1)[1].split(
        "</section>", 1
    )[0]
    assert "entry 25" in first_chat
    assert "entry 0" not in first_chat
    ten_message_page = client.get(
        "/archive",
        params={"group": "Group2", "page_size": 10},
    )
    assert ten_message_page.status_code == 200
    assert "Page 1 of 3" in ten_message_page.text
    ten_message_chat = ten_message_page.text.split('<section class="chat"', 1)[1].split(
        "</section>", 1
    )[0]
    assert "entry 25" in ten_message_chat
    assert "entry 15" not in ten_message_chat
    filtered_page = client.get(
        "/archive",
        params={
            "group": "Group2",
            "search": "entry",
            "from_date": "2026-11-30",
            "to_date": "2026-11-30",
            "page_size": 25,
        },
    )
    next_link = re.search(r'<a href="([^"]+)">Next</a>', filtered_page.text)
    assert next_link is not None
    next_query = parse_qs(urlparse(next_link.group(1).replace("&amp;", "&")).query)
    assert next_query["search"] == ["entry"]
    assert next_query["from_date"] == ["2026-11-30"]
    assert next_query["to_date"] == ["2026-11-30"]
    assert next_query["page"] == ["2"]
    assert next_query["conversation_page"] == ["1"]

    second_page = client.get(
        "/archive",
        params={"group": "Group2", "page_size": 25, "page": 2},
    )
    assert "Page 2 of 2" in second_page.text
    second_chat = second_page.text.split('<section class="chat"', 1)[1].split(
        "</section>", 1
    )[0]
    assert "entry 25" not in second_chat
    assert "entry 0" in second_chat

    rendered = client.get("/archive", params={"group": "Group1"})
    assert "<video controls" in rendered.text
    assert "<audio controls" in rendered.text
    assert "Download archived file" in rendered.text
    assert "Attachment unavailable (source_missing)" in rendered.text
    assert "Sender profile snapshot ID: <code>77</code>" in rendered.text
    assert "<span class=\"avatar\" aria-hidden=\"true\">LINE</span>" in rendered.text
    loose_image = client.get(
        "/archive/media/Group1/20261130/pic/m2.jpg"
    )
    zipped_image = client.get(
        "/archive/media/Group1/20261130/pic/m3.jpg"
    )
    assert (loose_image.status_code, loose_image.content, loose_image.headers["content-type"]) == (
        200,
        b"loose-image",
        "image/jpeg",
    )
    assert (zipped_image.status_code, zipped_image.content) == (200, b"zip-image")
    assert client.get(
        "/archive/media/Group1/20261130/pic/missing.jpg"
    ).status_code == 404


def test_group_pagination_and_filter_context(
    authenticated_client: TestClient,
    archive_root: Path,
) -> None:
    for group_number in range(3, 52):
        group_dir = archive_root / f"Group{group_number}"
        group_dir.mkdir()
        (group_dir / "LINE_20261130.md").write_text(
            "# LINE Chat - 2026-11-30\n\n"
            f"2026-11-30 10:00:00.000 | Sender | group {group_number}\n\n",
            encoding="utf-8",
        )

    client = authenticated_client
    first_page = client.get("/archive")
    assert "Page 1 of 2 · 51 groups" in first_page.text
    first_list = first_page.text.split('<ul class="group-list">', 1)[1].split(
        "</ul>", 1
    )[0]
    assert "Group51" in first_list
    assert "Factory Team" not in first_list

    next_groups = client.get("/archive", params={"conversation_page": 2})
    second_list = next_groups.text.split('<ul class="group-list">', 1)[1].split(
        "</ul>", 1
    )[0]
    assert "Factory Team" in second_list
    assert "Group2" not in second_list

    filtered = client.get(
        "/archive",
        params={"group": "Group1", "search": "script", "from_date": "2026-11-30"},
    )
    group_link = filtered.text.split('class="group-link', 1)[1].split("</a>", 1)[0]
    assert "search=script" in group_link
    assert "from_date=2026-11-30" in group_link


def test_archive_files_added_after_startup_are_visible_without_restart(
    authenticated_client: TestClient,
    archive_root: Path,
) -> None:
    client = authenticated_client
    initial = client.get("/archive", params={"group": "Group1"})
    assert "live markdown update" not in initial.text

    markdown_path = archive_root / "Group1" / "LINE_20261201.md"
    markdown_content = (
        "# LINE Chat - 2026-12-01\n\n"
        "2026-12-01 10:00:00.000 | New sender |\n\n"
        "```text\nlive markdown update\n```\n\n"
    )
    markdown_path.write_text(markdown_content, encoding="utf-8")
    markdown_page = client.get("/archive", params={"group": "Group1"})
    assert "live markdown update" in markdown_page.text
    assert markdown_path.read_text(encoding="utf-8") == markdown_content

    zip_path = archive_root / "Group1" / "LINE_20261202.zip"
    zip_markdown = (
        "# LINE Chat - 2026-12-02\n\n"
        "2026-12-02 10:00:00.000 | Zip sender |\n\n"
        "```text\nlive ZIP update\n```\n\n"
    )
    with zipfile.ZipFile(zip_path, "w") as archive:
        archive.writestr("LINE_20261202.md", zip_markdown)
    zip_page = client.get("/archive", params={"group": "Group1"})
    assert "live ZIP update" in zip_page.text
    with zipfile.ZipFile(zip_path) as archive:
        assert archive.read("LINE_20261202.md").decode("utf-8") == zip_markdown


def test_requires_authentication_and_rejects_bad_group_or_csrf(
    client: TestClient,
) -> None:
    redirect = client.get("/archive", follow_redirects=False)
    assert redirect.status_code == 303
    assert redirect.headers["location"] == "/archive/login"

    bad_login = client.post(
        "/archive/login",
        data={"username": "fixture-viewer", "password": "incorrect"},
    )
    assert bad_login.status_code == 401

    client.post(
        "/archive/login",
        data={"username": "fixture-viewer", "password": "fixture-password-only"},
    )
    assert client.get("/archive", params={"group": "../Group1"}).status_code == 404
    assert client.post("/archive/logout", data={"csrf_token": "wrong"}).status_code == 403

    session = read_session(
        client.cookies.get(SESSION_COOKIE_NAME),
        "fixture-session-secret-" * 3,
        "fixture-viewer",
    )
    assert session is not None
    logout = client.post(
        "/archive/logout",
        data={"csrf_token": session.csrf_token},
        follow_redirects=False,
    )
    assert logout.status_code == 303
    assert SESSION_COOKIE_NAME not in client.cookies
