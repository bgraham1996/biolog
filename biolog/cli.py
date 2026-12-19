"""The biolog command line (design D8). A thin layer over the core modules.

Commands: `add` (also reached as a bare `biolog <path>`), `list`, `search`,
`show`, `path`, `verify`, `retire`, `config`, `rebuild`, `serve`. Run with `uv run python -m biolog …` until the `[project.scripts]`
entry lands (phase 4).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import ingest, package_version, query
from .progress import for_terminal
from .config import Config, init_target, load_config, write_starter
from .errors import BiologError, IngestError
from .inspection import inspect
from .rebuild import rebuild
from .retire import retire
from .verify import NOTE, verify

COMMANDS = ("add", "list", "search", "show", "path", "verify", "retire", "config", "rebuild",
            "serve")


# --------------------------------------------------------------------------- #
# config / rebuild
# --------------------------------------------------------------------------- #

def cmd_config(cfg: Config, args: argparse.Namespace) -> int:
    print(f"config file: {cfg.file if cfg.file else 'none (built-in defaults)'}")
    rows = cfg.describe()
    width = max(len(key) for key, _, _ in rows)
    for key, value, origin in rows:
        if isinstance(value, list):
            value = ", ".join(value)
        if isinstance(value, bool):
            value = str(value).lower()
        print(f"  {key:<{width}}  {value}  ({origin})")
    return 0


def cmd_config_init(args: argparse.Namespace) -> int:
    """Runs without loading a config (there may not be one yet)."""
    target = Path(os.path.abspath(init_target(args.path, args.config)))
    data_root = args.data_root
    if not data_root.startswith(("~", "$", "/")):  # relative to where it was typed, not the file
        data_root = os.path.abspath(data_root)
    write_starter(target, data_root, force=args.force)
    cfg = load_config(target)
    print(f"Wrote {target}")
    print(f"  data_root  {cfg.data_root}")
    print(f"  db_path    {cfg.db_path}")
    if not cfg.data_root.is_dir():
        print(f"The data root does not exist yet; create it with: mkdir -p {cfg.data_root}")
    default = init_target(None, None, {})
    if target != default and not args.config:
        print(f"Not the default location; point biolog at it with --config {target} "
              f"or BIOLOG_CONFIG={target}")
    return 0


def cmd_rebuild(cfg: Config, args: argparse.Namespace) -> int:
    report = rebuild(cfg)
    print(
        f"Rebuilt {report.db_path} from {report.data_root}: "
        f"{len(report.indexed)} dataset(s), {report.files} file(s)."
    )
    for ds_dir, message in report.warnings:
        print(f"warning: {ds_dir}: {message}")
    for mpath, reason in report.skipped:
        print(f"skipped: {reason if reason.startswith(str(mpath)) else f'{mpath}: {reason}'}",
              file=sys.stderr)
    if report.skipped:
        print(f"{len(report.skipped)} manifest(s) skipped; they are not in the index.",
              file=sys.stderr)
    return 0 if report.ok else 1


# --------------------------------------------------------------------------- #
# add
# --------------------------------------------------------------------------- #

def _stdin_is_tty() -> bool:
    return sys.stdin.isatty()


def _ask(label: str, default: str | None = None, choices: tuple[str, ...] = ()) -> str | None:
    hint = f" [{'/'.join(choices)}]" if choices and len(choices) <= 8 else ""
    shown = f" ({default})" if default else ""
    while True:
        answer = input(f"{label}{hint}{shown}: ").strip() or (default or "")
        if not answer:
            return None
        if choices and answer not in choices:
            print(f"  choose one of: {', '.join(choices)}")
            continue
        return answer


def _confirm(question: str) -> bool:
    return input(f"{question} [Y/n]: ").strip().lower() in ("", "y", "yes")


def _request_from_args(args: argparse.Namespace) -> ingest.IngestRequest:
    mode = "copy" if args.copy else "move" if args.move else None
    return ingest.IngestRequest(
        accessions=list(args.accession or []), source=args.source, data_type=args.type,
        organism=args.organism, taxid=args.taxid, version=args.version, title=args.title,
        source_url=args.source_url, notes=args.note, slug=args.slug,
        derived_from=args.derived_from, derivation=args.derivation,
        tags=list(args.tag or []), mode=mode, hash=not args.no_hash,
    )


def _prompt_missing(cfg: Config, req: ingest.IngestRequest, insp) -> None:
    """Ask for each required value that's still missing, offering the guesses."""
    candidates = insp.accessions
    if not req.accessions:
        if candidates:
            print(f"Accessions found in file names: {', '.join(candidates[:8])}")
        acc = _ask("Primary accession", candidates[0] if candidates else None)
        if acc:
            req.accessions = [acc]
            if req.source is None:
                req.source = ingest.accession_source(acc)
            if req.data_type is None:
                req.data_type = ingest.accession_data_type(acc)
            ingest.fill_from_report(insp, req)
    if not req.source:
        req.source = _ask("Source", None, cfg.sources)
    if not req.data_type:
        req.data_type = _ask("Data type", None, cfg.data_types)
    if req.organism is None:
        req.organism = _ask("Organism (optional)")


