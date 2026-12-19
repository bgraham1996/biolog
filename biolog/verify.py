"""Check the registry against the disk (design D7).

`verify` reports; it does not repair. For each dataset checked:

- its directory and manifest exist, the manifest is valid and agrees with the index;
- every file in the manifest exists with the recorded size and (full mode) sha256;
  `--quick` checks size, and flags files modified after the dataset was added;
- no unexpected files have appeared in the dataset directory.

When verifying the whole registry (no references given) it also reports
manifests on disk that the index doesn't know (run `rebuild`), files under the
data root that belong to no dataset (orphans), and leftovers in staging.

Two database-only writes are allowed because they recompute, never decide:
`file.verified_at` is stamped for files whose sha256 just matched, and
`--rehash` fills in sha256 for files ingested with `--no-hash` (manifest first,
then the index). Nothing in the data itself is ever touched.
"""

from __future__ import annotations

import datetime as dt
import os
import sqlite3
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import manifest
from .config import Config
from .errors import ManifestError
from .hashing import hash_file
from .inspection import is_os_metadata, is_os_metadata_dir
from .progress import NullProgress
from .query import Entry, load, open_registry, resolve
from .rebuild import find_manifests, reserved_dirs

PROBLEM = "problem"
NOTE = "note"
# Allowance for filesystems with coarse timestamps when comparing mtime to added_at.
MTIME_SLACK = dt.timedelta(seconds=2)


@dataclass(frozen=True)
class Finding:
    kind: str  # missing_dir, missing_manifest, bad_manifest, manifest_mismatch, missing_file,
               # size_changed, hash_changed, modified, extra_file, not_hashed, rehashed,
               # not_indexed, orphan, staging_leftover
    path: Path
    message: str
    slug: str | None = None
    severity: str = PROBLEM

    def to_dict(self) -> dict:
        return {"kind": self.kind, "severity": self.severity, "slug": self.slug,
                "path": str(self.path), "message": self.message}


@dataclass
class VerifyReport:
    quick: bool
    datasets: int = 0
    files: int = 0
    bytes_hashed: int = 0
    findings: list[Finding] = field(default_factory=list)

    @property
    def problems(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == PROBLEM]

    @property
    def ok(self) -> bool:
        return not self.problems

    def to_dict(self) -> dict:
        return {"ok": self.ok, "quick": self.quick, "datasets": self.datasets,
                "files": self.files, "findings": [f.to_dict() for f in self.findings]}


def verify(cfg: Config, refs: list[str] | None = None, *, quick: bool = False,
           rehash: bool = False, progress: NullProgress | None = None) -> VerifyReport:
    conn = open_registry(cfg)
    try:
        return verify_with(conn, cfg, refs, quick=quick, rehash=rehash, progress=progress)
    finally:
        conn.close()


def verify_with(conn: sqlite3.Connection, cfg: Config, refs: list[str] | None = None, *,
                quick: bool = False, rehash: bool = False, record: bool = True,
                progress: NullProgress | None = None) -> VerifyReport:
    """`verify` on an open connection. The API passes `record=False` (and never `rehash`) so
    it stays read-only: `verified_at` is not stamped."""
    report = VerifyReport(quick=quick)
    if refs:
        entries = [resolve(conn, r) for r in refs]
    else:
        entries = [load(conn, r["id"]) for r in
                   conn.execute("SELECT id FROM dataset ORDER BY source, data_type, slug")]

    progress = progress or NullProgress()
    if not quick:  # one progress bar over everything that will be read
        to_read = [f for e in entries for f in e.dataset.files if f.sha256 or rehash]
        progress.start("verifying", sum(f.size for f in to_read), len(to_read))
    verified: list[tuple[str, str]] = []  # (dataset id, rel path) whose sha256 matched
    try:
        for entry in entries:
            verified.extend(_check_dataset(conn, entry, report, quick=quick, rehash=rehash,
                                           progress=progress))
    finally:
        progress.finish()
    if verified and record:
        now = manifest.utc_now()
        with conn:
            conn.executemany("UPDATE file SET verified_at = ? WHERE dataset_id = ? AND rel_path = ?",
                             [(now, ds_id, rel) for ds_id, rel in verified])
    if not refs:
        _check_tree(cfg, {e.path for e in entries}, report)
    return report


# --------------------------------------------------------------------------- #
# one dataset
# --------------------------------------------------------------------------- #

