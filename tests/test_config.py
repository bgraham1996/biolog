"""Config loading (design D9): precedence, defaults, path handling, validation."""

from __future__ import annotations

from pathlib import Path

import pytest

from biolog.config import load_config
from biolog.errors import ConfigError
from biolog.model import DATA_TYPES, SOURCES


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def test_defaults_without_any_config_file(isolated_home):
    cfg = load_config()
    assert cfg.file is None
    assert cfg.data_root == isolated_home / "biosets"
    assert cfg.db_path == isolated_home / "biosets" / ".biolog" / "registry.db"
    assert cfg.staging_dir == isolated_home / "biosets" / ".staging"
    assert cfg.ingest.default_mode == "move" and cfg.ingest.hash == "sha256"
    assert cfg.ingest.prompt is True
    assert cfg.api.port == 8765
    assert cfg.sources == SOURCES and cfg.data_types == DATA_TYPES
    assert all(origin == "default" for _, _, origin in cfg.describe())


def test_default_location_is_read(isolated_home, tmp_path):
    f = write(isolated_home / ".config/biolog/config.yaml", f"data_root: {tmp_path}/a\n")
    cfg = load_config()
    assert cfg.file == f
    assert cfg.data_root == tmp_path / "a"


def test_env_var_beats_default_location(isolated_home, tmp_path, monkeypatch):
    write(isolated_home / ".config/biolog/config.yaml", f"data_root: {tmp_path}/default\n")
    env_file = write(tmp_path / "env.yaml", f"data_root: {tmp_path}/env\n")
    monkeypatch.setenv("BIOLOG_CONFIG", str(env_file))
    assert load_config().data_root == tmp_path / "env"


def test_explicit_path_beats_env_var(tmp_path, monkeypatch):
    env_file = write(tmp_path / "env.yaml", f"data_root: {tmp_path}/env\n")
    cli_file = write(tmp_path / "cli.yaml", f"data_root: {tmp_path}/cli\n")
    monkeypatch.setenv("BIOLOG_CONFIG", str(env_file))
    assert load_config(cli_file).data_root == tmp_path / "cli"


def test_empty_env_var_is_ignored(isolated_home, monkeypatch):
    monkeypatch.setenv("BIOLOG_CONFIG", "")
    assert load_config().file is None


@pytest.mark.parametrize("how", ["explicit", "env"])
def test_missing_named_config_is_an_error(tmp_path, monkeypatch, how):
    missing = tmp_path / "nope.yaml"
    if how == "env":
        monkeypatch.setenv("BIOLOG_CONFIG", str(missing))
        with pytest.raises(ConfigError, match=r"\$BIOLOG_CONFIG"):
            load_config()
    else:
        with pytest.raises(ConfigError, match="--config"):
            load_config(missing)


def test_db_and_staging_follow_data_root(tmp_path):
    cfg = load_config(write(tmp_path / "c.yaml", f"data_root: {tmp_path}/root\n"))
    assert cfg.db_path == tmp_path / "root/.biolog/registry.db"
    assert cfg.staging_dir == tmp_path / "root/.staging"
    origins = {k: o for k, _, o in cfg.describe()}
    assert origins["data_root"] == str(tmp_path / "c.yaml")
    assert origins["db_path"] == "default"


def test_explicit_db_path_and_tilde_expansion(isolated_home, tmp_path):
    cfg = load_config(write(tmp_path / "c.yaml", "data_root: ~/data\ndb_path: ~/local/r.db\n"))
    assert cfg.data_root == isolated_home / "data"
    assert cfg.db_path == isolated_home / "local/r.db"


def test_relative_paths_are_relative_to_the_config_file(tmp_path):
    cfg = load_config(write(tmp_path / "etc/c.yaml", "data_root: ../store\n"))
    assert cfg.data_root == tmp_path / "store"


def test_empty_file_and_null_values_mean_defaults(isolated_home, tmp_path):
    assert load_config(write(tmp_path / "empty.yaml", "")).data_root == isolated_home / "biosets"
    cfg = load_config(write(tmp_path / "nulls.yaml", "data_root:\ningest:\n  prompt:\n"))
    assert cfg.data_root == isolated_home / "biosets" and cfg.ingest.prompt is True


def test_sections_are_read(tmp_path):
    cfg = load_config(write(tmp_path / "c.yaml", """\
ingest: {default_mode: copy, prompt: false}
lookup: {enabled: false, ncbi_api_key_env: MY_KEY}
api: {host: 127.0.0.1, port: 9000}
vocab: {source: [jgi, ncbi], data_type: [variants]}
"""))
    assert cfg.ingest.default_mode == "copy" and cfg.ingest.prompt is False
    assert cfg.lookup.enabled is False and cfg.lookup.ncbi_api_key_env == "MY_KEY"
    assert cfg.api.host == "127.0.0.1" and cfg.api.port == 9000
    assert cfg.sources == SOURCES + ("jgi",)  # additions, no duplicates
    assert cfg.data_types == DATA_TYPES + ("variants",)


@pytest.mark.parametrize("text, match", [
    ("data_rot: /x\n", "unknown key"),
    ("ingest: {mode: copy}\n", r"unknown key\(s\): ingest.mode"),
    ("ingest: {default_mode: link}\n", "default_mode"),
    ("ingest: {hash: md5}\n", "ingest.hash"),
    ("ingest: {prompt: 'no'}\n", "expected bool"),
    ("api: {port: true}\n", "expected int"),
    ("api: {port: 70000}\n", "api.port"),
    ("api: []\n", "expected a mapping"),
    ("vocab: {source: [JGI]}\n", "not a valid term"),
    ("vocab: {source: ['../x']}\n", "not a valid term"),
    ("data_root: 5\n", "expected a path"),
    ("- a\n- b\n", "must be a mapping"),
    ("data_root: [\n", "cannot read config"),
])
def test_invalid_configs_are_rejected(tmp_path, text, match):
    with pytest.raises(ConfigError, match=match):
        load_config(write(tmp_path / "c.yaml", text))
