"""Take a downloaded folder (or file) into the registry (design D4).

Non-interactive core; the CLI gathers metadata and confirms. Three steps:

1. `plan()`: inspect the source, settle the metadata and destination, check
   everything that can be checked without touching anything. `--dry-run` stops here.
2. `execute()` stages: the source goes into `<staging>/<id>/` (a rename on the same
   filesystem, otherwise a copy that hashes as it streams), every file gets its
   sha256, published md5s are checked, and `biolog.yaml` is written.
3. `execute()` commits: the database rows are inserted and the staged directory is
   renamed into place inside one transaction. Either both happen or neither does.

If anything fails before the commit, nothing is registered. A source that was
*renamed* into staging is renamed back, so the user's folder is where it was. A
source that was *copied* is untouched, and the partial copy is left in staging and
reported (`verify` lists staging leftovers). After a cross-filesystem move, the
source files are only deleted once the dataset is committed and the copy has been
re-hashed against the bytes read from the source.
"""

from __future__ import annotations

import os
import re
import sqlite3
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import manifest
from .config import Config
from .db import datasets_with_accession, find_dataset, insert_dataset, open_db, slug_taken
from .errors import IngestError
from .hashing import Digest, copy_hashing, hash_file
from .inspection import (Inspection, accession_data_type, accession_namespace,
                         accession_source, assembly_pair_primary, inspect, is_os_metadata)
from .model import SLUG, Accession, Dataset, FileEntry
from .progress import NullProgress

REQUIRED = ("accession", "source", "data_type")


@dataclass
class IngestRequest:
    """What the user asked for. None means "not given"."""

    accessions: list[str] = field(default_factory=list)  # the first one is primary
    source: str | None = None
    data_type: str | None = None
    organism: str | None = None
    taxid: int | None = None
    version: str | None = None
    title: str | None = None
    source_url: str | None = None
    notes: str | None = None
    slug: str | None = None
    derived_from: str | None = None  # id, slug or accession of a registered dataset
    derivation: str | None = None
    tags: list[str] = field(default_factory=list)
    mode: str | None = None  # move | copy; None = the config's ingest.default_mode
    hash: bool = True


@dataclass
class Plan:
    src: Path
    inspection: Inspection
    dataset: Dataset  # files carry size/format/md5_source; sha256 is filled in by execute
    dest: Path
    mode: str
    hash: bool
    warnings: list[str] = field(default_factory=list)


@dataclass
class Result:
    dataset: Dataset
    path: Path
    warnings: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- #
# guessing and planning
# --------------------------------------------------------------------------- #

def apply_guesses(insp: Inspection, req: IngestRequest, *, confident_only: bool) -> IngestRequest:
    """Fill gaps in `req` from what inspection found.

    The primary accession is guessed confidently when the source's own name is an
    accession (`GCA_000004695.1/`), when only one candidate was found anywhere, or
    when the candidates are one NCBI assembly's GenBank/RefSeq pair (GCA wins).
    Otherwise only interactive callers (`confident_only=False`) take the first
    candidate, and the user still confirms the plan. Organism, taxid, title and
    source URL then come from an NCBI report in the download, if there is one.
    """
    req = replace(req, accessions=list(req.accessions), tags=list(req.tags))
    if not req.accessions and insp.accessions:
        pair = assembly_pair_primary(insp.accessions)
        if insp.name_accession:
            req.accessions = [insp.name_accession]
        elif pair:
            req.accessions = [pair]
        elif len(insp.accessions) == 1 or not confident_only:
            req.accessions = [insp.accessions[0]]
    fill_from_report(insp, req)
    if req.source is None and req.accessions:
        req.source = accession_source(req.accessions[0])
    if req.data_type is None:
        req.data_type = insp.guessed_data_type() or (
            accession_data_type(req.accessions[0]) if req.accessions else None)
    return req


def fill_from_report(insp: Inspection, req: IngestRequest) -> None:
    """Fill organism, taxid, title and source URL from the download's own NCBI report.

    Only empty fields are filled: anything given on the command line wins. The
    report must describe the primary accession (or its GenBank/RefSeq twin), so a
    report that happens to sit in an unrelated download is never applied.
    """
    if not req.accessions:
        return
    report = insp.report_for(req.accessions[0])
    if report is None:
        return
    if req.organism is None:
        req.organism = report.organism
    if req.taxid is None:
        req.taxid = report.taxid
    if req.title is None:
        req.title = report.title
    if req.source_url is None and req.accessions[0].startswith(("GCA_", "GCF_")):
        req.source_url = f"https://www.ncbi.nlm.nih.gov/datasets/genome/{req.accessions[0]}/"


