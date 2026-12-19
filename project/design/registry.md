# Registry v1 — design

Status: **phases 1–5 built 2026-12-18; 0.1.2 deployed on the server 2026-12-19** (CLI + API
service; see *As built*, *Findings* and *Deployment*). Still to test: a cross-disk read-set ingest.
Phase 6 (ENA/NCBI lookup) to do. No board item yet.

## Goal

biolog is a registry for biological data (genomes, annotations, RNA-seq reads, proteomes, …)
downloaded to the LAN server. All datasets live under one **data root**, one directory per
dataset. A SQLite database is the register: it records accessions, source, type, organism,
version, the date added, checksums and **the filesystem path**. Consumers (the `aaja` pipelines,
ad-hoc scripts, the user from their Mac) ask biolog *where* a dataset is, then read the files
straight from disk.

biolog **records** data. It does not download it, and it never serves file contents.

## Non-goals (first cut)

- Downloading from NCBI/ENA/SRA/Ensembl/UniProt (fetch adapters are a possible v2).
- Serving file contents over HTTP. The API returns metadata and paths only.
- Writes through the HTTP API.
- Editing datasets in place. Datasets are immutable once registered (D5).
- Multi-host or multi-writer setups. One server, one writer.

## What exists now (checked 2026-12-18)

- A fresh devenv scaffold. `app/` is empty (`app/__init__.py` only). There is no project-specific
  code.
