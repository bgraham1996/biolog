"""Look at a downloaded folder before ingesting it (design D4, step 1).

Read-only. Lists the files, guesses each file's format, spots accession-like
names, picks up published md5 checksum files, and flags things ingest refuses
(symlinks, an existing manifest).
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from .manifest import MANIFEST_NAME

# --------------------------------------------------------------------------- #
# formats
# --------------------------------------------------------------------------- #

COMPRESSION = (".gz", ".bgz", ".bz2", ".xz", ".zst")
_FORMATS = {
    "fasta": ("fa", "fasta", "fna", "ffn", "faa", "frn", "fas", "fsa"),
    "fastq": ("fq", "fastq"),
    "gtf": ("gtf",),
    "gff3": ("gff", "gff3"),
    "genbank": ("gb", "gbk", "gbff"),
    "bam": ("bam",), "cram": ("cram",), "sam": ("sam",),
    "bed": ("bed",), "vcf": ("vcf",), "bcf": ("bcf",),
    "sra": ("sra",),
    "h5ad": ("h5ad",), "hdf5": ("h5", "hdf5"),
    "tsv": ("tsv",), "csv": ("csv",), "json": ("json", "jsonl"),
    "text": ("txt",),
}
_EXT_TO_FORMAT = {ext: fmt for fmt, exts in _FORMATS.items() for ext in exts}


def guess_format(name: str) -> str | None:
    """Format from the file name, ignoring a compression suffix (`x.fna.gz` -> fasta)."""
    lower = name.lower()
    for suffix in COMPRESSION:
        if lower.endswith(suffix):
            lower = lower[: -len(suffix)]
            break
    if is_checksum_name(lower):
        return "checksum"
    ext = lower.rsplit(".", 1)[-1] if "." in lower else ""
    return _EXT_TO_FORMAT.get(ext)


# --------------------------------------------------------------------------- #
# accessions
# --------------------------------------------------------------------------- #

# (pattern, namespace, source). Order matters: the first match wins.
_ACCESSION_PATTERNS: tuple[tuple[re.Pattern[str], str, str], ...] = tuple(
    (re.compile(p), ns, src) for p, ns, src in (
        (r"GCF_\d{9}\.\d+", "RefSeq", "ncbi"),
        (r"GCA_\d{9}\.\d+", "GenBank", "ncbi"),
        (r"[SED]RR\d{6,}", "SRA", "sra"),
        (r"[SED]RX\d{6,}", "SRA", "sra"),
        (r"[SED]RP\d{6,}", "SRA", "sra"),
        (r"[SED]RS\d{6,}", "SRA", "sra"),
        (r"PRJ(?:NA|EB|DB)\d+", "BioProject", "ncbi"),
        (r"GSE\d+", "GEO", "geo"),
        (r"GSM\d+", "GEO", "geo"),
        (r"UP\d{9}", "UniProt", "uniprot"),
        (r"ENS[A-Z]*[GTP]\d{11}(?:\.\d+)?", "Ensembl", "ensembl"),
    )
)
# Sources implied by the prefix of the *primary* accession.
_SRA_SOURCE = {"S": "sra", "E": "ena", "D": "sra"}


def accession_namespace(acc: str) -> str | None:
    for pattern, ns, _ in _ACCESSION_PATTERNS:
        if pattern.fullmatch(acc):
            return ns
    return None


def accession_source(acc: str) -> str | None:
    """The source an accession implies (GCF_ -> ncbi, ERR -> ena, GSE -> geo, …)."""
    for pattern, ns, src in _ACCESSION_PATTERNS:
        if pattern.fullmatch(acc):
            if ns == "SRA":
                return _SRA_SOURCE[acc[0]]
            return src
    return None


# What an accession says about the data it names: an assembly is a genome, a UniProt
# proteome id is a proteome, a sequencing run is reads.
_NAMESPACE_DATA_TYPE = {"RefSeq": "genome", "GenBank": "genome", "UniProt": "proteome"}
_RUN = re.compile(r"[SED]RR\d{6,}")


def accession_data_type(acc: str) -> str | None:
    if _RUN.fullmatch(acc):
        return "reads"
    return _NAMESPACE_DATA_TYPE.get(accession_namespace(acc) or "")


_ASSEMBLY = re.compile(r"GC([AF])_(\d{9}\.\d+)")


def assembly_pair_primary(candidates: list[str]) -> str | None:
    """The primary for a download that names one assembly under both its accessions.

    NCBI ships an assembly's GenBank (`GCA_n.v`) and RefSeq (`GCF_n.v`) records
    together. When every candidate is one of those two for the same `n.v`, it's one
    assembly, not an ambiguity: the GenBank accession (the original submission) is
    the primary and the RefSeq one becomes secondary. Anything else returns None.
    """
    parsed = [_ASSEMBLY.fullmatch(c) for c in candidates]
    if not candidates or not all(parsed):
        return None
    if len({m.group(2) for m in parsed}) != 1:
        return None
    return next((c for c in candidates if c.startswith("GCA_")), candidates[0])


def find_accessions(text: str) -> list[str]:
    """Accession-like substrings in a file or directory name, in order of appearance."""
    found: list[tuple[int, str]] = []
    for pattern, _, _ in _ACCESSION_PATTERNS:
        for m in re.finditer(rf"(?<![A-Za-z0-9]){pattern.pattern}(?![0-9])", text):
            found.append((m.start(), m.group(0)))
    seen: list[str] = []
    for _, acc in sorted(found):
        if acc not in seen:
            seen.append(acc)
    return seen


# --------------------------------------------------------------------------- #
# published checksums
# --------------------------------------------------------------------------- #

_CHECKSUM_NAMES = ("md5checksums.txt", "md5sums", "md5sums.txt", "md5sum.txt", "checksums.md5")
_MD5_LINE = re.compile(r"^([0-9a-fA-F]{32})\s+\*?(.+?)\s*$")
_BSD_LINE = re.compile(r"^MD5 \((.+)\) = ([0-9a-fA-F]{32})\s*$")
_BARE_MD5 = re.compile(r"^([0-9a-fA-F]{32})\s*$")


def is_checksum_name(name: str) -> bool:
    lower = name.lower()
    return lower in _CHECKSUM_NAMES or lower.endswith(".md5")


def parse_checksum_file(path: Path, rel_dir: str) -> dict[str, str]:
    """md5 per path (relative to the dataset root) from one checksum file.

    Understands GNU `md5sum` lines (`<md5>  ./path`, `<md5> *path`), BSD lines
    (`MD5 (path) = <md5>`), and a `x.fa.gz.md5` file holding just the hash.
    Unreadable lines are ignored: a checksum file is a bonus, not a requirement.
    """
    out: dict[str, str] = {}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return out
    for line in lines:
        line = line.strip()
        if m := _MD5_LINE.match(line):
            md5, name = m.group(1), m.group(2)
        elif m := _BSD_LINE.match(line):
            name, md5 = m.group(1), m.group(2)
        elif (m := _BARE_MD5.match(line)) and path.name.lower().endswith(".md5"):
            md5, name = m.group(1), path.name[:-4]
        else:
            continue
        name = name.removeprefix("./")
        rel = str(PurePosixPath(rel_dir) / name) if rel_dir else name
        out[rel] = md5.lower()
    return out


# --------------------------------------------------------------------------- #
# NCBI datasets reports
# --------------------------------------------------------------------------- #

NCBI_REPORT_NAME = "assembly_data_report.jsonl"


@dataclass(frozen=True)
class AssemblyReport:
    """What an NCBI datasets download says about one assembly, from its own report."""

    accession: str
    organism: str | None = None
    taxid: int | None = None
    assembly_name: str | None = None
    assembly_level: str | None = None
    paired_accession: str | None = None

    @property
    def title(self) -> str | None:
        if not self.assembly_name:
            return None
        return self.assembly_name + (f" ({self.assembly_level})" if self.assembly_level else "")


def parse_assembly_report(path: Path) -> dict[str, AssemblyReport]:
    """Reports by accession from `assembly_data_report.jsonl`. Unreadable lines are skipped."""
    out: dict[str, AssemblyReport] = {}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return out
    for line in lines:
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if not isinstance(d, dict) or not isinstance(d.get("accession"), str):
            continue
        org = d.get("organism") if isinstance(d.get("organism"), dict) else {}
        info = d.get("assemblyInfo") if isinstance(d.get("assemblyInfo"), dict) else {}
        taxid = org.get("taxId")
        out[d["accession"]] = AssemblyReport(
            accession=d["accession"],
            organism=org.get("organismName") if isinstance(org.get("organismName"), str) else None,
            taxid=taxid if isinstance(taxid, int) and not isinstance(taxid, bool) and taxid > 0
            else None,
            assembly_name=info.get("assemblyName") if isinstance(info.get("assemblyName"), str)
            else None,
            assembly_level=info.get("assemblyLevel") if isinstance(info.get("assemblyLevel"), str)
            else None,
            paired_accession=d.get("pairedAccession") if isinstance(d.get("pairedAccession"), str)
            else None,
        )
    return out


# --------------------------------------------------------------------------- #
# operating-system metadata (not data)
# --------------------------------------------------------------------------- #

# macOS writes these when a folder is copied to a non-Mac filesystem, archived or
# browsed in Finder. They describe other files and are never part of a dataset.
APPLEDOUBLE_MAGIC = b"\x00\x05\x16\x07"
OS_METADATA_FILES = frozenset({".DS_Store"})
OS_METADATA_DIRS = frozenset({"__MACOSX", ".Spotlight-V100", ".Trashes", ".fseventsd",
                              ".TemporaryItems"})


def is_os_metadata(path: Path) -> bool:
    """True for `.DS_Store` and for `._name` files that really are AppleDouble files.

    A `._` name alone isn't enough: the file must start with the AppleDouble magic
    number, so a real data file that happens to be named `._something` is kept.
    """
    name = path.name
    if name in OS_METADATA_FILES:
        return True
    if name.startswith("._"):
        try:
            with open(path, "rb") as fh:
                return fh.read(4) == APPLEDOUBLE_MAGIC
        except OSError:
            return False
    return False


def is_os_metadata_dir(name: str) -> bool:
    return name in OS_METADATA_DIRS


# --------------------------------------------------------------------------- #
# inspection
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class FoundFile:
    path: str  # relative to the dataset root, POSIX separators
    size: int
    format: str | None


@dataclass
class Inspection:
    src: Path
    single_file: bool  # the source is one file, not a folder
    files: list[FoundFile] = field(default_factory=list)
    accessions: list[str] = field(default_factory=list)  # candidates, best first
    name_accession: str | None = None  # the one accession in the source's own name, if any
    md5: dict[str, str] = field(default_factory=dict)  # rel path -> published md5
    ignored: list[str] = field(default_factory=list)  # OS metadata left out ("dir/" for dirs)
    reports: dict[str, AssemblyReport] = field(default_factory=dict)  # NCBI, by accession

    def report_for(self, accession: str) -> AssemblyReport | None:
        """NCBI's report for `accession`, or for its GenBank/RefSeq twin."""
        if accession in self.reports:
            return self.reports[accession]
        return next((r for r in self.reports.values() if r.paired_accession == accession), None)
    problems: list[str] = field(default_factory=list)  # reasons ingest must refuse

    @property
    def total_size(self) -> int:
        return sum(f.size for f in self.files)

    def guessed_data_type(self) -> str | None:
        """Only the unambiguous case: every data file is FASTQ -> reads."""
        data = [f for f in self.files if f.format not in ("checksum", "text", None)]
        if data and all(f.format == "fastq" for f in data):
            return "reads"
        return None