def extra_accessions(insp: Inspection, req: IngestRequest) -> list[str]:
    """Accessions found in file names that the request doesn't list yet.

    An NCBI download of `GCA_x` usually carries the RefSeq twin `GCF_x` too, and a
    run folder names every run it holds; recording them lets any of them find the
    dataset. They're secondary: the primary stays whatever was given or guessed.
    """
    return [a for a in insp.accessions if a not in req.accessions]


def missing(req: IngestRequest) -> list[str]:
    have = {"accession": bool(req.accessions), "source": bool(req.source),
            "data_type": bool(req.data_type)}
    return [k for k in REQUIRED if not have[k]]


def make_slug(primary: str, version: str | None) -> str:
    slug = primary
    if version and not re.search(rf"[._-]{re.escape(version)}$", primary):
        slug = f"{primary}_{version}"
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", slug).lstrip("._-")
    return slug


def plan(cfg: Config, src: str | Path, req: IngestRequest) -> Plan:
    """Work out exactly what an ingest would do. Changes nothing (it may read the database)."""
    src = Path(os.path.abspath(Path(src).expanduser()))
    if not cfg.data_root.is_dir():
        raise IngestError(f"data root does not exist: {cfg.data_root} (create it, or set "
                          "data_root in the config)")
    _check_outside_registry(cfg, src)

    insp = inspect(src)
    if insp.problems:
        raise IngestError(f"cannot ingest {src}:\n  - " + "\n  - ".join(insp.problems))

    gaps = missing(req)
    if gaps:
        hint = ""
        if "accession" in gaps and insp.accessions:
            hint = f" (candidates from file names: {', '.join(insp.accessions[:5])})"
        raise IngestError(f"missing required: {', '.join(gaps)}{hint}")
    if req.source not in cfg.sources:
        raise IngestError(f"source {req.source!r} is not one of: {', '.join(cfg.sources)} "
                          "(add it under vocab.source in the config)")
    if req.data_type not in cfg.data_types:
        raise IngestError(f"data type {req.data_type!r} is not one of: "
                          f"{', '.join(cfg.data_types)} (add it under vocab.data_type in the config)")
    mode = req.mode or cfg.ingest.default_mode
    if mode not in ("move", "copy"):
        raise IngestError(f"mode must be move or copy, got {mode!r}")
    if len(set(req.accessions)) != len(req.accessions):
        raise IngestError("the same accession was given twice")

    warnings: list[str] = []
    conn = _open_existing_db(cfg)
    try:
        derived_from = None
        if req.derived_from:
            if conn is None:
                raise IngestError(f"--derived-from {req.derived_from}: the registry is empty")
            parent = find_dataset(conn, req.derived_from)
            if parent is None:
                many = datasets_with_accession(conn, req.derived_from)
                why = (f"accession is on {len(many)} datasets; use a slug or id" if many
                       else "no registered dataset has that id, slug or accession")
                raise IngestError(f"--derived-from {req.derived_from}: {why}")
            derived_from = parent["id"]
            if not req.derivation:
                warnings.append("--derived-from without --derivation: say how it was derived")
        if conn is not None:
            for acc in req.accessions:
                for row in datasets_with_accession(conn, acc):
                    warnings.append(f"accession {acc} is already on dataset {row['slug']}")

        base = req.slug or make_slug(req.accessions[0], req.version)
        if not SLUG.match(base):
            raise IngestError(f"slug {base!r} is not usable as a directory name")
        slug, dest = _free_slug(cfg, conn, base, req.source, req.data_type)
        if slug != base:
            warnings.append(f"slug {base!r} is taken; using {slug!r}")
    finally:
        if conn is not None:
            conn.close()

    do_hash = req.hash
    files = tuple(
        FileEntry(f.path, f.size, f.format, None, insp.md5.get(f.path) if do_hash else None)
        for f in insp.files
    )
    if insp.md5 and not do_hash:
        warnings.append("--no-hash: the published md5 checksums will not be checked")
    accessions = tuple(
        Accession(a, accession_namespace(a), i == 0) for i, a in enumerate(req.accessions)
    )
    ds = Dataset(
        id=manifest.new_id(), slug=slug, source=req.source, data_type=req.data_type,
        added_at=manifest.utc_now(), accessions=accessions, files=files,
        organism=req.organism, taxid=req.taxid, version=req.version, title=req.title,
        source_url=req.source_url, notes=req.notes, derived_from=derived_from,
        derivation=req.derivation, tags=tuple(dict.fromkeys(req.tags)),
    )
    # Validate now (with placeholder hashes) so a bad value fails before anything moves.
    manifest.dumps(replace(ds, files=tuple(replace(f, sha256="0" * 64) for f in files)))
    return Plan(src, insp, ds, dest, mode, do_hash, warnings)


