"""Read and write dataset manifests, `biolog.yaml` (design D1).

The manifest is the source of truth for a dataset; the SQLite database is an
index rebuilt from manifests. Everything that must survive a rebuild (identity,
accessions, files and hashes, `derived_from`) is therefore here.

Validation here is *structural*: types, required fields, ids, safe relative
paths, exactly one primary accession. Whether `source`/`data_type` are in the
configured vocabularies is a separate check (`vocab_problems`), because a
config change must not make existing data unreadable.
"""

from __future__ import annotations

import datetime as dt
import os
import re
import tempfile
import uuid
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

from .errors import ManifestError
from .model import SLUG, STATUSES, VOCAB_TERM, Accession, Dataset, FileEntry

MANIFEST_NAME = "biolog.yaml"
MANIFEST_VERSION = 1

_HEADER = (
    "# biolog dataset manifest. Written by biolog; do not edit by hand.\n"
    "# Datasets are immutable: changes are registered as new datasets (--derived-from).\n"
)

_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_MD5 = re.compile(r"^[0-9a-f]{32}$")

_TOP_KEYS = (
    "biolog_manifest", "id", "slug", "source", "data_type", "organism", "taxid",
    "version", "title", "added_at", "status", "source_url", "derived_from",
    "derivation", "notes", "tags", "accessions", "files",
)
_ACCESSION_KEYS = ("accession", "namespace", "primary")
_FILE_KEYS = ("path", "size", "format", "sha256", "md5_source")


