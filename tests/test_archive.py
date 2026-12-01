from __future__ import annotations

from pathlib import Path
import hashlib

import pytest

from lineviewer.archive import (
    ArchiveReader,
    ArchiveUnavailableError,
    UnsafeMediaReferenceError,
)


def test_discovers_groups_parses_messages_and_deduplicates_zip_copies(
    archive_root: Path,
) -> None:
    groups = ArchiveReader(archive_root).scan()

    assert [group.group_id for group in groups] == ["Group2", "Group1"]
    group = next(group for group in groups if group.group_id == "Group1")
    assert group.display_name == "Factory Team"
    assert len(group.messages) == 11
    assert [message.message_id for message in group.messages] == [
        "m1",
        "m5",
        "before-boundary",
        "at-boundary",
        "m2",
        "m3",
        "m4",
        "m6",
        "m7",
        "m8",
        "m9",
    ]
    assert group.messages[0].text == "<script>alert(1)</script>"
    assert group.messages[4].timestamp.strftime("%Y-%m-%d %H:%M") == "2026-11-30 08:15"
    assert group.messages[4].timestamp.tzname() == "Asia/Bangkok"


def test_archive_day_boundary_sender_snapshot_and_missing_attachment(
    archive_root: Path,
) -> None:
    group = next(
        group for group in ArchiveReader(archive_root).scan()
        if group.group_id == "Group1"
    )
    messages = {message.message_id: message for message in group.messages}

    assert messages["before-boundary"].archive_day.isoformat() == "2026-11-29"
    assert messages["at-boundary"].archive_day.isoformat() == "2026-11-30"
    assert messages["m6"].sender == "Alice"
    assert messages["m6"].profile_snapshot_id == 77
    assert messages["m9"].media_type == "file"
    assert messages["m9"].media_status == "source_missing"


def test_reads_media_from_loose_files_and_zip_without_extracting(
    archive_root: Path,
) -> None:
    archive_file = archive_root / "Group1" / "LINE_20261130.zip"
    before_zip = hashlib.sha256(archive_file.read_bytes()).digest()
    before_files = sorted(path.relative_to(archive_root) for path in archive_root.rglob("*"))
    reader = ArchiveReader(archive_root)

    loose, loose_type = reader.read_media(
        "Group1", "LINE_20261130/pic/m2.jpg"
    )
    zipped, zip_type = reader.read_media(
        "Group1", "LINE_20261130/pic/m3.jpg"
    )

    assert (loose, loose_type) == (b"loose-image", "image/jpeg")
    assert (zipped, zip_type) == (b"zip-image", "image/jpeg")
    assert sorted(path.relative_to(archive_root) for path in archive_root.rglob("*")) == before_files
    assert hashlib.sha256(archive_file.read_bytes()).digest() == before_zip


@pytest.mark.parametrize(
    ("group_id", "path"),
    [
        ("../Group1", "LINE_20261130/pic/m2.jpg"),
        ("Group1", "../outside.jpg"),
        ("Group1", "LINE_20261130/pic/../../outside.jpg"),
        ("Group1", "LINE_20261340/pic/m2.jpg"),
        ("Group1", "LINE_20261130/pic/%2e%2e.jpg"),
    ],
)
def test_rejects_unsafe_media_references(
    archive_root: Path, group_id: str, path: str
) -> None:
    with pytest.raises(UnsafeMediaReferenceError):
        ArchiveReader(archive_root).read_media(group_id, path)


def test_missing_archive_root_is_reported(tmp_path: Path) -> None:
    with pytest.raises(ArchiveUnavailableError, match="configured archive root"):
        ArchiveReader(tmp_path / "missing").scan()
