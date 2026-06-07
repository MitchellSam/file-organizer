from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from file_organizer import db, migrator


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_CONTENT = b"sample file content for migration tests"


def _insert_ready(conn, src: Path, target_path: str, hash_val: str | None = None) -> int:
    """Insert a canonical file that is ready to be migrated."""
    cur = conn.execute(
        """INSERT INTO files
           (path, size, mtime, extension, status, target_path, migration_status, hash)
           VALUES (?, ?, 1000.0, 'jpg', 'canonical', ?, 'pending', ?)""",
        (str(src), len(_CONTENT), target_path, hash_val),
    )
    conn.commit()
    return cur.lastrowid


def _make_src(path: Path, content: bytes = _CONTENT) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return path


# ---------------------------------------------------------------------------
# Dry run
# ---------------------------------------------------------------------------

def test_dry_run_copies_nothing(tmp_path, tmp_db):
    conn = db.connect(tmp_db)
    src = _make_src(tmp_path / "src" / "photo.jpg")
    dest_root = tmp_path / "dest"
    _insert_ready(conn, src, "photos/2023/06/photo.jpg")

    stats = migrator.run(conn, dest_root=dest_root, dry_run=True)

    assert stats["copied"] == 1
    assert not (dest_root / "photos/2023/06/photo.jpg").exists()
    # migration_status not updated during dry run
    row = conn.execute("SELECT migration_status FROM files").fetchone()
    assert row["migration_status"] == "pending"


# ---------------------------------------------------------------------------
# Successful copy
# ---------------------------------------------------------------------------

def test_copies_file_to_dest(tmp_path, tmp_db):
    conn = db.connect(tmp_db)
    src = _make_src(tmp_path / "src" / "photo.jpg")
    dest_root = tmp_path / "dest"
    _insert_ready(conn, src, "photos/2023/06/photo.jpg")

    stats = migrator.run(conn, dest_root=dest_root, dry_run=False)

    assert stats["copied"] == 1
    assert stats["errors"] == 0
    dest = dest_root / "photos/2023/06/photo.jpg"
    assert dest.exists()
    assert dest.read_bytes() == _CONTENT


def test_creates_nested_dest_dirs(tmp_path, tmp_db):
    conn = db.connect(tmp_db)
    src = _make_src(tmp_path / "src" / "doc.pdf")
    dest_root = tmp_path / "dest"
    _insert_ready(conn, src, "documents/tax/2023/doc.pdf")

    migrator.run(conn, dest_root=dest_root, dry_run=False)

    assert (dest_root / "documents/tax/2023/doc.pdf").exists()


def test_marks_migration_status_done(tmp_path, tmp_db):
    conn = db.connect(tmp_db)
    src = _make_src(tmp_path / "src" / "photo.jpg")
    dest_root = tmp_path / "dest"
    file_id = _insert_ready(conn, src, "photos/2023/06/photo.jpg")

    migrator.run(conn, dest_root=dest_root, dry_run=False)

    row = conn.execute("SELECT migration_status FROM files WHERE id=?", (file_id,)).fetchone()
    assert row["migration_status"] == "done"


def test_only_migrates_pending_files(tmp_path, tmp_db):
    conn = db.connect(tmp_db)
    src = _make_src(tmp_path / "src" / "photo.jpg")
    dest_root = tmp_path / "dest"
    file_id = _insert_ready(conn, src, "photos/2023/06/photo.jpg")
    conn.execute("UPDATE files SET migration_status='done' WHERE id=?", (file_id,))
    conn.commit()

    stats = migrator.run(conn, dest_root=dest_root, dry_run=False)

    assert stats["copied"] == 0


def test_verifies_sha256_post_copy(tmp_path, tmp_db):
    import hashlib
    conn = db.connect(tmp_db)
    src = _make_src(tmp_path / "src" / "photo.jpg")
    dest_root = tmp_path / "dest"
    correct_hash = hashlib.sha256(_CONTENT).hexdigest()
    _insert_ready(conn, src, "photos/2023/06/photo.jpg", hash_val=correct_hash)

    stats = migrator.run(conn, dest_root=dest_root, dry_run=False)

    assert stats["verified"] == 1
    assert stats["errors"] == 0


