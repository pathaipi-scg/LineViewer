from __future__ import annotations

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
    assert "Alice" not in date_filter.text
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
    assert "entry 0" in first_chat
    assert "entry 25" not in first_chat

    second_page = client.get(
        "/archive",
        params={"group": "Group2", "page_size": 25, "page": 2},
    )
    assert "Page 2 of 2" in second_page.text
    second_chat = second_page.text.split('<section class="chat"', 1)[1].split(
        "</section>", 1
    )[0]
    assert "entry 25" in second_chat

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
