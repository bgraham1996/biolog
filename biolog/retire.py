"""Retire a dataset (design D5): a status flag, never a deletion.

The manifest is changed first (it's the source of truth), then the index. If the
index update fails, `rebuild` brings it back in line. The data files are not
touched; deleting them is a separate, deliberate step outside biolog v1.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field, replace

from . import manifest
from .config import Config
from .errors import BiologError
from .query import Entry, children, load, open_registry, resolve


@dataclass
class RetireResult:
    entry: Entry
    changed: bool
    warnings: list[str] = field(default_factory=list)


def retire(cfg: Config, ref: str, reason: str | None = None, *, undo: bool = False) -> RetireResult:
    new_status = "active" if undo else "retired"
    conn = open_registry(cfg)
    try:
        entry = resolve(conn, ref)
        on_disk = manifest.read(entry.path)
        if on_disk.id != entry.dataset.id:
            raise BiologError(f"{entry.path}: the manifest there is for a different dataset "
                              "(run `biolog verify`)")
        warnings = []
        if on_disk.status == new_status:
            return RetireResult(entry, False, [f"{entry.dataset.slug} is already {new_status}"])
        if not undo:
            active_children = [c["slug"] for c in children(conn, on_disk.id)
                               if c["status"] == "active"]
            if active_children:
                warnings.append("datasets derived from it are still active: "
                                + ", ".join(active_children))
        today = dt.date.today().isoformat()
        line = f"{'Un-retired' if undo else 'Retired'} {today}" + (f": {reason}" if reason else "")
        notes = f"{on_disk.notes}\n{line}" if on_disk.notes else line
        updated = replace(on_disk, status=new_status, notes=notes)
        manifest.write(entry.path, updated)
        with conn:
            conn.execute("UPDATE dataset SET status = ?, notes = ? WHERE id = ?",
                         (updated.status, updated.notes, updated.id))
        return RetireResult(load(conn, updated.id), True, warnings)
    finally:
        conn.close()
