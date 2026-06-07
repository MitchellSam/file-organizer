import time
from pathlib import Path

import pytest

from file_organizer import db, scanner


def test_scan_indexes_all_files(tmp_db, sample_dir):
    conn = db.connect(tmp_db)
    stats = scanner.scan(sample_dir, conn)

    names = {Path(r["path"]).name for r in conn.execute("SELECT path FROM files")}
    assert stats["walked"] == 5
    assert "vacation.jpg" in names
    assert "report.pdf" in names


def test_scan_hashes_duplicate_size_files(tmp_db, sample_dir):
    conn = db.connect(tmp_db)
    scanner.scan(sample_dir, conn)

    hashed = conn.execute("SELECT path, hash FROM files WHERE hash IS NOT NULL").fetchall()
    vacation_hashes = [r["hash"] for r in hashed if "vacation" in r["path"]]

    # Both vacation files share a size — both must be hashed and match
    assert len(vacation_hashes) == 2
    assert vacation_hashes[0] == vacation_hashes[1]


def test_scan_skips_hashing_unique_size_files(tmp_db, tmp_path):
    (tmp_path / "a.txt").write_bytes(b"x")
    (tmp_path / "b.txt").write_bytes(b"xx")
    (tmp_path / "c.txt").write_bytes(b"xxx")

    conn = db.connect(tmp_db)
    scanner.scan(tmp_path, conn)

    unhashed = conn.execute("SELECT COUNT(*) FROM files WHERE hash IS NULL").fetchone()[0]
    assert unhashed == 3  # all sizes unique — none hashed


def test_scan_is_resumable(tmp_db, sample_dir):
    conn = db.connect(tmp_db)
    stats1 = scanner.scan(sample_dir, conn)
    stats2 = scanner.scan(sample_dir, conn)

    assert stats2["inserted"] == 0
    assert stats2["skipped"] == stats1["walked"]


def test_scan_updates_modified_file(tmp_db, tmp_path):
    f = tmp_path / "file.txt"
    f.write_bytes(b"original content here")
    dupe = tmp_path / "dupe.txt"
    dupe.write_bytes(b"original content here")  # same size → gets hashed

    conn = db.connect(tmp_db)
    scanner.scan(tmp_path, conn)

    original_hash = conn.execute(
        "SELECT hash FROM files WHERE path = ?", (str(f),)
    ).fetchone()["hash"]
    assert original_hash is not None

    # Overwrite with different content, bump mtime
    time.sleep(0.05)
    f.write_bytes(b"completely different!!")

    scanner.scan(tmp_path, conn)

    new_hash = conn.execute(
        "SELECT hash FROM files WHERE path = ?", (str(f),)
    ).fetchone()["hash"]
    assert new_hash != original_hash


def test_scan_skips_symlinks_by_default(tmp_db, tmp_path):
    real = tmp_path / "real.txt"
    real.write_bytes(b"content")
    link = tmp_path / "link.txt"
    link.symlink_to(real)

    conn = db.connect(tmp_db)
    scanner.scan(tmp_path, conn, follow_symlinks=False)

    names = {Path(r["path"]).name for r in conn.execute("SELECT path FROM files")}
    assert "real.txt" in names
    assert "link.txt" not in names


def test_scan_cross_drive_dedup(tmp_db, tmp_path):
    """Scanning two separate directories finds cross-directory duplicates."""
    drive1 = tmp_path / "drive1"
    drive2 = tmp_path / "drive2"
    drive1.mkdir()
    drive2.mkdir()

    (drive1 / "photo.jpg").write_bytes(b"shared image bytes here")
    (drive2 / "photo_renamed.jpg").write_bytes(b"shared image bytes here")

    conn = db.connect(tmp_db)
    scanner.scan(drive1, conn)
    scanner.scan(drive2, conn)

    hashed = conn.execute("SELECT hash FROM files WHERE hash IS NOT NULL").fetchall()
    hashes = [r["hash"] for r in hashed]
    assert len(hashes) == 2
    assert hashes[0] == hashes[1]
