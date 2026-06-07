from __future__ import annotations

from pathlib import Path

import click
from rich.console import Console
from rich.rule import Rule

from file_organizer import classifier, db, deduplicator, migrator, organizer, reporter, scanner

_console = Console()


@click.group(invoke_without_command=True)
@click.option(
    "--db-path",
    default="index.db",
    show_default=True,
    type=click.Path(),
    help="Path to the SQLite index database.",
)
@click.pass_context
def main(ctx: click.Context, db_path: str) -> None:
    """File organizer — index, deduplicate, and migrate files across drives."""
    ctx.ensure_object(dict)
    ctx.obj["db_path"] = Path(db_path)
    if ctx.invoked_subcommand is None:
        ctx.invoke(wizard)


@main.command()
@click.argument("source", type=click.Path(exists=True, file_okay=False, path_type=Path))
@click.option("--follow-symlinks", is_flag=True, default=False, help="Follow symbolic links.")
@click.pass_context
def scan(ctx: click.Context, source: Path, follow_symlinks: bool) -> None:
    """Index all files under SOURCE into the database."""
    conn = db.connect(ctx.obj["db_path"])
    try:
        scanner.scan(source, conn, follow_symlinks=follow_symlinks)
    finally:
        conn.close()


@main.command()
@click.option("--perceptual", is_flag=True, default=False, help="Also detect near-duplicate images via perceptual hashing.")
@click.option("--threshold", default=10, show_default=True, help="Max Hamming distance for perceptual near-duplicate detection.")
@click.option("--dest", type=click.Path(), default=None, help="Destination path — used to prefer canonicals on the same drive.")
@click.pass_context
def dedup(ctx: click.Context, perceptual: bool, threshold: int, dest: str | None) -> None:
    """Identify duplicate files and mark canonical copies."""
    conn = db.connect(ctx.obj["db_path"])
    try:
        deduplicator.run(conn, dest=Path(dest) if dest else None, perceptual=perceptual, threshold=threshold)
    finally:
        conn.close()


@main.command()
@click.option("--no-geocode", is_flag=True, default=False, help="Skip GPS reverse geocoding.")
@click.pass_context
def classify(ctx: click.Context, no_geocode: bool) -> None:
    """Classify canonical files: assign categories, extract dates and GPS."""
    conn = db.connect(ctx.obj["db_path"])
    try:
        classifier.run(conn, geocode=not no_geocode)
    finally:
        conn.close()


@main.command()
@click.pass_context
def organize(ctx: click.Context) -> None:
    """Assign target paths to classified canonical files (nothing moves)."""
    conn = db.connect(ctx.obj["db_path"])
    try:
        organizer.run(conn)
    finally:
        conn.close()


@main.command()
@click.pass_context
def preview(ctx: click.Context) -> None:
    """Print the proposed destination tree without moving any files."""
    conn = db.connect(ctx.obj["db_path"])
    try:
        organizer.preview(conn)
    finally:
        conn.close()


@main.command()
@click.argument("dest", type=click.Path(path_type=Path))
@click.option("--dry-run/--no-dry-run", default=True, show_default=True, help="Print what would happen without copying.")
@click.option(
    "--on-duplicate",
    type=click.Choice(["leave", "trash", "delete", "quarantine"]),
    default="leave",
    show_default=True,
    help="What to do when a file already exists at the destination.",
)
@click.pass_context
def migrate(ctx: click.Context, dest: Path, dry_run: bool, on_duplicate: str) -> None:
    """Copy canonical files to DEST. Defaults to --dry-run."""
    conn = db.connect(ctx.obj["db_path"])
    try:
        migrator.run(conn, dest_root=dest, on_duplicate=on_duplicate, dry_run=dry_run)
    finally:
        conn.close()


@main.command()
@click.pass_context
def report(ctx: click.Context) -> None:
    """Show a summary report of the current database state."""
    conn = db.connect(ctx.obj["db_path"])
    try:
        reporter.run(conn)
    finally:
        conn.close()