def _check_outside_registry(cfg: Config, src: Path) -> None:
    root = cfg.data_root
    for guarded in (root, cfg.staging_dir, cfg.db_path.parent):
        if src == guarded or guarded.is_relative_to(src):
            raise IngestError(f"{src} contains the registry's {guarded}; refusing")
    if src.is_relative_to(root):
        raise IngestError(f"{src} is already under the data root {root}; registering data "
                          "in place (adopt) is not supported yet")
    if src.is_relative_to(cfg.staging_dir):
        raise IngestError(f"{src} is inside the staging area")


def _open_existing_db(cfg: Config) -> sqlite3.Connection | None:
    """The registry database, or None if there isn't one yet (so planning creates nothing)."""
    return open_db(cfg.db_path) if cfg.db_path.exists() else None


def _free_slug(cfg: Config, conn: sqlite3.Connection | None, base: str, source: str,
               data_type: str) -> tuple[str, Path]:
    n = 1
    while True:
        slug = base if n == 1 else f"{base}-{n}"
        dest = cfg.data_root / source / data_type / slug
        if not dest.exists() and not (conn is not None and slug_taken(conn, slug)):
            return slug, dest
        n += 1


# --------------------------------------------------------------------------- #
# execution
# --------------------------------------------------------------------------- #

def execute(cfg: Config, p: Plan, progress: NullProgress | None = None) -> Result:
    """Stage, hash, write the manifest and commit. See the module docstring.

    `progress` hears about each pass over the data (hashing, copying, re-checking).
    """
    progress = progress or NullProgress()
    total = sum(f.size for f in p.dataset.files)
    nfiles = len(p.dataset.files)
    cfg.staging_dir.mkdir(parents=True, exist_ok=True)
    if _device(cfg.staging_dir) != _device(cfg.data_root):
        raise IngestError(f"staging dir {cfg.staging_dir} must be on the same filesystem as "
                          f"the data root {cfg.data_root} (the final step is a rename)")
    stage = cfg.staging_dir / p.dataset.id
    renamed = p.mode == "move" and _device(p.src) == _device(cfg.staging_dir)
    warnings = list(p.warnings)
    staged = False
    try:
        if renamed:
            _rename_in(p, stage)
            staged = True
            if p.hash:
                progress.start("hashing", total, nfiles)
            digests = {}
            for f in p.dataset.files:
                progress.file(f.path)
                digests[f.path] = _hash(stage / f.path, p, f, progress)
            progress.finish()
        else:
            stage.mkdir()
            staged = True
            digests = {}
            progress.start("copying" + (" + hashing" if p.hash else ""), total, nfiles)
            for f in p.dataset.files:
                progress.file(f.path)
                (stage / f.path).parent.mkdir(parents=True, exist_ok=True)
                digests[f.path] = copy_hashing(_source_file(p, f), stage / f.path,
                                               sha256=p.hash, md5=f.md5_source is not None,
                                               on_bytes=progress.advance)
            progress.finish()
        files = _check_digests(p, digests)
        if p.mode == "move" and not renamed:
            _recheck_copy(p, stage, digests, progress)
        ds = replace(p.dataset, files=files)
        manifest.write(stage, ds)
        _commit(cfg, ds, stage, p.dest)
    except BaseException as e:
        progress.finish()
        if not staged:
            if isinstance(e, OSError):
                raise IngestError(f"could not stage {p.src}: {e}\nNothing was changed.") from e
            raise
        if renamed:
            note = _rename_back(p, stage)
        else:
            note = f"the partial copy is left in {stage} (the source is untouched)"
        if isinstance(e, IngestError):
            raise IngestError(f"{e}\nNothing was registered; {note}.") from e
        raise IngestError(f"ingest failed: {e!r}\nNothing was registered; {note}.") from e

    if p.mode == "move" and not renamed:
        warnings.extend(_remove_source(p))
    return Result(ds, p.dest, warnings)