def _human_size(n: int) -> str:
    size = float(n)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{n} B"


def _print_plan(p: ingest.Plan, dry_run: bool) -> None:
    ds = p.dataset
    print(f"{'Would ' + p.mode if dry_run else p.mode.capitalize()} {p.src}")
    print(f"  -> {p.dest}")
    rows = [
        ("id", ds.id), ("slug", ds.slug), ("source", ds.source), ("data_type", ds.data_type),
        ("accessions", ", ".join(
            f"{a.accession} ({a.namespace or '?'}{', primary' if a.primary else ''})"
            for a in ds.accessions)),
        ("organism", ds.organism), ("taxid", ds.taxid), ("version", ds.version),
        ("title", ds.title), ("source_url", ds.source_url), ("notes", ds.notes),
        ("tags", ", ".join(ds.tags) or None),
        ("derived_from", f"{ds.derived_from} ({ds.derivation or 'no derivation given'})"
         if ds.derived_from else None),
    ]
    for key, value in rows:
        if value is not None:
            print(f"  {key:<12} {value}")
    if p.inspection.ignored:
        shown = ", ".join(p.inspection.ignored[:3]) + (" …" if len(p.inspection.ignored) > 3 else "")
        print(f"  {'ignored':<12} {len(p.inspection.ignored)} macOS metadata item(s), not data "
              f"({shown})")
    checked = sum(1 for f in ds.files if f.md5_source)
    print(f"  {'files':<12} {len(ds.files)} ({_human_size(p.inspection.total_size)})"
          + (f", {checked} with a published md5" if checked else ""))
    print(f"  {'hashing':<12} {'sha256' if p.hash else 'off (--no-hash)'}")
    for w in p.warnings:
        print(f"warning: {w}")


def cmd_add(cfg: Config, args: argparse.Namespace) -> int:
    interactive = not args.yes and cfg.ingest.prompt and _stdin_is_tty()
    req = _request_from_args(args)
    insp = inspect(args.path)
    if insp.problems:
        raise IngestError(f"cannot ingest {args.path}:\n  - " + "\n  - ".join(insp.problems))
    req = ingest.apply_guesses(insp, req, confident_only=not interactive)
    if interactive and ingest.missing(req):
        _prompt_missing(cfg, req, insp)
    extras = ingest.extra_accessions(insp, req) if req.accessions else []
    if extras and not args.no_extra_accessions:
        if not interactive or _confirm(
                f"Also record {', '.join(extras[:8])}{' …' if len(extras) > 8 else ''} "
                "(found in file names) as secondary accessions?"):
            req.accessions.extend(extras)
    p = ingest.plan(cfg, args.path, req)
    _print_plan(p, args.dry_run)
    if args.dry_run:
        print("Dry run: nothing was changed.")
        return 0
    if interactive and not _confirm("Proceed?"):
        print("Cancelled; nothing was changed.")
        return 1
    result = ingest.execute(cfg, p, progress=for_terminal())
    for w in result.warnings:
        print(f"warning: {w}")
    print(f"Registered {result.dataset.slug} ({result.dataset.id})")
    print(f"  {result.path}")
    return 0


# --------------------------------------------------------------------------- #
# list / search / show / path
# --------------------------------------------------------------------------- #

def _filters(args: argparse.Namespace, text: str | None = None) -> query.Filters:
    status = "all" if args.all else "retired" if args.retired else "active"
    return query.Filters(source=args.source, data_type=args.type, organism=args.organism,
                         tag=args.tag, status=status, text=text)


