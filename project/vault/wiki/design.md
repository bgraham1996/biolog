---
type: wiki
subtype: design
tags: [design, architecture]
---

# Design

*Engineering-facing design notes for biolog: architecture, decisions, process.*

## Project-management vault

Dev items are notes carrying `FileType: 🚥 Dev Item` frontmatter (create with the `dev-item`
template in `vault_infra/templates/`); the [[Dev Items]] Obsidian **Bases** board queries them
into Board / Backlog / By Bucket / By Cycle views.

## Design docs

- `project/design/registry.md` — registry v1: manifest + SQLite index, `biolog <dir>` ingest,
  uv tool + read-only API, YAML config. Decided 2026-12-18; phases 1–5 built 2026-12-18, with an
  *As built* section per phase recording every place the build differs from the plan.

## Code map (2026-12-18)

The `biolog/` package is a library; the CLI and the API are thin layers over it.

| Layer | Modules |
|---|---|
| Surfaces | `cli.py` (argparse; `python -m biolog` / the `biolog` script), `api.py` (FastAPI, read-only) |
| Operations | `ingest.py` (plan → stage → commit), `rebuild.py`, `verify.py`, `retire.py`, `query.py` |
| Helpers | `inspection.py` (look at a download), `hashing.py`, `manifest.py` (`biolog.yaml`), `progress.py` (terminal progress line; core never prints) |
| Foundations | `config.py` (YAML config), `model.py` (dataclasses, vocabularies), `db.py` (schema v1), `errors.py` |

Rules the code keeps:

- **Manifest first, index second.** Every write changes `biolog.yaml` before SQLite, so the index
  can always be rebuilt from disk.
- **Plan, then act.** `ingest.plan()` changes nothing; `execute()` stages, hashes, checks, writes the
  manifest, then inserts rows and renames into place in one transaction.
- **Reads never create or change anything.** `query.open_registry` won't create a database; the API
  uses `mode=ro` connections and verify with `record=False`.
- `db.py` uses the scaffold's `libs/db/sqlite.py`; built wheels carry a vendored copy
  (`biolog/_vendor/sqlite.py`) instead of a top-level `libs`.

Tests: `uv run pytest --ignore tests/test_devenv.py` (231, offline, `tmp_path` data roots). The
`registry` fixture in `tests/conftest.py` ingests three real datasets for query/verify/API tests.
