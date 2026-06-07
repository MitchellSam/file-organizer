from pathlib import Path

import pytest
from PIL import Image

from file_organizer import db, deduplicator, scanner


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def scanned_sample(tmp_db, sample_dir):
    """DB already scanned with the standard sample directory."""
    conn = db.connect(tmp_db)
    scanner.scan(sample_dir, conn)
    return conn, sample_dir


@pytest.fixture
def image_dir(tmp_path: Path) -> Path:
    """Two near-duplicate JPEGs (same image, q=95 vs q=60) and one clearly different image.

    Image design: 4×4 grid of 50×50 solid-color blocks. Mostly DC energy → stable pHash
    across JPEG quality levels (measured Hamming distance = 8 at q=95 vs q=60, vs 62 for invert).
    """
    from PIL import ImageOps

    src = tmp_path / "images"
    src.mkdir()

    palette = [
        (200, 50, 50), (50, 50, 200), (50, 200, 50), (200, 200, 50),
        (200, 50, 200), (50, 200, 200), (200, 200, 200), (50, 50, 50),
        (150, 100, 50), (100, 150, 50), (50, 100, 150), (100, 50, 150),
        (150, 50, 100), (50, 150, 100), (100, 100, 100), (180, 180, 60),
    ]
    img = Image.new("RGB", (200, 200))
    for bx in range(4):
        for by in range(4):
            color = palette[bx * 4 + by]
            for x in range(50):
                for y in range(50):
                    img.putpixel((bx * 50 + x, by * 50 + y), color)

    img.save(src / "high_quality.jpg", "JPEG", quality=95)   # larger file → quality winner
    img.save(src / "low_quality.jpg", "JPEG", quality=60)    # smaller file → near-dup loser

    # Inverted colors → pHash Hamming distance ~62 from original → clearly not a near-dup
    ImageOps.invert(img).save(src / "different.jpg", "JPEG", quality=95)

    return src


# ---------------------------------------------------------------------------
# Exact deduplication
# ---------------------------------------------------------------------------

def test_exact_dedup_marks_duplicates(scanned_sample):
    conn, _ = scanned_sample
    deduplicator.run(conn)

    duplicates = conn.execute("SELECT path FROM files WHERE status='duplicate'").fetchall()
    dup_names = {Path(r["path"]).name for r in duplicates}
    assert dup_names == {"vacation_copy.jpg", "report_backup.pdf"}


def test_exact_dedup_marks_unique_files_canonical(scanned_sample):
    conn, _ = scanned_sample
    deduplicator.run(conn)

    canonicals = conn.execute("SELECT path FROM files WHERE status='canonical'").fetchall()
    canonical_names = {Path(r["path"]).name for r in canonicals}
    assert canonical_names == {"vacation.jpg", "other.jpg", "report.pdf"}


def test_exact_dedup_duplicate_has_canonical_id(scanned_sample):
    conn, _ = scanned_sample
    deduplicator.run(conn)

    dup = conn.execute(
        "SELECT canonical_id FROM files WHERE status='duplicate' LIMIT 1"
    ).fetchone()
    assert dup["canonical_id"] is not None


def test_exact_dedup_is_idempotent(scanned_sample):
    conn, _ = scanned_sample
    stats1 = deduplicator.run(conn)
    stats2 = deduplicator.run(conn)
    assert stats1 == stats2


def test_exact_dedup_canonical_prefers_shorter_path(tmp_db, tmp_path):
    short = tmp_path / "a" / "file.txt"
    long_ = tmp_path / "a" / "b" / "c" / "file.txt"
    short.parent.mkdir(parents=True)
    long_.parent.mkdir(parents=True)
    short.write_bytes(b"identical content here")
    long_.write_bytes(b"identical content here")

    conn = db.connect(tmp_db)
    scanner.scan(tmp_path, conn)
    deduplicator.run(conn)

    canonical = conn.execute("SELECT path FROM files WHERE status='canonical'").fetchone()
    assert Path(canonical["path"]) == short


def test_exact_dedup_cross_drive(tmp_db, tmp_path):
    """Duplicate found across two separately scanned directories."""
    drive1 = tmp_path / "drive1"
    drive2 = tmp_path / "drive2"
    drive1.mkdir()
    drive2.mkdir()
    drive1.joinpath("photo.jpg").write_bytes(b"shared content bytes here")
    drive2.joinpath("photo_renamed.jpg").write_bytes(b"shared content bytes here")

    conn = db.connect(tmp_db)
    scanner.scan(drive1, conn)
    scanner.scan(drive2, conn)
    stats = deduplicator.run(conn)

    assert stats["exact_groups"] == 1
    assert stats["exact_duplicates"] == 1


def test_exact_dedup_no_false_positives(tmp_db, tmp_path):
    """Files with different content are never marked as duplicates."""
    (tmp_path / "a.txt").write_bytes(b"content A")
    (tmp_path / "b.txt").write_bytes(b"content B")
    (tmp_path / "c.txt").write_bytes(b"content C")

    conn = db.connect(tmp_db)
    scanner.scan(tmp_path, conn)
    stats = deduplicator.run(conn)

    assert stats["exact_groups"] == 0
    assert stats["exact_duplicates"] == 0
    canonicals = conn.execute("SELECT COUNT(*) FROM files WHERE status='canonical'").fetchone()[0]
    assert canonicals == 3


# ---------------------------------------------------------------------------
# Perceptual (near-duplicate) deduplication
# ---------------------------------------------------------------------------

def test_perceptual_dedup_finds_near_duplicates(tmp_db, image_dir):
    conn = db.connect(tmp_db)
    scanner.scan(image_dir, conn)
    deduplicator.run(conn)  # exact pass first
    stats = deduplicator.run(conn, perceptual=True, threshold=10)

    assert stats["near_dup_groups"] >= 1
    assert stats["near_duplicates"] >= 1


def test_perceptual_dedup_keeps_higher_quality(tmp_db, image_dir):
    conn = db.connect(tmp_db)
    scanner.scan(image_dir, conn)
    deduplicator.run(conn, perceptual=True, threshold=10)

    canonical = conn.execute(
        "SELECT path FROM files WHERE status='canonical' AND path LIKE '%high_quality%'"
    ).fetchone()
    near_dup = conn.execute(
        "SELECT path FROM files WHERE status='near_duplicate' AND path LIKE '%low_quality%'"
    ).fetchone()

    assert canonical is not None, "high_quality.jpg should be canonical"
    assert near_dup is not None, "low_quality.jpg should be marked near_duplicate"


def test_perceptual_dedup_does_not_group_different_images(tmp_db, image_dir):
    conn = db.connect(tmp_db)
    scanner.scan(image_dir, conn)
    deduplicator.run(conn, perceptual=True, threshold=10)

    # different.jpg is a solid green image — should not be near-dup of the gradient images
    different = conn.execute(
        "SELECT status FROM files WHERE path LIKE '%different%'"
    ).fetchone()
    assert different["status"] == "canonical"


def test_perceptual_dedup_is_idempotent(tmp_db, image_dir):
    conn = db.connect(tmp_db)
    scanner.scan(image_dir, conn)
    stats1 = deduplicator.run(conn, perceptual=True, threshold=10)
    stats2 = deduplicator.run(conn, perceptual=True, threshold=10)
    assert stats1 == stats2
