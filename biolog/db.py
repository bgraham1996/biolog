"""The SQLite index (design D1, D3).

The database only holds what the manifests hold, plus things it can recompute
(`file.verified_at`). It is built on `libs.db.sqlite.connect` (named rows,
foreign keys on, WAL).

The database file must live on a local filesystem: SQLite locking over NFS/SMB
is unreliable (D9).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

try:  # installed wheel: the helper is vendored into the package at build time
    from ._vendor.sqlite import connect
except ImportError:  # the repo checkout (and editable installs): the scaffold's lib
    from libs.db.sqlite import connect

from .errors import SchemaError
from .model import Dataset

SCHEMA_VERSION = 1

# `derived_from` deliberately has no foreign key: a child dataset is still valid
# data if its parent's manifest is broken or missing, so rebuild indexes it and
# warns instead of refusing.
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dataset (
    id           TEXT PRIMARY KEY,
    slug         TEXT NOT NULL UNIQUE,
    source       TEXT NOT NULL,
    data_type    TEXT NOT NULL,
    organism     TEXT,
    taxid        INTEGER,
    version      TEXT,
    title        TEXT,
    path         TEXT NOT NULL UNIQUE,
    added_at     TEXT NOT NULL,
    source_url   TEXT,
    notes        TEXT,
    derived_from TEXT,
    derivation   TEXT,
    status       TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'retired'))
);

CREATE TABLE IF NOT EXISTS accession (
    dataset_id TEXT NOT NULL REFERENCES dataset(id) ON DELETE CASCADE,
    accession  TEXT NOT NULL,
    namespace  TEXT,
    is_primary INTEGER NOT NULL DEFAULT 0 CHECK (is_primary IN (0, 1)),
    PRIMARY KEY (dataset_id, accession)
);
CREATE INDEX IF NOT EXISTS accession_by_value ON accession(accession);
CREATE UNIQUE INDEX IF NOT EXISTS accession_one_primary ON accession(dataset_id) WHERE is_primary = 1;

CREATE TABLE IF NOT EXISTS file (
    dataset_id  TEXT NOT NULL REFERENCES dataset(id) ON DELETE CASCADE,
    rel_path    TEXT NOT NULL,
    size        INTEGER NOT NULL,
    format      TEXT,
    sha256      TEXT,
    md5_source  TEXT,
    verified_at TEXT,
    PRIMARY KEY (dataset_id, rel_path)
);

CREATE TABLE IF NOT EXISTS tag (
    dataset_id TEXT NOT NULL REFERENCES dataset(id) ON DELETE CASCADE,
    tag        TEXT NOT NULL,
    PRIMARY KEY (dataset_id, tag)
);
CREATE INDEX IF NOT EXISTS tag_by_value ON tag(tag);
"""

# Child tables first, so clearing never trips a foreign key.
TABLES = ("tag", "file", "accession", "dataset")


def open_db(path: str | Path) -> sqlite3.Connection:
    """Open (creating if needed) the registry database and make sure the schema exists."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = connect(path)
    try:
        ensure_schema(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def ensure_schema(conn: sqlite3.Connection) -> None:
    found = schema_version(conn)
    if found is not None and found > SCHEMA_VERSION:
        raise SchemaError(
            f"database schema version {found} is newer than this biolog "
            f"(supports {SCHEMA_VERSION}); upgrade biolog"
        )
    conn.executescript(SCHEMA)
    conn.execute(
        "INSERT OR IGNORE INTO meta (key, value) VALUES ('schema_version', ?)",
        (str(SCHEMA_VERSION),),
    )
    conn.commit()


def schema_version(conn: sqlite3.Connection) -> int | None:
    has_meta = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'meta'"
    ).fetchone()
    if not has_meta:
        return None
    row = conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
    return int(row["value"]) if row else None


def insert_dataset(conn: sqlite3.Connection, ds: Dataset, path: str | Path) -> None:
    """Insert one dataset and its children. Does not commit: callers own the transaction."""
    conn.execute(
        """INSERT INTO dataset (id, slug, source, data_type, organism, taxid, version, title,
                                path, added_at, source_url, notes, derived_from, derivation,
                                status)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (ds.id, ds.slug, ds.source, ds.data_type, ds.organism, ds.taxid, ds.version,
         ds.title, str(path), ds.added_at, ds.source_url, ds.notes, ds.derived_from,
         ds.derivation, ds.status),
    )
    conn.executemany(
        "INSERT INTO accession (dataset_id, accession, namespace, is_primary) VALUES (?, ?, ?, ?)",
        [(ds.id, a.accession, a.namespace, int(a.primary)) for a in ds.accessions],
    )
    conn.executemany(
        """INSERT INTO file (dataset_id, rel_path, size, format, sha256, md5_source)
           VALUES (?, ?, ?, ?, ?, ?)""",
        [(ds.id, f.path, f.size, f.format, f.sha256, f.md5_source) for f in ds.files],
    )
    conn.executemany(
        "INSERT INTO tag (dataset_id, tag) VALUES (?, ?)", [(ds.id, t) for t in ds.tags]
    )


def find_dataset(conn: sqlite3.Connection, ref: str) -> sqlite3.Row | None:
    """Resolve a user's reference to one dataset: its id, its slug, or an accession.

    An accession that belongs to several datasets is ambiguous and returns None;
    callers that need to say so can use `datasets_with_accession`.
    """
    row = conn.execute("SELECT * FROM dataset WHERE id = ? OR slug = ?", (ref, ref)).fetchone()
    if row:
        return row
    rows = datasets_with_accession(conn, ref)
    return rows[0] if len(rows) == 1 else None


def datasets_with_accession(conn: sqlite3.Connection, accession: str) -> list[sqlite3.Row]:
    return list(conn.execute(
        "SELECT d.* FROM dataset d JOIN accession a ON a.dataset_id = d.id "
        "WHERE a.accession = ? ORDER BY d.added_at", (accession,)))


def slug_taken(conn: sqlite3.Connection, slug: str) -> bool:
    return conn.execute("SELECT 1 FROM dataset WHERE slug = ?", (slug,)).fetchone() is not None
