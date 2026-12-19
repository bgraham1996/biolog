"""The read-only HTTP API, `biolog serve` (design D8, phase 5).

Metadata and paths only: it never serves file contents and never writes. Each
request opens its own read-only SQLite connection (`mode=ro`), so the API can't
change the index even by accident, and `verify` runs with `record=False`.

The paths it returns are paths **on the server**. A client on another machine
has to map them onto its own mount of the data root.

Endpoints (interactive docs at `/docs`):

    GET /health                                  status, version, dataset count
    GET /vocab                                   configured sources and data types
    GET /datasets?q=&source=&data_type=&organism=&tag=&status=   list / search
    GET /datasets/{ref}                          one dataset in full (id, slug or accession)
    GET /datasets/{ref}/path?file=&format=       its directory, or file paths
    GET /datasets/{ref}/verify?quick=            check it against its manifest and the disk
    GET /accessions/{accession}                  every dataset carrying an accession
    GET /verify?quick=                           check the whole registry (quick by default)
"""

from __future__ import annotations

import sqlite3
from enum import Enum
from typing import Any, Iterator

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from . import package_version, query
from .config import Config
from .db import datasets_with_accession
from .errors import BiologError, SchemaError
from .verify import verify_with


class Status(str, Enum):
    active = "active"
    retired = "retired"
    all = "all"


def summary(entry: query.Entry) -> dict[str, Any]:
    """The list view of a dataset: everything except the per-file detail."""
    ds = entry.dataset
    return {
        "id": ds.id, "slug": ds.slug, "source": ds.source, "data_type": ds.data_type,
        "organism": ds.organism, "taxid": ds.taxid, "version": ds.version, "title": ds.title,
        "status": ds.status, "added_at": ds.added_at, "path": str(entry.path),
        "primary_accession": ds.primary_accession.accession,
        "accessions": [a.accession for a in ds.accessions], "tags": list(ds.tags),
        "derived_from": ds.derived_from, "files": len(ds.files), "total_size": entry.total_size,
    }


def create_app(cfg: Config) -> FastAPI:
    app = FastAPI(
        title="biolog",
        version=package_version(),
        description="Read-only registry of biological datasets: metadata and server paths. "
                    "No file contents, no writes.",
    )
    app.state.cfg = cfg

    def get_conn() -> Iterator[sqlite3.Connection]:
        conn = query.open_readonly(cfg)
        try:
            yield conn
        finally:
            conn.close()

    @app.exception_handler(query.Ambiguous)
    def _ambiguous(request: Request, exc: query.Ambiguous) -> JSONResponse:
        return JSONResponse(status_code=409, content={"detail": str(exc)})

    @app.exception_handler(query.NotFound)
    def _not_found(request: Request, exc: query.NotFound) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.exception_handler(BiologError)
    def _unavailable(request: Request, exc: BiologError) -> JSONResponse:
        # No database yet, or one from a newer biolog: the service can't answer.
        return JSONResponse(status_code=503, content={"detail": str(exc)})

    @app.get("/health")
    def health() -> dict[str, Any]:
        try:
            conn = query.open_readonly(cfg)
        except (BiologError, SchemaError) as e:
            return {"status": "unavailable", "version": package_version(), "detail": str(e)}
        try:
            (n,) = conn.execute("SELECT count(*) FROM dataset").fetchone()
        finally:
            conn.close()
        return {"status": "ok", "version": package_version(), "datasets": n,
                "data_root": str(cfg.data_root)}

    @app.get("/vocab")
    def vocab() -> dict[str, list[str]]:
        return {"source": list(cfg.sources), "data_type": list(cfg.data_types)}

    @app.get("/datasets")
    def list_datasets(
        q: str | None = Query(None, description="substring of slug, title, organism, notes, "
                                                "derivation, accession or tag; or a taxid"),
        source: str | None = None,
        data_type: str | None = None,
        organism: str | None = Query(None, description="case-insensitive substring"),
        tag: str | None = None,
        status: Status = Status.active,
        conn: sqlite3.Connection = Depends(get_conn),
    ) -> list[dict[str, Any]]:
        filters = query.Filters(source=source, data_type=data_type, organism=organism, tag=tag,
                                status=status.value, text=q)
        return [summary(e) for e in query.find(conn, filters)]

    @app.get("/datasets/{ref}")
    def show(ref: str, conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        entry = query.resolve(conn, ref)
        d = entry.to_dict()
        d["derived"] = [dict(r) for r in query.children(conn, entry.dataset.id)]
        return d

    @app.get("/datasets/{ref}/path")
    def path(
        ref: str,
        file: str | None = Query(None, description="one file, relative to the dataset"),
        format: str | None = Query(None, description="every file of this format, e.g. fasta"),
        conn: sqlite3.Connection = Depends(get_conn),
    ) -> dict[str, Any]:
        if file and format:
            raise HTTPException(400, "give file or format, not both")
        entry = query.resolve(conn, ref)
        ds = entry.dataset
        result: dict[str, Any] = {"id": ds.id, "slug": ds.slug, "status": ds.status,
                                  "path": str(entry.path)}
        if file is not None:
            if file not in {f.path for f in ds.files}:
                raise query.NotFound(f"{ds.slug} has no file {file!r}")
            result["files"] = [str(entry.path / file)]
        elif format is not None:
            matches = [str(entry.path / f.path) for f in ds.files if f.format == format]
            if not matches:
                raise query.NotFound(f"{ds.slug} has no {format} files")
            result["files"] = matches
        return result

    @app.get("/datasets/{ref}/verify")
    def verify_one(ref: str, quick: bool = Query(False, description="size and mtime only"),
                   conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        return verify_with(conn, cfg, [ref], quick=quick, record=False).to_dict()

    @app.get("/accessions/{accession}")
    def accession(accession: str,
                  conn: sqlite3.Connection = Depends(get_conn)) -> list[dict[str, Any]]:
        rows = datasets_with_accession(conn, accession)
        if not rows:
            raise query.NotFound(f"no dataset carries accession {accession!r}")
        return [summary(query.load(conn, r["id"])) for r in rows]

    @app.get("/verify")
    def verify_all(quick: bool = Query(True, description="false hashes every file: slow"),
                   conn: sqlite3.Connection = Depends(get_conn)) -> dict[str, Any]:
        return verify_with(conn, cfg, None, quick=quick, record=False).to_dict()

    return app
