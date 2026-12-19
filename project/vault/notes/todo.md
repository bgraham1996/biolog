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
- [x] Install on the server (0.1.1, `~/biosets`) (2026-12-19)
- [x] Real test: NCBI assembly with published md5s, verify, rebuild, API service + firewall, curl from the Mac (2026-12-19)
- [x] Second NCBI download (Prochlorococcus MIT 9515) registered with plain `-y` on 0.1.2 (2026-12-19)
- [ ] Real test: ingest a read set from a different disk (copy-then-delete move)

## Next

- [ ] Phase 6: ENA/NCBI metadata lookup during `add` (organism, taxid, title; behind `lookup.enabled`)
- [ ] Later cycle: `biolog adopt` for downloads already on the server
- [ ] Maybe: `biolog unregister <ref>` (safe undo of an ingest; see design doc *Deployment*)
- [ ] Server tidy-up (safe to delete): `~/incoming/old-GCA_000004695.1.biolog.yaml`, `~/._ncbi_dataset`, empty `~/incomming/`
- [ ] Maybe: path mapping for API clients on other machines (server paths → client mount)
- [ ] Scaffold: `tests/test_devenv.py` can't import `devenv` (lives in `.bootstrap/`) without `PYTHONPATH=.bootstrap`
