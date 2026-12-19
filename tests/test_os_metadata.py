"""macOS metadata (`._*` AppleDouble files, `.DS_Store`, `__MACOSX/`) is never data,
and other accessions found in file names are offered as secondary ones.

Found in the first real ingest (2026-12-19): an NCBI folder copied off a Mac carried
13 AppleDouble files, and only GCA_ was recorded although GCF_ was also present.
"""

from __future__ import annotations

import hashlib

from biolog import ingest, manifest
from biolog.cli import main
from biolog.inspection import APPLEDOUBLE_MAGIC, inspect, is_os_metadata
from biolog.verify import verify

APPLEDOUBLE = APPLEDOUBLE_MAGIC + b"\x00\x02\x00\x00Mac OS X        " + b"\x00" * 100


def ncbi_download(tmp_path, *, junk=True):
    """The shape of an NCBI datasets download, optionally with macOS metadata."""
    src = tmp_path / "dl" / "GCA_000004695.1"
    data = src / "ncbi_dataset" / "data"
    files = {
        "README.md": b"# NCBI Datasets\n",
        "ncbi_dataset/data/GCA_000004695.1/GCA_000004695.1_dicty_2.7_genomic.fna": b">c\nACGT\n",
        "ncbi_dataset/data/GCA_000004695.1/genomic.gtf": b"gtf\n",
        "ncbi_dataset/data/GCF_000004695.1/GCF_000004695.1_dicty_2.7_genomic.fna": b">c\nACGA\n",
        "ncbi_dataset/data/data_summary.tsv": b"x\ty\n",
    }
    for rel, content in files.items():
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_bytes(content)
    sums = "".join(f"{hashlib.md5(c).hexdigest()}  {r}\n" for r, c in files.items()
                   if r.startswith("ncbi_dataset/"))
    (src / "md5sum.txt").write_text(sums)
    if junk:
        (src / "._README.md").write_bytes(APPLEDOUBLE)
        (src / "._ncbi_dataset").write_bytes(APPLEDOUBLE)
        (data / "GCA_000004695.1" / "._genomic.gtf").write_bytes(APPLEDOUBLE)
        (src / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1")
        (src / "__MACOSX").mkdir()
        (src / "__MACOSX" / "._README.md").write_bytes(APPLEDOUBLE)
    return src


def test_is_os_metadata(tmp_path):
    (tmp_path / "._x.fna").write_bytes(APPLEDOUBLE)
    (tmp_path / "._real_data.txt").write_bytes(b"not appledouble")
    (tmp_path / ".DS_Store").write_bytes(b"")
    assert is_os_metadata(tmp_path / "._x.fna")
    assert not is_os_metadata(tmp_path / "._real_data.txt")  # the name alone isn't enough
    assert is_os_metadata(tmp_path / ".DS_Store")


def test_inspection_leaves_metadata_out(tmp_path):
    insp = inspect(ncbi_download(tmp_path))
    paths = [f.path for f in insp.files]
    assert not any("/._" in "/" + p or p.endswith(".DS_Store") for p in paths)
    assert len(paths) == 6  # 5 data files + md5sum.txt
    assert sorted(insp.ignored) == [".DS_Store", "._README.md", "._ncbi_dataset", "__MACOSX/",
                                    "ncbi_dataset/data/GCA_000004695.1/._genomic.gtf"]
    assert len(insp.md5) == 4


def test_name_accession_is_a_confident_primary_and_others_are_extras(tmp_path):
    insp = inspect(ncbi_download(tmp_path))
    assert insp.name_accession == "GCA_000004695.1"
    assert insp.accessions == ["GCA_000004695.1", "GCF_000004695.1"]
    req = ingest.apply_guesses(insp, ingest.IngestRequest(), confident_only=True)
    assert req.accessions == ["GCA_000004695.1"] and req.source == "ncbi"
    assert ingest.extra_accessions(insp, req) == ["GCF_000004695.1"]


def test_ingest_by_rename_leaves_metadata_unrecorded_and_verify_ignores_it(cfg, tmp_path):
    src = ncbi_download(tmp_path)
    req = ingest.IngestRequest(accessions=["GCA_000004695.1", "GCF_000004695.1"],
                               source="ncbi", data_type="genome")
    result = ingest.execute(cfg, ingest.plan(cfg, src, req))
    ds = manifest.read(result.path)
    assert len(ds.files) == 6 and not any("._" in f.path for f in ds.files)
    assert (result.path / "._README.md").exists()  # came along with the rename, untouched
    assert verify(cfg).findings == []  # not "extra_file", not "orphan"


def test_ingest_by_copy_skips_metadata(cfg, tmp_path):
    src = ncbi_download(tmp_path)
    req = ingest.IngestRequest(accessions=["GCA_000004695.1"], source="ncbi", data_type="genome")
    result = ingest.execute(cfg, ingest.plan(cfg, src, ingest.IngestRequest(
        **{**req.__dict__, "mode": "copy"})))
    assert not (result.path / "._README.md").exists()
    assert not (result.path / "__MACOSX").exists()
    assert (src / "._README.md").exists()  # the source is untouched by a copy


def test_cross_filesystem_move_cleans_metadata_from_the_source(cfg, tmp_path, monkeypatch):
    src = ncbi_download(tmp_path)
    real = ingest._device
    monkeypatch.setattr(ingest, "_device", lambda p: -1 if p == src else real(p))
    req = ingest.IngestRequest(accessions=["GCA_000004695.1"], source="ncbi", data_type="genome")
    result = ingest.execute(cfg, ingest.plan(cfg, src, req))
    assert not src.exists() and result.warnings == []


def test_cli_yes_records_extra_accessions_and_reports_ignored(cfg, data_root, tmp_path, capsys):
    src = ncbi_download(tmp_path)
    assert main(["--config", str(cfg.file), str(src), "-y", "--organism",
                 "Dictyostelium discoideum"]) == 0
    out = capsys.readouterr().out
    assert "GCF_000004695.1 (RefSeq)" in out
    assert "ignored      5 macOS metadata item(s)" in out
    ds = manifest.read(data_root / "ncbi" / "genome" / "GCA_000004695.1")
    assert [a.accession for a in ds.accessions] == ["GCA_000004695.1", "GCF_000004695.1"]
    assert ds.primary_accession.accession == "GCA_000004695.1"


def test_cli_no_extra_accessions(cfg, data_root, tmp_path, capsys):
    src = ncbi_download(tmp_path, junk=False)
    assert main(["--config", str(cfg.file), str(src), "-y", "--no-extra-accessions"]) == 0
    ds = manifest.read(data_root / "ncbi" / "genome" / "GCA_000004695.1")
    assert [a.accession for a in ds.accessions] == ["GCA_000004695.1"]


def test_cli_interactive_asks_about_extras(cfg, data_root, tmp_path, monkeypatch, capsys):
    from biolog import cli
    src = ncbi_download(tmp_path, junk=False)
    monkeypatch.setattr(cli, "_stdin_is_tty", lambda: True)
    prompts = []
    answers = iter(["n", "y"])  # extras? no. proceed? yes.
    monkeypatch.setattr("builtins.input", lambda prompt="": prompts.append(prompt) or next(answers))
    assert main(["--config", str(cfg.file), "add", str(src), "-t", "genome"]) == 0
    assert "GCF_000004695.1" in prompts[0]
    ds = manifest.read(data_root / "ncbi" / "genome" / "GCA_000004695.1")
    assert [a.accession for a in ds.accessions] == ["GCA_000004695.1"]
