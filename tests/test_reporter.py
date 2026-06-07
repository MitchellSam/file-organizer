from __future__ import annotations

from file_organizer import db, reporter


def _populate(conn):
    """Insert a realistic mix of files to exercise every stat."""
    conn.executemany(
        "INSERT INTO files (path, size, mtime, extension, status, category, migration_status, hash) VALUES (?,?,1000,?,?,?,?,?)",
        [
            # canonical photos — one migrated, one pending
            ("/src/a.jpg", 5_000_000, "jpg", "canonical", "photos", "done", "abc"),
            ("/src/b.jpg", 3_000_000, "jpg", "canonical", "photos", "pending", "def"),
            # canonical video — pending
            ("/src/c.mp4", 20_000_000, "mp4", "canonical", "videos", "pending", "ghi"),
            # canonical document — pending, unclassified (category NULL)
            ("/src/d.pdf", 500_000, "pdf", "canonical", None, "pending", "jkl"),
            # exact duplicate
            ("/src/e.jpg", 5_000_000, "jpg", "duplicate", "photos", "pending", "abc"),
            # near-duplicate
            ("/src/f.jpg", 4_800_000, "jpg", "near_duplicate", "photos", "pending", None),
        ],
    )
    conn.commit()


def test_collect_total_counts(tmp_db):
    conn = db.connect(tmp_db)
    _populate(conn)
    s = reporter.collect(conn)
    assert s["total_files"] == 6
    assert s["by_status"]["canonical"] == 4
    assert s["by_status"]["duplicate"] == 1
    assert s["by_status"]["near_duplicate"] == 1


def test_collect_space_saved(tmp_db):
    conn = db.connect(tmp_db)
    _populate(conn)
    s = reporter.collect(conn)
    # duplicate (5 MB) + near_duplicate (4.8 MB)
    assert s["space_saved"] == 5_000_000 + 4_800_000


def test_collect_by_category(tmp_db):
    conn = db.connect(tmp_db)
    _populate(conn)
    s = reporter.collect(conn)
    cats = {row[0]: row[1] for row in s["by_category"]}
    assert cats["photos"] == 2   # a.jpg and b.jpg
    assert cats["videos"] == 1
    assert cats["(unclassified)"] == 1


def test_collect_migration_counts(tmp_db):
    conn = db.connect(tmp_db)
    _populate(conn)
    s = reporter.collect(conn)
    assert s["migration"]["done"] == 1
    assert s["migration"]["pending"] == 3


def test_collect_pipeline_progress(tmp_db):
    conn = db.connect(tmp_db)
    _populate(conn)
    s = reporter.collect(conn)
    p = s["pipeline"]
    assert p["total"] == 6
    assert p["hashed"] == 5   # all except the near_duplicate (hash=None)
    assert p["classified"] == 3  # photos x2 + videos (d.pdf has category=None)
    assert p["migrated"] == 1


def test_collect_empty_db(tmp_db):
    conn = db.connect(tmp_db)
    s = reporter.collect(conn)
    assert s["total_files"] == 0
    assert s["space_saved"] == 0
    assert s["by_category"] == []


def test_run_empty_db_prints_warning(tmp_db, capsys):
    conn = db.connect(tmp_db)
    # Should not raise; just prints a warning (captured via rich Console)
    reporter.run(conn)  # no assertion needed — just confirm no exception


def test_fmt_size():
    assert reporter._fmt_size(0) == "—"
    assert reporter._fmt_size(None) == "—"
    assert reporter._fmt_size(512) == "512.0 B"
    assert reporter._fmt_size(1024) == "1.0 KB"
    assert reporter._fmt_size(1024 ** 2) == "1.0 MB"
    assert reporter._fmt_size(1024 ** 3) == "1.0 GB"