def inspect(src: str | Path) -> Inspection:
    src = Path(src)
    if src.is_symlink():
        return Inspection(src, False, problems=[f"{src} is a symlink; pass the real path"])
    if src.is_file():
        insp = Inspection(src, True)
        name = src.name
        insp.files.append(FoundFile(name, src.stat().st_size, guess_format(name)))
        insp.accessions = find_accessions(name)
        insp.name_accession = _only(find_accessions(name))
        if name == MANIFEST_NAME:
            insp.problems.append(f"{src} is a biolog manifest, not data")
        if is_os_metadata(src):
            insp.problems.append(f"{src} is a macOS metadata file, not data")
        return insp
    if not src.is_dir():
        return Inspection(src, False, problems=[f"{src} does not exist"])

    insp = Inspection(src, False, name_accession=_only(find_accessions(src.name)))
    names_for_accessions = [src.name]
    checksum_files: list[tuple[Path, str]] = []
    for dirpath, dirnames, filenames in os.walk(src):
        here = Path(dirpath)
        rel_dir = here.relative_to(src).as_posix()
        rel_dir = "" if rel_dir == "." else rel_dir
        dirnames.sort()
        for d in list(dirnames):
            if is_os_metadata_dir(d):
                insp.ignored.append(_join(rel_dir, d) + "/")
                dirnames.remove(d)
            elif (here / d).is_symlink():
                insp.problems.append(f"symlinked directory: {_join(rel_dir, d)}")
                dirnames.remove(d)
        for name in sorted(filenames):
            full = here / name
            rel = _join(rel_dir, name)
            if full.is_symlink():
                insp.problems.append(f"symlink: {rel} (biolog stores real files only)")
                continue
            if not full.is_file():
                insp.problems.append(f"not a regular file: {rel}")
                continue
            if is_os_metadata(full):
                insp.ignored.append(rel)
                continue
            if rel == MANIFEST_NAME:
                insp.problems.append(
                    f"{src} already has a {MANIFEST_NAME}; it looks registered already")
                continue
            insp.files.append(FoundFile(rel, full.stat().st_size, guess_format(name)))
            names_for_accessions.append(name)
            if is_checksum_name(name):
                checksum_files.append((full, rel_dir))
            if name == NCBI_REPORT_NAME:
                insp.reports.update(parse_assembly_report(full))
    if not insp.files and not insp.problems:
        insp.problems.append(f"{src} contains no files")

    for path, rel_dir in checksum_files:
        insp.md5.update(parse_checksum_file(path, rel_dir))
    # Match checksums listed by basename only (common in flat downloads).
    known = {f.path for f in insp.files}
    by_base: dict[str, list[str]] = {}
    for f in insp.files:
        by_base.setdefault(PurePosixPath(f.path).name, []).append(f.path)
    resolved: dict[str, str] = {}
    for rel, md5 in insp.md5.items():
        if rel in known:
            resolved[rel] = md5
        elif len(by_base.get(PurePosixPath(rel).name, [])) == 1:
            resolved[by_base[PurePosixPath(rel).name][0]] = md5
    insp.md5 = resolved

    for name in names_for_accessions:
        for acc in find_accessions(name):
            if acc not in insp.accessions:
                insp.accessions.append(acc)
    return insp


def _only(items: list[str]) -> str | None:
    return items[0] if len(items) == 1 else None


def _join(rel_dir: str, name: str) -> str:
    return f"{rel_dir}/{name}" if rel_dir else name