def _print_table(entries: list[query.Entry], show_status: bool) -> None:
    if not entries:
        print("No datasets match.")
        return
    header = ["SLUG", "SOURCE", "TYPE", "ORGANISM", "ACCESSION", "FILES", "SIZE"]
    if show_status:
        header.append("STATUS")
    rows = []
    for e in entries:
        ds = e.dataset
        row = [ds.slug, ds.source, ds.data_type, ds.organism or "-",
               ds.primary_accession.accession, str(len(ds.files)), _human_size(e.total_size)]
        if show_status:
            row.append(ds.status)
        rows.append(row)
    widths = [max(len(r[i]) for r in [header] + rows) for i in range(len(header))]
    for r in [header] + rows:
        print("  ".join(c.ljust(w) for c, w in zip(r, widths)).rstrip())


def _list_or_search(cfg: Config, args: argparse.Namespace, text: str | None) -> int:
    conn = query.open_registry(cfg)
    try:
        entries = query.find(conn, _filters(args, text))
    finally:
        conn.close()
    if args.json:
        print(json.dumps([e.to_dict() for e in entries], indent=2))
    else:
        _print_table(entries, show_status=args.all or args.retired)
    return 0


def cmd_list(cfg: Config, args: argparse.Namespace) -> int:
    return _list_or_search(cfg, args, None)


def cmd_search(cfg: Config, args: argparse.Namespace) -> int:
    return _list_or_search(cfg, args, args.text)


def cmd_show(cfg: Config, args: argparse.Namespace) -> int:
    conn = query.open_registry(cfg)
    try:
        entry = query.resolve(conn, args.ref)
        kids = query.children(conn, entry.dataset.id)
        parent = (conn.execute("SELECT slug FROM dataset WHERE id = ?",
                               (entry.dataset.derived_from,)).fetchone()
                  if entry.dataset.derived_from else None)
    finally:
        conn.close()
    if args.json:
        d = entry.to_dict()
        d["derived"] = [{"id": k["id"], "slug": k["slug"], "status": k["status"]} for k in kids]
        print(json.dumps(d, indent=2))
        return 0
    ds = entry.dataset
    print(f"{ds.slug}  ({ds.status})")
    rows = [
        ("id", ds.id), ("path", entry.path), ("source", ds.source), ("data_type", ds.data_type),
        ("organism", ds.organism), ("taxid", ds.taxid), ("version", ds.version),
        ("title", ds.title), ("added_at", ds.added_at), ("source_url", ds.source_url),
        ("tags", ", ".join(ds.tags) or None),
        ("derived_from", (f"{parent['slug'] if parent else '(not indexed)'} "
                          f"[{ds.derived_from}]: {ds.derivation or '-'}") if ds.derived_from else None),
        ("derived", ", ".join(f"{k['slug']} ({k['status']})" for k in kids) or None),
    ]
    for key, value in rows:
        if value is not None:
            print(f"  {key:<12} {value}")
    if ds.notes:
        print("  notes")
        for line in ds.notes.splitlines():
            print(f"    {line}")
    print("  accessions")
    for a in ds.accessions:
        print(f"    {a.accession:<24} {a.namespace or '-'}{'  (primary)' if a.primary else ''}")
    print(f"  files ({len(ds.files)}, {_human_size(entry.total_size)})")
    width = max(len(f.path) for f in ds.files)
    for f in ds.files:
        sha = f.sha256[:12] if f.sha256 else "not hashed"
        print(f"    {f.path:<{width}}  {_human_size(f.size):>10}  {f.format or '-':<9} {sha}")
    return 0


def cmd_path(cfg: Config, args: argparse.Namespace) -> int:
    conn = query.open_registry(cfg)
    try:
        entry = query.resolve(conn, args.ref)
    finally:
        conn.close()
    ds = entry.dataset
    if ds.status != "active":
        print(f"biolog: warning: {ds.slug} is {ds.status}", file=sys.stderr)
    if args.file:
        if args.file not in {f.path for f in ds.files}:
            raise query.NotFound(f"{ds.slug} has no file {args.file!r}")
        print(entry.path / args.file)
    elif args.format:
        matches = [f for f in ds.files if f.format == args.format]
        if not matches:
            raise query.NotFound(f"{ds.slug} has no {args.format} files")
        for f in matches:
            print(entry.path / f.path)
    else:
        print(entry.path)
    return 0


# --------------------------------------------------------------------------- #
# verify / retire
# --------------------------------------------------------------------------- #

