"""Load biolog's YAML config (design D9).

Where the config comes from, highest priority first:

1. an explicit path (the CLI's `--config PATH`),
2. `$BIOLOG_CONFIG`,
3. `~/.config/biolog/config.yaml`.

An explicit or `$BIOLOG_CONFIG` path must exist. The default path is optional:
with no file, every value takes its built-in default, so the tool works out of
the box. Unknown keys are errors, so a typo can't silently fall back to a default.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

import yaml

from .errors import ConfigError
from .model import DATA_TYPES, SOURCES, VOCAB_TERM

ENV_VAR = "BIOLOG_CONFIG"
DEFAULT_DATA_ROOT = "~/biosets"
INGEST_MODES = ("move", "copy")
HASH_ALGORITHMS = ("sha256",)

# Origins reported by `biolog config`.
DEFAULT = "default"


def default_config_path() -> Path:
    return Path.home() / ".config" / "biolog" / "config.yaml"


@dataclass(frozen=True)
class IngestConfig:
    default_mode: str = "move"
    hash: str = "sha256"
    prompt: bool = True


@dataclass(frozen=True)
class LookupConfig:
    enabled: bool = True
    ncbi_api_key_env: str = "NCBI_API_KEY"  # name of an env var, never the key itself


@dataclass(frozen=True)
class ApiConfig:
    host: str = "0.0.0.0"
    port: int = 8765


@dataclass(frozen=True)
class Config:
    data_root: Path
    db_path: Path
    staging_dir: Path
    ingest: IngestConfig = IngestConfig()
    lookup: LookupConfig = LookupConfig()
    api: ApiConfig = ApiConfig()
    sources: tuple[str, ...] = SOURCES
    data_types: tuple[str, ...] = DATA_TYPES
    file: Path | None = None  # the config file read; None = built-in defaults only
    origins: Mapping[str, str] = field(default_factory=dict)  # dotted key -> file or "default"

    def describe(self) -> list[tuple[str, Any, str]]:
        """Every effective value as (dotted key, value, origin), for `biolog config`."""
        values: dict[str, Any] = {
            "data_root": self.data_root,
            "db_path": self.db_path,
            "staging_dir": self.staging_dir,
            "ingest.default_mode": self.ingest.default_mode,
            "ingest.hash": self.ingest.hash,
            "ingest.prompt": self.ingest.prompt,
            "lookup.enabled": self.lookup.enabled,
            "lookup.ncbi_api_key_env": self.lookup.ncbi_api_key_env,
            "api.host": self.api.host,
            "api.port": self.api.port,
            "vocab.source": list(self.sources),
            "vocab.data_type": list(self.data_types),
        }
        return [(k, v, self.origins.get(k, DEFAULT)) for k, v in values.items()]


# The file's shape: section -> key -> accepted type. Top-level path keys are separate.
_PATH_KEYS = ("data_root", "db_path", "staging_dir")
_SECTIONS: dict[str, dict[str, type]] = {
    "ingest": {"default_mode": str, "hash": str, "prompt": bool},
    "lookup": {"enabled": bool, "ncbi_api_key_env": str},
    "api": {"host": str, "port": int},
    "vocab": {"source": list, "data_type": list},
}


def find_config_file(
    explicit: str | Path | None = None, env: Mapping[str, str] | None = None
) -> Path | None:
    """The config file to read, or None when there is none (use the defaults)."""
    env = os.environ if env is None else env
    if explicit is not None:
        path = Path(explicit).expanduser()
        if not path.is_file():
            raise ConfigError(f"config file not found: {path} (from --config)")
        return path
    if env.get(ENV_VAR):
        path = Path(env[ENV_VAR]).expanduser()
        if not path.is_file():
            raise ConfigError(f"config file not found: {path} (from ${ENV_VAR})")
        return path
    path = default_config_path()
    return path if path.is_file() else None


def load_config(
    explicit: str | Path | None = None, env: Mapping[str, str] | None = None
) -> Config:
    """Find, read and validate the config, filling in defaults."""
    path = find_config_file(explicit, env)
    raw: dict[str, Any] = {}
    if path is not None:
        try:
            loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError) as e:
            raise ConfigError(f"{path}: cannot read config: {e}") from e
        if loaded is None:
            loaded = {}
        if not isinstance(loaded, dict):
            raise ConfigError(f"{path}: the config must be a mapping of keys to values")
        raw = loaded
    return _build(raw, path)


def _build(raw: dict[str, Any], path: Path | None) -> Config:
    where = str(path) if path else "<defaults>"
    origin = str(path) if path else DEFAULT
    origins: dict[str, str] = {}

    unknown = set(raw) - set(_PATH_KEYS) - set(_SECTIONS)
    if unknown:
        raise ConfigError(f"{where}: unknown key(s): {', '.join(sorted(unknown))}")

    # Relative paths in the file are relative to the file, not to the cwd.
    base = path.parent if path else Path.cwd()

    def path_value(key: str, default: Path) -> Path:
        value = raw.get(key)
        if value is None:  # absent, or present but empty: use the default
            return default
        if not isinstance(value, str) or not value.strip():
            raise ConfigError(f"{where}: {key}: expected a path")
        origins[key] = origin
        p = Path(os.path.expandvars(value)).expanduser()
        return _absolute(p if p.is_absolute() else base / p)

    data_root = path_value("data_root", _absolute(Path(DEFAULT_DATA_ROOT).expanduser()))
    db_path = path_value("db_path", data_root / ".biolog" / "registry.db")
    staging_dir = path_value("staging_dir", data_root / ".staging")

    sections: dict[str, dict[str, Any]] = {}
    for name, schema in _SECTIONS.items():
        section = raw.get(name)
        if section is None:
            section = {}
        if not isinstance(section, dict):
            raise ConfigError(f"{where}: {name}: expected a mapping")
        unknown = set(section) - set(schema)
        if unknown:
            keys = ", ".join(f"{name}.{k}" for k in sorted(unknown))
            raise ConfigError(f"{where}: unknown key(s): {keys}")
        values: dict[str, Any] = {}
        for key, typ in schema.items():
            if section.get(key) is None:
                continue
            value = section[key]
            # bool is an int subclass; don't accept `port: true`.
            if not isinstance(value, typ) or (typ is int and isinstance(value, bool)):
                raise ConfigError(
                    f"{where}: {name}.{key}: expected {typ.__name__}, got {value!r}"
                )
            values[key] = value
            origins[f"{name}.{key}"] = origin
        sections[name] = values

    ingest = IngestConfig(**sections["ingest"])
    if ingest.default_mode not in INGEST_MODES:
        raise ConfigError(
            f"{where}: ingest.default_mode: must be one of {', '.join(INGEST_MODES)}"
        )
    if ingest.hash not in HASH_ALGORITHMS:
        raise ConfigError(f"{where}: ingest.hash: must be one of {', '.join(HASH_ALGORITHMS)}")
    api = ApiConfig(**sections["api"])
    if not 0 < api.port < 65536:
        raise ConfigError(f"{where}: api.port: must be between 1 and 65535")

    vocab = sections["vocab"]
    return Config(
        data_root=data_root,
        db_path=db_path,
        staging_dir=staging_dir,
        ingest=ingest,
        lookup=LookupConfig(**sections["lookup"]),
        api=api,
        sources=_extend_vocab(SOURCES, vocab.get("source", []), f"{where}: vocab.source"),
        data_types=_extend_vocab(
            DATA_TYPES, vocab.get("data_type", []), f"{where}: vocab.data_type"
        ),
        file=path,
        origins=origins,
    )


def _absolute(p: Path) -> Path:
    """Absolute and normalised, without resolving symlinks (keeps the user's spelling)."""
    return Path(os.path.abspath(p))


def _extend_vocab(builtin: tuple[str, ...], extra: list[Any], where: str) -> tuple[str, ...]:
    terms = list(builtin)
    for term in extra:
        if not isinstance(term, str) or not VOCAB_TERM.match(term):
            raise ConfigError(
                f"{where}: {term!r} is not a valid term "
                "(lowercase letters, digits, '_' and '-'; it becomes a directory name)"
            )
        if term not in terms:
            terms.append(term)
    return tuple(terms)


# --------------------------------------------------------------------------- #
# `biolog config init`
# --------------------------------------------------------------------------- #

STARTER = """\
# biolog config (design D9). Every key is optional; a missing or empty value
# means the built-in default shown in the comment. `biolog config` prints the
# effective values and where each came from.
#
# Looked up in order: --config PATH, then $BIOLOG_CONFIG, then
# ~/.config/biolog/config.yaml.

# Where every dataset lives, one directory each: <data_root>/<source>/<type>/<slug>/
# ~ and $VARS are expanded; relative paths are relative to this file.
data_root: {data_root}

# The SQLite index. Keep it on a LOCAL disk: SQLite locking over NFS/SMB is unreliable.
# db_path:                  # default: <data_root>/.biolog/registry.db

# Where ingest stages a dataset before the final rename. Must be on the same
# filesystem as data_root.
# staging_dir:              # default: <data_root>/.staging

ingest:
  default_mode: move        # move | copy (per run: --move / --copy)
  hash: sha256              # sha256 every file on ingest (per run: --no-hash)
  prompt: true              # false = never prompt, as if --yes were always given

lookup:                     # ENA/NCBI metadata auto-fill (not built yet)
  enabled: true
  ncbi_api_key_env: NCBI_API_KEY   # the NAME of an env var holding the key, never the key

api:                        # `biolog serve` (read-only HTTP API)
  host: 0.0.0.0
  port: 8765

vocab:                      # additions to the built-in vocabularies
  source: []                # built in: {sources}
  data_type: []             # built in: {data_types}
"""


def starter_config(data_root: str = DEFAULT_DATA_ROOT) -> str:
    return STARTER.format(data_root=data_root, sources=", ".join(SOURCES),
                          data_types=", ".join(DATA_TYPES))


def init_target(path: str | Path | None, explicit: str | Path | None = None,
                env: Mapping[str, str] | None = None) -> Path:
    """Where `config init` writes: PATH, else --config, else $BIOLOG_CONFIG, else the default."""
    env = os.environ if env is None else env
    for candidate in (path, explicit, env.get(ENV_VAR) or None):
        if candidate:
            return Path(candidate).expanduser()
    return default_config_path()


def write_starter(target: Path, data_root: str = DEFAULT_DATA_ROOT, *, force: bool = False) -> Path:
    """Write a commented starter config. Refuses to overwrite unless `force`."""
    if target.exists() and not force:
        raise ConfigError(f"{target} already exists (use --force to overwrite)")
    text = starter_config(data_root)
    _build(yaml.safe_load(text), target)  # never write a config that wouldn't load
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return target
