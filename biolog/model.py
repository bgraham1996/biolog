"""The dataset data model (design D3) and the built-in vocabularies.

A `Dataset` is exactly what a manifest holds. Its filesystem path is *not* part
of it: the path is wherever the manifest sits, so a moved data root is fixed by
`rebuild` rather than by editing manifests.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Built-in controlled vocabularies (D3). The config can add to them (D9).
SOURCES: tuple[str, ...] = ("ncbi", "ena", "sra", "geo", "ensembl", "uniprot", "other")
DATA_TYPES: tuple[str, ...] = (
    "genome", "annotation", "transcriptome", "reads", "proteome", "index", "other",
)
STATUSES: tuple[str, ...] = ("active", "retired")

# Vocabulary terms become directory names (D2), so keep them boring.
VOCAB_TERM = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
# A slug is the dataset's directory name: readable, no separators, not hidden.
SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


@dataclass(frozen=True)
class Accession:
    accession: str
    namespace: str | None = None  # RefSeq, GenBank, SRA, GEO, ENA, Ensembl, UniProt, …
    primary: bool = False


@dataclass(frozen=True)
class FileEntry:
    path: str  # relative to the dataset directory, POSIX separators
    size: int
    format: str | None = None
    sha256: str | None = None  # None only when ingested with --no-hash
    md5_source: str | None = None  # the md5 the source published, if any


@dataclass(frozen=True)
class Dataset:
    id: str  # uuid4, generated at ingest; stable across rebuilds
    slug: str
    source: str
    data_type: str
    added_at: str  # ISO 8601, UTC
    accessions: tuple[Accession, ...]
    files: tuple[FileEntry, ...]
    organism: str | None = None
    taxid: int | None = None
    version: str | None = None
    title: str | None = None
    source_url: str | None = None
    notes: str | None = None
    derived_from: str | None = None  # id of the parent dataset (D6)
    derivation: str | None = None  # how it was derived from the parent
    status: str = "active"
    tags: tuple[str, ...] = ()

    @property
    def primary_accession(self) -> Accession:
        return next(a for a in self.accessions if a.primary)
