from __future__ import annotations

import hashlib
import os
import sqlite3
from pathlib import Path

from rich.console import Console
from rich.progress import (
    BarColumn,
    MofNCompleteColumn,
    Progress,
    SpinnerColumn,
    TimeRemainingColumn,
)

console = Console()

# Directories that should never be walked
_SKIP_DIRS = {"$RECYCLE.BIN", "System Volume Information", ".Spotlight-V100", ".fseventsd"}


def _sha256(path: Path) -> str | None:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()
    except (PermissionError, OSError):
        return None


def scan(source: Path, conn: sqlite3.Connection, follow_symlinks: bool = False) -> dict:
    """Walk *source*, upsert file metadata into *conn*, then hash potential duplicates.

    Returns a dict of counts: walked, inserted, updated, skipped, errors, hashed.
    """
    source = source.resolve()
    stats = {"walked": 0, "inserted": 0, "updated": 0, "skipped": 0, "errors": 0, "hashed": 0}

    console.print(f"[bold]Scanning[/bold] {source}")

    # Phase 1: walk the directory tree and collect (path, size, mtime, extension)
    records: list[tuple[str, int, float, str]] = []
    with Progress(SpinnerColumn(), "[progress.description]{task.description}", console=console) as p:
        task = p.add_task("Walking...", total=None)
        for dirpath, dirnames, filenames in os.walk(source, followlinks=follow_symlinks):
            dirnames[:] = [
                d for d in dirnames if d not in _SKIP_DIRS and not d.startswith(".")
            ]
            for name in filenames:
                if name.startswith("."):
                    continue
                filepath = Path(dirpath) / name
                if not follow_symlinks and filepath.is_symlink():
                    continue
                try:
                    st = filepath.stat()
                    ext = filepath.suffix.lower().lstrip(".")
                    records.append((str(filepath), st.st_size, st.st_mtime, ext))
                    stats["walked"] += 1
                    p.update(task, description=f"Walking... {stats['walked']} files")
                except (PermissionError, OSError) as exc:
                    console.print(f"[yellow]skip[/yellow] {filepath}: {exc}")
                    stats["errors"] += 1

    console.print(f"Found {stats['walked']} files")

    # Phase 2: upsert records (no hashing yet)
    cur = conn.cursor()
    for path, size, mtime, ext in records:
        row = cur.execute("SELECT id, mtime FROM files WHERE path = ?", (path,)).fetchone()
        if row is None:
            cur.execute(
                "INSERT INTO files (path, size, mtime, extension) VALUES (?, ?, ?, ?)",
                (path, size, mtime, ext),
            )
            stats["inserted"] += 1
        elif row["mtime"] != mtime:
            # File changed on disk — reset all derived fields
            cur.execute(
                """UPDATE files
                   SET size=?, mtime=?, extension=?, hash=NULL, phash=NULL,
                       status='pending', category=NULL, canonical_id=NULL,
                       target_dir=NULL, target_filename=NULL, target_path=NULL,
                       migration_status='pending'
                   WHERE path=?""",
                (size, mtime, ext, path),
            )
            stats["updated"] += 1
        else:
            stats["skipped"] += 1
    conn.commit()

    # Phase 3: hash only files whose size appears more than once in the DB.
    # Files with a unique size cannot be exact duplicates — skip hashing them.
    dup_size_rows = cur.execute(
        "SELECT size FROM files WHERE hash IS NULL GROUP BY size HAVING COUNT(*) > 1"
    ).fetchall()
    dup_sizes = tuple(row["size"] for row in dup_size_rows)

    to_hash: list[tuple[int, str]] = []
    if dup_sizes:
        placeholders = ",".join("?" * len(dup_sizes))
        to_hash = [
            (row["id"], row["path"])
            for row in cur.execute(
                f"SELECT id, path FROM files WHERE hash IS NULL AND size IN ({placeholders})",
                dup_sizes,
            )
        ]

    if to_hash:
        with Progress(
            SpinnerColumn(),
            "[progress.description]{task.description}",
            BarColumn(),
            MofNCompleteColumn(),
            TimeRemainingColumn(),
            console=console,
        ) as p:
            task = p.add_task("Hashing potential duplicates...", total=len(to_hash))
            for file_id, path in to_hash:
                digest = _sha256(Path(path))
                if digest:
                    cur.execute("UPDATE files SET hash=? WHERE id=?", (digest, file_id))
                    stats["hashed"] += 1
                else:
                    stats["errors"] += 1
                p.advance(task)
        conn.commit()

    console.print(
        f"[green]Done.[/green] "
        f"inserted={stats['inserted']} updated={stats['updated']} "
        f"skipped={stats['skipped']} hashed={stats['hashed']} errors={stats['errors']}"
    )
    return stats
