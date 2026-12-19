"""The read-only API (phase 5), through FastAPI's TestClient."""

from __future__ import annotations

import sqlite3

import pytest
from fastapi.testclient import TestClient

from biolog.api import create_app


@pytest.fixture
def client(cfg, registry):
    return TestClient(create_app(cfg))


def snapshot(cfg):
    conn = sqlite3.connect(cfg.db_path)
    try:
        return list(conn.iterdump())
    finally:
        conn.close()


def test_health_and_vocab(client):
    r = client.get("/health")
    assert r.status_code == 200 and r.json()["status"] == "ok" and r.json()["datasets"] == 3
    assert "genome" in client.get("/vocab").json()["data_type"]


def test_health_without_a_database(cfg):
    c = TestClient(create_app(cfg))
    assert c.get("/health").json()["status"] == "unavailable"
    r = c.get("/datasets")
    assert r.status_code == 503 and "no registry database" in r.json()["detail"]
    assert not cfg.db_path.exists()  # the API never creates one


def test_list_and_filters(client):
    slugs = lambda r: [d["slug"] for d in r.json()]  # noqa: E731
    assert slugs(client.get("/datasets")) == ["GCF_000001405.40", "GRCh38_star_2.7.11b",
                                              "SRR1234567"]
    assert slugs(client.get("/datasets", params={"data_type": "reads"})) == ["SRR1234567"]
    assert slugs(client.get("/datasets", params={"q": "grch38", "source": "ncbi"})) == [
        "GCF_000001405.40"]
    assert slugs(client.get("/datasets", params={"organism": "MUS"})) == ["SRR1234567"]
    assert slugs(client.get("/datasets", params={"status": "retired"})) == []
    assert client.get("/datasets", params={"status": "bogus"}).status_code == 422
    first = client.get("/datasets").json()[0]
    assert first["files"] == 2 and first["primary_accession"] == "GCF_000001405.40"


def test_show(client, registry):
    r = client.get("/datasets/GCA_000001405.29")
    assert r.status_code == 200
    d = r.json()
    assert d["id"] == registry["human"].dataset.id and len(d["files"]) == 2
    assert [k["slug"] for k in d["derived"]] == ["GRCh38_star_2.7.11b"]
    assert client.get("/datasets/nope").status_code == 404


def test_ambiguous_reference_is_409(cfg, client, tmp_path):
    from conftest import ingest_files
    for slug in ("a", "b"):
        ingest_files(cfg, tmp_path / slug, slug, {"x.txt": b"x"}, accessions=["PRJNA99"],
                     source="ncbi", data_type="other", slug=slug)
    r = client.get("/datasets/PRJNA99")
    assert r.status_code == 409 and "several datasets" in r.json()["detail"]
    assert len(client.get("/accessions/PRJNA99").json()) == 2


def test_path(client, registry):
    human = registry["human"].path
    r = client.get("/datasets/GCF_000001405.40/path")
    assert r.json()["path"] == str(human) and "files" not in r.json()
    r = client.get("/datasets/GCF_000001405.40/path", params={"format": "fasta"})
    assert r.json()["files"] == [str(human / "GCF_000001405.40_genomic.fna.gz")]
    r = client.get("/datasets/GCF_000001405.40/path", params={"file": "genomic.gtf.gz"})
    assert r.json()["files"] == [str(human / "genomic.gtf.gz")]
    assert client.get("/datasets/GCF_000001405.40/path",
                      params={"file": "nope"}).status_code == 404
    assert client.get("/datasets/GCF_000001405.40/path",
                      params={"file": "a", "format": "b"}).status_code == 400


def test_verify_endpoints_report_and_never_write(cfg, client, registry):
    before = snapshot(cfg)
    r = client.get("/datasets/SRR1234567/verify")
    assert r.json()["ok"] is True and r.json()["quick"] is False
    (registry["reads"].path / "SRR1234567_1.fastq.gz").write_bytes(b"@X1")
    r = client.get("/datasets/SRR1234567/verify")
    assert r.json()["ok"] is False
    assert r.json()["findings"][0]["kind"] == "hash_changed"
    whole = client.get("/verify").json()
    assert whole["quick"] is True and whole["datasets"] == 3
    assert snapshot(cfg) == before  # no verified_at stamps, nothing else either


def test_accessions(client):
    r = client.get("/accessions/GCF_000001405.40")
    assert sorted(d["slug"] for d in r.json()) == ["GCF_000001405.40", "GRCh38_star_2.7.11b"]
    assert client.get("/accessions/XYZ").status_code == 404


def test_no_write_methods(client):
    assert client.post("/datasets", json={}).status_code == 405
    assert client.delete("/datasets/SRR1234567").status_code == 405


def test_readonly_connection_cannot_write(cfg, registry):
    from biolog import query
    conn = query.open_readonly(cfg)
    try:
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            conn.execute("DELETE FROM dataset")
    finally:
        conn.close()


def test_serve_command_wires_config(cfg, monkeypatch, capsys):
    import uvicorn
    from biolog.cli import main
    seen = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: seen.update(kw, app=app))
    assert main(["--config", str(cfg.file), "serve", "--port", "9999"]) == 0
    assert seen["host"] == "0.0.0.0" and seen["port"] == 9999
    assert seen["app"].title == "biolog"
    out = capsys.readouterr()
    assert "read-only" in out.out and "no registry database" in out.err
