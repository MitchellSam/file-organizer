from __future__ import annotations

import sqlite3
from collections import defaultdict
from pathlib import Path

import imagehash
import pybktree
from PIL import Image
from rich.console import Console
from rich.progress import BarColumn, MofNCompleteColumn, Progress, SpinnerColumn, TimeRemainingColumn
from rich.table import Table

console = Console()

IMAGE_EXTS = {"jpg", "jpeg", "png", "heic", "heif", "tiff", "tif", "bmp", "webp"}


class _UnionFind:
    def __init__(self) -> None:
        self._parent: dict = {}

    def find(self, x):
        if x not in self._parent:
            self._parent[x] = x
        if self._parent[x] != x:
            self._parent[x] = self.find(self._parent[x])
        return self._parent[x]

    def union(self, x, y) -> None:
        px, py = self.find(x), self.find(y)
        if px != py:
            self._parent[px] = py

    def groups(self) -> dict:
        result: dict = {}
        for x in self._parent:
            result.setdefault(self.find(x), []).append(x)
        return result


def run(
    conn: sqlite3.Connection,
    dest: Path | None = None,
    perceptual: bool = False,
    threshold: int = 10,
) -> dict:
    """Mark duplicate files in the DB and print a summary report."""
    stats = _exact_dedup(conn, dest)
    if perceptual:
        stats.update(_perceptual_dedup(conn, threshold))
    _print_report(stats)
    return stats


# ---------------------------------------------------------------------------
# Exact deduplication
# ---------------------------------------------------------------------------

def _pick_canonical(files: list[sqlite3.Row], dest: Path | None) -> sqlite3.Row:
    """From a list of identical files, pick the best canonical copy.

    Prefers a file on the same drive as dest (minimises copy distance),
    then falls back to shortest path.
    """
    if dest is not None:
        dest_anchor = Path(dest).resolve().anchor
        same_drive = [f for f in files if Path(f["path"]).anchor == dest_anchor]
        if same_drive:
            return min(same_drive, key=lambda f: len(f["path"]))
    return min(files, key=lambda f: len(f["path"]))


def _exact_dedup(conn: sqlite3.Connection, dest: Path | None) -> dict:
    cur = conn.cursor()

    # Reset so dedup is idempotent across re-runs (e.g. after scanning a new drive)
    cur.execute("UPDATE files SET status='pending', canonical_id=NULL")
    conn.commit()

    dup_groups = cur.execute("""
        SELECT hash
        FROM files
        WHERE hash IS NOT NULL
        GROUP BY hash
        HAVING COUNT(*) > 1
    """).fetchall()

    stats: dict = {"exact_groups": 0, "exact_duplicates": 0, "exact_bytes_reclaimable": 0}

    for group in dup_groups:
        files = cur.execute(
            "SELECT * FROM files WHERE hash = ?", (group["hash"],)
        ).fetchall()

        canonical = _pick_canonical(files, dest)
        cur.execute(
            "UPDATE files SET status='canonical', canonical_id=NULL WHERE id=?",
            (canonical["id"],),
        )
        for f in files:
            if f["id"] != canonical["id"]:
                cur.execute(
                    "UPDATE files SET status='duplicate', canonical_id=? WHERE id=?",
                    (canonical["id"], f["id"]),
                )
                stats["exact_duplicates"] += 1
                stats["exact_bytes_reclaimable"] += f["size"]
        stats["exact_groups"] += 1

    cur.execute("UPDATE files SET status='canonical' WHERE status='pending'")
    conn.commit()
    return stats


# ---------------------------------------------------------------------------
# Perceptual (near-duplicate) deduplication
# ---------------------------------------------------------------------------

def _compute_phash(path: Path) -> tuple[str | None, int]:
    """Open the image once and return (phash_hex, pixel_count)."""
    try:
        with Image.open(path) as img:
            ph = str(imagehash.phash(img))
            w, h = img.size
            return ph, w * h
    except Exception:
        return None, 0


def _pixel_count(path: Path) -> int:
    try:
        with Image.open(path) as img:
            w, h = img.size
            return w * h
    except Exception:
        return 0


