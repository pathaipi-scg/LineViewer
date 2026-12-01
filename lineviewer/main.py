from __future__ import annotations

from dataclasses import replace
from datetime import date
import logging
import secrets
from urllib.parse import urlencode

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from lineviewer.archive import (
    ARCHIVE_TIMEZONE,
    ARCHIVE_TIMEZONE_NAME,
    ArchiveGroup,
    ArchiveMessage,
    ArchiveReader,
    ArchiveUnavailableError,
    UnsafeMediaReferenceError,
)
from lineviewer.auth import (
    SESSION_COOKIE_NAME,
    ViewerSession,
    create_session,
    read_session,
    verify_password,
)
from lineviewer.config import PROJECT_ROOT, Settings, get_settings

logger = logging.getLogger(__name__)
app = FastAPI(
    title="LineViewer",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)
app.mount(
    "/static",
    StaticFiles(directory=str(PROJECT_ROOT / "lineviewer" / "static")),
    name="static",
)
templates = Jinja2Templates(directory=str(PROJECT_ROOT / "lineviewer" / "templates"))
MAX_FORM_BYTES = 4096
MAX_SEARCH_LENGTH = 200
MAX_PAGE = 100_000


def require_session(
    request: Request,
    settings: Settings = Depends(get_settings),
) -> ViewerSession:
    session = read_session(
        request.cookies.get(SESSION_COOKIE_NAME),
        settings.session_secret,
        settings.viewer_username,
    )
    if session is None:
        raise HTTPException(
            status_code=303,
            headers={"Location": "/archive/login"},
        )
    return session


def _reader(settings: Settings) -> ArchiveReader:
    return ArchiveReader(settings.archive_root)


def _filters_url(
    *,
    group_id: str | None,
    page: int = 1,
    page_size: int = 50,
    search: str = "",
    from_date: date | None = None,
    to_date: date | None = None,
    group_search: str = "",
    conversation_page: int = 1,
) -> str:
    values: dict[str, str | int] = {
        "page": page,
        "page_size": page_size,
        "conversation_page": conversation_page,
    }
    if group_id:
        values["group"] = group_id
    if search:
        values["search"] = search
    if from_date:
        values["from_date"] = from_date.isoformat()
    if to_date:
        values["to_date"] = to_date.isoformat()
    if group_search:
        values["group_search"] = group_search
    return f"/archive?{urlencode(values)}"


@app.get("/", include_in_schema=False)
async def home() -> RedirectResponse:
    return RedirectResponse("/archive", status_code=303)


@app.get("/archive/login", response_class=HTMLResponse)
async def login_page(request: Request) -> HTMLResponse:
    response = templates.TemplateResponse(
        request=request,
        name="login.html",
        context={"request": request, "error": None},
    )
    return _secure_html(response)


