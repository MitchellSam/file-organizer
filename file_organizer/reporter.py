from __future__ import annotations

import sqlite3

from rich.console import Console
from rich.rule import Rule
from rich.table import Table

console = Console()


def _fmt_size(n: int | None) -> str:
    if not n:
        return "—"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024:
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} PB"


def collect(conn: sqlite3.Connection) -> dict:
    """Query the DB and return a plain dict of stats — separated for testability."""
    # Total counts and sizes by status
    status_rows = conn.execute(
        "SELECT status, COUNT(*) AS n, COALESCE(SUM(size), 0) AS sz FROM files GROUP BY status"
    ).fetchall()
    by_status: dict[str, int] = {}
    size_by_status: dict[str, int] = {}
    for row in status_rows:
        by_status[row["status"]] = row["n"]
        size_by_status[row["status"]] = row["sz"]

    total_files = sum(by_status.values())
    total_size = sum(size_by_status.values())

    # Category breakdown (canonical files only)
    cat_rows = conn.execute(
        """SELECT COALESCE(category, '(unclassified)') AS cat,
                  COUNT(*) AS n,
                  COALESCE(SUM(size), 0) AS sz
           FROM files
           WHERE status = 'canonical'
           GROUP BY cat
           ORDER BY sz DESC"""
    ).fetchall()
    by_category = [(r["cat"], r["n"], r["sz"]) for r in cat_rows]

    # Migration status (canonical files only)
    mig_rows = conn.execute(
        """SELECT migration_status, COUNT(*) AS n
           FROM files
           WHERE status = 'canonical'
           GROUP BY migration_status"""
    ).fetchall()
    migration = {r["migration_status"]: r["n"] for r in mig_rows}

    # Pipeline progress counters
    pipeline = conn.execute(
        """SELECT
             COUNT(*)                                                              AS total,
             COUNT(hash)                                                           AS hashed,
             COUNT(CASE WHEN status='canonical' AND category IS NOT NULL THEN 1 END) AS classified,
             COUNT(CASE WHEN status='canonical' AND target_path IS NOT NULL THEN 1 END) AS organized,
             COUNT(CASE WHEN status='canonical' AND migration_status='done' THEN 1 END) AS migrated
           FROM files"""
    ).fetchone()

    space_saved = size_by_status.get("duplicate", 0) + size_by_status.get("near_duplicate", 0)

    return {
        "total_files": total_files,
        "total_size": total_size,
        "by_status": by_status,
        "size_by_status": size_by_status,
        "by_category": by_category,
        "migration": migration,
        "pipeline": dict(pipeline),
        "space_saved": space_saved,
    }


def run(conn: sqlite3.Connection) -> None:
    """Render a formatted report to the console."""
    if conn.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 0:
        console.print("[yellow]Database is empty. Run 'scan' first.[/yellow]")
        return

    s = collect(conn)

    console.print(Rule("[bold]File Organizer Report[/bold]"))
    console.print()

    # ── Overview by status ────────────────────────────────────────────────
    t = Table(title="Overview", show_lines=False, title_style="bold")
    t.add_column("Status", style="cyan")
    t.add_column("Files", justify="right")
    t.add_column("Size", justify="right")

    status_order = ["canonical", "duplicate", "near_duplicate", "pending"]
    for status in status_order:
        n = s["by_status"].get(status, 0)
        sz = s["size_by_status"].get(status, 0)
        label = status.replace("_", " ")
        t.add_row(label, f"{n:,}", _fmt_size(sz))

    t.add_section()
    t.add_row("[bold]Total[/bold]", f"[bold]{s['total_files']:,}[/bold]", f"[bold]{_fmt_size(s['total_size'])}[/bold]")
    console.print(t)

    if s["space_saved"]:
        console.print(f"  Space saved by deduplication: [green]{_fmt_size(s['space_saved'])}[/green]")
    console.print()

    # ── By category ──────────────────────────────────────────────────────
    if s["by_category"]:
        t2 = Table(title="Categories  (canonical files)", show_lines=False, title_style="bold")
        t2.add_column("Category", style="cyan")
        t2.add_column("Files", justify="right")
        t2.add_column("Size", justify="right")
        for cat, n, sz in s["by_category"]:
            t2.add_row(cat, f"{n:,}", _fmt_size(sz))
        console.print(t2)
        console.print()

    # ── Migration progress ────────────────────────────────────────────────
    t3 = Table(title="Migration  (canonical files)", show_lines=False, title_style="bold")
    t3.add_column("Status", style="cyan")
    t3.add_column("Files", justify="right")
    for status in ("done", "pending", "skipped"):
        n = s["migration"].get(status, 0)
        color = "green" if status == "done" else ("yellow" if status == "pending" else "dim")
        t3.add_row(f"[{color}]{status}[/{color}]", f"{n:,}")
    console.print(t3)
    console.print()

    # ── Pipeline progress ─────────────────────────────────────────────────
    p = s["pipeline"]
    console.print("[bold]Pipeline progress[/bold]")
    console.print(
        f"  Scanned [cyan]{p['total']:,}[/cyan]  "
        f"Hashed [cyan]{p['hashed']:,}[/cyan]  "
        f"Classified [cyan]{p['classified']:,}[/cyan]  "
        f"Organized [cyan]{p['organized']:,}[/cyan]  "
        f"Migrated [cyan]{p['migrated']:,}[/cyan]"
    )
    console.print()
