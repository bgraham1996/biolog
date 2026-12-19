"""Reading the registry: resolve, list/search filters, loading datasets back from the index."""

from __future__ import annotations

import pytest

from biolog import manifest, query
from biolog.errors import BiologError
from biolog.retire import retire


@pytest.fixture
def conn(cfg, registry):
    c = query.open_registry(cfg)
    yield c
    c.close()


def slugs(entries):
    return [e.dataset.slug for e in entries]


def test_open_registry_never_creates(cfg):
    with pytest.raises(BiologError, match="no registry database"):
        query.open_registry(cfg)
    assert not cfg.db_path.exists()


def test_load_matches_the_manifest(conn, registry):
    for result in registry.values():
        entry = query.load(conn, result.dataset.id)
        assert entry.dataset == manifest.read(result.path) == result.dataset
        assert entry.path == result.path


def test_resolve_by_id_slug_and_accession(conn, registry):
    human = registry["human"].dataset
    assert query.resolve(conn, human.id).dataset.id == human.id
    assert query.resolve(conn, human.slug).dataset.id == human.id
    # Primary on both the genome and the index, but it is also the genome's slug: slug wins.
    assert query.resolve(conn, "GCF_000001405.40").dataset.id == human.id
    # A secondary accession on one dataset is unique.
    assert query.resolve(conn, "GCA_000001405.29").dataset.id == human.id
    assert query.resolve(conn, "SRR1234567").dataset.slug == "SRR1234567"
    with pytest.raises(query.NotFound, match="no dataset matches"):
        query.resolve(conn, "nope")


def test_ambiguous_accession(cfg, tmp_path, registry):
    from conftest import ingest_files
    for slug in ("a", "b"):
        ingest_files(cfg, tmp_path / slug, slug, {"x.txt": b"x"}, accessions=["PRJNA99"],
                     source="ncbi", data_type="other", slug=slug)
    c = query.open_registry(cfg)
    try:
        with pytest.raises(query.NotFound, match=r"several datasets: a \(active\), b"):
            query.resolve(c, "PRJNA99")
    finally:
        c.close()


def test_resolve_prefers_the_active_holder(cfg, tmp_path, registry):
    from conftest import ingest_files
    for slug in ("a", "b"):
        ingest_files(cfg, tmp_path / slug, slug, {"x.txt": b"x"}, accessions=["PRJNA99"],
                     source="ncbi", data_type="other", slug=slug)
    retire(cfg, "a")
    c = query.open_registry(cfg)
    try:
        assert query.resolve(c, "PRJNA99").dataset.slug == "b"
    finally:
        c.close()


def test_resolve_prefers_primary_holder(cfg, tmp_path, registry):
    from conftest import ingest_files
    ingest_files(cfg, tmp_path, "x", {"a.txt": b"a"}, accessions=["PRJNA1", "SRR1234567"],
                 source="ncbi", data_type="other")
    c = query.open_registry(cfg)
    try:  # SRR1234567 is primary only on the reads dataset
        assert query.resolve(c, "SRR1234567").dataset.slug == "SRR1234567"
    finally:
        c.close()


@pytest.mark.parametrize("filters, expected", [
    (query.Filters(), ["GCF_000001405.40", "GRCh38_star_2.7.11b", "SRR1234567"]),
    (query.Filters(source="sra"), ["SRR1234567"]),
    (query.Filters(data_type="index"), ["GRCh38_star_2.7.11b"]),
    (query.Filters(organism="homo"), ["GCF_000001405.40", "GRCh38_star_2.7.11b"]),
    (query.Filters(tag="reference"), ["GCF_000001405.40"]),
    (query.Filters(text="grch38"), ["GCF_000001405.40", "GRCh38_star_2.7.11b"]),
    (query.Filters(text="GCA_000001405"), ["GCF_000001405.40"]),
    (query.Filters(text="10090"), ["SRR1234567"]),
    (query.Filters(text="100%"), ["SRR1234567"]),  # % is literal, not a wildcard
    (query.Filters(text="STAR 2.7"), ["GRCh38_star_2.7.11b"]),
    (query.Filters(text="nothing"), []),
])
def test_find(conn, filters, expected):
    assert slugs(query.find(conn, filters)) == expected


def test_status_filter(cfg, registry):
    retire(cfg, "SRR1234567")
    c = query.open_registry(cfg)
    try:
        assert "SRR1234567" not in slugs(query.find(c))
        assert slugs(query.find(c, query.Filters(status="retired"))) == ["SRR1234567"]
        assert len(query.find(c, query.Filters(status="all"))) == 3
    finally:
        c.close()


def test_to_dict(conn, registry):
    d = query.resolve(conn, "SRR1234567").to_dict()
    assert d["path"] == str(registry["reads"].path) and d["total_size"] == 6
    assert "biolog_manifest" not in d and d["files"][0]["verified_at"] is None