@app.post("/archive/login", response_class=HTMLResponse)
async def login(request: Request, settings: Settings = Depends(get_settings)) -> Response:
    form = await _read_form(request)
    username = form.get("username", "")
    password = form.get("password", "")
    username_matches = _constant_time_equal(username, settings.viewer_username)
    if not username_matches or not verify_password(
        password, settings.viewer_password_hash
    ):
        response = templates.TemplateResponse(
            request=request,
            name="login.html",
            context={"request": request, "error": "Invalid username or password"},
            status_code=401,
        )
        return _secure_html(response)

    token, _ = create_session(
        username, settings.session_secret, settings.session_ttl_seconds
    )
    response = RedirectResponse(url="/archive", status_code=303)
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=settings.session_ttl_seconds,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="strict",
        path="/archive",
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@app.post("/archive/logout")
async def logout(
    request: Request,
    session: ViewerSession = Depends(require_session),
) -> Response:
    form = await _read_form(request)
    if not _constant_time_equal(form.get("csrf_token", ""), session.csrf_token):
        raise HTTPException(status_code=403, detail="Invalid CSRF token")
    response = RedirectResponse(url="/archive/login", status_code=303)
    response.delete_cookie(
        SESSION_COOKIE_NAME,
        path="/archive",
        httponly=True,
        secure=get_settings().cookie_secure,
        samesite="strict",
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/archive", response_class=HTMLResponse)
async def archive_page(
    request: Request,
    session: ViewerSession = Depends(require_session),
    settings: Settings = Depends(get_settings),
    group: str | None = None,
    search: str = Query("", max_length=MAX_SEARCH_LENGTH),
    group_search: str = Query("", max_length=MAX_SEARCH_LENGTH),
    from_date: date | None = None,
    to_date: date | None = None,
    page: int = Query(1, ge=1, le=MAX_PAGE),
    page_size: int = Query(50, ge=10, le=100),
    conversation_page: int = Query(1, ge=1, le=MAX_PAGE),
) -> HTMLResponse:
    if from_date and to_date and from_date > to_date:
        raise HTTPException(status_code=422, detail="from_date must not be after to_date")
    try:
        groups = _reader(settings).scan()
    except ArchiveUnavailableError as exc:
        logger.error("Configured archive root is unavailable")
        raise HTTPException(status_code=503, detail="Archive is temporarily unavailable") from exc

    matching_groups = [
        item
        for item in groups
        if group_search.casefold() in f"{item.group_id} {item.display_name}".casefold()
    ]
    group_total_pages = max(1, (len(matching_groups) + 49) // 50)
    conversation_page = min(conversation_page, group_total_pages)
    group_first = (conversation_page - 1) * 50
    visible_groups = matching_groups[group_first : group_first + 50]
    selected_group = next((item for item in groups if item.group_id == group), None)
    if group is not None and selected_group is None:
        raise HTTPException(status_code=404, detail="Archive group not found")

    group_urls = {
        item.group_id: _filters_url(
            group_id=item.group_id,
            page_size=page_size,
            search=search,
            from_date=from_date,
            to_date=to_date,
            group_search=group_search,
            conversation_page=conversation_page,
        )
        for item in visible_groups
    }
    group_previous_url = None
    group_next_url = None
    if conversation_page > 1:
        group_previous_url = _filters_url(
            group_id=selected_group.group_id if selected_group else None,
            page=page,
            page_size=page_size,
            search=search,
            from_date=from_date,
            to_date=to_date,
            group_search=group_search,
            conversation_page=conversation_page - 1,
        )
    if conversation_page < group_total_pages:
        group_next_url = _filters_url(
            group_id=selected_group.group_id if selected_group else None,
            page=page,
            page_size=page_size,
            search=search,
            from_date=from_date,
            to_date=to_date,
            group_search=group_search,
            conversation_page=conversation_page + 1,
        )

    matched_messages: list[ArchiveMessage] = []
    total_pages = 1
    page_messages: list[ArchiveMessage] = []
    previous_url = None
    next_url = None
    if selected_group is not None:
        term = search.casefold().strip()
        matched_messages = [
            message
            for message in selected_group.messages
            if (not term or term in f"{message.sender}\n{message.text}".casefold())
            and (from_date is None or message.archive_day >= from_date)
            and (to_date is None or message.archive_day <= to_date)
        ]
        matched_messages.sort(key=lambda message: message.timestamp, reverse=True)
        total_pages = max(1, (len(matched_messages) + page_size - 1) // page_size)
        page = min(page, total_pages)
        first = (page - 1) * page_size
        page_messages = matched_messages[first : first + page_size]
        if page > 1:
            previous_url = _filters_url(
                group_id=selected_group.group_id,
                page=page - 1,
                page_size=page_size,
                search=search,
                from_date=from_date,
                to_date=to_date,
                group_search=group_search,
                conversation_page=conversation_page,
            )
        if page < total_pages:
            next_url = _filters_url(
                group_id=selected_group.group_id,
                page=page + 1,
                page_size=page_size,
                search=search,
                from_date=from_date,
                to_date=to_date,
                group_search=group_search,
                conversation_page=conversation_page,
            )
        try:
            page_messages = [
                replace(message, media_url=_media_url(message))
                if message.media_path
                else message
                for message in page_messages
            ]
        except (OSError, ArchiveUnavailableError) as exc:
            logger.exception("Could not check referenced archive media")
            raise HTTPException(
                status_code=503, detail="Archive media is unavailable"
            ) from exc

    clear_url = (
        _filters_url(
            group_id=selected_group.group_id,
            page_size=page_size,
            group_search=group_search,
            conversation_page=conversation_page,
        )
        if selected_group
        else "/archive"
    )
    response = templates.TemplateResponse(
        request=request,
        name="archive.html",
        context={
            "request": request,
            "session": session,
            "groups": visible_groups,
            "group_count": len(matching_groups),
            "conversation_page": conversation_page,
            "group_total_pages": group_total_pages,
            "group_previous_url": group_previous_url,
            "group_next_url": group_next_url,
            "group_urls": group_urls,
            "selected_group": selected_group,
            "messages": page_messages,
            "message_count": len(matched_messages),
            "page": page,
            "page_size": page_size,
            "total_pages": total_pages,
            "previous_url": previous_url,
            "next_url": next_url,
            "search": search,
            "group_search": group_search,
            "from_date": from_date,
            "to_date": to_date,
            "clear_url": clear_url,
            "timezone_name": ARCHIVE_TIMEZONE_NAME,
        },
    )
    return _secure_html(response)


@app.get(
    "/archive/media/{group_id}/{day}/{folder}/{filename}",
    include_in_schema=False,
)
async def archive_media(
    group_id: str,
    day: str,
    folder: str,
    filename: str,
    session: ViewerSession = Depends(require_session),
    settings: Settings = Depends(get_settings),
) -> Response:
    relative_path = f"LINE_{day}/{folder}/{filename}"
    try:
        content, media_type = _reader(settings).read_media(group_id, relative_path)
    except UnsafeMediaReferenceError as exc:
        raise HTTPException(status_code=404, detail="Archive media not found") from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Archive media not found") from exc
    except ArchiveUnavailableError as exc:
        logger.exception("Could not read archive media")
        raise HTTPException(status_code=503, detail="Archive media is unavailable") from exc
    except ValueError as exc:
        raise HTTPException(status_code=413, detail="Archive media is too large") from exc
    except OSError as exc:
        logger.exception("Could not read archive media")
        raise HTTPException(status_code=503, detail="Archive media is unavailable") from exc

    response = Response(content=content, media_type=media_type)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Cache-Control"] = "private, max-age=300"
    if media_type == "application/pdf":
        response.headers["Content-Disposition"] = "attachment"
    return response


async def _read_form(request: Request) -> dict[str, str]:
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > MAX_FORM_BYTES:
                raise HTTPException(status_code=413, detail="Form is too large")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid content length") from exc
    body = await request.body()
    if len(body) > MAX_FORM_BYTES:
        raise HTTPException(status_code=413, detail="Form is too large")
    if request.headers.get("content-type", "").split(";", 1)[0] != "application/x-www-form-urlencoded":
        raise HTTPException(status_code=415, detail="Form encoding is not supported")
    from urllib.parse import parse_qs

    parsed = parse_qs(body.decode("utf-8", errors="replace"), keep_blank_values=True)
    return {key: values[0] for key, values in parsed.items() if values}


def _constant_time_equal(left: str, right: str) -> bool:
    return secrets.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


def _media_url(message: ArchiveMessage) -> str | None:
    if not message.media_path:
        return None
    reader = _reader(get_settings())
    try:
        if not reader.media_exists(message.group_id, message.media_path):
            return None
    except (FileNotFoundError, UnsafeMediaReferenceError, ValueError):
        return None
    path = message.media_path.split("/")
    return (
        f"/archive/media/{message.group_id}/{path[0].removeprefix('LINE_')}/"
        f"{path[1]}/{path[2]}"
    )


def _secure_html(response: HTMLResponse) -> HTMLResponse:
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data:; style-src 'self'; "
        "form-action 'self'; frame-ancestors 'none'; base-uri 'self'"
    )
    return response
