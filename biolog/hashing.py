"""File hashing and hash-while-copying (design D7, Q4).

sha256 is what biolog records. md5 is only computed when the source published
one to check against, so it costs nothing otherwise.
"""

from __future__ import annotations

import hashlib
import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

CHUNK = 8 * 1024 * 1024


@dataclass(frozen=True)
class Digest:
    size: int
    sha256: str | None
    md5: str | None


def hash_file(path: str | Path, *, sha256: bool = True, md5: bool = False,
              on_bytes: Callable[[int], None] | None = None) -> Digest:
    """Read a file once, computing the requested digests. `on_bytes` is told each chunk's size."""
    h_sha = hashlib.sha256() if sha256 else None
    h_md5 = hashlib.md5(usedforsecurity=False) if md5 else None
    size = 0
    with open(path, "rb") as fh:
        while chunk := fh.read(CHUNK):
            size += len(chunk)
            if h_sha:
                h_sha.update(chunk)
            if h_md5:
                h_md5.update(chunk)
            if on_bytes:
                on_bytes(len(chunk))
    return Digest(size, h_sha.hexdigest() if h_sha else None, h_md5.hexdigest() if h_md5 else None)


def copy_hashing(src: str | Path, dst: str | Path, *, sha256: bool = True,
                 md5: bool = False, on_bytes: Callable[[int], None] | None = None) -> Digest:
    """Copy `src` to `dst` (which must not exist), hashing the bytes as they stream.

    The copy is fsynced and keeps the source's permissions and timestamps (so a
    later `verify --quick` on mtime works).
    """
    h_sha = hashlib.sha256() if sha256 else None
    h_md5 = hashlib.md5(usedforsecurity=False) if md5 else None
    size = 0
    with open(src, "rb") as fin, open(dst, "xb") as fout:
        while chunk := fin.read(CHUNK):
            size += len(chunk)
            if h_sha:
                h_sha.update(chunk)
            if h_md5:
                h_md5.update(chunk)
            fout.write(chunk)
            if on_bytes:
                on_bytes(len(chunk))
        fout.flush()
        os.fsync(fout.fileno())
    shutil.copystat(src, dst)
    return Digest(size, h_sha.hexdigest() if h_sha else None, h_md5.hexdigest() if h_md5 else None)
