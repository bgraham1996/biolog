"""verify (design D7): finds missing files, changed hashes, orphans, staging leftovers."""

from __future__ import annotations

import os
import sqlite3
import time

import pytest

from biolog import manifest
from biolog.verify import verify

from conftest import ingest_files


def kinds(report):
    return sorted(f.kind for f in report.findings)


def test_clean_registry_verifies_and_stamps_verified_at(cfg, registry):
    report = verify(cfg)
    assert report.ok and report.findings == []
    assert report.datasets == 3 and report.files == 6 and report.bytes_hashed > 0
    conn = sqlite3.connect(cfg.db_path)
    assert conn.execute("SELECT count(*) FROM file WHERE verified_at IS NULL").fetchone() == (0,)
    conn.close()


def test_missing_file(cfg, registry):
    (registry["human"].path / "genomic.gtf.gz").unlink()
    report = verify(cfg)
    assert not report.ok and kinds(report) == ["missing_file"]
    assert report.findings[0].slug == "GCF_000001405.40"


def test_changed_hash_same_size(cfg, registry):
    (registry["reads"].path / "SRR1234567_1.fastq.gz").write_bytes(b"@X1")
    assert kinds(verify(cfg)) == ["hash_changed"]
    # quick mode doesn't hash, but notices the file was modified after it was added
    path = registry["reads"].path / "SRR1234567_1.fastq.gz"
    future = time.time() + 3600
    os.utime(path, (future, future))
    assert kinds(verify(cfg, quick=True)) == ["modified"]


def test_changed_size(cfg, registry):
    (registry["reads"].path / "SRR1234567_1.fastq.gz").write_bytes(b"@longer")
    assert kinds(verify(cfg, quick=True)) == ["size_changed"]


def test_quick_mode_passes_a_clean_registry_without_hashing(cfg, registry):
    report = verify(cfg, quick=True)
    assert report.ok and report.bytes_hashed == 0


def test_orphan_and_extra_file(cfg, data_root, registry):
    stray = data_root / "ncbi" / "genome" / "manual-download"
    stray.mkdir()
    (stray / "x.fa").write_text(">x")
    (stray / ".DS_Store").write_text("")
    (registry["human"].path / "notes.txt").write_text("added later")
    report = verify(cfg)
    assert kinds(report) == ["extra_file", "orphan"]
    orphan = next(f for f in report.findings if f.kind == "orphan")
    assert orphan.path == stray and "1 file(s)" in orphan.message


def test_staging_leftovers(cfg, registry):
    (cfg.staging_dir / "0000-dead").mkdir(parents=True)
    assert kinds(verify(cfg)) == ["staging_leftover"]


def test_missing_dir_missing_and_bad_manifest(cfg, registry):
    import shutil
    shutil.rmtree(registry["reads"].path)
    (registry["index"].path / "biolog.yaml").unlink()
    (registry["human"].path / "biolog.yaml").write_text("biolog_manifest: 1\n")
    assert kinds(verify(cfg)) == ["bad_manifest", "missing_dir", "missing_manifest"]


def test_manifest_and_index_disagree(cfg, registry):
    conn = sqlite3.connect(cfg.db_path)
    conn.execute("UPDATE dataset SET organism = 'Pan troglodytes' WHERE slug = 'SRR1234567'")
    conn.commit()
    conn.close()
    report = verify(cfg)
    assert kinds(report) == ["manifest_mismatch"]
    assert "organism" in report.findings[0].message


def test_manifest_not_indexed(cfg, data_root, registry):
    from conftest import make_dataset, place
    place(data_root, make_dataset(7))
    report = verify(cfg, quick=True)
    assert "not_indexed" in kinds(report)


def test_verify_selected_datasets_skips_tree_checks(cfg, data_root, registry):
    (cfg.staging_dir / "leftover").mkdir(parents=True)
    report = verify(cfg, ["SRR1234567"])
    assert report.ok and report.datasets == 1


def test_no_hash_note_and_rehash(cfg, tmp_path):
    result = ingest_files(cfg, tmp_path, "SRR7654321", {"r.fastq.gz": b"@r"},
                          accessions=["SRR7654321"], source="sra", data_type="reads", hash=False)
    report = verify(cfg)
    assert report.ok and kinds(report) == ["not_hashed"]
    report = verify(cfg, rehash=True)
    assert report.ok and kinds(report) == ["rehashed"]
    ds = manifest.read(result.path)
    assert ds.files[0].sha256 is not None
    report = verify(cfg)  # manifest and index agree, and the hash now checks out
    assert report.ok and report.findings == []