def _check_dataset(conn: sqlite3.Connection, entry: Entry, report: VerifyReport, *,
                   quick: bool, rehash: bool,
                   progress: NullProgress | None = None) -> list[tuple[str, str]]:
    progress = progress or NullProgress()
    ds, path = entry.dataset, entry.path
    report.datasets += 1

    def add(kind: str, where: Path, message: str, severity: str = PROBLEM) -> None:
        report.findings.append(Finding(kind, where, message, ds.slug, severity))

    if not path.is_dir():
        add("missing_dir", path, "dataset directory is missing")
        return []

    files = ds.files  # fall back to the index's file list if the manifest is unusable
    on_disk = None
    try:
        on_disk = manifest.read(path)
    except ManifestError as e:
        missing = not (path / manifest.MANIFEST_NAME).exists()
        add("missing_manifest" if missing else "bad_manifest", path / manifest.MANIFEST_NAME,
            "manifest is missing" if missing else str(e))
    if on_disk is not None:
        files = on_disk.files
        if on_disk != ds:
            add("manifest_mismatch", path / manifest.MANIFEST_NAME,
                "manifest and index disagree on: " + ", ".join(_differences(on_disk, ds))
                + " (run `biolog rebuild`)")

    added_at = _parse_time(ds.added_at)
    matched: list[tuple[str, str]] = []
    unhashed: list[str] = []
    for f in files:
        report.files += 1
        fp = path / f.path
        try:
            st = fp.stat()
        except FileNotFoundError:
            add("missing_file", fp, "file is missing")
            continue
        if st.st_size != f.size:
            add("size_changed", fp, f"size is {st.st_size}, expected {f.size}")
            continue
        if quick:
            mtime = dt.datetime.fromtimestamp(st.st_mtime, dt.UTC)
            if added_at and mtime > added_at + MTIME_SLACK:
                add("modified", fp, f"modified {mtime:%Y-%m-%d %H:%M} UTC, after the dataset "
                                    f"was added ({ds.added_at})")
            continue
        if f.sha256 is None:
            unhashed.append(f.path)
            continue
        progress.file(f"{ds.slug}/{f.path}")
        digest = hash_file(fp, on_bytes=progress.advance)
        report.bytes_hashed += digest.size
        if digest.sha256 != f.sha256:
            add("hash_changed", fp, "sha256 does not match the manifest")
        else:
            matched.append((ds.id, f.path))

    if unhashed:
        if rehash and on_disk is not None:
            _rehash(conn, path, on_disk, unhashed, report, progress)
            for rel in unhashed:
                add("rehashed", path / rel, "sha256 computed and recorded", NOTE)
        else:
            add("not_hashed", path, f"{len(unhashed)} file(s) have no sha256 "
                                    "(ingested with --no-hash; `verify --rehash` fills them in)",
                NOTE)

    listed = {f.path for f in files}
    for rel in _files_under(path):
        if rel != manifest.MANIFEST_NAME and rel not in listed and not is_os_metadata(path / rel):
            add("extra_file", path / rel, "file is not in the manifest")
    return matched


def _rehash(conn: sqlite3.Connection, path: Path, ds, rels: list[str],
            report: VerifyReport, progress: NullProgress) -> None:
    """Fill in missing sha256s: manifest first (the source of truth), then the index."""
    want = set(rels)
    new_files = []
    for f in ds.files:
        if f.path in want:
            progress.file(f"{ds.slug}/{f.path}")
            digest = hash_file(path / f.path, on_bytes=progress.advance)
            report.bytes_hashed += digest.size
            f = replace(f, sha256=digest.sha256)
        new_files.append(f)
    updated = replace(ds, files=tuple(new_files))
    manifest.write(path, updated)
    with conn:
        conn.executemany("UPDATE file SET sha256 = ? WHERE dataset_id = ? AND rel_path = ?",
                         [(f.sha256, ds.id, f.path) for f in new_files if f.path in want])


def _differences(a, b) -> list[str]:
    da, db_ = manifest.to_dict(a), manifest.to_dict(b)
    return [k for k in da if da[k] != db_[k]]


def _parse_time(value: str) -> dt.datetime | None:
    try:
        t = dt.datetime.fromisoformat(value)
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=dt.UTC)


def _files_under(root: Path) -> list[str]:
    """Every file below `root`, skipping OS metadata directories (`__MACOSX/`, …)."""
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not is_os_metadata_dir(d))
        rel_dir = Path(dirpath).relative_to(root)
        for name in sorted(filenames):
            out.append((rel_dir / name).as_posix())
    return out


# --------------------------------------------------------------------------- #
# the whole tree
# --------------------------------------------------------------------------- #

def _check_tree(cfg: Config, indexed: set[Path], report: VerifyReport) -> None:
    root = cfg.data_root
    if not root.is_dir():
        report.findings.append(Finding("missing_dir", root, "data root does not exist"))
        return
    reserved = reserved_dirs(cfg)
    dataset_dirs = set(indexed)  # an indexed dataset with a broken manifest isn't an orphan
    for mpath in find_manifests(root, reserved):
        dataset_dirs.add(mpath.parent)
        if mpath.parent not in indexed:
            report.findings.append(Finding(
                "not_indexed", mpath.parent, "has a manifest but is not in the index "
                "(run `biolog rebuild`)"))

    orphans: dict[Path, int] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        here = Path(dirpath)
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".")
                             and not is_os_metadata_dir(d)
                             and here / d not in reserved and here / d not in dataset_dirs)
        visible = [f for f in filenames
                   if not f.startswith(".") and not is_os_metadata(here / f)]
        if visible:
            orphans[here] = len(visible)
    for where, n in orphans.items():
        report.findings.append(Finding(
            "orphan", where, f"{n} file(s) that belong to no dataset"))

    staging = cfg.staging_dir
    if staging.is_dir():
        for entry in sorted(staging.iterdir()):
            report.findings.append(Finding(
                "staging_leftover", entry, "left in staging by an ingest that did not finish"))
