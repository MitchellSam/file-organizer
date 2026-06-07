from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path

import exifread
from geopy.exc import GeocoderTimedOut, GeocoderUnavailable
from geopy.geocoders import Nominatim
from rich.console import Console
from rich.progress import BarColumn, MofNCompleteColumn, Progress, SpinnerColumn, TimeRemainingColumn

console = Console()

_PHOTO_EXTS = {
    "jpg", "jpeg", "png", "gif", "heic", "heif", "tiff", "tif",
    "bmp", "webp", "raw", "cr2", "nef", "arw", "dng", "orf", "rw2", "sr2",
}
_VIDEO_EXTS = {
    "mp4", "mov", "avi", "mkv", "m4v", "wmv", "flv", "webm",
    "3gp", "ts", "mts", "m2ts", "mpg", "mpeg", "vob", "ogv",
}
_DOC_EXTS = {
    "pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "md",
    "rtf", "odt", "ods", "odp", "csv", "pages", "numbers", "keynote",
    "epub", "html", "htm",
}
_TAX_PATTERNS = {"tax", "w2", "w-2", "1099", "receipt", "invoice", "statement", "irs"}


def _classify(path: Path, extension: str) -> str:
    ext = extension.lower()
    if ext in _PHOTO_EXTS:
        return "photos"
    if ext in _VIDEO_EXTS:
        return "videos"
    if ext in _DOC_EXTS:
        name = path.stem.lower()
        if any(p in name for p in _TAX_PATTERNS):
            return "tax"
        return "documents"
    return "misc"


def _to_decimal(values_tag, ref: str) -> float:
    ratios = values_tag.values
    d = ratios[0].num / ratios[0].den
    m = ratios[1].num / ratios[1].den
    s = ratios[2].num / ratios[2].den
    result = d + m / 60 + s / 3600
    if ref.strip() in ("S", "W"):
        result = -result
    return result


def _extract_exif(path: Path, mtime: float) -> tuple[str, float | None, float | None]:
    """Return (taken_at ISO string, lat, lon). Falls back to mtime if no EXIF date."""
    try:
        with open(path, "rb") as f:
            tags = exifread.process_file(f, details=False)
    except (OSError, PermissionError):
        return datetime.fromtimestamp(mtime).isoformat(), None, None

    taken_at = None
    for tag in ("EXIF DateTimeOriginal", "EXIF DateTimeDigitized", "Image DateTime"):
        if tag in tags:
            try:
                dt = datetime.strptime(str(tags[tag]), "%Y:%m:%d %H:%M:%S")
                taken_at = dt.isoformat()
                break
            except ValueError:
                pass

    if taken_at is None:
        taken_at = datetime.fromtimestamp(mtime).isoformat()

    lat = lon = None
    lat_ref = tags.get("GPS GPSLatitudeRef")
    lat_vals = tags.get("GPS GPSLatitude")
    lon_ref = tags.get("GPS GPSLongitudeRef")
    lon_vals = tags.get("GPS GPSLongitude")

    if all([lat_ref, lat_vals, lon_ref, lon_vals]):
        try:
            lat = _to_decimal(lat_vals, str(lat_ref))
            lon = _to_decimal(lon_vals, str(lon_ref))
        except (ZeroDivisionError, IndexError, AttributeError):
            lat = lon = None

    return taken_at, lat, lon


_geolocator: Nominatim | None = None


def _get_geolocator() -> Nominatim:
    global _geolocator
    if _geolocator is None:
        _geolocator = Nominatim(user_agent="file-organizer/0.1")
    return _geolocator


def _reverse_geocode(lat: float, lon: float) -> str | None:
    try:
        result = _get_geolocator().reverse((lat, lon), language="en", timeout=10)
        if result is None:
            return None
        addr = result.raw.get("address", {})
        parts = []
        for key in ("city", "town", "village", "county", "state", "country"):
            if key in addr and addr[key]:
                parts.append(addr[key])
                if len(parts) == 2:
                    break
        return ", ".join(parts) if parts else None
    except (GeocoderTimedOut, GeocoderUnavailable, Exception):
        return None


def run(conn: sqlite3.Connection, geocode: bool = True) -> dict:
    """Classify all canonical files: assign category, extract dates and GPS."""
    rows = conn.execute(
        "SELECT id, path, extension, mtime FROM files WHERE status = 'canonical'"
    ).fetchall()

    stats = {"classified": 0, "geocoded": 0, "errors": 0}

    with Progress(
        SpinnerColumn(),
        "[progress.description]{task.description}",
        BarColumn(),
        MofNCompleteColumn(),
        TimeRemainingColumn(),
        console=console,
    ) as p:
        task = p.add_task("Classifying...", total=len(rows))
        for row in rows:
            path = Path(row["path"])
            try:
                category = _classify(path, row["extension"] or "")
                taken_at, lat, lon = _extract_exif(path, row["mtime"])
                geo_location = None
                if geocode and lat is not None and lon is not None:
                    geo_location = _reverse_geocode(lat, lon)
                    if geo_location:
                        stats["geocoded"] += 1
                conn.execute(
                    "UPDATE files SET category=?, taken_at=?, geo_location=? WHERE id=?",
                    (category, taken_at, geo_location, row["id"]),
                )
                stats["classified"] += 1
            except Exception as exc:
                console.print(f"[yellow]warn[/yellow] {path}: {exc}")
                stats["errors"] += 1
            p.advance(task)

    conn.commit()
    console.print(
        f"[green]Done.[/green] classified={stats['classified']} "
        f"geocoded={stats['geocoded']} errors={stats['errors']}"
    )
    return stats