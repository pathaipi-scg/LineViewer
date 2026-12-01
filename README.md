# LineViewer

LineViewer is a standalone, read-only FastAPI application for browsing archived LINE chats stored as Markdown files and ZIP bundles. It reads directly from `ARCHIVE_ROOT`. It does not connect to LineBot, the LINE API, MQTT, Cloudflare, or MSSQL, and it never extracts or writes archive files.

## Windows deployment

Deploy the application source and the required `GroupN` archive folders to the factory server. The archive folders can be copied manually; LineViewer does not synchronize them.

### Requirements

- Windows PowerShell
- Python 3.11 (the project has been verified with Python 3.11.9)
- Read and list permissions for the archive directory
- A free local port, default 1836

### Create the virtual environment and install dependencies

Open PowerShell in the LineViewer project directory. On a new server, create the environment and install the dependencies:

```powershell
Set-Location 'D:\AI\LineViewer'
py -3.11 --version
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

If `.venv` already exists, use it rather than recreating it; install or update packages with the final command above.

### Configure `.env`

Create the local configuration from the safe example and edit it:

```powershell
Copy-Item .env.example .env
notepad .env
```

Set the following values for that server:

- `HOST=127.0.0.1`
- `PORT=1836` (or another approved, available local port)
- `ARCHIVE_ROOT=D:\Path\To\LineChatArchive`, pointing to the directory containing the copied `GroupN` folders
- `ARCHIVE_VIEWER_USERNAME` to a dedicated viewer account name
- `ARCHIVE_VIEWER_PASSWORD_HASH` to the generated PBKDF2 hash below
- `ARCHIVE_SESSION_SECRET` to a newly generated random value
- Keep `ARCHIVE_SESSION_TTL_SECONDS` positive; set `ARCHIVE_COOKIE_SECURE=true` only when serving through HTTPS

Do not commit `.env`, passwords, hashes, or session secrets. Keep viewer credentials separate from LineBot or other production credentials.

### Set the viewer password

Run this command from the project directory. Enter the desired password at the hidden prompt, then copy the printed hash into `ARCHIVE_VIEWER_PASSWORD_HASH` in `.env`:

```powershell
.\.venv\Scripts\python.exe -c "from getpass import getpass; from lineviewer.auth import hash_password; print(hash_password(getpass()))"
```

Generate a fresh session secret and put its output in `ARCHIVE_SESSION_SECRET`:

```powershell
.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(48))"
```

### Start LineViewer

Run the project launcher:

```powershell
.\LineViewer.bat
```

The launcher uses `.venv\Scripts\python.exe`; the application loads `.env` and binds using its configured `HOST` and `PORT`. With the defaults, open `http://127.0.0.1:1836/archive` on the server. Keep the console window open while the viewer is in use.

The default bind is loopback-only. Do not expose the application by changing the bind address or firewall rules without factory approval; arrange approved network access or a reverse proxy separately if remote clients need access.

## Supported archive layout

The reader discovers direct child directories named `GroupN`. It reads `LINE_YYYYMMDD.md` files and Markdown entries inside ZIP files in each group folder. Relative attachment references such as `LINE_YYYYMMDD/pic/<id>.jpg` are served from a matching folder or ZIP entry; ZIP contents are read in place and never extracted. Group display names come from optional `Group name:` Markdown metadata.

Managed archive messages use a timestamp/sender/content row, an optional LINE identity comment, and a fenced text block. Duplicate copies are suppressed by message ID and by a content fingerprint when IDs are absent. Unsafe media paths are rejected, unsupported or missing attachments are shown as unavailable, and Markdown text is rendered as escaped text rather than HTML. The reader rescans the archive on each request so newly copied or updated files are visible without restarting LineViewer.

## Features

- Password-protected sessions with signed, HTTP-only cookies and CSRF-protected sign-out
- Automatic group discovery, latest-activity ordering, and 50-group pagination
- Message text and sender search
- Inclusive date filtering by Bangkok production/archive day (07:00–06:59)
- Newest-first messages; Next navigates to older messages
- Inline image, video, and audio display, plus generic file downloads
- Graceful missing-media handling

The Vault does not always contain group-name metadata, profile pictures, or original attachment names and sizes. In those cases LineViewer uses the archived `GroupN` identifier and `LINE` avatar fallback, and does not invent missing attachment details.

## Read-only operation and privacy

LineViewer performs directory listing, file reads, and ZIP reads only. For defense in depth, grant the application account read/list permissions—but not write permissions—on the archive. Keep archives outside the Git working tree; archive folders, exports, images, and common attachment types are ignored by `.gitignore`.

No automatic synchronization or archive modification is performed. Copy the required group folders manually when updating a server's archive.

## Tests

Run the automated tests from the project directory:

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

Tests create isolated temporary archive fixtures and do not read from or write to the configured production archive.
