# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## biolog

A registry for biological datasets on the LAN server: one directory per dataset under a data
root, a `biolog.yaml` manifest in each (the source of truth), and a SQLite index rebuilt from
them. CLI + read-only FastAPI, installed on the server as a uv tool. Status (2026-12-19): 0.1.1
deployed on the LAN server (CLI + API service on :8765, first dataset registered; see the design
doc's *Deployment* section). GitHub `bgraham1996/biolog`, branch `main`. Next: a cross-disk
read-set test, then phase 6 (ENA/NCBI lookup). Docs: `README.md`,
`project/design/registry.md`, `project/vault/docs/overview.md`, `project/vault/wiki/design.md`.

Python 3.13 managed with [`uv`](https://docs.astral.sh/uv/). Run from inside this directory:

```bash
uv sync             # create/refresh .venv and install deps
uv run main.py      # ongoing project commands (doctor | add-lib | container | setup)
uv run pytest --ignore tests/test_devenv.py   # biolog tests (the scaffold test needs PYTHONPATH=.bootstrap)
```

## Layout

- `biolog/` — the registry package (core library + CLI). Design and as-built notes:
  `project/design/registry.md`. Run it with `uv run biolog [--config PATH] COMMAND` (installed on the server with `uv tool install`; see README)
  (`add`/bare path, `list`, `search`, `show`, `path`, `verify`, `retire`, `config [init]`, `rebuild`, `serve` (read-only FastAPI, `biolog/api.py`)). Tests: `uv run pytest --ignore tests/test_devenv.py`
  (the scaffold's devenv test needs `PYTHONPATH=.bootstrap`).
- `deploy/biolog.service` — systemd user unit for `biolog serve` (see README).
- `app/` — scaffold placeholder (unused; biolog code lives in `biolog/`).
- `libs/` — reusable building blocks (add more with `uv run main.py add-lib <domain>`).
- `project/vault/` — the Obsidian project-management vault (dev-item board + docs/wiki/notes).
- `.bootstrap/` — scaffolder machinery kept out of the project's way (the `main.py` command
  surface dispatches into it). Not application code.

Follow the cascading conventions in `~/dev/CLAUDE.md` and `~/CLAUDE.md`.
