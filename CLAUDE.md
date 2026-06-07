# CLAUDE.md — file-organizer

A cross-platform CLI tool for indexing, deduplicating, and organizing files across multiple hard drives and storage devices. Built in Python, packaged with `uv`.

## Commands

```bash
# Install dependencies
uv sync

# Run the CLI
uv run file-organizer <subcommand> [options]

# Subcommands
uv run file-organizer scan <source_path>       # Index a drive/directory
uv run file-organizer dedup [--perceptual]     # Detect duplicates
uv run file-organizer classify                 # Categorize files, extract metadata
uv run file-organizer tag [--tagger local|claude]  # AI tag photos/docs (optional)
uv run file-organizer preview                  # Show proposed target structure
uv run file-organizer migrate <dest_path> [--dry-run] [--on-duplicate leave|trash|delete|quarantine]

# Run tests
uv run pytest
uv run pytest tests/test_scanner.py           # Single test file
uv run pytest -k "test_dedup"                 # Single test by name

# Lint / format
uv run ruff check .
uv run ruff format .
```

## Architecture

The pipeline is strictly linear. Each phase reads from and writes to a central SQLite database (`index.db`). Phases can be re-run independently and are resume-safe.

```
scan → dedup → classify → [tag] → preview → migrate
         ↑ all state lives in SQLite
```

### Phase modules

- **`scanner.py`** — Walks source directories, computes SHA-256 hashes, writes to `files` table. Two-pass hashing: group by size first, only hash files that share a size with another (skips hashing unique-size files). Resume-safe: skips paths already in DB with matching `mtime`.
- **`deduplicator.py`** — Groups files by `hash` for exact duplicates. Optionally computes pHash (perceptual hash) via `imagehash` and uses a BK-tree (`pybktree`) to find near-duplicates within a Hamming distance threshold. Canonical copy selection: prefer same drive as destination (fewer bytes to move), then shortest path.
- **`classifier.py`** — Assigns `category` (photos, videos, documents, tax, downloads, misc) by extension/MIME. Extracts EXIF date via `exifread`; falls back to `mtime`. Reverse-geocodes GPS coords to place names via `geopy`.
- **`tagger.py`** — Optional AI tagging. Supports local models via Ollama (`llava`, `moondream`) or Claude vision API. Produces `ai_tags` JSON array stored in DB. Only runs on canonical files.
- **`organizer.py`** — Assigns `target_dir` and `target_filename` to each canonical file. Filename construction priority: `[date]_[geo_location]_[ai_tags].[ext]`. Handles collisions with `_001` counter suffix. Writes `target_path` to DB — nothing moves yet.
- **`migrator.py`** — Reads `target_path` from DB, copies files, verifies SHA-256 post-copy, logs result. Handles `--on-duplicate` flag. Default is `--dry-run` on first invocation.
- **`db.py`** — Schema definition and migrations. Single source of truth for the SQLite schema.
- **`cli.py`** — `click`-based entry point wiring all subcommands. Textual TUI for long-running operations (scan, migrate).

### SQLite schema (core columns)

```sql
files(
  id, path, size, mtime, hash, phash,
  extension, category,
  canonical_id,       -- FK to files.id; NULL if this file is canonical
  status,             -- 'canonical' | 'duplicate' | 'near_duplicate'
  ai_tags,            -- JSON array e.g. ["beach", "sunset"]
  geo_location,       -- reverse-geocoded string e.g. "Central Park, New York"
  target_dir,
  target_filename,
  target_path,        -- computed: target_dir + target_filename
  migration_status    -- 'pending' | 'done' | 'skipped'
)
```

### Cross-platform rules

- Use `pathlib.Path` everywhere — never string-concatenate paths.
- Drive roots differ: `C:\` on Windows, `/Volumes/Name` on Mac. Abstract behind a `Source` config object; auto-detect by `os.name`.
- Normalize paths to lowercase before collision checks (HFS+ and NTFS are case-insensitive by default).
- Skip symlinks by default; `--follow-symlinks` opts in.
- Catch `PermissionError` on all file operations — log and skip, never crash.

### Duplicate detection tiers

| Tier | Method | Applies to |
|---|---|---|
| Exact | SHA-256 hash match | All files |
| Near | pHash + BK-tree, configurable Hamming threshold | Images only, opt-in via `--perceptual` |

For near-duplicate groups, the highest-quality copy is canonical: rank by `(width × height)` descending, then `file_size` descending.

### Target filename format

```
photos/YYYY/MM/YYYY-MM-DD_HHMMSS[_location][_tag1_tag2].ext
documents/tax/YYYY/normalized_filename.pdf
videos/YYYY/YYYY-MM-DD_HHMMSS.ext
downloads/original_filename.ext
```

## Stack

```
Python 3.12+, uv (packaging)
click, textual, rich       — CLI and TUI
Pillow, exifread           — image decoding and EXIF
imagehash, pybktree        — perceptual hashing and BK-tree
geopy                      — GPS reverse geocoding
httpx                      — Claude vision API (optional)
sqlite3                    — stdlib, no ORM
ruff                       — lint and format
pytest                     — tests
```
