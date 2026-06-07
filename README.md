# File Organizer

A command-line tool for indexing, deduplicating, and organizing files across multiple drives. It scans your files into a local database, identifies duplicates (including visually similar photos), classifies and dates everything, and then copies the cleaned-up collection to a destination drive — without touching your originals until you say so.

---

## For end users — using the executable

Download the executable for your operating system (`file-organizer` on Mac/Linux, `file-organizer.exe` on Windows) and place it somewhere convenient.

### Quickstart: the guided wizard

Running the program with no arguments launches an interactive wizard that walks you through every step:

**Mac / Linux** — open Terminal and run:
```
./file-organizer
```

**Windows** — open Command Prompt, navigate to the folder containing the `.exe`, and run:
```
file-organizer.exe
```

The wizard will ask for your source directories, detect duplicates, classify your files, show you a preview of the proposed layout, and finally copy everything to a destination of your choice.

---

### Running steps manually

If you prefer more control, you can run each phase individually. Every command reads from and writes to a local database file (`index.db` by default, created automatically in your current folder).

#### 1. Scan — index files into the database

```
file-organizer scan /path/to/your/drive
```

Run this once per source drive or folder. You can scan multiple sources into the same database.

| Option | Description |
|---|---|
| `--follow-symlinks` | Follow symbolic links (off by default) |
| `--db-path PATH` | Use a custom database file (default: `index.db`) |

#### 2. Dedup — find and mark duplicates

```
file-organizer dedup
```

Exact duplicates are always detected. Add `--perceptual` to also find near-duplicate images (slightly cropped, resized, or re-saved versions of the same photo).

| Option | Description |
|---|---|
| `--perceptual` | Detect near-duplicate images via perceptual hashing |
| `--threshold N` | Sensitivity for perceptual matching — lower = stricter (default: 10) |
| `--dest PATH` | Prefer originals already on this drive as the canonical copy |

#### 3. Classify — categorize and extract metadata

```
file-organizer classify
```

Assigns each file a category (photos, videos, documents, etc.), extracts dates from EXIF data, and reverse-geocodes GPS coordinates to place names. Requires an internet connection for geocoding; use `--no-geocode` to skip it.

#### 4. Organize — assign target paths

```
file-organizer organize
```

Computes where each file will go. Nothing is moved — this just writes the proposed destination paths into the database.

#### 5. Preview — see the proposed layout

```
file-organizer preview
```

Prints the full proposed directory tree so you can review it before anything is copied.

#### 6. Report — summary of current state

```
file-organizer report
```

Shows counts of files, duplicates, categories, and migration status.

#### 7. Migrate — copy files to destination

```
file-organizer migrate /path/to/destination --no-dry-run
```

Copies canonical files to the destination, verifies each copy, and logs the result. Defaults to `--dry-run` (prints what would happen without copying anything) — pass `--no-dry-run` when you're ready to proceed.

| Option | Description |
|---|---|
| `--dry-run` / `--no-dry-run` | Simulate only vs. actually copy (default: dry-run) |
| `--on-duplicate` | What to do if a file already exists at the destination: `leave` (default), `trash`, `delete`, or `quarantine` |

---

### Global option

All commands accept `--db-path` before the subcommand name to use a different database file:

```
file-organizer --db-path /Volumes/MyDrive/index.db scan /Volumes/MyDrive
```

---

## For developers — building the executable

### Prerequisites

- [uv](https://docs.astral.sh/uv/getting-started/installation/) (Python package manager)
- Git

### Setup

```bash
git clone <repo-url>
cd file-organizer
uv sync --group dev
```

### Build

Run this on the machine matching the target platform — PyInstaller produces an executable for the OS it runs on.

```bash
uv run pyinstaller file_organizer.spec
```

The output is placed in `dist/`:
- **Mac/Linux:** `dist/file-organizer`
- **Windows:** `dist\file-organizer.exe`

That file is fully self-contained — no Python installation is needed on the end user's machine.

### Running from source (development)

```bash
uv run file-organizer <subcommand> [options]
```

### Tests

```bash
uv run pytest
```