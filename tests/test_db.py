from file_organizer import db


def test_connect_creates_schema(tmp_db):
    conn = db.connect(tmp_db)
    tables = {
        r[0]
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    assert "files" in tables
    assert "schema_version" in tables


def test_connect_is_idempotent(tmp_db):
    db.connect(tmp_db)
    db.connect(tmp_db)  # second call must not raise or corrupt the DB
    conn = db.connect(tmp_db)
    version = conn.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0]
    assert version == 1


def test_wal_mode_enabled(tmp_db):
    conn = db.connect(tmp_db)
    mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert mode == "wal"
