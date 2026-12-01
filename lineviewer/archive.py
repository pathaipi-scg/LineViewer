from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import hashlib
import logging
from pathlib import Path, PurePosixPath
import re
import zipfile

logger = logging.getLogger(__name__)

ARCHIVE_TIMEZONE_NAME = "Asia/Bangkok"
ARCHIVE_TIMEZONE = timezone(timedelta(hours=7), name=ARCHIVE_TIMEZONE_NAME)
GROUP_PATTERN = re.compile(r"Group[1-9][0-9]*\Z")
ROW_PATTERN = re.compile(
    r"^(?P<timestamp>20\d{2}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}(?:\.\d{1,6})?)"
    r"\s*\|\s*(?P<sender>.*?)\s*\|\s*(?P<content>.*)$"
)
MESSAGE_ID_PATTERN = re.compile(r"\bmessage_id=([A-Za-z0-9_-]{1,255})\b")
MEDIA_REFERENCE_PATTERN = re.compile(
    r"(?:!\[\[(?P<image>[^]\r\n]+)\]\]|\[[^\]\r\n]+\]\(<(?P<link>[^>\r\n]+)>\))"
)
MEDIA_PATH_PATTERN = re.compile(
    r"^LINE_(?P<day>\d{8})/(?P<folder>pic|clip|audio|file)/"
    r"(?P<filename>[A-Za-z0-9_-]{1,255}\.(?:jpg|jpeg|png|gif|webp|mp4|3gp|m4a|mp3|pdf))$",
    re.IGNORECASE,
)
MAX_MARKDOWN_BYTES = 16 * 1024 * 1024
MAX_MEDIA_BYTES = 30 * 1024 * 1024
MEDIA_TYPES = {
    ".jpg": ("image/jpeg", "image"),
    ".jpeg": ("image/jpeg", "image"),
    ".png": ("image/png", "image"),
    ".gif": ("image/gif", "image"),
    ".webp": ("image/webp", "image"),
    ".mp4": ("video/mp4", "video"),
    ".3gp": ("video/3gpp", "video"),
    ".m4a": ("audio/mp4", "audio"),
    ".mp3": ("audio/mpeg", "audio"),
    ".pdf": ("application/pdf", "file"),
}
_DAY_FOLDER_PATTERN = re.compile(r"^LINE_(\d{8})$")
_FENCE_PATTERN = re.compile(r"^\s*(`{3,}|~{3,})")
_METADATA_PATTERN = re.compile(r"^<!-- linebot: (?P<metadata>.*?) -->$")
_GROUP_NAME_PATTERN = re.compile(r"^Group name:\s*(.*?)\s*$")


@dataclass(frozen=True)
class ArchiveMessage:
    group_id: str
    timestamp: datetime
    sender: str
    text: str
    media_path: str | None = None
    media_type: str | None = None
    message_id: str | None = None
    media_url: str | None = None

    @property
    def local_date(self) -> date:
        return self.timestamp.astimezone(ARCHIVE_TIMEZONE).date()


@dataclass(frozen=True)
class ArchiveGroup:
    group_id: str
    display_name: str
    messages: tuple[ArchiveMessage, ...]

    @property
    def latest_message(self) -> ArchiveMessage | None:
        return self.messages[-1] if self.messages else None


class ArchiveUnavailableError(RuntimeError):
    pass


class UnsafeMediaReferenceError(ValueError):
    pass


