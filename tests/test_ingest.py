"""Ingest (design D4): staging, move/copy, hashing, checks, failure safety, collisions."""

from __future__ import annotations

import hashlib
import shutil
import sqlite3

import pytest

from biolog import db, ingest, manifest
from biolog.errors import IngestError
from biolog.ingest import IngestRequest
from biolog.rebuild import rebuild

ACC = "GCF_000001405.40"


def make_download(tmp_path, name=ACC, with_md5=True, bad_md5=False):
    src = tmp_path / "downloads" / name
    (src / "extra").mkdir(parents=True)
    (src / f"{name}_genomic.fna.gz").write_bytes(b"ACGT" * 1000)
    (src / "extra" / "genomic.gtf.gz").write_bytes(b"gtf data")
    if with_md5:
        md5 = hashlib.md5(b"ACGT" * 1000).hexdigest()
        if bad_md5:
            md5 = "0" * 32
        (src / "md5checksums.txt").write_text(f"{md5}  ./{name}_genomic.fna.gz\n")
    return src


def req(**kw):
    base = dict(accessions=[ACC], source="ncbi", data_type="genome", organism="Homo sapiens")
    base.update(kw)
    return IngestRequest(**base)


def add(cfg, src, **kw):
    return ingest.execute(cfg, ingest.plan(cfg, src, req(**kw)))


def db_rows(cfg, sql, params=()):
    conn = sqlite3.connect(cfg.db_path)
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def staging_contents(cfg):
    return sorted(p.name for p in cfg.staging_dir.iterdir()) if cfg.staging_dir.exists() else []


def test_move_registers_and_removes_source(cfg, data_root, tmp_path):
    src = make_download(tmp_path)
    result = add(cfg, src)
    dest = data_root / "ncbi" / "genome" / ACC
    assert result.path == dest and not src.exists()
    assert (dest / "extra" / "genomic.gtf.gz").read_bytes() == b"gtf data"
    ds = manifest.read(dest)
    assert ds == result.dataset
    fasta = next(f for f in ds.files if f.format == "fasta")
    assert fasta.sha256 == hashlib.sha256(b"ACGT" * 1000).hexdigest()
    assert fasta.md5_source == hashlib.md5(b"ACGT" * 1000).hexdigest()
    assert ds.primary_accession.namespace == "RefSeq"
    assert db_rows(cfg, "SELECT slug, path FROM dataset") == [(ACC, str(dest))]
    assert db_rows(cfg, "SELECT count(*) FROM file") == [(3,)]
    assert staging_contents(cfg) == []


def test_ingested_database_matches_a_rebuild(cfg, tmp_path):
    add(cfg, make_download(tmp_path))
    add(cfg, make_download(tmp_path, name="GCF_000001635.27"),
        accessions=["GCF_000001635.27"], tags=["mouse"])
    conn = sqlite3.connect(cfg.db_path)
    before = list(conn.iterdump())
    conn.close()
    assert rebuild(cfg).ok
    conn = sqlite3.connect(cfg.db_path)
    assert list(conn.iterdump()) == before
    conn.close()


def test_copy_keeps_the_source(cfg, data_root, tmp_path):
    src = make_download(tmp_path)
    result = add(cfg, src, mode="copy")
    assert (src / f"{ACC}_genomic.fna.gz").exists()
    assert (result.path / f"{ACC}_genomic.fna.gz").read_bytes() == b"ACGT" * 1000


def test_config_default_mode_copy(tmp_path, data_root):
    from biolog.config import load_config
    (tmp_path / "c.yaml").write_text(f"data_root: {data_root}\ningest: {{default_mode: copy}}\n")
    cfg = load_config(tmp_path / "c.yaml")
    src = make_download(tmp_path)
    add(cfg, src)
    assert src.exists()


def test_cross_filesystem_move_copies_then_deletes(cfg, tmp_path, monkeypatch):
    src = make_download(tmp_path)
    (src / "extra" / "emptydir").mkdir()
    real = ingest._device
    monkeypatch.setattr(ingest, "_device", lambda p: -1 if p == src else real(p))
    result = add(cfg, src)
    assert not src.exists()
    assert manifest.read(result.path).files[0].sha256 is not None


