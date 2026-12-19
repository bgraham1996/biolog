"""Rebuilding the index from manifests (design D1), and the schema it writes into (D3)."""

from __future__ import annotations

import shutil
import sqlite3
from dataclasses import replace

import pytest

from biolog import db
from biolog.errors import BiologError, SchemaError
from biolog.rebuild import find_manifests, rebuild

from conftest import make_dataset, place


def dump(path) -> list[str]:
    conn = sqlite3.connect(path)
    try:
        return list(conn.iterdump())
    finally:
        conn.close()


def rows(cfg, sql, params=()):
    conn = db.open_db(cfg.db_path)
    try:
        return [tuple(r) for r in conn.execute(sql, params)]
    finally:
        conn.close()


def test_rebuild_indexes_every_manifest(cfg, data_root):
    a = place(data_root, make_dataset(1))
    place(data_root, make_dataset(2, source="ensembl", data_type="annotation", tags=()))
    report = rebuild(cfg)
    assert report.ok and not report.warnings
    assert len(report.indexed) == 2 and report.files == 4
    assert cfg.db_path == data_root / ".biolog" / "registry.db"
    assert rows(cfg, "SELECT slug, path, taxid, status FROM dataset WHERE id = ?",
                (make_dataset(1).id,)) == [("GCF_000000001.1", str(a), 9606, "active")]
    assert rows(cfg, "SELECT accession, namespace, is_primary FROM accession "
                     "WHERE dataset_id = ? ORDER BY accession", (make_dataset(1).id,)) == [
        ("GCA_000000001.1", "GenBank", 0), ("GCF_000000001.1", "RefSeq", 1)]
    assert rows(cfg, "SELECT rel_path, size, sha256, md5_source FROM file "
                     "WHERE dataset_id = ? ORDER BY rel_path", (make_dataset(1).id,))[0] == (
        "GCF_000000001.1_genomic.fna.gz", 1234, "a" * 64, "b" * 32)
    assert rows(cfg, "SELECT tag FROM tag") == [("test",)]


def test_rebuild_produces_the_same_database(cfg, data_root):
    for n in range(1, 4):
        place(data_root, make_dataset(n))
    rebuild(cfg)
    first = dump(cfg.db_path)
    rebuild(cfg)
    assert dump(cfg.db_path) == first
    # From nothing at all: the identities come from the manifests, so they match.
    shutil.rmtree(cfg.db_path.parent)
    rebuild(cfg)
    assert dump(cfg.db_path) == first


def test_rebuild_drops_datasets_whose_directory_is_gone(cfg, data_root):
    gone = place(data_root, make_dataset(1))
    place(data_root, make_dataset(2))
    rebuild(cfg)
    shutil.rmtree(gone)
    rebuild(cfg)
    assert rows(cfg, "SELECT slug FROM dataset") == [("GCF_000000002.1",)]
    assert rows(cfg, "SELECT count(*) FROM file") == [(2,)]


def test_moved_data_root_is_fixed_by_rebuild(cfg, data_root, tmp_path):
    place(data_root, make_dataset(1))
    new_root = tmp_path / "moved"
    data_root.rename(new_root)
    from biolog.config import load_config
    (tmp_path / "c2.yaml").write_text(f"data_root: {new_root}\n")
    cfg2 = load_config(tmp_path / "c2.yaml")
    rebuild(cfg2)
    [(path,)] = rows(cfg2, "SELECT path FROM dataset")
    assert path == str(new_root / "ncbi/genome/GCF_000000001.1")


def test_invalid_manifest_is_skipped_and_others_indexed(cfg, data_root):
    place(data_root, make_dataset(1))
    broken = data_root / "ncbi/genome/broken"
    broken.mkdir(parents=True)
    (broken / "biolog.yaml").write_text("biolog_manifest: 1\nid: nope\n")
    report = rebuild(cfg)
    assert not report.ok
    assert [p for p, _ in report.skipped] == [broken / "biolog.yaml"]
    assert "invalid manifest" in report.skipped[0][1]
    assert rows(cfg, "SELECT slug FROM dataset") == [("GCF_000000001.1",)]


