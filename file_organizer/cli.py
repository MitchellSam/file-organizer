from __future__ import annotations

from pathlib import Path

import click
from rich.console import Console
from rich.rule import Rule

from file_organizer import classifier, db, deduplicator, migrator, organizer, reporter, scanner

_console = Console()


def _available_roots() -> list[Path]:
    import os
    import string
    if os.name == "nt":
        return [Path(f"{d}:\\") for d in string.ascii_uppercase if Path(f"{d}:\\").exists()]
    roots = [Path("/")]
    volumes = Path("/Volumes")
    if volumes.is_dir():
        roots += sorted(v for v in volumes.iterdir() if v.is_dir())
    return roots


def _pick_folder(
    start: Path | None = None,
    title: str = "Select a folder",
    allow_new: bool = False,
) -> Path | None:
    """Launch an interactive folder-picker TUI. Returns the chosen path, or None if cancelled.

    Controls:
      ↑↓         navigate the tree
      ← / →     collapse / expand a folder
      Enter      select the highlighted folder (or navigate if the path bar is focused)
      Esc        cancel
    Click a drive button to switch drives. Click the path bar to type a path directly.
    """
    from textual.app import App, ComposeResult
    from textual.binding import Binding
    from textual.containers import Horizontal
    from textual.widgets import Button, DirectoryTree, Footer, Header, Input, Label

    root = (start or Path.home()).resolve()
    drives = _available_roots()

    class _DirsOnly(DirectoryTree):
        def filter_paths(self, paths):
            return [p for p in paths if p.is_dir()]

    class _FolderPicker(App):
        CSS = """
        Label   { padding: 0 1; }
        #drives { height: auto; padding: 0 1; }
        Button.drive { min-width: 6; margin-right: 1; }
        Input   { margin: 0 1; }
        _DirsOnly { height: 1fr; }
        """
        BINDINGS = [
            Binding("escape", "cancel", "Cancel"),
            Binding("enter", "confirm", "Select", priority=True),
        ]

        def compose(self) -> ComposeResult:
            yield Header(show_clock=False)
            yield Label("[dim]↑↓ navigate · click/→ expand · ← collapse · Enter select · Esc cancel[/dim]")
            with Horizontal(id="drives"):
                for i, drive in enumerate(drives):
                    yield Button(str(drive), id=f"drive_{i}", classes="drive")
            yield Input(value=str(root), id="path_input")
            yield _DirsOnly(root, id="tree")
            yield Footer()

        def on_mount(self) -> None:
            self.title = title
            self._current_path: Path = root
            self.query_one("#tree").focus()

        def on_tree_node_highlighted(self, event) -> None:
            try:
                path = event.node.data.path
                if path and path.is_dir():
                    self._current_path = path
                    self.query_one(Input).value = str(path)
            except (AttributeError, TypeError):
                pass

        def on_button_pressed(self, event: Button.Pressed) -> None:
            if event.button.id and event.button.id.startswith("drive_"):
                idx = int(event.button.id.split("_")[1])
                drive = drives[idx]
                self.query_one(_DirsOnly).path = drive
                self._current_path = drive
                self.query_one(Input).value = str(drive)
                self.query_one(_DirsOnly).focus()

        def action_confirm(self) -> None:
            input_widget = self.query_one(Input)
            if input_widget.has_focus:
                p = Path(input_widget.value).expanduser().resolve()
                if p.is_dir():
                    self.query_one(_DirsOnly).path = p
                    self._current_path = p
                    self.query_one(_DirsOnly).focus()
                elif allow_new:
                    self.exit(p)
            else:
                self.exit(self._current_path)

        def action_cancel(self) -> None:
            self.exit(None)

    return _FolderPicker().run()


# ── Main menu TUI ─────────────────────────────────────────────────────────────