def test_cross_filesystem_move_leaves_unrecorded_files(cfg, tmp_path, monkeypatch):
    src = make_download(tmp_path)
    p = ingest.plan(cfg, src, req())
    (src / "arrived-late.txt").write_text("x")  # appears after planning
    real = ingest._device
    monkeypatch.setattr(ingest, "_device", lambda x: -1 if x == src else real(x))
    result = ingest.execute(cfg, p)
    assert (src / "arrived-late.txt").exists()
    assert not (src / f"{ACC}_genomic.fna.gz").exists()
    assert any("did not take in" in w for w in result.warnings)


def test_md5_mismatch_registers_nothing_and_restores_source(cfg, data_root, tmp_path):
    src = make_download(tmp_path, bad_md5=True)
    with pytest.raises(IngestError, match="does not match the published") as e:
        add(cfg, src)
    assert "put back where it was" in str(e.value)
    assert (src / f"{ACC}_genomic.fna.gz").exists() and not (src / "biolog.yaml").exists()
    assert not (data_root / "ncbi").exists()
    assert staging_contents(cfg) == []
    assert not cfg.db_path.exists() or db_rows(cfg, "SELECT count(*) FROM dataset") == [(0,)]


def test_md5_mismatch_on_copy_leaves_partial_copy_in_staging(cfg, tmp_path):
    src = make_download(tmp_path, bad_md5=True)
    with pytest.raises(IngestError, match="left in") as e:
        add(cfg, src, mode="copy")
    assert src.exists() and len(staging_contents(cfg)) == 1
    assert str(cfg.staging_dir) in str(e.value)


def test_failure_during_commit_leaves_nothing_half_registered(cfg, data_root, tmp_path,
                                                              monkeypatch):
    add(cfg, make_download(tmp_path, name="GCF_000001635.27"), accessions=["GCF_000001635.27"])
    src = make_download(tmp_path)

    def boom(*a, **k):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(ingest, "insert_dataset", boom)
    with pytest.raises(IngestError, match="disk on fire"):
        add(cfg, src)
    assert src.exists() and not (src / "biolog.yaml").exists()
    assert not (data_root / "ncbi" / "genome" / ACC).exists()
    assert db_rows(cfg, "SELECT slug FROM dataset") == [("GCF_000001635.27",)]
    assert staging_contents(cfg) == []


def test_failure_at_db_commit_undoes_the_rename(cfg, data_root, tmp_path, monkeypatch):
    src = make_download(tmp_path)
    real_open = ingest.open_db

    class FailingCommit:
        def __init__(self, conn):
            self._conn = conn

        def commit(self):
            raise sqlite3.OperationalError("database is locked")

        def __getattr__(self, name):
            return getattr(self._conn, name)

    monkeypatch.setattr(ingest, "open_db", lambda p: FailingCommit(real_open(p)))
    with pytest.raises(IngestError, match="database is locked"):
        add(cfg, src)
    assert src.exists() and not (data_root / "ncbi" / "genome" / ACC).exists()
    assert db_rows(cfg, "SELECT count(*) FROM dataset") == [(0,)]


def test_slug_collision_gets_a_suffix(cfg, data_root, tmp_path):
    add(cfg, make_download(tmp_path))
    second = make_download(tmp_path / "again")
    p = ingest.plan(cfg, second, req())
    assert p.dataset.slug == f"{ACC}-2"
    assert any("is taken" in w for w in p.warnings)
    assert any("already on dataset" in w for w in p.warnings)
    result = ingest.execute(cfg, p)
    assert result.path == data_root / "ncbi" / "genome" / f"{ACC}-2"


def test_directory_on_disk_but_not_in_db_also_collides(cfg, data_root, tmp_path):
    (data_root / "ncbi" / "genome" / ACC).mkdir(parents=True)
    assert ingest.plan(cfg, make_download(tmp_path), req()).dataset.slug == f"{ACC}-2"


def test_version_goes_into_slug():
    assert ingest.make_slug("homo_sapiens", "112") == "homo_sapiens_112"
    assert ingest.make_slug("GCF_000001405.40", "40") == "GCF_000001405.40"
    assert ingest.make_slug("weird name/x", None) == "weird_name_x"


def test_dry_run_plan_changes_nothing(cfg, data_root, tmp_path):
    src = make_download(tmp_path)
    before = sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*"))
    p = ingest.plan(cfg, src, req())
    assert p.dest == data_root / "ncbi" / "genome" / ACC
    assert sorted(x.relative_to(tmp_path) for x in tmp_path.rglob("*")) == before
    assert not cfg.db_path.exists() and not cfg.staging_dir.exists()


