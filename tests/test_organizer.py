from __future__ import annotations

import json
from pathlib import Path

import pytest

from file_organizer import db, organizer


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _insert_canonical(
    conn,
    path: str,
    extension: str = "jpg",
    mtime: float = 1_686_000_000.0,  # 2023-06-06
    category: str = "photos",
    taken_at: str | None = "2023-06-15T14:30:00",
    geo_location: str | None = None,
    ai_tags: str | None = None,
) -> int:
    cur = conn.execute(
        """INSERT INTO files
           (path, size, mtime, extension, status, category, taken_at, geo_location, ai_tags)
           VALUES (?, 100, ?, ?, 'canonical', ?, ?, ?, ?)""",
        (path, mtime, extension, category, taken_at, geo_location, ai_tags),
    )
    conn.commit()
    return cur.lastrowid


# ---------------------------------------------------------------------------
# _build_target unit tests
# ---------------------------------------------------------------------------

def test_photos_target_dir_and_stem(tmp_db):
    conn = db.connect(tmp_db)
    _insert_canonical(conn, "/drives/a/IMG_001.jpg", taken_at="2023-06-15T14:30:00")
    row = conn.execute("SELECT * FROM files").fetchone()
    from datetime import datetime
    dt = datetime.fromisoformat("2023-06-15T14:30:00")
    target_dir, stem = organizer._build_target(row, dt)
    assert target_dir == "photos/2023/06"
    assert stem == "2023-06-15_143000"


def test_photos_target_includes_location(tmp_db):
    conn = db.connect(tmp_db)
    _insert_canonical(conn, "/a/x.jpg", geo_location="Central Park, New York")
    row = conn.execute("SELECT * FROM files").fetchone()
    from datetime import datetime
    dt = datetime.fromisoformat("2023-06-15T14:30:00")
    _, stem = organizer._build_target(row, dt)
    assert "central_park_new_york" in stem


def test_photos_target_includes_ai_tags(tmp_db):
    conn = db.connect(tmp_db)
    _insert_canonical(conn, "/a/x.jpg", ai_tags=json.dumps(["sunset", "beach"]))
    row = conn.execute("SELECT * FROM files").fetchone()
    from datetime import datetime
    dt = datetime.fromisoformat("2023-06-15T14:30:00")
    _, stem = organizer._build_target(row, dt)
    assert "sunset" in stem
    assert "beach" in stem


def test_videos_target(tmp_db):
    conn = db.connect(tmp_db)
    _insert_canonical(conn, "/a/clip.mp4", extension="mp4", category="videos")
    row = conn.execute("SELECT * FROM files").fetchone()
    from datetime import datetime
    dt = datetime.fromisoformat("2023-06-15T14:30:00")
    target_dir, stem = organizer._build_target(row, dt)
    assert target_dir == "videos/2023"
    assert stem == "2023-06-15_143000"


def test_documents_target(tmp_db):
    conn = db.connect(tmp_db)
    _insert_canonical(conn, "/a/Annual Report.pdf", extension="pdf", category="documents")
    row = conn.execute("SELECT * FROM files").fetchone()
    from datetime import datetime
    dt = datetime.fromisoformat("2023-06-15T14:30:00")
    target_dir, stem = organizer._build_target(row, dt)
    assert target_dir == "documents/2023"
    assert stem == "annual_report"


def test_tax_target(tmp_db):
    conn = db.connect(tmp_db)
    _insert_canonical(conn, "/a/Tax Return 2022.pdf", extension="pdf", category="tax")
    row = conn.execute("SELECT * FROM files").fetchone()
    from datetime import datetime
    dt = datetime.fromisoformat("2023-06-15T14:30:00")
    target_dir, stem = organizer._build_target(row, dt)
    assert target_dir == "documents/tax/2023"
    assert stem == "tax_return_2022"