def cmd_verify(cfg: Config, args: argparse.Namespace) -> int:
    report = verify(cfg, args.refs or None, quick=args.quick, rehash=args.rehash,
                    progress=for_terminal())
    if args.json:
        print(json.dumps(report.to_dict(), indent=2))
        return 0 if report.ok else 1
    for f in report.findings:
        label = "note" if f.severity == NOTE else f.kind.replace("_", " ")
        who = f"{f.slug}: " if f.slug else ""
        print(f"{label:<17} {who}{f.path}: {f.message}")
    mode = "quick (size and mtime)" if report.quick else "full (sha256)"
    problems = len(report.problems)
    print(f"Verified {report.datasets} dataset(s), {report.files} file(s), {mode}: "
          + ("OK." if report.ok else f"{problems} problem(s)."))
    return 0 if report.ok else 1


def cmd_retire(cfg: Config, args: argparse.Namespace) -> int:
    result = retire(cfg, args.ref, args.reason, undo=args.undo)
    for w in result.warnings:
        print(f"warning: {w}")
    ds = result.entry.dataset
    if result.changed:
        print(f"{ds.slug} is now {ds.status}. Its files are untouched at {result.entry.path}")
    return 0


# --------------------------------------------------------------------------- #
# serve
# --------------------------------------------------------------------------- #

def cmd_serve(cfg: Config, args: argparse.Namespace) -> int:
    import uvicorn

    from .api import create_app

    host = args.host or cfg.api.host
    port = args.port or cfg.api.port
    if not cfg.db_path.exists():
        print(f"warning: no registry database at {cfg.db_path} yet; the API will answer 503 "
              "until a dataset is added or `biolog rebuild` runs", file=sys.stderr)
    print(f"biolog API (read-only) on http://{host}:{port}  docs: /docs  data root: "
          f"{cfg.data_root}")
    if host not in ("127.0.0.1", "localhost", "::1"):
        print("note: listening beyond localhost with no authentication; it serves metadata and "
              "paths only, never file contents")
    uvicorn.run(create_app(cfg), host=host, port=port, log_level=args.log_level)
    return 0


