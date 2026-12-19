"""Manifest read/write (design D1): round-trip, atomic write, validation."""

from __future__ import annotations

from dataclasses import replace

import pytest
import yaml

from biolog import manifest
from biolog.errors import ManifestError
from biolog.model import Accession, FileEntry

from conftest import make_dataset


def test_round_trip(tmp_path):
    ds = make_dataset()
    path = manifest.write(tmp_path, ds)
    assert path == tmp_path / "biolog.yaml"
    assert manifest.read(tmp_path) == ds
    assert manifest.read(path) == ds


def test_round_trip_minimal_dataset(tmp_path):
    ds = make_dataset(organism=None, taxid=None, version=None, title=None, tags=(),
                      accessions=(Accession("SRR1", primary=True),),
                      files=(FileEntry("r_1.fastq.gz", 0),))
    manifest.write(tmp_path, ds)
    assert manifest.read(tmp_path) == ds


def test_written_manifest_is_readable_yaml_with_header(tmp_path):
    manifest.write(tmp_path, make_dataset(version="112", added_at="2026-12-18T12:00:00Z"))
    text = (tmp_path / "biolog.yaml").read_text()
    assert text.startswith("# biolog dataset manifest")
    data = yaml.safe_load(text)
    # Strings that look like numbers/timestamps stay strings.
    assert data["version"] == "112"
    assert data["added_at"] == "2026-12-18T12:00:00Z"
    assert list(data)[:3] == ["biolog_manifest", "id", "slug"]


def test_write_leaves_no_temp_files_and_replaces(tmp_path):
    tmp_path = tmp_path / "ds"
    tmp_path.mkdir()
    manifest.write(tmp_path, make_dataset(title="first"))
    manifest.write(tmp_path, make_dataset(title="second"))
    assert [p.name for p in tmp_path.iterdir()] == ["biolog.yaml"]
    assert manifest.read(tmp_path).title == "second"


def test_invalid_dataset_is_never_written(tmp_path):
    tmp_path = tmp_path / "ds"
    tmp_path.mkdir()
    with pytest.raises(ManifestError):
        manifest.write(tmp_path, make_dataset(id="not-a-uuid"))
    assert list(tmp_path.iterdir()) == []


def test_hand_touched_yaml_types_are_normalised():
    text = manifest.dumps(make_dataset())
    text = text.replace("version: '1'", "version: 112").replace(
        "added_at: '2026-12-18T12:00:00Z'", "added_at: 2026-12-18 12:00:00")
    ds = manifest.loads(text)
    assert ds.version == "112"
    assert ds.added_at == "2026-12-18T12:00:00Z"


def _data():
    return manifest.to_dict(make_dataset())


def _mutate(**changes):
    d = _data()
    for key, value in changes.items():
        if value is KeyError:
            d.pop(key)
        else:
            d[key] = value
    return yaml.safe_dump(d)


@pytest.mark.parametrize("changes, match", [
    ({"biolog_manifest": KeyError}, "biolog_manifest: missing"),
    ({"biolog_manifest": 2}, "newer than this biolog"),
    ({"id": KeyError}, "id: expected"),
    ({"id": "00000000-0000-4000-8000-00000000000A"}, "id: expected a lowercase UUID"),
    ({"slug": "../evil"}, "slug"),
    ({"slug": ".hidden"}, "slug"),
    ({"source": "NCBI"}, "source"),
    ({"added_at": "yesterday"}, "added_at"),
    ({"status": "deleted"}, "status"),
    ({"taxid": "9606"}, "taxid"),
    ({"version": 1.10}, "quote it"),
    ({"derived_from": "00000000-0000-4000-8000-000000000001"}, "derived from itself"),
    ({"tags": ["a", "a"]}, "duplicate tags"),
    ({"extra": 1}, r"unknown key\(s\): extra"),
    ({"accessions": []}, "accessions: expected a non-empty list"),
    ({"files": []}, "files: expected a non-empty list"),
])
def test_invalid_top_level_fields(changes, match):
    with pytest.raises(ManifestError, match=match):
        manifest.loads(_mutate(**changes))


@pytest.mark.parametrize("accessions, match", [
    ([{"accession": "A", "primary": False}], "exactly one must be primary"),
    ([{"accession": "A", "primary": True}, {"accession": "B", "primary": True}],
     r"exactly one must be primary \(found 2\)"),
    ([{"accession": "A", "primary": True}, {"accession": "A"}], "duplicate 'A'"),
    ([{"accession": "A B", "primary": True}], "no spaces"),
    ([{"accession": "A", "primary": "yes"}], "true or false"),
])
def test_invalid_accessions(accessions, match):
    with pytest.raises(ManifestError, match=match):
        manifest.loads(_mutate(accessions=accessions))


@pytest.mark.parametrize("path", ["/abs/x.fa", "../x.fa", "a/../x.fa", "a//x.fa", "./x.fa",
                                  "a\\x.fa", "", "biolog.yaml"])
def test_unsafe_file_paths_are_rejected(path):
    with pytest.raises(ManifestError, match=r"files\[0\]\.path"):
        manifest.loads(_mutate(files=[{"path": path, "size": 1}]))


@pytest.mark.parametrize("entry, match", [
    ({"path": "x", "size": -1}, "size"),
    ({"path": "x", "size": True}, "size"),
    ({"path": "x", "size": 1, "sha256": "ABC"}, "sha256"),
    ({"path": "x", "size": 1, "md5_source": "z" * 32}, "md5_source"),
])
def test_invalid_file_entries(entry, match):
    with pytest.raises(ManifestError, match=match):
        manifest.loads(_mutate(files=[entry]))


def test_all_problems_reported_at_once():
    with pytest.raises(ManifestError) as e:
        manifest.loads(_mutate(id="x", slug="../x", status="gone"))
    message = str(e.value)
    assert "id:" in message and "slug:" in message and "status:" in message


@pytest.mark.parametrize("text", ["", "- a\n", "key: [unclosed\n"])
def test_non_manifest_text(text):
    with pytest.raises(ManifestError):
        manifest.loads(text)


def test_missing_manifest_file(tmp_path):
    with pytest.raises(ManifestError, match="cannot read manifest"):
        manifest.read(tmp_path)


def test_vocab_problems():
    ds = make_dataset(source="jgi")
    assert manifest.vocab_problems(ds, ("ncbi",), ("genome",)) == [
        "source 'jgi' is not in the configured vocabulary"]
    assert manifest.vocab_problems(replace(ds, source="ncbi"), ("ncbi",), ("genome",)) == []