def _show_main_menu() -> str | None:
    """Show the main menu. Returns the selected action id, or None to exit."""
    from textual.app import App, ComposeResult
    from textual.binding import Binding
    from textual.widgets import Footer, Header, OptionList
    from textual.widgets.option_list import Option

    def _sep(label: str) -> Option:
        return Option(f"── {label} ──", disabled=True)

    MENU = [
        Option("Run full wizard  (scan → dedup → classify → organize → migrate)", id="full_wizard"),
        _sep("Pipeline steps"),
        Option("1 · Scan directories",       id="scan"),
        Option("2 · Deduplicate",            id="dedup"),
        Option("3 · Classify files",         id="classify"),
        Option("4 · Assign target paths",    id="organize"),
        Option("5 · Preview layout",         id="preview"),
        Option("6 · Migrate files",          id="migrate"),
        _sep("Data"),
        Option("View summary report",        id="report"),
        Option("Browse files",               id="browse_files"),
        Option("Browse duplicate groups",    id="browse_duplicates"),
        _sep(""),
        Option("Exit",                       id="exit"),
    ]

    class _Menu(App):
        BINDINGS = [
            Binding("escape", "quit_app", "Exit"),
            Binding("enter", "select_item", "Select", priority=True),
        ]

        def compose(self) -> ComposeResult:
            yield Header(show_clock=False)
            yield OptionList(*MENU, id="menu")
            yield Footer()

        def on_mount(self) -> None:
            self.title = "File Organizer"
            self.query_one(OptionList).focus()

        def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
            self.exit(event.option.id)

        def action_select_item(self) -> None:
            ol = self.query_one(OptionList)
            if ol.highlighted is not None:
                opt = ol.get_option_at_index(ol.highlighted)
                self.exit(opt.id)

        def action_quit_app(self) -> None:
            self.exit(None)

    result = _Menu().run()
    return result if isinstance(result, str) else None


# ── Data browser TUI ──────────────────────────────────────────────────────────

def _browse_table(title: str, rows: list, columns: list) -> None:
    """Show a list of rows in a scrollable, sortable DataTable."""
    from textual.app import App, ComposeResult
    from textual.binding import Binding
    from textual.widgets import DataTable, Footer, Header, Label

    class _TableApp(App):
        BINDINGS = [Binding("escape,q", "quit_app", "Close")]

        def compose(self) -> ComposeResult:
            yield Header(show_clock=False)
            yield Label(f"[dim]{len(rows)} row(s) · ↑↓ scroll · click a column header to sort · Esc/Q close[/dim]")
            yield DataTable(cursor_type="row")
            yield Footer()

        def on_mount(self) -> None:
            self.title = title
            table = self.query_one(DataTable)
            table.add_columns(*columns)
            for row in rows:
                table.add_row(*[str(v) if v is not None else "—" for v in row])
            table.focus()

        def action_quit_app(self) -> None:
            self.exit()

    _TableApp().run()


# ── Individual pipeline step helpers ─────────────────────────────────────────

def _step_scan(conn) -> None:
    _console.print("[bold cyan]Scan source directories[/bold cyan]")
    sources: list[Path] = []
    while True:
        _console.print("  [dim]Opening folder picker…[/dim]")
        picked = _pick_folder(title="Select source directory to scan")
        if picked is None:
            if not sources:
                _console.print("  [yellow]Select at least one source directory.[/yellow]")
                if not click.confirm("  Try again?", default=True):
                    return
                continue
            break
        sources.append(picked)
        _console.print(f"  [green]Added:[/green] {picked}")
        if not click.confirm("  Add another source directory?", default=False):
            break
    follow_symlinks = click.confirm("  Follow symbolic links?", default=False)
    _console.print()
    for source in sources:
        scanner.scan(source, conn, follow_symlinks=follow_symlinks)


def _step_dedup(conn) -> None:
    _console.print("[bold cyan]Deduplicate[/bold cyan]")
    perceptual = click.confirm("  Detect near-duplicate images (perceptual hashing)?", default=False)
    threshold = 10
    if perceptual:
        threshold = click.prompt("  Hamming distance threshold", default=10, type=int)
    dest_hint = None
    if click.confirm("  Set a destination drive hint (helps prefer canonicals already on that drive)?", default=False):
        _console.print("  [dim]Opening folder picker…[/dim]")
        dest_hint = _pick_folder(title="Select destination drive / folder hint")
    _console.print()
    deduplicator.run(conn, dest=dest_hint, perceptual=perceptual, threshold=threshold)


def _step_classify(conn) -> None:
    _console.print("[bold cyan]Classify[/bold cyan]")
    geocode = click.confirm("  Reverse-geocode GPS coordinates? (requires internet)", default=True)
    _console.print()
    classifier.run(conn, geocode=geocode)


