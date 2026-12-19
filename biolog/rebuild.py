"""Regenerate the SQLite index from the manifests under the data root (design D1).

`rebuild` walks the data root for `biolog.yaml` files and replaces the index's
contents with what they say, in one transaction: readers see the old index or
the new one, never a half-built one. It never touches the data or the
manifests.

- A manifest that can't be read or is invalid is **skipped** and reported
  (exit status non-zero), and the other datasets are still indexed.
- A second manifest with an id or slug already seen (a copied directory, say)
  is skipped and reported too.
- Softer problems are **warnings** and the dataset is still indexed: a source or
  data type outside the configured vocabulary, a `derived_from` pointing at no
  indexed dataset, a directory that isn't where the layout (D2) would put it.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

from . import manifest
from .config import Config
from .db import TABLES, insert_dataset, open_db
from .errors import BiologError, ManifestError
from .model import Dataset


@dataclass
class RebuildReport:
    data_root: Path
    db_path: Path
    indexed: list[tuple[Dataset, Path]] = field(default_factory=list)
    skipped: list[tuple[Path, str]] = field(default_factory=list)  # (manifest path, reason)
    warnings: list[tuple[Path, str]] = field(default_factory=list)  # (dataset dir, message)

    @property
    def files(self) -> int:
        return sum(len(ds.files) for ds, _ in self.indexed)

    @property
    def ok(self) -> bool:
        return not self.skipped


def reserved_dirs(cfg: Config) -> set[Path]:
    """Directories under the data root that never hold datasets."""
    return {cfg.data_root / ".biolog", cfg.data_root / ".staging",
            cfg.staging_dir, cfg.db_path.parent}


def find_manifests(data_root: Path, reserved: set[Path] = frozenset()) -> Iterator[Path]:
    """Yield every dataset manifest under `data_root`, in sorted order.

    Hidden and reserved directories are skipped, symlinks aren't followed, and the
    walk doesn't descend into a dataset once its manifest is found (datasets don't
    nest), so a large reads directory costs nothing to walk past.
    """
    for dirpath, dirnames, filenames in os.walk(data_root):
        here = Path(dirpath)
        if here != data_root and manifest.MANIFEST_NAME in filenames:
            dirnames[:] = []
            yield here / manifest.MANIFEST_NAME
            continue
        dirnames[:] = sorted(
            d for d in dirnames if not d.startswith(".") and here / d not in reserved
        )


def rebuild(cfg: Config) -> RebuildReport:
    root = cfg.data_root
    if not root.is_dir():
        raise BiologError(f"data root does not exist: {root} (set data_root in the config)")

    report = RebuildReport(data_root=root, db_path=cfg.db_path)
    by_id: dict[str, Path] = {}
    by_slug: dict[str, Path] = {}

    for mpath in find_manifests(root, reserved_dirs(cfg)):
        ds_dir = mpath.parent
        try:
            ds = manifest.read(mpath)
        except ManifestError as e:
            report.skipped.append((mpath, str(e)))
            continue
        if ds.id in by_id:
            report.skipped.append((mpath, f"duplicate id {ds.id} (also in {by_id[ds.id]})"))
            continue
        if ds.slug in by_slug:
            report.skipped.append((mpath, f"duplicate slug {ds.slug!r} (also in {by_slug[ds.slug]})"))
            continue
        by_id[ds.id] = ds_dir
        by_slug[ds.slug] = ds_dir

        for problem in manifest.vocab_problems(ds, cfg.sources, cfg.data_types):
            report.warnings.append((ds_dir, problem))
        expected = root / ds.source / ds.data_type / ds.slug
        if ds_dir != expected:
            report.warnings.append(
                (ds_dir, f"not at the layout path {expected.relative_to(root)}")
            )
        report.indexed.append((ds, ds_dir))

    for ds, ds_dir in report.indexed:
        if ds.derived_from and ds.derived_from not in by_id:
            report.warnings.append(
                (ds_dir, f"derived_from {ds.derived_from} is not an indexed dataset")
            )

    conn = open_db(cfg.db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            for table in TABLES:
                conn.execute(f"DELETE FROM {table}")
            for ds, ds_dir in report.indexed:
                insert_dataset(conn, ds, ds_dir)
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
    finally:
        conn.close()
    return report
