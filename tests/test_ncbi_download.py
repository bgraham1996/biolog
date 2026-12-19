"""NCBI datasets downloads (0.1.2): a GCA/GCF pair is one assembly, and the
download's own `assembly_data_report.jsonl` fills organism, taxid and title.

From the second real ingest (2026-12-19): a folder named `ncbi_dataset` holding
GCA_000015665.1 and its RefSeq twin needed `-a`, `--organism` and `--taxid` by hand.
"""

from __future__ import annotations

import json

from biolog import ingest, manifest
from biolog.cli import main
from biolog.inspection import assembly_pair_primary, inspect, parse_assembly_report

GCA, GCF = "GCA_000015665.1", "GCF_000015665.1"
ORGANISM = "Prochlorococcus marinus str. MIT 9515"


def report_line(acc, paired, source):
    return json.dumps({
        "accession": acc, "pairedAccession": paired, "sourceDatabase": source,
        "organism": {"organismName": ORGANISM, "taxId": 167542,
                     "infraspecificNames": {"strain": "MIT 9515"}},
        "assemblyInfo": {"assemblyName": "ASM1566v1", "assemblyLevel": "Complete Genome"},
    })


def ncbi_folder(tmp_path, name="ncbi_dataset", report=True):
    """The shape `datasets download genome` produces, in a folder not named after it."""
    src = tmp_path / "dl" / name
    data = src / "ncbi_dataset" / "data"
    for acc in (GCA, GCF):
        (data / acc).mkdir(parents=True)
        (data / acc / f"{acc}_ASM1566v1_genomic.fna").write_bytes(b">chr\nACGT\n")
    (src / "README.md").write_text("# NCBI Datasets\n")
    if report:
        (data / "assembly_data_report.jsonl").write_text(
            report_line(GCA, GCF, "SOURCE_DATABASE_GENBANK") + "\n"
            + report_line(GCF, GCA, "SOURCE_DATABASE_REFSEQ") + "\n")
    return src


def test_assembly_pair_primary():
    assert assembly_pair_primary([GCA, GCF]) == GCA
    assert assembly_pair_primary([GCF, GCA]) == GCA
    assert assembly_pair_primary([GCF]) == GCF
    assert assembly_pair_primary([GCA, "GCF_000015665.2"]) is None  # different versions
    assert assembly_pair_primary([GCA, "GCA_000001405.40"]) is None  # different assemblies
    assert assembly_pair_primary([GCA, "SRR1234567"]) is None
    assert assembly_pair_primary([]) is None


def test_parse_assembly_report(tmp_path):
    f = tmp_path / "assembly_data_report.jsonl"
    f.write_text(report_line(GCA, GCF, "G") + "\nnot json\n[1]\n{\"no\": \"accession\"}\n")
    reports = parse_assembly_report(f)
    assert list(reports) == [GCA]
    r = reports[GCA]
    assert (r.organism, r.taxid, r.title, r.paired_accession) == (
        ORGANISM, 167542, "ASM1566v1 (Complete Genome)", GCF)
    assert parse_assembly_report(tmp_path / "missing.jsonl") == {}


def test_yes_needs_no_hints_for_an_ncbi_download(cfg, tmp_path):
    insp = inspect(ncbi_folder(tmp_path))
    req = ingest.apply_guesses(insp, ingest.IngestRequest(), confident_only=True)
    assert req.accessions == [GCA] and (req.source, req.data_type) == ("ncbi", "genome")
    assert (req.organism, req.taxid, req.title) == (ORGANISM, 167542, "ASM1566v1 (Complete Genome)")
    assert req.source_url == f"https://www.ncbi.nlm.nih.gov/datasets/genome/{GCA}/"
    assert ingest.extra_accessions(insp, req) == [GCF]


def test_command_line_values_win_over_the_report(tmp_path):
    insp = inspect(ncbi_folder(tmp_path))
    req = ingest.apply_guesses(insp, ingest.IngestRequest(organism="Pro. marinus", taxid=1219),
                               confident_only=True)
    assert (req.organism, req.taxid) == ("Pro. marinus", 1219)
    assert req.title == "ASM1566v1 (Complete Genome)"  # still filled: it wasn't given


def test_report_matches_the_twin_when_the_primary_is_refseq(tmp_path):
    src = ncbi_folder(tmp_path)
    (src / "ncbi_dataset/data/assembly_data_report.jsonl").write_text(
        report_line(GCA, GCF, "G") + "\n")  # only the GenBank record
    req = ingest.apply_guesses(inspect(src), ingest.IngestRequest(accessions=[GCF]),
                               confident_only=True)
    assert req.organism == ORGANISM


def test_unrelated_report_is_not_applied(tmp_path):
    insp = inspect(ncbi_folder(tmp_path))
    req = ingest.apply_guesses(insp, ingest.IngestRequest(accessions=["GCA_000001405.40"]),
                               confident_only=True)
    assert req.organism is None and req.taxid is None and req.title is None


def test_without_a_report_the_pair_still_resolves(tmp_path):
    insp = inspect(ncbi_folder(tmp_path, report=False))
    req = ingest.apply_guesses(insp, ingest.IngestRequest(), confident_only=True)
    assert req.accessions == [GCA] and req.organism is None


def test_cli_plain_yes_registers_with_full_metadata(cfg, data_root, tmp_path, capsys):
    src = ncbi_folder(tmp_path)
    assert main(["--config", str(cfg.file), str(src), "-y"]) == 0
    ds = manifest.read(data_root / "ncbi" / "genome" / GCA)
    assert [a.accession for a in ds.accessions] == [GCA, GCF]
    assert (ds.organism, ds.taxid, ds.title) == (ORGANISM, 167542, "ASM1566v1 (Complete Genome)")
    assert ds.source_url.endswith(f"/{GCA}/")
    out = capsys.readouterr().out
    assert "title        ASM1566v1 (Complete Genome)" in out