def utc_now() -> str:
    """The current time as the ISO 8601 UTC string manifests use."""
    return dt.datetime.now(dt.UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def new_id() -> str:
    return str(uuid.uuid4())


# --------------------------------------------------------------------------- #
# writing
# --------------------------------------------------------------------------- #

def to_dict(ds: Dataset) -> dict[str, Any]:
    return {
        "biolog_manifest": MANIFEST_VERSION,
        "id": ds.id,
        "slug": ds.slug,
        "source": ds.source,
        "data_type": ds.data_type,
        "organism": ds.organism,
        "taxid": ds.taxid,
        "version": ds.version,
        "title": ds.title,
        "added_at": ds.added_at,
        "status": ds.status,
        "source_url": ds.source_url,
        "derived_from": ds.derived_from,
        "derivation": ds.derivation,
        "notes": ds.notes,
        "tags": list(ds.tags),
        "accessions": [
            {"accession": a.accession, "namespace": a.namespace, "primary": a.primary}
            for a in ds.accessions
        ],
        "files": [
            {"path": f.path, "size": f.size, "format": f.format,
             "sha256": f.sha256, "md5_source": f.md5_source}
            for f in ds.files
        ],
    }


def dumps(ds: Dataset) -> str:
    """Serialise a dataset to manifest text. Validates first: never write a bad manifest."""
    data = to_dict(ds)
    _validate(data, "<dataset>")
    body = yaml.safe_dump(data, sort_keys=False, allow_unicode=True, default_flow_style=False)
    return _HEADER + body


def write(directory: str | Path, ds: Dataset) -> Path:
    """Write `<directory>/biolog.yaml` atomically (temp file, fsync, rename)."""
    directory = Path(directory)
    text = dumps(ds)
    target = directory / MANIFEST_NAME
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=f".{MANIFEST_NAME}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return target


# --------------------------------------------------------------------------- #
# reading
# --------------------------------------------------------------------------- #

def read(path: str | Path) -> Dataset:
    """Read a manifest, given the dataset directory or the manifest file itself."""
    path = Path(path)
    if path.is_dir():
        path = path / MANIFEST_NAME
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        raise ManifestError(f"{path}: cannot read manifest: {e.strerror or e}") from e
    return loads(text, str(path))


def loads(text: str, origin: str = "<string>") -> Dataset:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise ManifestError(f"{origin}: not valid YAML: {e}") from e
    if not isinstance(data, dict):
        raise ManifestError(f"{origin}: a manifest must be a mapping")
    data = _normalise(data)
    _validate(data, origin)
    return _from_dict(data)


def _normalise(data: dict[str, Any]) -> dict[str, Any]:
    """Undo YAML's implicit typing where a hand-touched manifest would trip it."""
    data = dict(data)
    added = data.get("added_at")
    if isinstance(added, dt.datetime):  # an unquoted timestamp
        if added.tzinfo is None:
            added = added.replace(tzinfo=dt.UTC)
        data["added_at"] = added.isoformat().replace("+00:00", "Z")
    if isinstance(data.get("version"), int) and not isinstance(data["version"], bool):
        data["version"] = str(data["version"])  # `version: 112` means "112"
    return data


def _from_dict(d: dict[str, Any]) -> Dataset:
    return Dataset(
        id=d["id"],
        slug=d["slug"],
        source=d["source"],
        data_type=d["data_type"],
        added_at=d["added_at"],
        organism=d.get("organism"),
        taxid=d.get("taxid"),
        version=d.get("version"),
        title=d.get("title"),
        source_url=d.get("source_url"),
        notes=d.get("notes"),
        derived_from=d.get("derived_from"),
        derivation=d.get("derivation"),
        status=d.get("status") or "active",
        tags=tuple(d.get("tags") or ()),
        accessions=tuple(
            Accession(a["accession"], a.get("namespace"), bool(a.get("primary", False)))
            for a in d["accessions"]
        ),
        files=tuple(
            FileEntry(f["path"], f["size"], f.get("format"), f.get("sha256"), f.get("md5_source"))
            for f in d["files"]
        ),
    )


# --------------------------------------------------------------------------- #
# validation
# --------------------------------------------------------------------------- #

def _validate(d: dict[str, Any], origin: str) -> None:
    """Raise ManifestError listing every structural problem found."""
    problems: list[str] = []

    def bad(msg: str) -> None:
        problems.append(msg)

    def opt_str(key: str, obj: dict[str, Any] = d, prefix: str = "") -> None:
        v = obj.get(key)
        if v is not None and not isinstance(v, str):
            bad(f"{prefix}{key}: expected text, got {v!r}")

    unknown = set(d) - set(_TOP_KEYS)
    if unknown:
        bad(f"unknown key(s): {', '.join(sorted(unknown))}")

    version = d.get("biolog_manifest")
    if version is None:
        bad("biolog_manifest: missing (is this a biolog manifest?)")
    elif not isinstance(version, int) or isinstance(version, bool):
        bad(f"biolog_manifest: expected an integer, got {version!r}")
    elif version > MANIFEST_VERSION:
        bad(f"biolog_manifest: version {version} is newer than this biolog "
            f"(supports {MANIFEST_VERSION}); upgrade biolog")
    elif version < 1:
        bad(f"biolog_manifest: invalid version {version}")

    if not _is_uuid(d.get("id")):
        bad(f"id: expected a lowercase UUID, got {d.get('id')!r}")

    slug = d.get("slug")
    if not isinstance(slug, str) or not SLUG.match(slug):
        bad(f"slug: expected letters, digits, '.', '_' or '-' (not starting with '.'), got {slug!r}")

    for key in ("source", "data_type"):
        v = d.get(key)
        if not isinstance(v, str) or not VOCAB_TERM.match(v):
            bad(f"{key}: expected a lowercase vocabulary term, got {v!r}")

    added = d.get("added_at")
    if not isinstance(added, str) or not _is_iso_datetime(added):
        bad(f"added_at: expected an ISO 8601 timestamp, got {added!r}")

    status = d.get("status") or "active"
    if status not in STATUSES:
        bad(f"status: must be one of {', '.join(STATUSES)}, got {status!r}")

    taxid = d.get("taxid")
    if taxid is not None and (not isinstance(taxid, int) or isinstance(taxid, bool) or taxid < 1):
        bad(f"taxid: expected a positive integer, got {taxid!r}")

    if isinstance(d.get("version"), float):
        bad(f"version: {d['version']!r} was read as a number; quote it (e.g. \"1.10\")")
    else:
        opt_str("version")
    for key in ("organism", "title", "source_url", "notes", "derivation"):
        opt_str(key)

    derived = d.get("derived_from")
    if derived is not None:
        if not _is_uuid(derived):
            bad(f"derived_from: expected a dataset id (UUID), got {derived!r}")
        elif derived == d.get("id"):
            bad("derived_from: a dataset cannot be derived from itself")

    tags = d.get("tags", [])
    if tags is None:
        tags = []
    if not isinstance(tags, list) or not all(isinstance(t, str) and t.strip() for t in tags):
        bad("tags: expected a list of non-empty text values")
    elif len(set(tags)) != len(tags):
        bad("tags: duplicate tags")

    _validate_accessions(d.get("accessions"), bad, opt_str)
    _validate_files(d.get("files"), bad, opt_str)

    if problems:
        raise ManifestError(f"{origin}: invalid manifest:\n  - " + "\n  - ".join(problems))


def _validate_accessions(accs: Any, bad, opt_str) -> None:
    if not isinstance(accs, list) or not accs:
        bad("accessions: expected a non-empty list")
        return
    seen: set[str] = set()
    primaries = 0
    for i, a in enumerate(accs):
        p = f"accessions[{i}]."
        if not isinstance(a, dict):
            bad(f"accessions[{i}]: expected a mapping")
            continue
        unknown = set(a) - set(_ACCESSION_KEYS)
        if unknown:
            bad(f"{p}unknown key(s): {', '.join(sorted(unknown))}")
        acc = a.get("accession")
        if not isinstance(acc, str) or not acc or any(c.isspace() for c in acc):
            bad(f"{p}accession: expected text with no spaces, got {acc!r}")
        elif acc in seen:
            bad(f"{p}accession: duplicate {acc!r}")
        else:
            seen.add(acc)
        opt_str("namespace", a, p)
        primary = a.get("primary", False)
        if not isinstance(primary, bool):
            bad(f"{p}primary: expected true or false, got {primary!r}")
        elif primary:
            primaries += 1
    if primaries != 1:
        bad(f"accessions: exactly one must be primary (found {primaries})")


def _validate_files(files: Any, bad, opt_str) -> None:
    if not isinstance(files, list) or not files:
        bad("files: expected a non-empty list")
        return
    seen: set[str] = set()
    for i, f in enumerate(files):
        p = f"files[{i}]."
        if not isinstance(f, dict):
            bad(f"files[{i}]: expected a mapping")
            continue
        unknown = set(f) - set(_FILE_KEYS)
        if unknown:
            bad(f"{p}unknown key(s): {', '.join(sorted(unknown))}")
        path = f.get("path")
        problem = _rel_path_problem(path)
        if problem:
            bad(f"{p}path: {problem}")
        elif path in seen:
            bad(f"{p}path: duplicate {path!r}")
        else:
            seen.add(path)
        size = f.get("size")
        if not isinstance(size, int) or isinstance(size, bool) or size < 0:
            bad(f"{p}size: expected a non-negative integer, got {size!r}")
        opt_str("format", f, p)
        sha = f.get("sha256")
        if sha is not None and (not isinstance(sha, str) or not _SHA256.match(sha)):
            bad(f"{p}sha256: expected 64 lowercase hex characters, got {sha!r}")
        md5 = f.get("md5_source")
        if md5 is not None and (not isinstance(md5, str) or not _MD5.match(md5)):
            bad(f"{p}md5_source: expected 32 lowercase hex characters, got {md5!r}")


def _rel_path_problem(path: Any) -> str | None:
    """Why `path` isn't a safe dataset-relative POSIX path, or None if it is."""
    if not isinstance(path, str) or not path:
        return f"expected a relative path, got {path!r}"
    if "\\" in path:
        return f"use '/' separators, got {path!r}"
    pure = PurePosixPath(path)
    if pure.is_absolute():
        return f"must be relative to the dataset directory, got {path!r}"
    if any(part in ("..", ".", "") for part in path.split("/")):
        return f"must not contain '.', '..' or empty segments, got {path!r}"
    if path == MANIFEST_NAME:
        return "the manifest itself is not a data file"
    return None


def _is_uuid(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return str(uuid.UUID(value)) == value
    except ValueError:
        return False


def _is_iso_datetime(value: str) -> bool:
    try:
        dt.datetime.fromisoformat(value)
    except ValueError:
        return False
    return True


def vocab_problems(ds: Dataset, sources: tuple[str, ...], data_types: tuple[str, ...]) -> list[str]:
    """Vocabulary mismatches against the configured lists (warnings on rebuild)."""
    problems = []
    if ds.source not in sources:
        problems.append(f"source {ds.source!r} is not in the configured vocabulary")
    if ds.data_type not in data_types:
        problems.append(f"data_type {ds.data_type!r} is not in the configured vocabulary")
    return problems