def test_no_hash(cfg, tmp_path):
    p = ingest.plan(cfg, make_download(tmp_path), req(hash=False))
    assert any("--no-hash" in w for w in p.warnings)
    ds = ingest.execute(cfg, p).dataset
    assert all(f.sha256 is None and f.md5_source is None for f in ds.files)


def test_single_file(cfg, data_root, tmp_path):
    f = tmp_path / "UP000005640_9606.fasta.gz"
    f.write_bytes(b">p\nMK")
    r = IngestRequest(accessions=["UP000005640"], source="uniprot", data_type="proteome")
    result = ingest.execute(cfg, ingest.plan(cfg, f, r))
    assert not f.exists()
    assert (result.path / f.name).read_bytes() == b">p\nMK"
    assert [x.path for x in result.dataset.files] == [f.name]


def test_single_file_failure_is_put_back(cfg, tmp_path, monkeypatch):
    f = tmp_path / "UP000005640_9606.fasta.gz"
    f.write_bytes(b">p")
    monkeypatch.setattr(ingest, "insert_dataset", lambda *a: 1 / 0)
    r = IngestRequest(accessions=["UP000005640"], source="uniprot", data_type="proteome")
    with pytest.raises(IngestError):
        ingest.execute(cfg, ingest.plan(cfg, f, r))
    assert f.read_bytes() == b">p" and staging_contents(cfg) == []


def test_derived_from_resolves_slug_to_id(cfg, tmp_path):
    parent = add(cfg, make_download(tmp_path)).dataset
    idx = tmp_path / "star_index"
    idx.mkdir()
    (idx / "SA").write_bytes(b"index")
    child = ingest.execute(cfg, ingest.plan(cfg, idx, req(
        accessions=[ACC], data_type="index", slug="GRCh38_star",
        derived_from=ACC, derivation="STAR 2.7.11b"))).dataset
    assert child.derived_from == parent.id
    assert db_rows(cfg, "SELECT derived_from FROM dataset WHERE slug = 'GRCh38_star'") == [
        (parent.id,)]


def test_derived_from_unknown_is_refused(cfg, tmp_path):
    add(cfg, make_download(tmp_path))
    with pytest.raises(IngestError, match="no registered dataset"):
        ingest.plan(cfg, make_download(tmp_path / "b"), req(derived_from="nope"))


@pytest.mark.parametrize("kw, match", [
    (dict(accessions=[]), "missing required: accession"),
    (dict(source="jgi"), "not one of"),
    (dict(data_type="variants"), "not one of"),
    (dict(accessions=[ACC, ACC]), "twice"),
    (dict(slug=".hidden"), "not usable"),
    (dict(taxid=0), "taxid"),
])
def test_bad_requests_are_refused_before_anything_moves(cfg, tmp_path, kw, match):
    src = make_download(tmp_path)
    with pytest.raises(Exception, match=match):
        ingest.plan(cfg, src, req(**kw))
    assert src.exists()


def test_source_inside_data_root_is_refused(cfg, data_root):
    inside = data_root / "incoming"
    inside.mkdir()
    (inside / "x.fa").write_text(">x")
    with pytest.raises(IngestError, match="adopt"):
        ingest.plan(cfg, inside, req())
    with pytest.raises(IngestError, match="contains the registry"):
        ingest.plan(cfg, data_root.parent, req())


def test_missing_data_root(tmp_path):
    from biolog.config import load_config
    (tmp_path / "c.yaml").write_text(f"data_root: {tmp_path}/nope\n")
    with pytest.raises(IngestError, match="data root does not exist"):
        ingest.plan(load_config(tmp_path / "c.yaml"), make_download(tmp_path), req())


def test_guesses():
    from biolog.inspection import Inspection, FoundFile
    from pathlib import Path
    insp = Inspection(Path("/x"), False, files=[FoundFile("SRR1234567_1.fastq.gz", 1, "fastq")],
                      accessions=["SRR1234567"])
    r = ingest.apply_guesses(insp, IngestRequest(), confident_only=True)
    assert (r.accessions, r.source, r.data_type) == (["SRR1234567"], "sra", "reads")
    insp.accessions = ["SRR1234567", "SRR7654321"]
    assert ingest.apply_guesses(insp, IngestRequest(), confident_only=True).accessions == []
    assert ingest.apply_guesses(insp, IngestRequest(), confident_only=False).accessions == [
        "SRR1234567"]