def _device(path: Path) -> int:
    return os.stat(path).st_dev


def _source_file(p: Plan, f: FileEntry) -> Path:
    return p.src if p.inspection.single_file else p.src / f.path


def _rename_in(p: Plan, stage: Path) -> None:
    if p.inspection.single_file:
        stage.mkdir()
        os.rename(p.src, stage / p.src.name)
    else:
        os.rename(p.src, stage)


def _rename_back(p: Plan, stage: Path) -> str:
    """Undo `_rename_in`, putting the user's data back where it was."""
    try:
        (stage / manifest.MANIFEST_NAME).unlink(missing_ok=True)
        if p.inspection.single_file:
            os.rename(stage / p.src.name, p.src)
            stage.rmdir()
        else:
            os.rename(stage, p.src)
        return f"{p.src} was put back where it was"
    except OSError as err:
        return f"could not move it back ({err}); the data is in {stage}"


def _hash(path: Path, p: Plan, f: FileEntry, progress: NullProgress) -> Digest:
    if not p.hash:
        return Digest(path.stat().st_size, None, None)
    return hash_file(path, md5=f.md5_source is not None, on_bytes=progress.advance)


def _check_digests(p: Plan, digests: dict[str, Digest]) -> tuple[FileEntry, ...]:
    problems = []
    files = []
    for f in p.dataset.files:
        d = digests[f.path]
        if d.size != f.size:
            problems.append(f"{f.path}: size changed during ingest ({f.size} -> {d.size})")
        if f.md5_source is not None and d.md5 != f.md5_source:
            problems.append(f"{f.path}: md5 {d.md5} does not match the published {f.md5_source}")
        files.append(replace(f, size=d.size, sha256=d.sha256))
    if problems:
        raise IngestError("checks failed:\n  - " + "\n  - ".join(problems))
    return tuple(files)


def _recheck_copy(p: Plan, stage: Path, digests: dict[str, Digest],
                  progress: NullProgress) -> None:
    """Before a cross-filesystem move deletes anything, re-read the copy."""
    if p.hash:
        progress.start("re-checking copy", sum(f.size for f in p.dataset.files),
                       len(p.dataset.files))
    for f in p.dataset.files:
        want = digests[f.path]
        if p.hash:
            progress.file(f.path)
            got = hash_file(stage / f.path, on_bytes=progress.advance)
        else:
            got = Digest((stage / f.path).stat().st_size, None, None)
        if got.size != want.size or got.sha256 != want.sha256:
            raise IngestError(f"{f.path}: the copy does not match the source")
    progress.finish()


def _commit(cfg: Config, ds: Dataset, stage: Path, dest: Path) -> None:
    conn = open_db(cfg.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            if slug_taken(conn, ds.slug) or dest.exists():
                raise IngestError(f"{dest} was taken while ingesting; run it again")
            insert_dataset(conn, ds, dest)
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.rename(stage, dest)
            try:
                conn.commit()
            except BaseException:
                os.rename(dest, stage)
                raise
        except BaseException:
            conn.rollback()
            raise
    finally:
        conn.close()


def _remove_source(p: Plan) -> list[str]:
    """Delete the source files that were copied in, then any directories left empty.

    Only files biolog recorded are removed, plus the macOS metadata files
    (`._*`, `.DS_Store`, `__MACOSX/`) that inspection left out: they only describe
    files that have now moved. Anything else that appeared in the source meanwhile
    is left alone and reported.
    """
    if p.inspection.single_file:
        try:
            p.src.unlink()
            return []
        except OSError as e:
            return [f"could not remove the source file {p.src}: {e}"]
    errors = []
    for f in p.dataset.files:
        try:
            (p.src / f.path).unlink()
        except OSError as e:
            errors.append(f"could not remove {p.src / f.path}: {e}")
    for rel in p.inspection.ignored:
        target = p.src / rel.rstrip("/")
        junk = ([target] if not rel.endswith("/") else
                [Path(d) / n for d, _, names in os.walk(target) for n in names])
        for path in junk:
            if is_os_metadata(path):
                try:
                    path.unlink()
                except OSError:
                    pass
    for dirpath, _, _ in sorted(os.walk(p.src, topdown=False), key=lambda t: -len(t[0])):
        try:
            os.rmdir(dirpath)
        except OSError:
            pass
    if p.src.exists():
        errors.append(f"{p.src} still has files biolog did not take in; left it in place")
    return errors
