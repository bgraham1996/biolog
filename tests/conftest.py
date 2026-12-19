"""Shared fixtures for the biolog tests: throwaway data roots and datasets. No network."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from biolog import manifest
from biolog.config import Config, load_config
from biolog.model import Accession, Dataset, FileEntry


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    """Point HOME at a temp dir and clear $BIOLOG_CONFIG, so no test reads real config."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("BIOLOG_CONFIG", raising=False)
    return home


@pytest.fixture
def data_root(tmp_path) -> Path:
    root = tmp_path / "biosets"
    root.mkdir()
    return root


@pytest.fixture
def cfg(tmp_path, data_root) -> Config:
    path = tmp_path / "config.yaml"
    path.write_text(f"data_root: {data_root}\n")
    return load_config(path)


def make_dataset(n: int = 1, **overrides) -> Dataset:
    """A valid dataset; `n` varies the id/slug/accession so several can coexist."""
    acc = f"GCF_{n:09d}.1"
    ds = Dataset(
        id=f"00000000-0000-4000-8000-{n:012d}",
        slug=acc,
        source="ncbi",
        data_type="genome",
        added_at="2026-12-18T12:00:00Z",
        organism="Homo sapiens",
        taxid=9606,
        version="1",
        title=f"Test assembly {n}",
        tags=("test",),
        accessions=(Accession(acc, "RefSeq", True), Accession(f"GCA_{n:09d}.1", "GenBank")),
        files=(
            FileEntry(f"{acc}_genomic.fna.gz", 1234, "fasta", "a" * 64, "b" * 32),
            FileEntry("annotation/genomic.gtf.gz", 99, "gtf", "c" * 64),
        ),
    )
    return replace(ds, **overrides)


def place(root: Path, ds: Dataset, rel: str | None = None) -> Path:
    """Write `ds`'s manifest at its layout path (or `rel`) under `root`; return the directory."""
    d = root / (rel or f"{ds.source}/{ds.data_type}/{ds.slug}")
    d.mkdir(parents=True, exist_ok=True)
    manifest.write(d, ds)
    return d


def ingest_files(cfg, tmp_path, name: str, files: dict[str, bytes], **request):
    """Create a download folder with `files` and ingest it for real; return the Result."""
    from biolog import ingest

    src = tmp_path / "downloads" / name
    for rel, data in files.items():
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_bytes(data)
    return ingest.execute(cfg, ingest.plan(cfg, src, ingest.IngestRequest(**request)))


@pytest.fixture
def registry(cfg, tmp_path):
    """Three real datasets: a human genome, an index derived from it, and mouse reads."""
    human = ingest_files(cfg, tmp_path, "GCF_000001405.40",
                         {"GCF_000001405.40_genomic.fna.gz": b"ACGT" * 100,
                          "genomic.gtf.gz": b"gtf"},
                         accessions=["GCF_000001405.40", "GCA_000001405.29"], source="ncbi",
                         data_type="genome", organism="Homo sapiens", taxid=9606,
                         title="GRCh38.p14", tags=["reference"])
    index = ingest_files(cfg, tmp_path, "star", {"SA": b"index", "Genome": b"g"},
                         accessions=["GCF_000001405.40"], source="other", data_type="index",
                         organism="Homo sapiens", slug="GRCh38_star_2.7.11b",
                         derived_from="GCF_000001405.40", derivation="STAR 2.7.11b genomeGenerate")
    reads = ingest_files(cfg, tmp_path, "SRR1234567",
                         {"SRR1234567_1.fastq.gz": b"@r1", "SRR1234567_2.fastq.gz": b"@r2"},
                         accessions=["SRR1234567"], source="sra", data_type="reads",
                         organism="Mus musculus", taxid=10090, notes="pilot run, 100% lane")
    return {"human": human, "index": index, "reads": reads}