def test_duplicate_id_and_slug_are_skipped(cfg, data_root):
    place(data_root, make_dataset(1))
    place(data_root, make_dataset(1), rel="ncbi/genome/copy-of-1")  # copied directory
    place(data_root, make_dataset(2, slug="GCF_000000001.1"), rel="other/other/x")
    report = rebuild(cfg)
    reasons = [r for _, r in report.skipped]
    assert any("duplicate id" in r for r in reasons)
    assert any("duplicate slug" in r for r in reasons)
    assert rows(cfg, "SELECT count(*) FROM dataset") == [(1,)]


def test_soft_problems_warn_but_still_index(cfg, data_root):
    place(data_root, make_dataset(1, source="jgi"))
    place(data_root, make_dataset(2, derived_from=make_dataset(9).id, derivation="filtered"))
    place(data_root, make_dataset(3), rel="ncbi/genome/somewhere-else")
    report = rebuild(cfg)
    assert report.ok and len(report.indexed) == 3
    messages = " | ".join(m for _, m in report.warnings)
    assert "source 'jgi' is not in the configured vocabulary" in messages
    assert "derived_from" in messages and "not an indexed dataset" in messages
    assert "not at the layout path ncbi/genome/GCF_000000003.1" in messages


def test_derived_from_an_indexed_dataset_is_clean(cfg, data_root):
    parent = make_dataset(1)
    place(data_root, parent)
    place(data_root, make_dataset(2, data_type="index", derived_from=parent.id,
                                  derivation="STAR 2.7.11b index"))
    report = rebuild(cfg)
    assert report.ok and not report.warnings
    assert rows(cfg, "SELECT derived_from FROM dataset WHERE derivation IS NOT NULL") == [
        (parent.id,)]


def test_reserved_hidden_and_nested_manifests_are_ignored(cfg, data_root):
    outer = place(data_root, make_dataset(1))
    place(data_root, make_dataset(2), rel=".staging/some-id")
    place(data_root, make_dataset(3), rel=".biolog/x")
    place(data_root, make_dataset(4), rel=".hidden/x")
    place(data_root, make_dataset(5), rel=f"{outer.relative_to(data_root)}/inner")
    assert list(find_manifests(data_root)) == [outer / "biolog.yaml"]
    assert len(rebuild(cfg).indexed) == 1


def test_custom_staging_dir_inside_root_is_skipped(tmp_path, data_root):
    from biolog.config import load_config
    (tmp_path / "c.yaml").write_text(f"data_root: {data_root}\nstaging_dir: {data_root}/incoming\n")
    cfg = load_config(tmp_path / "c.yaml")
    place(data_root, make_dataset(1), rel="incoming/x")
    assert rebuild(cfg).indexed == []


def test_missing_data_root_is_an_error_and_creates_nothing(tmp_path):
    from biolog.config import load_config
    (tmp_path / "c.yaml").write_text(f"data_root: {tmp_path}/nope\n")
    with pytest.raises(BiologError, match="data root does not exist"):
        rebuild(load_config(tmp_path / "c.yaml"))
    assert not (tmp_path / "nope").exists()


def test_failed_rebuild_keeps_the_old_index(cfg, data_root, monkeypatch):
    place(data_root, make_dataset(1))
    rebuild(cfg)
    before = dump(cfg.db_path)
    place(data_root, make_dataset(2))

    def boom(*args, **kwargs):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr("biolog.rebuild.insert_dataset", boom)
    with pytest.raises(RuntimeError):
        rebuild(cfg)
    assert dump(cfg.db_path) == before


def test_schema_constraints(cfg):
    conn = db.open_db(cfg.db_path)
    try:
        ds = make_dataset(1)
        db.insert_dataset(conn, ds, "/x")
        conn.commit()
        with pytest.raises(sqlite3.IntegrityError):  # second primary accession
            conn.execute("INSERT INTO accession VALUES (?, 'X', NULL, 1)", (ds.id,))
        with pytest.raises(sqlite3.IntegrityError):  # bad status
            db.insert_dataset(conn, replace(make_dataset(2), status="gone"), "/y")
        conn.rollback()
        assert db.schema_version(conn) == db.SCHEMA_VERSION
    finally:
        conn.close()


def test_newer_schema_is_refused(cfg):
    conn = db.open_db(cfg.db_path)
    conn.execute("UPDATE meta SET value = '99' WHERE key = 'schema_version'")
    conn.commit()
    conn.close()
    with pytest.raises(SchemaError, match="newer than this biolog"):
        db.open_db(cfg.db_path)
