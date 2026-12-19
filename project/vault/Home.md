# Home

Map of content for **biolog**'s vault — its project-management and documentation layer.
biolog is a registry for the biological datasets on the LAN server: one directory per dataset,
a `biolog.yaml` manifest in each, and a rebuildable SQLite index, used through a CLI and a
read-only API.

## Start here

- [[Dashboards]] — the live [[Dev Items]] board (status / backlog / by-area / by-cycle)
- `docs/overview.md` — what this project does (feature-facing)
- `wiki/design.md` — architecture & decisions (engineering-facing)
- `notes/todo.md` — the live working list

## Registry files

`metadata.json` and `config.json` sit at the vault root so Obsidian can read them and
`project-registry` can discover them.

## Recent work

- 2026-12-18 — Registry v1 designed (`project/design/registry.md`) and phases 1–5 built: config,
  manifests, index + `rebuild`; ingest; `list`/`search`/`show`/`path`/`verify`/`retire`; uv-tool
  packaging + `config init`; `biolog serve` API. 213 tests.
- 2026-12-19 — Progress output for long ingests/verifies, systemd unit for `serve`; committed to
  `main` and pushed to GitHub (`bgraham1996/biolog`). 221 tests. Not yet on the server.
