# Overview

A registry for the biological datasets downloaded to the LAN server (genomes, annotations,
RNA-seq reads, proteomes, indexes, …): what we have, where it is, and whether it's still intact.

## Purpose

Downloads used to pile up in ad-hoc folders, and pipelines hard-coded paths to them. biolog gives
every dataset one home under a single **data root**, records its accessions, source, type,
organism, version, checksums and path, and lets pipelines and people ask "where is GRCh38's
FASTA?" instead of remembering. It **records** data: it doesn't download anything and never
serves file contents.

## How it works

- **One directory per dataset:** `<data_root>/<source>/<data_type>/<slug>/`, e.g.
  `~/biosets/ncbi/genome/GCF_000001405.40/`. `ls` stays readable without the tool.
- **The data describes itself:** each dataset directory holds a `biolog.yaml` manifest (identity,
  accessions, files with sha256 hashes). It's the source of truth.
- **A SQLite index** built from the manifests answers queries fast. If it's lost or out of date,
  `biolog rebuild` regenerates it.
- **Datasets don't change after they're registered.** A new release, or a project's edited copy,
  is a new dataset (`--derived-from` links it to the original). `retire` flags an old one without
  deleting anything.

## Using it

Install on the server with `uv tool install`, then `biolog config init` (the README has the
details). Day to day:

```bash
biolog ~/Downloads/GCF_000001405.40 --organism "Homo sapiens" --taxid 9606   # take in a download
biolog list                                   # what we have
biolog search musculus                        # find by name, accession, organism, tag, taxid
biolog show GCF_000001405.40                  # everything about one dataset
biolog path GCF_000001405.40 -f fasta         # paths for a pipeline, one per line
biolog verify                                 # is everything still intact? (reports only)
biolog retire SRR1234567 --reason "superseded"
```

- **Ingest** (`biolog <path>` or `biolog add <path>`) moves the download in by default (`--copy`
  keeps it). It guesses accessions, the source and FASTQ read sets from the file names, asks for
  anything still missing, and shows the plan before doing anything (`--dry-run` stops there,
  `--yes` never asks). Every file is hashed, and published md5 checksum files are checked. If
  anything fails, nothing is registered and the download is put back where it was.
- **Pipelines** call `biolog path <accession or slug>` (Snakemake/Nextflow friendly), or the API.
- **The API** (`biolog serve`, port 8765) is read-only: list/search/show, paths, accession lookup
  and verify, with interactive docs at `/docs`. It returns server paths, never file contents.
- **Config** lives in `~/.config/biolog/config.yaml`: data root (default `~/biosets`), ingest
  defaults, API host/port, extra vocabulary. `biolog config` shows the effective values.

## Status (2026-12-19)

Phases 1–5 of the v1 plan are built and tested (core, ingest, query and integrity, packaging, API).
Version 0.1.2 is installed on the server with the API running as a service (reachable from the Mac
at `http://10.0.0.1:8765`). Two datasets are registered: `GCA_000004695.1` (*D. discoideum*) and
`GCA_000015665.1` (*Prochlorococcus marinus* MIT 9515, the first ingested with plain `-y`). Code on GitHub (`bgraham1996/biolog`). Phase 6 (filling organism/taxid/title from ENA/NCBI
during ingest) is next. Registering downloads already on the server in place (`adopt`) is
deferred to a later cycle.

## Where to read more

- `README.md`: install and command summary.
- `project/design/registry.md`: the decisions and why, plus *As built* notes per phase.
- `wiki/design.md`: the engineering index and code map.

## Docs vs. wiki

- **`docs/`** (here) — feature-facing: what the project does and how to use it.
- **`wiki/`** — engineering-facing: architecture, decisions, dev process.