@main.command()
@click.pass_context
def wizard(ctx: click.Context) -> None:
    """Interactive guided workflow — walks through every phase with prompts."""
    _console.print(Rule("[bold]File Organizer[/bold]"))
    _console.print()

    conn = db.connect(ctx.obj["db_path"])
    try:
        # ── 1. SCAN ──────────────────────────────────────────────────────────
        _console.print("[bold cyan]Step 1 of 6 — Scan source directories[/bold cyan]")
        sources: list[Path] = []
        while True:
            raw = click.prompt("  Source path (blank when done)", default="", show_default=False)
            if not raw:
                if not sources:
                    _console.print("  [yellow]Add at least one source path.[/yellow]")
                    continue
                break
            p = Path(raw).expanduser().resolve()
            if not p.is_dir():
                _console.print(f"  [red]Not a directory:[/red] {p}")
                continue
            sources.append(p)
            _console.print(f"  [green]Added[/green] {p}")

        follow_symlinks = click.confirm("  Follow symbolic links?", default=False)
        _console.print()
        for source in sources:
            scanner.scan(source, conn, follow_symlinks=follow_symlinks)

        # ── 2. DEDUP ─────────────────────────────────────────────────────────
        _console.print()
        _console.print("[bold cyan]Step 2 of 6 — Deduplicate[/bold cyan]")
        perceptual = click.confirm("  Detect near-duplicate images (perceptual hashing)?", default=False)
        threshold = 10
        if perceptual:
            threshold = click.prompt("  Hamming distance threshold", default=10, type=int)
        raw_dest = click.prompt(
            "  Destination drive path — helps prefer canonicals already on that drive (blank to skip)",
            default="",
            show_default=False,
        )
        dest_hint = Path(raw_dest).expanduser() if raw_dest else None
        _console.print()
        deduplicator.run(conn, dest=dest_hint, perceptual=perceptual, threshold=threshold)

        # ── 3. CLASSIFY ──────────────────────────────────────────────────────
        _console.print()
        _console.print("[bold cyan]Step 3 of 6 — Classify[/bold cyan]")
        geocode = click.confirm("  Reverse-geocode GPS coordinates? (requires internet)", default=True)
        _console.print()
        classifier.run(conn, geocode=geocode)

        # ── 4. ORGANIZE ──────────────────────────────────────────────────────
        _console.print()
        _console.print("[bold cyan]Step 4 of 6 — Assign target paths[/bold cyan]")
        _console.print()
        organizer.run(conn)

        # ── 5. PREVIEW ───────────────────────────────────────────────────────
        _console.print()
        _console.print("[bold cyan]Step 5 of 6 — Preview[/bold cyan]")
        if click.confirm("  Show proposed file tree?", default=True):
            _console.print()
            organizer.preview(conn)
        _console.print()
        reporter.run(conn)
        if not click.confirm("  Continue to migration?", default=False):
            _console.print("[yellow]Stopped before migration. Run 'migrate' when ready.[/yellow]")
            return

        # ── 6. MIGRATE ───────────────────────────────────────────────────────
        _console.print()
        _console.print("[bold cyan]Step 6 of 6 — Migrate[/bold cyan]")
        while True:
            raw_root = click.prompt("  Destination path")
            dest_root = Path(raw_root).expanduser().resolve()
            if not dest_root.exists():
                if click.confirm(f"  {dest_root} does not exist — create it?", default=True):
                    dest_root.mkdir(parents=True)
                    break
            else:
                break

        on_dup = click.prompt(
            "  What to do when a file already exists at the destination",
            type=click.Choice(["leave", "trash", "delete", "quarantine"]),
            default="leave",
        )

        _console.print()
        _console.print("[dim]Dry run first...[/dim]")
        migrator.run(conn, dest_root=dest_root, on_duplicate=on_dup, dry_run=True)

        _console.print()
        if click.confirm("  Looks good — proceed with actual migration?", default=False):
            migrator.run(conn, dest_root=dest_root, on_duplicate=on_dup, dry_run=False)
            _console.print()
            reporter.run(conn)
            _console.print(Rule("[bold green]Done![/bold green]"))
        else:
            _console.print("[yellow]Migration cancelled. Run 'migrate' when ready.[/yellow]")

    finally:
        conn.close()