def _perceptual_dedup(conn: sqlite3.Connection, threshold: int) -> dict:
    cur = conn.cursor()
    stats: dict = {"near_dup_groups": 0, "near_duplicates": 0, "near_bytes_reclaimable": 0}

    ext_placeholders = ",".join("?" * len(IMAGE_EXTS))

    # ── Phase 1: compute pHash (+ cache pixel counts to avoid re-opening later) ──
    to_hash = cur.execute(
        f"SELECT id, path, size FROM files WHERE status='canonical' AND phash IS NULL"
        f" AND extension IN ({ext_placeholders})",
        tuple(IMAGE_EXTS),
    ).fetchall()

    quality_cache: dict[int, tuple[int, int]] = {}  # id -> (pixel_count, file_size)

    if to_hash:
        with Progress(
            SpinnerColumn(), "[progress.description]{task.description}",
            BarColumn(), MofNCompleteColumn(), TimeRemainingColumn(),
            console=console,
        ) as p:
            task = p.add_task("Computing perceptual hashes...", total=len(to_hash))
            for row in to_hash:
                ph, px = _compute_phash(Path(row["path"]))
                quality_cache[row["id"]] = (px, row["size"])
                cur.execute("UPDATE files SET phash=? WHERE id=?", (ph, row["id"]))
                p.advance(task)
        conn.commit()

    rows = cur.execute(
        f"SELECT id, path, size, phash FROM files"
        f" WHERE status='canonical' AND phash IS NOT NULL"
        f" AND extension IN ({ext_placeholders})",
        tuple(IMAGE_EXTS),
    ).fetchall()

    if len(rows) < 2:
        return stats

    # ── Phase 2: quality-score images that were already hashed in a prior run ──
    unscored = [row for row in rows if row["id"] not in quality_cache]
    if unscored:
        with Progress(
            SpinnerColumn(), "[progress.description]{task.description}",
            BarColumn(), MofNCompleteColumn(), TimeRemainingColumn(),
            console=console,
        ) as p:
            task = p.add_task("Scoring image quality...", total=len(unscored))
            for row in unscored:
                quality_cache[row["id"]] = (_pixel_count(Path(row["path"])), row["size"])
                p.advance(task)

    # ── Phase 3: build BK-tree and find near-duplicate pairs ──
    phash_to_ids: dict[str, list[int]] = defaultdict(list)
    id_to_row: dict[int, sqlite3.Row] = {}
    for row in rows:
        phash_to_ids[row["phash"]].append(row["id"])
        id_to_row[row["id"]] = row

    unique_phashes = list(phash_to_ids.keys())

    def hamming(a: str, b: str) -> int:
        return imagehash.hex_to_hash(a) - imagehash.hex_to_hash(b)

    edges: set[tuple[int, int]] = set()
    with Progress(
        SpinnerColumn(), "[progress.description]{task.description}",
        BarColumn(), MofNCompleteColumn(), TimeRemainingColumn(),
        console=console,
    ) as p:
        task = p.add_task("Building near-duplicate index...", total=len(unique_phashes))
        tree = pybktree.BKTree(hamming, unique_phashes)
        for ph in unique_phashes:
            ids = phash_to_ids[ph]
            for i in range(len(ids)):
                for j in range(i + 1, len(ids)):
                    edges.add((ids[i], ids[j]))
            for _dist, neighbor_ph in tree.find(ph, threshold):
                if neighbor_ph == ph:
                    continue
                for id1 in phash_to_ids[ph]:
                    for id2 in phash_to_ids[neighbor_ph]:
                        edges.add((min(id1, id2), max(id1, id2)))
            p.advance(task)

    if not edges:
        return stats

    # ── Phase 4: union-find → mark near-duplicates ──
    uf = _UnionFind()
    for id1, id2 in edges:
        uf.union(id1, id2)

    for _root, members in uf.groups().items():
        if len(members) < 2:
            continue
        ranked = sorted(
            members,
            key=lambda fid: quality_cache.get(fid, (0, id_to_row[fid]["size"])),
            reverse=True,
        )
        canonical_id = ranked[0]
        for fid in ranked[1:]:
            cur.execute(
                "UPDATE files SET status='near_duplicate', canonical_id=? WHERE id=?",
                (canonical_id, fid),
            )
            stats["near_duplicates"] += 1
            stats["near_bytes_reclaimable"] += id_to_row[fid]["size"]
        stats["near_dup_groups"] += 1

    conn.commit()
    return stats


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------

def _fmt_bytes(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024:
            return f"{n:.1f} {unit}"
        n /= 1024  # type: ignore[assignment]
    return f"{n:.1f} PB"


def _print_report(stats: dict) -> None:
    table = Table(title="Deduplication Report")
    table.add_column("Metric")
    table.add_column("Value", justify="right")
    table.add_row("Exact duplicate groups", str(stats.get("exact_groups", 0)))
    table.add_row("Exact duplicate files", str(stats.get("exact_duplicates", 0)))
    table.add_row("Space reclaimable (exact)", _fmt_bytes(stats.get("exact_bytes_reclaimable", 0)))
    if "near_dup_groups" in stats:
        table.add_row("Near-duplicate groups", str(stats["near_dup_groups"]))
        table.add_row("Near-duplicate files", str(stats["near_duplicates"]))
        table.add_row("Space reclaimable (near)", _fmt_bytes(stats.get("near_bytes_reclaimable", 0)))
    console.print(table)