# --------------------------------------------------------------------------- #
# parser
# --------------------------------------------------------------------------- #

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="biolog", description="Registry for biological datasets.",
        epilog="`biolog <path>` is short for `biolog add <path>`.")
    parser.add_argument("-V", "--version", action="version", version=f"biolog {package_version()}")
    parser.add_argument("--config", type=Path, metavar="PATH",
                        help="config file (default: $BIOLOG_CONFIG, then ~/.config/biolog/config.yaml)")
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    p = sub.add_parser("add", help="move (or copy) a downloaded folder or file into the registry")
    p.add_argument("path", help="the downloaded folder or file")
    meta = p.add_argument_group("metadata")
    meta.add_argument("-a", "--accession", action="append", metavar="ACC",
                      help="accession; repeatable, the first is primary "
                           "(default: guessed from the folder and file names)")
    meta.add_argument("--no-extra-accessions", action="store_true",
                      help="don't add other accessions found in file names as secondary ones")
    meta.add_argument("-s", "--source", help="ncbi, ena, sra, geo, ensembl, uniprot, other, … "
                                             "(default: implied by the primary accession)")
    meta.add_argument("-t", "--type", metavar="DATA_TYPE",
                      help="genome, annotation, transcriptome, reads, proteome, index, other, …")
    meta.add_argument("--organism")
    meta.add_argument("--taxid", type=int)
    meta.add_argument("--version", help="release or assembly version (appended to the slug)")
    meta.add_argument("--title")
    meta.add_argument("--source-url")
    meta.add_argument("--note", help="free-text notes")
    meta.add_argument("--slug", help="directory name (default: <primary accession>[_<version>])")
    meta.add_argument("--tag", action="append", help="repeatable")
    meta.add_argument("--derived-from", metavar="REF",
                      help="id, slug or accession of the dataset this was made from")
    meta.add_argument("--derivation", help="how it was derived (e.g. 'STAR 2.7.11b index')")
    how = p.add_argument_group("behaviour")
    mode = how.add_mutually_exclusive_group()
    mode.add_argument("--copy", action="store_true", help="keep the original")
    mode.add_argument("--move", action="store_true", help="move the original (default)")
    how.add_argument("--no-hash", action="store_true",
                     help="skip sha256 (and published md5 checks) for this ingest")
    how.add_argument("-n", "--dry-run", action="store_true",
                     help="show what would happen; change nothing")
    how.add_argument("-y", "--yes", action="store_true",
                     help="don't prompt; fail if something required is missing")
    p.set_defaults(func=cmd_add)

    def filters(p: argparse.ArgumentParser) -> None:
        p.add_argument("-s", "--source")
        p.add_argument("-t", "--type", metavar="DATA_TYPE")
        p.add_argument("--organism", help="case-insensitive substring")
        p.add_argument("--tag")
        status = p.add_mutually_exclusive_group()
        status.add_argument("--retired", action="store_true", help="only retired datasets")
        status.add_argument("--all", action="store_true", help="active and retired datasets")
        p.add_argument("--json", action="store_true", help="machine-readable output")

    p = sub.add_parser("list", help="list datasets (active ones by default)")
    filters(p)
    p.set_defaults(func=cmd_list)
    p = sub.add_parser("search", help="find datasets by slug, accession, organism, title, "
                                      "notes, tag or taxid")
    p.add_argument("text")
    filters(p)
    p.set_defaults(func=cmd_search)
    p = sub.add_parser("show", help="everything about one dataset")
    p.add_argument("ref", help="id, slug or accession")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_show)
    p = sub.add_parser("path", help="print a dataset's directory (or file paths) for scripts")
    p.add_argument("ref", help="id, slug or accession")
    which = p.add_mutually_exclusive_group()
    which.add_argument("file", nargs="?", help="a file in the dataset (relative path)")
    which.add_argument("-f", "--format", help="print every file of this format (e.g. fasta, gtf)")
    p.set_defaults(func=cmd_path)
    p = sub.add_parser("verify", help="check datasets against their manifests and the disk "
                                      "(reports only)")
    p.add_argument("refs", nargs="*", metavar="REF",
                   help="datasets to check (default: everything, plus orphans and staging)")
    p.add_argument("--quick", action="store_true", help="size and mtime only, no hashing")
    p.add_argument("--rehash", action="store_true",
                   help="record sha256 for files ingested with --no-hash")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_verify)
    p = sub.add_parser("retire", help="mark a dataset retired (files are not deleted)")
    p.add_argument("ref", help="id, slug or accession")
    p.add_argument("--reason", help="recorded in the dataset's notes")
    p.add_argument("--undo", action="store_true", help="make a retired dataset active again")
    p.set_defaults(func=cmd_retire)

    p = sub.add_parser("serve", help="run the read-only HTTP API")
    p.add_argument("--host", help="interface to bind (default: api.host in the config, 0.0.0.0)")
    p.add_argument("--port", type=int, help="port (default: api.port in the config, 8765)")
    p.add_argument("--log-level", default="info",
                   choices=("critical", "error", "warning", "info", "debug"))
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("config", help="show the effective config (`config init` writes a starter)")
    p.set_defaults(func=cmd_config)
    config_sub = p.add_subparsers(dest="config_command", metavar="ACTION")
    q = config_sub.add_parser("show", help="the effective config and where each value came from")
    q.set_defaults(func=cmd_config)
    q = config_sub.add_parser("init", help="write a commented starter config")
    q.add_argument("path", nargs="?", help="where to write it (default: --config, "
                                          "$BIOLOG_CONFIG, then ~/.config/biolog/config.yaml)")
    q.add_argument("--data-root", default="~/biosets", metavar="DIR",
                   help="the data root to put in it (default: ~/biosets)")
    q.add_argument("--force", action="store_true", help="overwrite an existing file")
    q.set_defaults(func=cmd_config_init, no_config=True)
    p = sub.add_parser("rebuild", help="regenerate the database from the manifests on disk")
    p.set_defaults(func=cmd_rebuild)
    return parser


def _fall_through_to_add(argv: list[str]) -> list[str]:
    """`biolog <path> …` -> `biolog add <path> …` when the first positional isn't a command."""
    i = 0
    while i < len(argv):
        token = argv[i]
        if token == "--config":
            i += 2
            continue
        if token.startswith("-"):
            i += 1
            continue
        if token not in COMMANDS and os.path.exists(token):
            return argv[:i] + ["add"] + argv[i:]
        return argv
    return argv


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    args = build_parser().parse_args(_fall_through_to_add(argv))
    try:
        if getattr(args, "no_config", False):
            return args.func(args)
        cfg = load_config(args.config)
        return args.func(cfg, args)
    except BiologError as e:
        print(f"biolog: error: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nbiolog: interrupted", file=sys.stderr)
        return 130
