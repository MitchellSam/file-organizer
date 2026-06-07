from __future__ import annotations

from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import piexif
import pytest
from PIL import Image

from file_organizer import classifier, db


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _insert_canonical(conn, path: str, extension: str = "jpg", mtime: float = 1_000_000.0) -> int:
    cur = conn.execute(
        "INSERT INTO files (path, size, mtime, extension, status) VALUES (?, 100, ?, ?, 'canonical')",
        (path, mtime, extension),
    )
    conn.commit()
    return cur.lastrowid


def _make_jpeg(path: Path, date_str: str | None = None, lat: float | None = None, lon: float | None = None) -> None:
    """Save a minimal JPEG, optionally embedding EXIF DateTimeOriginal and/or GPS."""
    img = Image.new("RGB", (10, 10), color=(100, 150, 200))
    exif_dict: dict = {"0th": {}, "Exif": {}, "GPS": {}, "1st": {}}

    if date_str:
        exif_dict["Exif"][piexif.ExifIFD.DateTimeOriginal] = date_str.encode()

    if lat is not None and lon is not None:
        def to_dms(v: float) -> tuple:
            v = abs(v)
            d = int(v)
            m = int((v - d) * 60)
            s = round(((v - d) * 60 - m) * 60 * 100)
            return ((d, 1), (m, 1), (s, 100))

        exif_dict["GPS"] = {
            piexif.GPSIFD.GPSLatitudeRef: b"N" if lat >= 0 else b"S",
            piexif.GPSIFD.GPSLatitude: to_dms(lat),
            piexif.GPSIFD.GPSLongitudeRef: b"E" if lon >= 0 else b"W",
            piexif.GPSIFD.GPSLongitude: to_dms(lon),
        }

    img.save(path, "JPEG", exif=piexif.dump(exif_dict))


# ---------------------------------------------------------------------------
# Category classification
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("ext,expected", [
    ("jpg", "photos"),
    ("jpeg", "photos"),
    ("png", "photos"),
    ("cr2", "photos"),
    ("mp4", "videos"),
    ("mov", "videos"),
    ("mkv", "videos"),
    ("pdf", "documents"),
    ("docx", "documents"),
    ("txt", "documents"),
    ("xyz", "misc"),
    ("", "misc"),
])
def test_classify_by_extension(ext, expected):
    path = Path(f"somefile.{ext}" if ext else "somefile")
    assert classifier._classify(path, ext) == expected


def test_classify_tax_by_filename():
    assert classifier._classify(Path("tax_2023.pdf"), "pdf") == "tax"
    assert classifier._classify(Path("1099_interest.pdf"), "pdf") == "tax"
    assert classifier._classify(Path("w2_income.pdf"), "pdf") == "tax"
    assert classifier._classify(Path("invoice_jan.pdf"), "pdf") == "tax"
    # Normal document should not be classified as tax
    assert classifier._classify(Path("resume.pdf"), "pdf") == "documents"


# ---------------------------------------------------------------------------
# EXIF date extraction
# ---------------------------------------------------------------------------

def test_exif_date_extracted(tmp_path):
    jpeg = tmp_path / "photo.jpg"
    _make_jpeg(jpeg, date_str="2023:06:15 14:30:00")
    taken_at, lat, lon = classifier._extract_exif(jpeg, mtime=0.0)
    assert taken_at == "2023-06-15T14:30:00"
    assert lat is None
    assert lon is None


def test_exif_date_fallback_to_mtime(tmp_path):
    txt = tmp_path / "notes.txt"
    txt.write_text("hello")
    mtime = 1_700_000_000.0
    taken_at, lat, lon = classifier._extract_exif(txt, mtime=mtime)
    expected = datetime.fromtimestamp(mtime).isoformat()
    assert taken_at == expected
    assert lat is None and lon is None


def test_exif_missing_date_falls_back_to_mtime(tmp_path):
    # JPEG with no DateTimeOriginal tag
    jpeg = tmp_path / "nodatephoto.jpg"
    _make_jpeg(jpeg)  # no date_str
    mtime = 1_600_000_000.0
    taken_at, lat, lon = classifier._extract_exif(jpeg, mtime=mtime)
    expected = datetime.fromtimestamp(mtime).isoformat()
    assert taken_at == expected


# ---------------------------------------------------------------------------
# GPS extraction
# ---------------------------------------------------------------------------

def test_gps_coordinates_extracted(tmp_path):
    jpeg = tmp_path / "gps_photo.jpg"
    _make_jpeg(jpeg, date_str="2023:07:04 10:00:00", lat=40.7128, lon=-74.0060)
    taken_at, lat, lon = classifier._extract_exif(jpeg, mtime=0.0)
    assert taken_at == "2023-07-04T10:00:00"
    assert lat is not None and abs(lat - 40.7128) < 0.01
    assert lon is not None and abs(lon - (-74.0060)) < 0.01


# ---------------------------------------------------------------------------
# run() integration
# ---------------------------------------------------------------------------

def test_run_classifies_only_canonicals(tmp_path, tmp_db):
    conn = db.connect(tmp_db)
    src = tmp_path / "src"
    src.mkdir()

    jpeg = src / "photo.jpg"
    _make_jpeg(jpeg, date_str="2023:01:01 12:00:00")

    other = src / "dupe.jpg"
    other.write_bytes(b"duplicate bytes")

    canon_id = _insert_canonical(conn, str(jpeg), extension="jpg")
    # Insert a duplicate (not canonical)
    conn.execute(
        "INSERT INTO files (path, size, mtime, extension, status, canonical_id) VALUES (?, 100, 1000, 'jpg', 'duplicate', ?)",
        (str(other), canon_id),
    )
    conn.commit()

    stats = classifier.run(conn, geocode=False)
    assert stats["classified"] == 1

    row = conn.execute("SELECT category, taken_at FROM files WHERE id=?", (canon_id,)).fetchone()
    assert row["category"] == "photos"
    assert row["taken_at"] == "2023-01-01T12:00:00"

    # Duplicate should have no category set
    dupe = conn.execute("SELECT category FROM files WHERE status='duplicate'").fetchone()
    assert dupe["category"] is None


def test_geocode_disabled_skips_reverse_lookup(tmp_path, tmp_db):
    conn = db.connect(tmp_db)
    src = tmp_path / "src"
    src.mkdir()

    jpeg = src / "gps.jpg"
    _make_jpeg(jpeg, date_str="2023:07:04 10:00:00", lat=40.7128, lon=-74.0060)
    _insert_canonical(conn, str(jpeg), extension="jpg")

    stats = classifier.run(conn, geocode=False)
    assert stats["geocoded"] == 0
    row = conn.execute("SELECT geo_location FROM files WHERE status='canonical'").fetchone()
    assert row["geo_location"] is None


def test_geocode_calls_reverse_geocoder(tmp_path, tmp_db):
    conn = db.connect(tmp_db)
    src = tmp_path / "src"
    src.mkdir()

    jpeg = src / "gps.jpg"
    _make_jpeg(jpeg, date_str="2023:07:04 10:00:00", lat=40.7128, lon=-74.0060)
    _insert_canonical(conn, str(jpeg), extension="jpg")

    with patch("file_organizer.classifier._reverse_geocode", return_value="New York, United States") as mock_geo:
        stats = classifier.run(conn, geocode=True)

    mock_geo.assert_called_once()
    assert stats["geocoded"] == 1
    row = conn.execute("SELECT geo_location FROM files WHERE status='canonical'").fetchone()
    assert row["geo_location"] == "New York, United States"
