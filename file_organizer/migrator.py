from __future__ import annotations

import hashlib
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

from rich.console import Console
from rich.progress import BarColumn, MofNCompleteColumn, Progress, SpinnerColumn, TimeRemainingColumn

console = Console()


def _sha256(path: Path) -> str | None:
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest()
    except (OSError, PermissionError):
        return None


def _handle_existing(dest: Path, dest_root: Path, on_duplicate: str) -> bool:
    """Handle a file that already exists at *dest*.

    Returns True if the caller should proceed with the copy, False to skip.
    """
    if on_duplicate == "leave":
        return False

    if on_duplicate == "delete":
        dest.unlink()
        return True

    # 'trash' and 'quarantine' both move the conflicting file to a holding area
    # under dest_root so nothing is permanently lost.
    holding = dest_root / ".file_organizer_trash"
    holding.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    shutil.move(str(dest), str(holding / f"{dest.stem}_{ts}{dest.suffix}"))
    return True


def run(
    conn: sqlite3.Connection,
    dest_root: Path,
    on_duplicate: str = "leave",
    dry_run: bool = True,
) -> dict:
    """Copy canonical files to *dest_root* using their assigned target_path.

    When *dry_run* is True (the default), nothing is copied — the proposed
    operations are printed instead.
    """
    rows = conn.execute(
        """SELECT id, path, hash, target_path
           FROM files
           WHERE status = 'canonical'
             AND target_path IS NOT NULL
             AND migration_status = 'pending'"""
    ).fetchall()

    stats = {"copied": 0, "skipped": 0, "verified": 0, "errors": 0}

    label = "Dry run" if dry_run else "Migrating"
    with Progress(
        SpinnerColumn(),
        "[progress.description]{task.description}",
        BarColumn(),
        MofNCompleteColumn(),
        TimeRemainingColumn(),
        console=console,
    ) as p:
        task = p.add_task(f"{label}...", total=len(rows))
        for row in rows:
            src = Path(row["path"])
            dest = dest_root / row["target_path"]

            if dry_run:
                console.print(f"  [dim]would copy[/dim] {src}\n            → {dest}")
                stats["copied"] += 1
                p.advance(task)
                continue

            if not src.exists():
                console.print(f"[yellow]missing[/yellow] {src}")
                stats["errors"] += 1
                p.advance(task)
                continue

            if dest.exists():
                proceed = _handle_existing(dest, dest_root, on_duplicate)
                if not proceed:
                    conn.execute(
                        "UPDATE files SET migration_status='skipped' WHERE id=?", (row["id"],)
                    )
                    stats["skipped"] += 1
                    p.advance(task)
                    continue

            dest.parent.mkdir(parents=True, exist_ok=True)
            try:
                shutil.copy2(str(src), str(dest))
                dest_hash = _sha256(dest)
                if dest_hash is not None and row["hash"] is not None and dest_hash != row["hash"]:
                    console.print(f"[red]hash mismatch[/red] {dest} — removing")
                    dest.unlink()
                    stats["errors"] += 1
                else:
                    conn.execute(
                        "UPDATE files SET migration_status='done', path=? WHERE id=?",
                        (str(dest), row["id"]),
                    )
                    stats["copied"] += 1
                    if dest_hash is not None:
                        stats["verified"] += 1
            except (OSError, PermissionError) as exc:
                console.print(f"[yellow]error[/yellow] {src}: {exc}")
                stats["errors"] += 1

            p.advance(task)

    if not dry_run:
        conn.commit()

    verb = "would copy" if dry_run else "copied"
    console.print(
        f"[green]Done.[/green] {verb}={stats['copied']} "
        f"skipped={stats['skipped']} verified={stats['verified']} errors={stats['errors']}"
    )
    return stats
