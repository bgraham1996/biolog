---
type: note
subtype: working
tags: [todo, working]
---

# Working List

*Quick capture. For anything substantial, prefer a dev-item note in `items/` so it shows up on the
[[Dev Items]] board.*

## Now

- [x] Commit registry phases 1–5 to `main` and push to GitHub `bgraham1996/biolog` (2026-12-19)
- [ ] Install on the server: `uv tool install git+https://github.com/bgraham1996/biolog`, `biolog config init`, `mkdir -p ~/biosets`
- [ ] Real test on the server (NCBI assembly with md5checksums.txt, a cross-disk read set, verify, serve + `deploy/biolog.service`, curl from the Mac, rebuild)

## Next

- [ ] Phase 6: ENA/NCBI metadata lookup during `add` (organism, taxid, title; behind `lookup.enabled`)
- [ ] Later cycle: `biolog adopt` for downloads already on the server
- [ ] Maybe: path mapping for API clients on other machines (server paths → client mount)
- [ ] Scaffold: `tests/test_devenv.py` can't import `devenv` (lives in `.bootstrap/`) without `PYTHONPATH=.bootstrap`