- `libs/db/sqlite.py` is a stdlib `sqlite3` wrapper (`connect()` sets `row_factory`,
  `foreign_keys=ON` and WAL; there's also a `SQLite` class). The registry's storage layer can use it.
- `libs/logs/logger.py` is a stdlib logging helper.
- `pyproject.toml` has no runtime dependencies. The extras are `ux` (rich, questionary),
  `servers` (fastapi, uvicorn) and `db` (psycopg2, not needed here). There is no
  `[project.scripts]` entry yet.
- `main.py` is the **scaffold's** command router (`doctor | add-lib | container | setup`). It isn't
  the biolog CLI and must stay separate from it (D8).
- Consumers: the `~/dev/aaja/` bioinformatics projects, which run on the same server.

## Decisions

### D1: Source of truth → **a manifest in each dataset directory, with SQLite as a rebuildable index** (decided 2026-12-18)

Every dataset directory holds a small machine-written manifest, `biolog.yaml`, with the
dataset's metadata and file list. The SQLite database indexes those manifests for fast querying.
`biolog rebuild` can always regenerate it from them.

- *Database only:* simpler, but losing or corrupting the database orphans the data, and a copied
  directory carries no description of itself.
- *Manifest only:* robust, but every query would mean walking the tree.
- *Both (chosen):* the data describes itself, `verify`/`rebuild` follow naturally, and it's the
  same pattern `project-registry` uses.

**Consequence:** anything that must survive a rebuild has to be in the manifest, **including
the dataset's identity** (D3) and its `derived_from` links. The database may only add things it
can recompute (`verified_at`, caches).

Manifest format: YAML, for readability with `cat` and consistency with the config (D9). JSON
(stdlib) would also work; this is a low-stakes choice.

### D2: Directory layout → **readable paths: `<data_root>/<source>/<data_type>/<primary_accession>[_<version>]/`** (decided 2026-12-18)

For example, `~/biosets/ncbi/genome/GCF_000001405.40/` or
`~/biosets/ensembl/annotation/homo_sapiens_GRCh38_112/`. `ls` stays useful without the tool.
Opaque `<uuid>/` directories would be collision-proof but unreadable. On a name collision the
slug gets a numeric suffix. The database still stores the path, so consumers never rebuild it
from metadata.

Reserved at the root: `.biolog/` (database, logs) and `.staging/` (D4).

### D3: Data model → **dataset → accessions, files, tags** (decided 2026-12-18)

One **dataset** is one download, which is one directory. Accessions are many-to-one because a
GEO series has many GSM/SRR, an assembly has several files, and the same genome has Ensembl and
RefSeq identifiers.

```
dataset    id (uuid, from manifest), slug, source, data_type, organism, taxid,
           version, title, path, added_at, source_url, notes,
           derived_from (dataset id, nullable), derivation (text, nullable), status
accession  dataset_id, accession, namespace (RefSeq/GenBank/SRA/GEO/ENA/Ensembl/UniProt/…),
           is_primary
file       dataset_id, rel_path, size, format, sha256, md5_source (nullable), verified_at
tag        dataset_id, tag
```

The `id` is a UUID generated when the dataset is ingested and written to the manifest. That's why
it's stable across `rebuild` (an autoincrement integer would not be). People use the slug or an
accession; `id` is for links (`derived_from`).

Controlled vocabularies (extensible through config, D9):
- **source:** ncbi, ena, sra, geo, ensembl, uniprot, other
- **data_type:** genome, annotation, transcriptome, reads, proteome, index, other

### D4: Ingest → **`biolog <dir>` moves a downloaded folder into the registry through staging** (decided 2026-12-18)

biolog never downloads, but it does **take in** a downloaded folder. Pointing the tool at a
directory runs these steps:

1. **Inspect:** list the files, guess formats (`.fa/.fasta[.gz]`, `.fastq.gz`, `.gtf`, `.gff3`, …),
   and spot accession-like names (`GCF_…`, `GCA_…`, `SRR…`, `GSE…`, `UP…`).
2. **Metadata:** take values from flags (`--accession`, `--source`, `--type`, `--organism`,
   `--version`, `--tag`, `--derived-from`, `--note`). Optionally auto-fill organism, taxid and
   title from ENA/NCBI for a known accession. Prompt for any required value that's still missing.
   `--yes` makes it non-interactive (fails if something required is missing).
3. **Stage:** move the folder into `<data_root>/.staging/<id>/`, hash every file (sha256) and
   write `biolog.yaml`.
4. **Commit:** rename into the final path (D2) and insert the database rows in **one
   transaction**. If anything fails, the dataset stays in `.staging/` and is reported. It is
   never half-registered.

Options: **moving is the default**, and `--copy` keeps the original. A move between filesystems
is really a copy plus delete, so the source is only removed after the hashes check out.
`--dry-run` prints the destination and metadata without touching anything. `--no-hash` skips
hashing for very large read sets (the hashes can be filled in later by `verify --rehash`).

CLI shape: `biolog add <dir>` is the real command, and a bare `biolog <dir>` falls through to it.
This avoids a directory named `list` being ambiguous with the subcommand.

~~`biolog adopt <dir>` registers a directory that is **already** under the data root, in place
(for downloads that predate biolog).~~ Deferred 2026-12-18 to a later cycle (see Q2).

### D5: Immutability → **datasets don't change after registration; changes produce new datasets** (decided 2026-12-18)

A newer Ensembl release or a re-downloaded assembly version is a new dataset, not an overwrite.
If a project needs a modified dataset (filtered, reformatted, edited), it makes its copy
somewhere else and `biolog add`s the result with `--derived-from <id>`. Removing a dataset is an
explicit `biolog retire` (status flag; deleting the files is a separate, confirmed step). This
keeps paths that pipelines have already recorded valid.

### D6: Derived data → **a normal dataset with `derived_from` + `derivation`; in v1** (decided 2026-12-18)

STAR/BLAST/salmon indexes, filtered proteomes and project-edited genomes all use the same
mechanism as D5. Including it costs two columns, and D5 depends on it, so it's in v1.

### D7: Integrity → **sha256 on ingest, the source's md5 where one is published, `verify` command** (decided 2026-12-18)

`biolog verify [<dataset>]` checks:
- files listed in the manifest that are missing or have a changed size or hash;
- manifests that disagree with the database;
- directories under the data root with no manifest (orphans);
- leftovers in `.staging/`.

It reports only and changes nothing. `--quick` checks size and mtime only, for big trees.

### D8: Packaging and surfaces → **one package installed as a uv tool: library core, CLI, read-only API** (decided 2026-12-18)

- **Core library:** registry logic (ingest, query, verify, rebuild, manifests) in an importable
  package. The CLI and API are thin layers over it.
- **CLI:** a `[project.scripts] biolog = …` entry point, installed on the server with
  `uv tool install` (from the repo path or a git URL). It's separate from the scaffold's `main.py`.
  Commands: `add` (bare path), `list`/`search`, `show`, `path`, `verify`, `rebuild`,
  `retire`, `config`, `serve`.
- **HTTP API (`biolog serve`):** FastAPI, **read-mostly**: list/search/show datasets, resolve an
  accession to a path, and a manifest check endpoint (runs `verify` for one dataset). No ingest or
  edits. Reached from the Mac and the pipelines over the LAN.

Two limits of the uv-tool route, recorded so they don't surprise anyone later:
- **Writes happen on the server.** The data root and the database are there, so `biolog add`
  runs there (over SSH, or into a server-side mount). From the Mac, read through the API.
- **A uv tool can't be imported from other venvs.** Pipelines resolve paths with `biolog path <acc>`
  (fine in Snakemake/Nextflow) or the API. If in-code `from biolog import resolve` is wanted later,
  the same package can also be added as a normal dependency. That works because the core is a
  library (see Q1 on its name).

### D9: Configuration → **a YAML config file** (decided 2026-12-18)

The tool reads a YAML config for anything site-specific, so nothing is hard-coded:

```yaml
# ~/.config/biolog/config.yaml
data_root: ~/biosets                    # default (decided 2026-12-18); ~ is expanded
db_path: ~/biosets/.biolog/registry.db  # default: <data_root>/.biolog/registry.db
staging_dir: ~/biosets/.staging         # default: <data_root>/.staging
ingest:
  default_mode: move                    # move | copy
  hash: sha256
  prompt: true                          # false = behave as --yes
lookup:
  enabled: true                         # ENA/NCBI metadata auto-fill
  ncbi_api_key_env: NCBI_API_KEY        # name of an env var, never the key itself
api:
  host: 0.0.0.0
  port: 8765
vocab:                                  # additions to the built-in lists (D3)
  source: []
  data_type: []
```

Where the config comes from (highest priority first): `--config PATH`, then `$BIOLOG_CONFIG`,
then `~/.config/biolog/config.yaml`. `biolog config` prints the effective config and where each
value came from. `biolog config init` writes a commented starter file. With no config file, `data_root`
defaults to `~/biosets/` (decided 2026-12-18), so the tool works out of the box on the server.

Reading YAML needs **PyYAML**, the project's first required runtime dependency. That's acceptable
because the tool is installed, not run from a fresh clone. (TOML would be stdlib via `tomllib`,
but YAML was the choice.)

**Database location:** the default keeps the database inside the data root (`.biolog/`) so the
registry and its data move together. The SQLite file must sit on a **local** filesystem on the
server, not on an NFS/SMB mount, because SQLite locking over network filesystems is unreliable.

## Out of scope / later

- `biolog adopt`: registering datasets already on the server in place (deferred 2026-12-18, Q2).
- Fetch adapters (NCBI `datasets`, SRA `prefetch`, ENA, Ensembl FTP, UniProt) feeding into `add`.
- Usage tracking: which aaja project used which dataset.
- Write endpoints on the API, auth.
- A TUI browser (the `ux` extra makes this cheap later).
- Syncing a summary into the Immrama vault (via `neo-juno` style).
- `biolog unregister <ref>`: move a dataset folder out of the data root, drop its manifest and update
  the index, never deleting data (suggested 2026-12-19 after a manual undo went wrong; see
  *Deployment*). Until then the README documents the manual steps.

## Build plan

Each phase works on its own and comes with tests (pytest, `tmp_path` data roots, no network).

1. **Core + config:** *(built 2026-12-18)* config loading (D9), manifest read/write, schema plus `libs/db/sqlite.py`,
   `rebuild` from manifests. *Tests:* config precedence; manifest round-trip; rebuild produces the
   same database.
2. **Ingest:** *(built 2026-12-18)* `add` / bare path with staging, move/copy, hashing, `--dry-run`, `--yes`.
   *Tests:* failure mid-ingest leaves nothing half-registered; collisions; copy keeps the
   source.
3. **Query + integrity:** *(built 2026-12-18)* `list`/`search`/`show`/`path`, `verify`, `retire`. *Tests:* verify finds
   a missing file, a changed hash, an orphan, leftovers in staging.
4. **Packaging:** *(built 2026-12-18)* `[project.scripts]` entry, `uv tool install` on the server, `config init`.
5. **API:** *(built 2026-12-18)* `serve` with read endpoints plus the manifest check. *Tests:* FastAPI `TestClient`.
6. **Metadata lookup:** optional ENA/NCBI auto-fill (network, behind config, mocked in tests).

## Answers from the user (2026-12-18)

- **Q1: package name → a new `biolog/` package.** The core lives in `biolog/`, not the scaffold's
  `app/`.
- **Q2: existing downloads → yes, but out of scope for v1.** `adopt` moves to a later
  version/cycle. v1 only ingests new downloads with `biolog <dir>`.
- **Q3: data root → defaults to `~/biosets/`.** It can be overridden in the config (D9). On the
  server this is the user's home directory, which needs to be on a local disk for SQLite.

- **Q4: hashing → hash every file on ingest by default (option a).** sha256 for every file,
  computed while the data streams during a copy between disks. Checked against the source's md5
  where one is published. `--no-hash` skips it for one ingest, and `verify --rehash` fills it in
  later. Why: the cost is paid once at ingest, and it's what makes cross-disk moves safe,
  catches corrupt downloads, and lets `verify` enforce immutability (D5, D7). Rejected: (b) a
  size limit, which would drop checking exactly on the large read sets where corruption is
  likeliest; (c) off by default.

## As built (2026-12-18): phases 1 and 2

Run with `uv run python -m biolog [--config PATH] COMMAND` until phase 4 adds the
`[project.scripts]` entry. Tests: `uv run pytest --ignore tests/test_devenv.py` (150 pass, no
network). PyYAML is now a runtime dependency.

| Module | What it does |
|---|---|
| `biolog/config.py` | D9 config: `--config` > `$BIOLOG_CONFIG` > `~/.config/biolog/config.yaml` > defaults; `Config.describe()` gives each value's origin |
| `biolog/model.py` | `Dataset` / `Accession` / `FileEntry` dataclasses, built-in vocabularies |
| `biolog/manifest.py` | `biolog.yaml` read, atomic write, structural validation |
| `biolog/db.py` | schema v1 on `libs.db.sqlite.connect`; `insert_dataset`, `find_dataset` (id, slug or unique accession) |
| `biolog/rebuild.py` | walks the data root, replaces the index in one transaction |
| `biolog/inspection.py` | read-only look at a download: formats, accession candidates, published md5 files, refusals |
| `biolog/hashing.py` | sha256 (+ md5 only when one was published), hash-while-copying |
| `biolog/ingest.py` | `plan()` (changes nothing) then `execute()` (stage, hash, check, manifest, commit) |
| `biolog/cli.py` | `add` (and bare `biolog <path>`), `config`, `rebuild` |

Where the build differs from, or adds to, the design:

- **Config:** relative paths in the file resolve against the file's directory; `$VARS` are expanded
  as well as `~`; unknown keys and bad values are errors (a typo never silently becomes a default);
  a `null` value means "use the default".
- **Manifest:** a `biolog_manifest: 1` format-version key (newer versions are refused); every key
  is written, nulls included, so the schema is visible with `cat`. Validation lists every problem
  at once. A dataset must have at least one file and exactly one primary accession. An unquoted
  `version: 1.10` is refused (YAML would read 1.1); an unquoted timestamp or integer version is
  normalised. `path` and `verified_at` are not in the manifest (path is wherever the manifest is).
- **Schema:** `slug` is unique across the whole registry, not per source/type, because people refer
  to datasets by slug. `derived_from` has **no foreign key**: a child stays indexable if its
  parent's manifest is broken; rebuild warns instead. A `meta` table records `schema_version`; a
  newer schema is refused.
- **Rebuild:** invalid manifests and second copies of an id or slug are skipped and reported (exit 1);
  the rest are still indexed. Vocabulary mismatches, dangling `derived_from` and directories off the
  D2 layout are warnings only, so a config change never drops data from the index. Hidden and
  reserved directories are skipped, and the walk stops at a dataset directory. It refuses to run if
  the data root doesn't exist rather than creating it.
- **Ingest guesses:** source is implied by the primary accession (GCF_/GCA_/PRJ → ncbi, SRR → sra,
  ERR → ena, GSE → geo, UP → uniprot); data type is only guessed when every data file is FASTQ
  (reads). With `--yes`, an accession is taken from file names only when exactly one candidate was
  found. Interactive mode prompts for what's missing and asks to confirm the plan; it's only
  interactive on a TTY with `ingest.prompt: true`.
- **Published md5s:** picked up from `md5checksums.txt`, `MD5SUMS`, `*.md5` (GNU and BSD formats,
  basename-only lines matched to a unique file). A mismatch aborts the ingest.
- **Failure handling:** a source that was renamed into staging (same filesystem) is **renamed back**
  on failure, so the user's folder ends up where it was, rather than staying in `.staging/`. A
  copied source is untouched and the partial copy stays in `.staging/<id>/` and is reported.
- **Cross-filesystem move:** copy with streaming hash, re-hash the copy before commit, then after the
  commit delete only the files biolog recorded and directories left empty; anything that appeared in
  the source meanwhile is left and reported.
- **Slugs:** `<primary accession>[_<version>]` (version skipped when the accession already ends with
  it), overridable with `--slug`; collisions (in the database *or* on disk) get `-2`, `-3`, ….
- **Refused sources:** symlinks inside the download, an existing `biolog.yaml`, anything under the
  data root (that's `adopt`, deferred) or containing the registry. A single file is accepted and
  becomes a one-file dataset.
- Staging must be on the same filesystem as the data root (checked; the final step is a rename).
- `--derived-from` accepts an id, slug or unique accession; it warns without `--derivation`.
- The scaffold's `tests/test_devenv.py` fails to import `devenv` (it lives in `.bootstrap/`); that's
  pre-existing and untouched, hence the `--ignore`.

## As built (2026-12-18): phase 3

Tests: 193 pass (`uv run pytest --ignore tests/test_devenv.py`).

| Module | What it does |
|---|---|
| `biolog/query.py` | `open_registry` (never creates a database), `load` (a `Dataset` back from rows, in manifest order), `resolve`, `find` (filters + text search), `children` |
| `biolog/verify.py` | `verify` / `verify_with` (the latter on an open connection, for the phase 5 API); structured `VerifyReport` with `Finding`s |
| `biolog/retire.py` | `retire` / `--undo` |

Commands: `list`, `search TEXT`, `show REF`, `path REF [FILE | -f FORMAT]`, `verify [REF…]
[--quick] [--rehash]`, `retire REF [--reason] [--undo]`. `list`/`search`/`show`/`verify` take
`--json`. `REF` is an id, slug or accession everywhere.

Where the build differs from, or adds to, the design:

- **Resolving a reference:** an exact id or slug wins. An accession often sits on several datasets
  (a genome and the index derived from it), so among the *active* holders the one with it as the
  primary accession wins; then a single active holder; then a single holder of any status. Anything
  else is an error that lists the candidates.
- **`list`** shows active datasets by default (`--retired`, `--all`); filters `--source`, `--type`,
  `--organism` (substring), `--tag`. **`search`** matches substrings of slug, title, organism,
  notes, derivation, accessions and tags, plus an exact taxid when the text is a number. `%`/`_`
  are literal.
- **`path`** prints the dataset directory, one file (`path REF FILE`), or every file of a format
  (`-f fasta`), one per line for shell use. A retired dataset still resolves, with a warning on
  stderr, so pipelines that recorded it keep working but are told.
- **`verify`** checks each indexed dataset (retired ones too): directory, manifest present/valid/
  agreeing with the index, each file's size and (full mode) sha256, and files not in the manifest
  (`extra_file`, an addition to D7). With no references it also reports manifests not in the index,
  orphans (grouped per directory; hidden files ignored) and staging leftovers. `--quick` replaces
  hashing with an mtime check: a file modified after `added_at` is flagged (ingest keeps the
  original mtimes, so this is reliable). Exit 1 on any problem; `not_hashed` is only a note.
- **`verify` writes two recomputable things, nothing else:** `file.verified_at` is stamped for files
  whose sha256 just matched, and `--rehash` fills in missing sha256s (manifest first, then index),
  as Q4 planned. D7's "changes nothing" holds for the data and every decided field.
- **`retire`** writes the manifest first, then the index, and appends a dated line
  (`Retired 2026-12-18: <reason>`) to `notes`, so the history lives in the manifest without a new
  schema field. It warns when active datasets are derived from the one being retired. `--undo`
  reverses it. Files are never touched; deleting them stays outside biolog v1.

## As built (2026-12-18): phase 4

Tests: 202 pass. Verified by building the wheel and running `uv tool install` into a throwaway
`UV_TOOL_DIR` (not the real tool dir), then `config init`, an ingest, `list` and `verify` from
outside the repo.

- `pyproject.toml`: `[project.scripts] biolog = "biolog.cli:main"`, a hatchling build backend, and
  a wheel containing only the `biolog` package. `uv sync` now also installs the project (editable)
  into `.venv`, so `uv run biolog …` works inside the repo.
- **The SQLite helper is vendored at build time, not shipped as `libs`.** The wheel force-includes
  `libs/db/sqlite.py` as `biolog/_vendor/sqlite.py`, and `biolog/db.py` imports that first, falling
  back to `libs.db.sqlite` in a checkout. Shipping a top-level `libs` package (as `hourglass` does)
  would collide with, or be shadowed by, another project's own `libs/` once biolog is added to it as
  a dependency (D8's "import from pipelines later" route). `libs/db/sqlite.py` stays the one source.
- **`biolog config init [PATH] [--data-root DIR] [--force]`** writes a commented starter file that
  documents every key. It goes to PATH, else `--config`, else `$BIOLOG_CONFIG`, else
  `~/.config/biolog/config.yaml`. It refuses to overwrite without `--force`, checks the text loads
  before writing, doesn't create the data root (it prints the `mkdir -p`), and runs without loading
  a config, so `--config new.yaml config init` works for a file that doesn't exist yet. A relative
  `--data-root` is made absolute from the cwd. `biolog config show` is an alias for `biolog config`.
- `biolog --version` (from the installed package metadata).
- `README.md` now has install, config and usage sections.
- **Not done here:** installing on the server. That's `uv tool install <path-or-git-url>` over SSH,
  then `biolog config init` and `mkdir -p ~/biosets`, and it's the user's call when.

## As built (2026-12-18): phase 5

Tests: 213 pass (`tests/test_api.py` uses FastAPI's `TestClient`). Also run live on
`127.0.0.1` against a throwaway registry and queried with curl.

`biolog/api.py` has `create_app(cfg)`; `biolog serve [--host] [--port] [--log-level]` runs it with
uvicorn (defaults from `api.host`/`api.port`, `0.0.0.0:8765`). Interactive docs at `/docs`.

| Endpoint | Returns |
|---|---|
| `GET /health` | status, version, dataset count, data root (`unavailable` rather than an error with no database) |
| `GET /vocab` | configured sources and data types |
| `GET /datasets?q=&source=&data_type=&organism=&tag=&status=` | dataset summaries (no per-file detail); same filters as `list`/`search` |
| `GET /datasets/{ref}` | one dataset in full, plus the datasets derived from it |
| `GET /datasets/{ref}/path?file=&format=` | its directory, or file paths (like `biolog path`) |
| `GET /datasets/{ref}/verify?quick=` | the manifest check for one dataset (full by default) |
| `GET /accessions/{accession}` | every dataset carrying an accession, any status |
| `GET /verify?quick=` | the whole-registry check (quick by default: full hashes everything) |

Where the build differs from, or adds to, the design:

- **Read-only by construction:** every request opens its own SQLite connection with `mode=ro`, and
  verify runs with `record=False` (no `verified_at` stamps) and never `rehash`. Tests check the
  database dump is unchanged after verify calls and that the connection refuses writes.
- **FastAPI and uvicorn are now required dependencies** (not the `servers` extra), so
  `uv tool install` gives a working `serve` without remembering an extra. They add ~10 small
  packages to the tool's environment. `httpx` is in the dev group for `TestClient`.
- **Status codes:** unknown reference 404; an ambiguous accession 409 with the candidates; no
  database (or a newer schema) 503; bad query values 422 (FastAPI's validation).
- Added `/accessions/{acc}` and a whole-registry `/verify` beyond the design's "list/search/show,
  resolve, manifest check". `query.Ambiguous` (a `NotFound` subclass) was added for the 409.
- **No authentication**, as decided (read-only metadata on the LAN). `serve` prints a note when
  bound beyond localhost.
- **Paths are server paths.** A client on the Mac has to map them onto its own mount of the data
  root; there's no path rewriting (a possible later config option).
- Starlette warns that `httpx` with `TestClient` is deprecated in favour of `httpx2`; it's a test-only
  warning and harmless for now.

## Additions before the first real test (2026-12-19)

- **Progress output** (`biolog/progress.py`): ingest reports each pass over the data (hashing;
  copying + hashing; re-checking the copy before a cross-filesystem move deletes the source) and a
  full `verify`/`--rehash` reports one bar over every file it reads. The core takes a `Progress`
  object and never prints; the CLI passes a self-overwriting stderr line only when stderr is a
  terminal, so pipes, cron, the API and tests stay silent. Redraws are throttled to 4/s.
- **`deploy/biolog.service`**: a systemd *user* unit for `biolog serve` (restart on failure,
  `loginctl enable-linger` to survive logout), documented in the README.
- The repo now lives on GitHub (`biolog`), default branch `main`.

## Findings from the first real ingest (2026-12-19)

The first ingest on the server (`GCA_000004695.1`, *Dictyostelium discoideum*, an NCBI datasets
folder) registered correctly: right layout path, all 9 published md5s in `md5sum.txt` checked and
matched (confirmed independently with `md5sum -c`), sha256 recorded, quick verify clean, staging
empty, data root on local ext4. Two problems, fixed in 0.1.1:

- **macOS metadata recorded as data.** The folder had been copied off the Mac and carried 13
  AppleDouble `._*` files (`._genomic.gtf`, …), which were recorded as dataset files, some even
  labelled `fasta`/`gtf` by name, so `biolog path … -f fasta` would have returned them.
  *Fix:* inspection leaves out `.DS_Store`, `._*` files that really are AppleDouble (checked by the
  `00 05 16 07` magic number, not the name alone) and `__MACOSX/` (plus `.Spotlight-V100`,
  `.Trashes`, `.fseventsd`, `.TemporaryItems`). They aren't recorded or copied; with a rename they
  ride along untouched and `verify` ignores them (no `extra_file`/`orphan`); a cross-filesystem move
  deletes them from the source along with the files it took. The plan prints how many were ignored.
- **Only one accession recorded.** NCBI downloads carry the RefSeq twin (`GCF_…`) of a GenBank
  assembly, but only the first candidate became an accession, so `biolog path GCF_000004695.1`
  found nothing. *Fix:* other accessions found in file names are added as secondary accessions
  (asked interactively, automatic with `--yes`, off with `--no-extra-accessions`). The primary is
  now guessed confidently when the folder's own name is an accession, even with several candidates.
- Also: the data type is now implied by the primary accession when nothing else decides it
  (GCA_/GCF_ → genome, UP… → proteome, SRR/ERR/DRR → reads).

## Second real ingest: NCBI downloads need no hints (0.1.2, 2026-12-19)

A download of `GCA_000015665.1` (*Prochlorococcus marinus* MIT 9515) arrived as a folder called
`ncbi_dataset`, so there was no accession in the folder name to pick the primary. With `-y`, biolog
refused (two candidates), and organism and taxid had to be typed in although the download carries
them. Fixed in 0.1.2:

- **A GenBank/RefSeq pair is one assembly.** When every candidate is `GCA_n.v` or `GCF_n.v` for the
  same `n.v`, the GCA accession is a confident primary and the GCF one is secondary
  (`inspection.assembly_pair_primary`).
- **The download's own NCBI report fills metadata.** `assembly_data_report.jsonl` (written by NCBI
  `datasets`) gives organism, taxid and assembly name/level, which become `organism`, `taxid` and
  `title` (e.g. `ASM1566v1 (Complete Genome)`), plus a `source_url` to the NCBI datasets page. Only
  empty fields are filled (flags win), and only from the record for the primary accession or its
  twin, so an unrelated report is never applied. This covers much of phase 6 for NCBI downloads
  without any network access; phase 6 (lookups) remains for downloads that carry no report.

## Deployment (2026-12-19)

On the LAN server (`bg@10.0.0.1`, Ubuntu, systemd 255):

- **Install:** `uv tool install git+https://github.com/bgraham1996/biolog` → `~/.local/bin/biolog`,
  0.1.1. Config at `~/.config/biolog/config.yaml` from `biolog config init`; data root `~/biosets`
  on the root ext4 volume (local, as SQLite needs).
- **API service:** `deploy/biolog.service` as a systemd user unit, enabled, with lingering on
  (`loginctl enable-linger bg`) so it survives logout and reboot. ufw is active on the server; the
  rule allows 8765/tcp from `10.0.0.0/24` only (the direct link to the Mac). The server is also on
  a wifi LAN (`192.168.0.0/24`) and Tailscale, deliberately left closed because the API has no
  authentication. Checked from the Mac: every endpoint, 404s, 405 for writes, `/docs`.
- **First dataset:** `GCA_000004695.1` (*D. discoideum*), registered with 0.1.1 after the fixes in
  *Findings*: GCA primary + GCF secondary, 11 files, 15 macOS files ignored, 9 published md5s
  matched, full verify clean. (Registered before 0.1.2, so it has no title or source URL.)
- **Upgraded to 0.1.2** the same day (`uv tool upgrade biolog`, then restart the service), and
  `GCA_000015665.1` (*Prochlorococcus marinus* MIT 9515) registered with a plain
  `biolog ~/ncbi_dataset -y`: both accessions, organism, taxid 167542, title and source URL all
  filled automatically; 7 files, 10 macOS items ignored, 5 published md5s matched. Full verify of
  the registry (2 datasets, 18 files) clean; found by API search from the Mac.
- **Two operational lessons:**
  - Undoing a registration by hand went wrong: `mv <dataset> ~/incoming/` with no `~/incoming`
    renamed the dataset folder to `~/incoming`. No data was lost (all hashes re-checked) and it was
    repaired with moves only, but it's an argument for a `biolog unregister` command (listed under
    *Out of scope / later*). The README now documents the safe manual steps.
  - `sudo` on the server can't be run through Claude Code's `!` prefix (no terminal for the
    password prompt); privileged steps have to be run by the user in their own terminal.

## Open questions

None at 2026-12-19.

## Links

- Vault: `project/vault/wiki/design.md` (engineering index and code map; links here) and
  `project/vault/docs/overview.md` (feature-facing overview).
- `README.md`: install, config, commands and API summary.
- `libs/db/sqlite.py`: the SQLite helper the storage layer builds on.
- `~/dev/project-registry`: precedent for the manifest + rebuildable SQLite index pattern.
- `~/dev/aaja/`: the main consumers.
