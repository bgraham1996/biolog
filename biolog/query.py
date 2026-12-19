"""Read the registry: resolve references, list, search, show (design D8, phase 3).

Everything here reads the SQLite index only; it never walks the data root.
`verify` is what compares the index against the disk.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .config import Config
from .db import SCHEMA_VERSION, datasets_with_accession, open_db, schema_version
from .errors import BiologError, SchemaError
from .model import Accession, Dataset, FileEntry


class NotFound(BiologError):
    """No dataset matches a reference."""


class Ambiguous(NotFound):
    """Several datasets match a reference (an accession on more than one)."""


def open_registry(cfg: Config) -> sqlite3.Connection:
    """Open the existing registry database for reading; never creates one."""
    if not cfg.db_path.exists():
        raise BiologError(f"no registry database at {cfg.db_path} "
                          "(add a dataset, or run `biolog rebuild`)")
    return open_db(cfg.db_path)


def open_readonly(cfg: Config) -> sqlite3.Connection:
    """Open the registry database read-only (the API's connections: it never writes)."""
    if not cfg.db_path.exists():
        raise BiologError(f"no registry database at {cfg.db_path}")
    conn = sqlite3.connect(f"{cfg.db_path.as_uri()}?mode=ro", uri=True, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    found = schema_version(conn)
    if found is None or found > SCHEMA_VERSION:
        conn.close()
        raise SchemaError(f"database schema version {found} is not one this biolog reads "
                          f"(supports {SCHEMA_VERSION})")
    return conn


# --------------------------------------------------------------------------- #
# loading datasets from the index
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class Entry:
    """A dataset as the index knows it: the manifest's content plus where it lives."""

    dataset: Dataset
    path: Path
    verified_at: dict[str, str | None]  # rel path -> last full verify (database-only)

    @property
    def total_size(self) -> int:
        return sum(f.size for f in self.dataset.files)

    def to_dict(self) -> dict:
        from .manifest import to_dict
        d = to_dict(self.dataset)
        d.pop("biolog_manifest")
        d["path"] = str(self.path)
        d["total_size"] = self.total_size
        for f in d["files"]:
            f["verified_at"] = self.verified_at.get(f["path"])
        return d


def load(conn: sqlite3.Connection, dataset_id: str) -> Entry:
    """Rebuild a `Dataset` from its rows (in manifest order: rows are inserted in order)."""
    row = conn.execute("SELECT * FROM dataset WHERE id = ?", (dataset_id,)).fetchone()
    if row is None:
        raise NotFound(f"no dataset with id {dataset_id}")
    accs = conn.execute("SELECT * FROM accession WHERE dataset_id = ? ORDER BY rowid",
                        (dataset_id,)).fetchall()
    files = conn.execute("SELECT * FROM file WHERE dataset_id = ? ORDER BY rowid",
                         (dataset_id,)).fetchall()
    tags = conn.execute("SELECT tag FROM tag WHERE dataset_id = ? ORDER BY rowid",
                        (dataset_id,)).fetchall()
    ds = Dataset(
        id=row["id"], slug=row["slug"], source=row["source"], data_type=row["data_type"],
        added_at=row["added_at"], organism=row["organism"], taxid=row["taxid"],
        version=row["version"], title=row["title"], source_url=row["source_url"],
        notes=row["notes"], derived_from=row["derived_from"], derivation=row["derivation"],
        status=row["status"], tags=tuple(t["tag"] for t in tags),
        accessions=tuple(Accession(a["accession"], a["namespace"], bool(a["is_primary"]))
                         for a in accs),
        files=tuple(FileEntry(f["rel_path"], f["size"], f["format"], f["sha256"],
                              f["md5_source"]) for f in files),
    )
    return Entry(ds, Path(row["path"]), {f["rel_path"]: f["verified_at"] for f in files})


def resolve(conn: sqlite3.Connection, ref: str) -> Entry:
    """Find the one dataset a user means by an id, a slug or an accession.

    An accession often sits on several datasets (a genome and the index derived
    from it, or an old retired download). Among the *active* ones, a dataset with it
    as the primary accession wins; failing that, a single active holder wins.
    Anything else is ambiguous and the error lists the candidates.
    """
    row = conn.execute("SELECT id FROM dataset WHERE id = ? OR slug = ?", (ref, ref)).fetchone()
    if row:
        return load(conn, row["id"])
    holders = datasets_with_accession(conn, ref)
    if not holders:
        raise NotFound(f"no dataset matches {ref!r} (by id, slug or accession)")
    active = [h for h in holders if h["status"] == "active"]
    primary = [h for h in active if conn.execute(
        "SELECT 1 FROM accession WHERE dataset_id = ? AND accession = ? AND is_primary = 1",
        (h["id"], ref)).fetchone()]
    for group in (primary, active, holders):
        if len(group) == 1:
            return load(conn, group[0]["id"])
        if group:
            break
    names = ", ".join(f"{h['slug']} ({h['status']})" for h in holders)
    raise Ambiguous(f"{ref!r} is on several datasets: {names}; use a slug or id")


# --------------------------------------------------------------------------- #
# list / search
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class Filters:
    source: str | None = None
    data_type: str | None = None
    organism: str | None = None  # case-insensitive substring
    tag: str | None = None
    status: str = "active"  # active | retired | all
    text: str | None = None  # search: substring of slug/title/organism/notes/accession/tag


def find(conn: sqlite3.Connection, filters: Filters = Filters()) -> list[Entry]:
    where, params = [], []
    if filters.status != "all":
        where.append("d.status = ?")
        params.append(filters.status)
    if filters.source:
        where.append("d.source = ?")
        params.append(filters.source)
    if filters.data_type:
        where.append("d.data_type = ?")
        params.append(filters.data_type)
    if filters.organism:
        where.append("d.organism LIKE ? ESCAPE '\\'")
        params.append(f"%{_escape(filters.organism)}%")
    if filters.tag:
        where.append("EXISTS (SELECT 1 FROM tag t WHERE t.dataset_id = d.id AND t.tag = ?)")
        params.append(filters.tag)
    if filters.text:
        like = f"%{_escape(filters.text)}%"
        clauses = [f"d.{c} LIKE ? ESCAPE '\\'" for c in ("slug", "title", "organism", "notes",
                                                         "derivation")]
        clauses.append("EXISTS (SELECT 1 FROM accession a WHERE a.dataset_id = d.id "
                       "AND a.accession LIKE ? ESCAPE '\\')")
        clauses.append("EXISTS (SELECT 1 FROM tag t WHERE t.dataset_id = d.id "
                       "AND t.tag LIKE ? ESCAPE '\\')")
        p = [like] * len(clauses)
        if filters.text.isdigit():
            clauses.append("d.taxid = ?")
            p.append(int(filters.text))
        where.append("(" + " OR ".join(clauses) + ")")
        params.extend(p)
    sql = "SELECT d.id FROM dataset d"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY d.source, d.data_type, d.slug"
    return [load(conn, r["id"]) for r in conn.execute(sql, params)]


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def children(conn: sqlite3.Connection, dataset_id: str) -> list[sqlite3.Row]:
    return list(conn.execute("SELECT id, slug, status FROM dataset WHERE derived_from = ? "
                             "ORDER BY slug", (dataset_id,)))
