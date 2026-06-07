from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_VERSION = 2

_DDL = """
CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY
);

CREATE TABLE IF NOT EXISTS files (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    path             TEXT    NOT NULL UNIQUE,
    size             INTEGER NOT NULL,
    mtime            REAL    NOT NULL,
    hash             TEXT,
    phash            TEXT,
    extension        TEXT,
    category         TEXT,
    taken_at         TEXT,
    canonical_id     INTEGER REFERENCES files(id),
    status           TEXT    NOT NULL DEFAULT 'pending',
    ai_tags          TEXT,
    geo_location     TEXT,
    target_dir       TEXT,
    target_filename  TEXT,
    target_path      TEXT,
    migration_status TEXT    NOT NULL DEFAULT 'pending'
);

CREATE INDEX IF NOT EXISTS idx_files_hash         ON files(hash);
CREATE INDEX IF NOT EXISTS idx_files_size         ON files(size);
CREATE INDEX IF NOT EXISTS idx_files_status       ON files(status);
CREATE INDEX IF NOT EXISTS idx_files_canonical_id ON files(canonical_id);
"""


def connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    conn.executescript(_DDL)
    version = conn.execute("SELECT version FROM schema_version").fetchone()
    if version is None:
        conn.execute("INSERT INTO schema_version VALUES (?)", (SCHEMA_VERSION,))
        conn.commit()