def _step_organize(conn) -> None:
    _console.print("[bold cyan]Assign target paths[/bold cyan]")
    _console.print()
    organizer.run(conn)


def _step_preview(conn) -> None:
    _console.print("[bold cyan]Preview layout[/bold cyan]")
    _console.print()
    organizer.preview(conn)


def _step_migrate(conn) -> None:
    _console.print("[bold cyan]Migrate[/bold cyan]")
    dest_root: Path | None = None
    while True:
        _console.print("  [dim]Opening folder picker…[/dim]")
        dest_root = _pick_folder(title="Select migration destination", allow_new=True)
        if dest_root is None:
            if not click.confirm("  No destination selected — try again?", default=True):
                _console.print("[yellow]Migration cancelled.[/yellow]")
                return
            continue
        if not dest_root.exists():
            if click.confirm(f"  {dest_root} does not exist — create it?", default=True):
                dest_root.mkdir(parents=True)
                break
            continue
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
        _console.print("[yellow]Migration cancelled.[/yellow]")


def _run_full_wizard(conn) -> None:
    _console.print(Rule("[bold]Full Wizard[/bold]"))
    _console.print()

    _console.print("[bold cyan]Step 1 of 6 — Scan source directories[/bold cyan]")
    _step_scan(conn)

    _console.print()
    _console.print("[bold cyan]Step 2 of 6 — Deduplicate[/bold cyan]")
    _step_dedup(conn)

    _console.print()
    _console.print("[bold cyan]Step 3 of 6 — Classify[/bold cyan]")
    _step_classify(conn)

    _console.print()
    _console.print("[bold cyan]Step 4 of 6 — Assign target paths[/bold cyan]")
    _step_organize(conn)

    _console.print()
    _console.print("[bold cyan]Step 5 of 6 — Preview[/bold cyan]")
    if click.confirm("  Show proposed file tree?", default=True):
        _step_preview(conn)
    _console.print()
    reporter.run(conn)
    if not click.confirm("  Continue to migration?", default=False):
        _console.print("[yellow]Stopped before migration. Run 'migrate' when ready.[/yellow]")
        return

    _console.print()
    _console.print("[bold cyan]Step 6 of 6 — Migrate[/bold cyan]")
    _step_migrate(conn)


# ── Browse helpers ────────────────────────────────────────────────────────────

def _browse_files(conn) -> None:
    rows = conn.execute(
        "SELECT path, size, extension, category, status, migration_status FROM files ORDER BY path"
    ).fetchall()
    _browse_table(
        "Browse Files",
        [tuple(r) for r in rows],
        ["Path", "Size (B)", "Ext", "Category", "Status", "Migration"],
    )


def _browse_duplicates(conn) -> None:
    rows = conn.execute("""
        SELECT f.path, c.path, f.size, f.status
        FROM files f
        JOIN files c ON f.canonical_id = c.id
        WHERE f.status IN ('duplicate', 'near_duplicate')
        ORDER BY c.path, f.path
    """).fetchall()
    _browse_table(
        "Browse Duplicate Groups",
        [tuple(r) for r in rows],
        ["Duplicate", "Canonical", "Size (B)", "Type"],
    )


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
    """Interactive guided workflow — main menu with access to all pipeline steps and data views."""
    conn = db.connect(ctx.obj["db_path"])
    try:
        while True:
            action = _show_main_menu()
            if action is None or action == "exit":
                break

            _console.print()
            if action == "full_wizard":
                _run_full_wizard(conn)
            elif action == "scan":
                _step_scan(conn)
            elif action == "dedup":
                _step_dedup(conn)
            elif action == "classify":
                _step_classify(conn)
            elif action == "organize":
                _step_organize(conn)
            elif action == "preview":
                _step_preview(conn)
            elif action == "migrate":
                _step_migrate(conn)
            elif action == "report":
                reporter.run(conn)
            elif action == "browse_files":
                _browse_files(conn)
            elif action == "browse_duplicates":
                _browse_duplicates(conn)

            if action not in ("browse_files", "browse_duplicates"):
                _console.print()
                click.pause(info="  Press any key to return to the menu…")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