def test_misc_target(tmp_db):
    conn = db.connect(tmp_db)
    _insert_canonical(conn, "/a/weird.xyz", extension="xyz", category="misc", taken_at=None)
    row = conn.execute("SELECT * FROM files").fetchone()
    from datetime import datetime
    dt = datetime.fromtimestamp(1_686_000_000.0)
    target_dir, stem = organizer._build_target(row, dt)
    assert target_dir == "misc"
    assert stem == "weird"


# ---------------------------------------------------------------------------
# run() integration tests
# ---------------------------------------------------------------------------

def test_run_assigns_target_path(tmp_path, tmp_db):
    conn = db.connect(tmp_db)
    _insert_canonical(conn, str(tmp_path / "photo.jpg"), taken_at="2023-06-15T14:30:00")
    organizer.run(conn)
    row = conn.execute("SELECT target_dir, target_filename, target_path FROM files").fetchone()
    assert row["target_dir"] == "photos/2023/06"
    assert row["target_filename"] == "2023-06-15_143000.jpg"
    assert row["target_path"] == "photos/2023/06/2023-06-15_143000.jpg"


def test_run_skips_unclassified(tmp_path, tmp_db):
    conn = db.connect(tmp_db)
    # Insert canonical with no category (not yet classified)
    conn.execute(
        "INSERT INTO files (path, size, mtime, extension, status) VALUES (?, 100, 1000, 'jpg', 'canonical')",
        (str(tmp_path / "unclassified.jpg"),),
    )
    conn.commit()
    organizer.run(conn)
    row = conn.execute("SELECT target_path FROM files").fetchone()
    assert row["target_path"] is None


def test_run_resolves_collisions(tmp_path, tmp_db):
    conn = db.connect(tmp_db)
    # Two photos with the same taken_at → same base stem → collision
    _insert_canonical(conn, str(tmp_path / "a.jpg"), taken_at="2023-06-15T14:30:00")
    _insert_canonical(conn, str(tmp_path / "b.jpg"), taken_at="2023-06-15T14:30:00")
    organizer.run(conn)
    paths = [r["target_path"] for r in conn.execute("SELECT target_path FROM files ORDER BY target_path")]
    assert len(set(paths)) == 2  # no duplicates
    assert paths[0] == "photos/2023/06/2023-06-15_143000.jpg"
    assert paths[1] == "photos/2023/06/2023-06-15_143000_001.jpg"


def test_run_is_idempotent(tmp_path, tmp_db):
    conn = db.connect(tmp_db)
    _insert_canonical(conn, str(tmp_path / "photo.jpg"), taken_at="2023-01-01T00:00:00")
    organizer.run(conn)
    first = conn.execute("SELECT target_path FROM files").fetchone()["target_path"]
    organizer.run(conn)
    second = conn.execute("SELECT target_path FROM files").fetchone()["target_path"]
    assert first == second


def test_run_date_falls_back_to_mtime(tmp_path, tmp_db):
    conn = db.connect(tmp_db)
    # 2022-06-01 — mid-year, unambiguously 2022 in any timezone
    mtime = 1_654_041_600.0
    _insert_canonical(conn, str(tmp_path / "photo.jpg"), mtime=mtime, taken_at=None)
    organizer.run(conn)
    row = conn.execute("SELECT target_dir FROM files").fetchone()
    assert "2022" in row["target_dir"]


# ---------------------------------------------------------------------------
# preview()
# ---------------------------------------------------------------------------

def test_preview_returns_file_count(tmp_path, tmp_db):
    conn = db.connect(tmp_db)
    _insert_canonical(conn, str(tmp_path / "photo.jpg"), taken_at="2023-06-15T14:30:00")
    _insert_canonical(conn, str(tmp_path / "clip.mp4"), extension="mp4", category="videos")
    organizer.run(conn)
    count = organizer.preview(conn)
    assert count == 2


def test_preview_no_paths_returns_zero(tmp_db):
    conn = db.connect(tmp_db)
    count = organizer.preview(conn)
    assert count == 0
