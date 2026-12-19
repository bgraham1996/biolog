"""Inspecting a download before ingest: formats, accessions, checksums, refusals."""

from __future__ import annotations

import hashlib

import pytest

from biolog.inspection import (accession_namespace, accession_source, find_accessions,
                               guess_format, inspect, parse_checksum_file)


@pytest.mark.parametrize("name, fmt", [
    ("GCF_000001405.40_GRCh38.p14_genomic.fna.gz", "fasta"),
    ("x.faa", "fasta"), ("reads_1.fq.gz", "fastq"), ("SRR1.fastq.bz2", "fastq"),
    ("genes.gtf.gz", "gtf"), ("genes.gff", "gff3"), ("x.gbff.gz", "genbank"),
    ("md5checksums.txt", "checksum"), ("x.fa.gz.md5", "checksum"),
    ("README", None), ("weird.xyz", None),
])
def test_guess_format(name, fmt):
    assert guess_format(name) == fmt


@pytest.mark.parametrize("acc, ns, src", [
    ("GCF_000001405.40", "RefSeq", "ncbi"), ("GCA_000001405.29", "GenBank", "ncbi"),
    ("SRR1234567", "SRA", "sra"), ("ERR1234567", "SRA", "ena"),
    ("GSE12345", "GEO", "geo"), ("UP000005640", "UniProt", "uniprot"),
    ("PRJNA123", "BioProject", "ncbi"), ("whatever", None, None),
])
def test_accession_namespace_and_source(acc, ns, src):
    assert accession_namespace(acc) == ns
    assert accession_source(acc) == src


def test_find_accessions_in_names():
    assert find_accessions("GCF_000001405.40_GRCh38.p14_genomic.fna.gz") == ["GCF_000001405.40"]
    assert find_accessions("SRR1234567_1.fastq.gz") == ["SRR1234567"]
    assert find_accessions("nothing-here.txt") == []
    assert find_accessions("xSRR1234567") == []  # not at a word boundary


def test_inspect_folder(tmp_path):
    src = tmp_path / "GCF_000001405.40"
    (src / "sub").mkdir(parents=True)
    (src / "a.fna.gz").write_bytes(b"AAAA")
    (src / "sub" / "b.gtf").write_bytes(b"gtf")
    md5 = hashlib.md5(b"AAAA").hexdigest()
    (src / "md5checksums.txt").write_text(f"{md5}  ./a.fna.gz\n{'0' * 32}  ./not-here\n")
    insp = inspect(src)
    assert not insp.problems and not insp.single_file
    assert [(f.path, f.size, f.format) for f in insp.files] == [
        ("a.fna.gz", 4, "fasta"), ("md5checksums.txt", insp.files[1].size, "checksum"),
        ("sub/b.gtf", 3, "gtf")]
    assert insp.md5 == {"a.fna.gz": md5}
    assert insp.accessions == ["GCF_000001405.40"]
    assert insp.total_size == 7 + insp.files[1].size


def test_checksum_formats(tmp_path):
    f = tmp_path / "sums"
    f.write_text(f"{'a' * 32} *bin.fa\nMD5 (bsd.fa) = {'B' * 32}\ngarbage line\n")
    assert parse_checksum_file(f, "dir") == {"dir/bin.fa": "a" * 32, "dir/bsd.fa": "b" * 32}
    single = tmp_path / "x.fa.gz.md5"
    single.write_text(f"{'c' * 32}\n")
    assert parse_checksum_file(single, "") == {"x.fa.gz": "c" * 32}


def test_basename_only_checksum_matches_a_unique_file(tmp_path):
    src = tmp_path / "d"
    (src / "deep").mkdir(parents=True)
    (src / "deep" / "x.fa").write_bytes(b"x")
    (src / "MD5SUMS").write_text(f"{'d' * 32}  x.fa\n")
    assert inspect(src).md5 == {"deep/x.fa": "d" * 32}


def test_reads_are_guessed(tmp_path):
    src = tmp_path / "SRR1234567"
    src.mkdir()
    (src / "SRR1234567_1.fastq.gz").write_bytes(b"@r")
    (src / "SRR1234567_2.fastq.gz").write_bytes(b"@r")
    assert inspect(src).guessed_data_type() == "reads"


def test_single_file(tmp_path):
    f = tmp_path / "UP000005640_9606.fasta.gz"
    f.write_bytes(b">p")
    insp = inspect(f)
    assert insp.single_file and [x.path for x in insp.files] == [f.name]
    assert insp.accessions == ["UP000005640"]


def test_refusals(tmp_path):
    assert "does not exist" in inspect(tmp_path / "nope").problems[0]
    empty = tmp_path / "empty"
    empty.mkdir()
    assert "contains no files" in inspect(empty).problems[0]
    reg = tmp_path / "reg"
    reg.mkdir()
    (reg / "biolog.yaml").write_text("x")
    (reg / "a.fa").write_text(">a")
    assert "already has a biolog.yaml" in inspect(reg).problems[0]
    linked = tmp_path / "linked"
    linked.mkdir()
    (linked / "link.fa").symlink_to(reg / "a.fa")
    assert "symlink" in inspect(linked).problems[0]


def test_accession_data_type():
    from biolog.inspection import accession_data_type
    assert accession_data_type("GCF_000001405.40") == "genome"
    assert accession_data_type("GCA_000004695.1") == "genome"
    assert accession_data_type("UP000005640") == "proteome"
    assert accession_data_type("SRR1234567") == "reads"
    assert accession_data_type("GSE12345") is None
