from __future__ import annotations

import json
import re
import sqlite3
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from rich.console import Console
from rich.progress import BarColumn, MofNCompleteColumn, Progress, SpinnerColumn, TimeRemainingColumn
from rich.tree import Tree

console = Console()


def _safe_name(s: str, max_len: int = 40) -> str:
    """Lowercase, collapse non-alphanumeric runs to underscores."""
    result = re.sub(r"[^a-zA-Z0-9]+", "_", s).strip("_").lower()
    return (result or "file")[:max_len]


def _parse_date(taken_at: str | None, mtime: float) -> datetime:
    if taken_at:
        try:
            return datetime.fromisoformat(taken_at)
        except ValueError:
            pass
    return datetime.fromtimestamp(mtime)


def _build_target(row: sqlite3.Row, dt: datetime) -> tuple[str, str]:
    """Return (target_dir, base_stem_without_ext) for a canonical file."""
    category = row["category"] or "misc"
    year = dt.strftime("%Y")
    month = dt.strftime("%m")
    date_prefix = dt.strftime("%Y-%m-%d_%H%M%S")

    if category == "photos":
        parts = [date_prefix]
        if row["geo_location"]:
            parts.append(_safe_name(row["geo_location"]))
        if row["ai_tags"]:
            try:
                for tag in json.loads(row["ai_tags"])[:3]:
                    safe = _safe_name(tag)
                    if safe:
                        parts.append(safe)
            except (json.JSONDecodeError, TypeError):
                pass
        return f"photos/{year}/{month}", "_".join(parts)

    if category == "videos":
        return f"videos/{year}", date_prefix

    if category == "tax":
        stem = _safe_name(Path(row["path"]).stem)
        return f"documents/tax/{year}", stem

    if category == "documents":
        stem = _safe_name(Path(row["path"]).stem)
        return f"documents/{year}", stem

    # misc or anything unknown
    return "misc", Path(row["path"]).stem


def run(conn: sqlite3.Connection) -> dict:
    """Assign target_dir / target_filename / target_path to all classified canonicals."""
    rows = conn.execute(
        """SELECT id, path, extension, mtime, taken_at, category, geo_location, ai_tags
           FROM files
           WHERE status = 'canonical' AND category IS NOT NULL"""
    ).fetchall()

    stats = {"assigned": 0, "collisions": 0, "skipped": 0}
    assigned: set[str] = set()

    # Pre-load already-assigned target paths from a previous run to avoid
    # re-using paths that belong to files not in this batch (e.g. already migrated).
    for existing in conn.execute("SELECT target_path FROM files WHERE target_path IS NOT NULL"):
        if existing["target_path"]:
            assigned.add(existing["target_path"])

    # Reset target columns for files we are about to (re-)assign.
    conn.execute(
        "UPDATE files SET target_dir=NULL, target_filename=NULL, target_path=NULL "
        "WHERE status='canonical' AND category IS NOT NULL"
    )
    assigned.clear()

    with Progress(
        SpinnerColumn(),
        "[progress.description]{task.description}",
        BarColumn(),
        MofNCompleteColumn(),
        TimeRemainingColumn(),
        console=console,
    ) as p:
        task = p.add_task("Organizing...", total=len(rows))
        for row in rows:
            dt = _parse_date(row["taken_at"], row["mtime"])
            target_dir, base_stem = _build_target(row, dt)
            ext = (row["extension"] or "").lower()
            dot_ext = f".{ext}" if ext else ""

            filename = base_stem + dot_ext
            target_path = f"{target_dir}/{filename}"

            if target_path in assigned:
                for i in range(1, 10_000):
                    filename = f"{base_stem}_{i:03d}{dot_ext}"
                    target_path = f"{target_dir}/{filename}"
                    if target_path not in assigned:
                        break
                stats["collisions"] += 1

            assigned.add(target_path)
            conn.execute(
                "UPDATE files SET target_dir=?, target_filename=?, target_path=? WHERE id=?",
                (target_dir, filename, target_path, row["id"]),
            )
            stats["assigned"] += 1
            p.advance(task)

    conn.commit()
    console.print(
        f"[green]Done.[/green] assigned={stats['assigned']} collisions_resolved={stats['collisions']}"
    )
    return stats


def preview(conn: sqlite3.Connection) -> int:
    """Print a Rich tree of the proposed migration. Returns the file count."""
    rows = conn.execute(
        "SELECT target_dir, target_filename FROM files WHERE target_path IS NOT NULL ORDER BY target_path"
    ).fetchall()

    if not rows:
        console.print(
            "[yellow]No target paths assigned yet. "
            "Run 'classify' then 'organize' first.[/yellow]"
        )
        return 0

    groups: dict[str, list[str]] = defaultdict(list)
    for row in rows:
        groups[row["target_dir"]].append(row["target_filename"])

    root = Tree("[bold].[/bold]")
    nodes: dict[str, Tree] = {}

    def get_branch(dir_path: str) -> Tree:
        if dir_path in nodes:
            return nodes[dir_path]
        parts = dir_path.split("/")
        if len(parts) == 1:
            branch = root.add(f"[blue]{parts[0]}/[/blue]")
        else:
            parent = get_branch("/".join(parts[:-1]))
            branch = parent.add(f"[blue]{parts[-1]}/[/blue]")
        nodes[dir_path] = branch
        return branch

    for dir_path in sorted(groups):
        branch = get_branch(dir_path)
        for filename in sorted(groups[dir_path]):
            branch.add(filename)

    console.print(root)
    total = len(rows)
    console.print(
        f"\n[green]{total}[/green] files across "
        f"[green]{len(groups)}[/green] directories"
    )
    return total