def test_hash_mismatch_removes_dest_and_records_error(tmp_path, tmp_db):
    conn = db.connect(tmp_db)
    src = _make_src(tmp_path / "src" / "photo.jpg")
    dest_root = tmp_path / "dest"
    # Store a wrong hash in the DB
    _insert_ready(conn, src, "photos/2023/06/photo.jpg", hash_val="deadbeef" * 8)

    stats = migrator.run(conn, dest_root=dest_root, dry_run=False)

    assert stats["errors"] == 1
    assert stats["copied"] == 0
    assert not (dest_root / "photos/2023/06/photo.jpg").exists()


def test_missing_source_records_error(tmp_path, tmp_db):
    conn = db.connect(tmp_db)
    dest_root = tmp_path / "dest"
    # src path does not exist on disk
    _insert_ready(conn, tmp_path / "src" / "ghost.jpg", "photos/2023/06/ghost.jpg")

    stats = migrator.run(conn, dest_root=dest_root, dry_run=False)

    assert stats["errors"] == 1
    assert stats["copied"] == 0


# ---------------------------------------------------------------------------
# on_duplicate modes
# ---------------------------------------------------------------------------

def test_on_duplicate_leave_skips(tmp_path, tmp_db):
    conn = db.connect(tmp_db)
    src = _make_src(tmp_path / "src" / "photo.jpg")
    dest_root = tmp_path / "dest"
    dest = dest_root / "photos/2023/06/photo.jpg"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(b"existing content")
    _insert_ready(conn, src, "photos/2023/06/photo.jpg")

    stats = migrator.run(conn, dest_root=dest_root, on_duplicate="leave", dry_run=False)

    assert stats["skipped"] == 1
    assert dest.read_bytes() == b"existing content"  # untouched


def test_on_duplicate_delete_overwrites(tmp_path, tmp_db):
    conn = db.connect(tmp_db)
    src = _make_src(tmp_path / "src" / "photo.jpg")
    dest_root = tmp_path / "dest"
    dest = dest_root / "photos/2023/06/photo.jpg"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(b"old content")
    _insert_ready(conn, src, "photos/2023/06/photo.jpg")

    stats = migrator.run(conn, dest_root=dest_root, on_duplicate="delete", dry_run=False)

    assert stats["copied"] == 1
    assert dest.read_bytes() == _CONTENT


def test_on_duplicate_quarantine_moves_to_trash_dir(tmp_path, tmp_db):
    conn = db.connect(tmp_db)
    src = _make_src(tmp_path / "src" / "photo.jpg")
    dest_root = tmp_path / "dest"
    dest = dest_root / "photos/2023/06/photo.jpg"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(b"conflicting content")
    _insert_ready(conn, src, "photos/2023/06/photo.jpg")

    stats = migrator.run(conn, dest_root=dest_root, on_duplicate="quarantine", dry_run=False)

    assert stats["copied"] == 1
    trash_dir = dest_root / ".file_organizer_trash"
    assert trash_dir.exists()
    trashed = list(trash_dir.iterdir())
    assert len(trashed) == 1
    assert trashed[0].read_bytes() == b"conflicting content"


def test_on_duplicate_trash_moves_to_trash_dir(tmp_path, tmp_db):
    conn = db.connect(tmp_db)
    src = _make_src(tmp_path / "src" / "photo.jpg")
    dest_root = tmp_path / "dest"
    dest = dest_root / "photos/2023/06/photo.jpg"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(b"old")
    _insert_ready(conn, src, "photos/2023/06/photo.jpg")

    stats = migrator.run(conn, dest_root=dest_root, on_duplicate="trash", dry_run=False)

    assert stats["copied"] == 1
    assert (dest_root / ".file_organizer_trash").exists()