class ArchiveReader:
    def __init__(self, archive_root: Path):
        self.archive_root = archive_root.expanduser().resolve()

    def scan(self) -> list[ArchiveGroup]:
        if not self.archive_root.is_dir():
            raise ArchiveUnavailableError("The configured archive root is unavailable")

        groups: list[ArchiveGroup] = []
        try:
            children = sorted(self.archive_root.iterdir(), key=lambda path: path.name.casefold())
        except OSError as exc:
            raise ArchiveUnavailableError("The configured archive root cannot be read") from exc

        for directory in children:
            if (
                not GROUP_PATTERN.fullmatch(directory.name)
                or directory.is_symlink()
                or not directory.is_dir()
            ):
                continue
            group_path = self._safe_path(directory, self.archive_root)
            if group_path is None:
                logger.warning("Skipping an archive group outside its configured root")
                continue

            messages: list[ArchiveMessage] = []
            seen_ids: set[str] = set()
            seen_fingerprints: set[str] = set()
            display_name = directory.name

            for markdown_path in sorted(group_path.glob("*.md"), key=lambda path: path.name.casefold()):
                safe_markdown = self._safe_path(markdown_path, group_path)
                if safe_markdown is None:
                    logger.warning("Skipping an unsafe Markdown archive file")
                    continue
                try:
                    if safe_markdown.stat().st_size > MAX_MARKDOWN_BYTES:
                        logger.warning("Skipping an oversized Markdown archive file")
                        continue
                except OSError:
                    logger.exception("Could not inspect an archive Markdown file")
                    continue
                try:
                    parsed, name = self._parse_markdown(
                        safe_markdown.read_bytes(), directory.name
                    )
                except OSError:
                    logger.exception("Could not read an archive Markdown file")
                    continue
                messages.extend(
                    self._unique_messages(parsed, seen_ids, seen_fingerprints)
                )
                if name:
                    display_name = name

            for zip_path in sorted(group_path.glob("*.zip"), key=lambda path: path.name.casefold()):
                safe_zip = self._safe_path(zip_path, group_path)
                if safe_zip is None:
                    logger.warning("Skipping an unsafe archive ZIP file")
                    continue
                try:
                    with zipfile.ZipFile(safe_zip) as archive:
                        for item in archive.infolist():
                            if (
                                item.is_dir()
                                or not item.filename.lower().endswith(".md")
                                or item.file_size > MAX_MARKDOWN_BYTES
                                or not self._safe_zip_markdown_name(item.filename)
                            ):
                                continue
                            try:
                                parsed, name = self._parse_markdown(
                                    archive.read(item), directory.name
                                )
                            except (OSError, RuntimeError, zipfile.BadZipFile):
                                logger.warning("Could not read an archive Markdown entry")
                                continue
                            messages.extend(
                                self._unique_messages(
                                    parsed, seen_ids, seen_fingerprints
                                )
                            )
                            if name:
                                display_name = name
                except (OSError, zipfile.BadZipFile):
                    logger.exception("Could not read an archive ZIP file")

            messages.sort(key=lambda message: (message.timestamp, message.message_id or ""))
            groups.append(
                ArchiveGroup(directory.name, display_name, tuple(messages))
            )

        return groups

    def read_media(self, group_id: str, relative_path: str) -> tuple[bytes, str]:
        match = self._validate_media_reference(group_id, relative_path)
        group_path = self._group_path(group_id)
        if group_path is None:
            raise FileNotFoundError("Archive group not found")

        relative = PurePosixPath(relative_path)
        loose_path = self._safe_path(group_path.joinpath(*relative.parts), group_path)
        if loose_path is not None and loose_path.is_file():
            if loose_path.stat().st_size > MAX_MEDIA_BYTES:
                raise ValueError("Archive media exceeds the supported size")
            return loose_path.read_bytes(), MEDIA_TYPES[loose_path.suffix.lower()][0]

        for safe_zip in self._zip_paths(group_path):
            try:
                with zipfile.ZipFile(safe_zip) as archive:
                    try:
                        item = archive.getinfo(relative_path)
                    except KeyError:
                        continue
                    if item.is_dir() or item.file_size > MAX_MEDIA_BYTES:
                        raise ValueError("Archive media exceeds the supported size")
                    return archive.read(item), MEDIA_TYPES[
                        Path(match.group("filename")).suffix.lower()
                    ][0]
            except zipfile.BadZipFile:
                logger.exception("Could not read an archive ZIP file")
                raise ArchiveUnavailableError("An archive ZIP file is unreadable")
        raise FileNotFoundError("Archive media not found")

    def media_exists(self, group_id: str, relative_path: str) -> bool:
        self._validate_media_reference(group_id, relative_path)
        group_path = self._group_path(group_id)
        if group_path is None:
            return False

        relative = PurePosixPath(relative_path)
        loose_path = self._safe_path(group_path.joinpath(*relative.parts), group_path)
        if loose_path is not None and loose_path.is_file():
            return loose_path.stat().st_size <= MAX_MEDIA_BYTES

        for safe_zip in self._zip_paths(group_path):
            try:
                with zipfile.ZipFile(safe_zip) as archive:
                    try:
                        item = archive.getinfo(relative_path)
                    except KeyError:
                        continue
                    return not item.is_dir() and item.file_size <= MAX_MEDIA_BYTES
            except zipfile.BadZipFile:
                logger.exception("Could not read an archive ZIP file")
                raise ArchiveUnavailableError("An archive ZIP file is unreadable")
        return False

    @staticmethod
    def _validate_media_reference(group_id: str, relative_path: str) -> re.Match[str]:
        if not GROUP_PATTERN.fullmatch(group_id):
            raise UnsafeMediaReferenceError("Invalid archive group")
        match = MEDIA_PATH_PATTERN.fullmatch(relative_path)
        if match is None:
            raise UnsafeMediaReferenceError("Invalid archive media reference")
        try:
            datetime.strptime(match.group("day"), "%Y%m%d")
        except ValueError as exc:
            raise UnsafeMediaReferenceError("Invalid archive media date") from exc
        return match

    def _group_path(self, group_id: str) -> Path | None:
        root = self.archive_root
        candidate = root / group_id
        if candidate.is_symlink() or not candidate.is_dir():
            return None
        return self._safe_path(candidate, root)

    @staticmethod
    def _zip_paths(group_path: Path) -> list[Path]:
        paths: list[Path] = []
        for path in sorted(group_path.glob("*.zip"), key=lambda item: item.name.casefold()):
            safe_path = ArchiveReader._safe_path(path, group_path)
            if safe_path is not None:
                paths.append(safe_path)
        return paths

    @staticmethod
    def _safe_path(path: Path, parent: Path) -> Path | None:
        try:
            if path.is_symlink():
                return None
            resolved = path.resolve(strict=True)
            resolved.relative_to(parent.resolve(strict=True))
            return resolved
        except (OSError, ValueError):
            return None

    @staticmethod
    def _safe_zip_markdown_name(name: str) -> bool:
        if "\\" in name or name.startswith("/"):
            return False
        parts = PurePosixPath(name).parts
        if any(part in {"", ".", ".."} for part in parts):
            return False
        return PurePosixPath(name).name.lower().endswith(".md")

    def _parse_markdown(
        self, content: bytes, group_id: str
    ) -> tuple[list[ArchiveMessage], str | None]:
        text = content.decode("utf-8-sig", errors="replace")
        lines = text.splitlines()
        display_name = None
        for line in lines[:30]:
            match = _GROUP_NAME_PATTERN.fullmatch(line)
            if match:
                display_name = _strip_inline_code(match.group(1))
                break

        messages: list[ArchiveMessage] = []
        pending_message_id: str | None = None
        index = 0
        while index < len(lines):
            line = lines[index]
            index += 1
            metadata = _METADATA_PATTERN.fullmatch(line)
            if metadata:
                message_id = MESSAGE_ID_PATTERN.search(metadata.group("metadata"))
                pending_message_id = message_id.group(1) if message_id else None
                continue

            row = ROW_PATTERN.fullmatch(line)
            if not row:
                continue
            try:
                timestamp = _parse_timestamp(row.group("timestamp"))
            except ValueError:
                pending_message_id = None
                continue

            sender = _strip_inline_code(row.group("sender"))
            content_field = row.group("content")
            media_path, media_type = _parse_media_reference(content_field)
            if media_path is None and index < len(lines):
                media_path, media_type = _parse_media_reference(lines[index])
                if media_path is not None:
                    index += 1

            message_text = ""
            while index < len(lines) and not lines[index].strip():
                index += 1
            if index < len(lines):
                fence = _FENCE_PATTERN.match(lines[index])
                if fence:
                    delimiter = fence.group(1)
                    index += 1
                    body: list[str] = []
                    while index < len(lines):
                        closing = _FENCE_PATTERN.match(lines[index])
                        if (
                            closing
                            and closing.group(1)[0] == delimiter[0]
                            and len(closing.group(1)) >= len(delimiter)
                        ):
                            index += 1
                            break
                        body.append(lines[index])
                        index += 1
                    message_text = "\n".join(body)

            messages.append(
                ArchiveMessage(
                    group_id=group_id,
                    timestamp=timestamp,
                    sender=sender,
                    text=message_text,
                    media_path=media_path,
                    media_type=media_type,
                    message_id=pending_message_id,
                )
            )
            pending_message_id = None

        return messages, display_name

    @staticmethod
    def _unique_messages(
        messages: list[ArchiveMessage],
        seen_ids: set[str],
        seen_fingerprints: set[str],
    ) -> list[ArchiveMessage]:
        unique: list[ArchiveMessage] = []
        for message in messages:
            fingerprint = hashlib.sha256(
                "\0".join(
                    (
                        message.timestamp.isoformat(),
                        message.sender,
                        message.text,
                        message.media_path or "",
                    )
                ).encode("utf-8")
            ).hexdigest()
            duplicate = (
                message.message_id in seen_ids
                if message.message_id
                else fingerprint in seen_fingerprints
            )
            if duplicate:
                continue
            if message.message_id:
                seen_ids.add(message.message_id)
            else:
                seen_fingerprints.add(fingerprint)
            unique.append(message)
        return unique


def _parse_timestamp(value: str) -> datetime:
    for pattern in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(value, pattern).replace(tzinfo=ARCHIVE_TIMEZONE)
        except ValueError:
            continue
    raise ValueError("Invalid archive timestamp")


def _strip_inline_code(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value.startswith("`") and value.endswith("`"):
        value = value[1:-1]
    return value.replace("\\|", "|").replace("\\`", "`")


def _parse_media_reference(value: str) -> tuple[str | None, str | None]:
    for match in MEDIA_REFERENCE_PATTERN.finditer(value):
        relative_path = match.group("image") or match.group("link")
        parsed = MEDIA_PATH_PATTERN.fullmatch(relative_path)
        if parsed is None:
            continue
        try:
            datetime.strptime(parsed.group("day"), "%Y%m%d")
        except ValueError:
            continue
        extension = Path(parsed.group("filename")).suffix.lower()
        media_info = MEDIA_TYPES.get(extension)
        if media_info is not None:
            return relative_path, media_info[1]
    return None, None
