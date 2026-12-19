"""Phase 4: the installable entry point, `config init`, --version, the vendored SQLite helper."""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest
import yaml

from biolog import config
from biolog.cli import main
from biolog.config import load_config, write_starter
from biolog.errors import ConfigError
from biolog.model import DATA_TYPES, SOURCES

ROOT = Path(__file__).resolve().parents[1]


def test_entry_point_and_wheel_config():
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert pyproject["project"]["scripts"]["biolog"] == "biolog.cli:main"
    wheel = pyproject["tool"]["hatch"]["build"]["targets"]["wheel"]
    assert wheel["packages"] == ["biolog"]  # no top-level `libs` in the wheel
    vendored = wheel["force-include"]
    assert vendored == {"libs/db/sqlite.py": "biolog/_vendor/sqlite.py"}
    assert (ROOT / "libs/db/sqlite.py").is_file()
    # The vendored copy only exists inside built wheels; the checkout uses libs/ directly.
    assert not (ROOT / "biolog/_vendor").exists()


def test_db_uses_the_scaffold_helper_in_a_checkout():
    import biolog.db
    import libs.db.sqlite
    assert biolog.db.connect is libs.db.sqlite.connect


def test_version(capsys):
    with pytest.raises(SystemExit) as e:
        main(["--version"])
    assert e.value.code == 0
    assert capsys.readouterr().out.startswith("biolog 0.1")


def test_starter_config_loads_to_the_defaults(isolated_home, tmp_path):
    target = write_starter(tmp_path / "c.yaml")
    cfg = load_config(target)
    assert cfg.data_root == isolated_home / "biosets"
    assert cfg.db_path == isolated_home / "biosets/.biolog/registry.db"
    assert cfg.ingest == config.IngestConfig() and cfg.api == config.ApiConfig()
    assert cfg.sources == SOURCES and cfg.data_types == DATA_TYPES
    text = target.read_text()
    assert "LOCAL disk" in text and "ncbi, ena, sra" in text
    # every documented key is present, commented or not
    for key in ("data_root:", "# db_path:", "# staging_dir:", "default_mode:", "ncbi_api_key_env:"):
        assert key in text


def test_starter_refuses_to_overwrite(tmp_path):
    target = tmp_path / "c.yaml"
    target.write_text("data_root: /keep/me\n")
    with pytest.raises(ConfigError, match="already exists"):
        write_starter(target)
    assert target.read_text() == "data_root: /keep/me\n"
    write_starter(target, "/new/root", force=True)
    assert yaml.safe_load(target.read_text())["data_root"] == "/new/root"


def test_init_target_precedence(isolated_home, tmp_path):
    env = {"BIOLOG_CONFIG": str(tmp_path / "env.yaml")}
    assert config.init_target("p.yaml", "cli.yaml", env) == Path("p.yaml")
    assert config.init_target(None, "cli.yaml", env) == Path("cli.yaml")
    assert config.init_target(None, None, env) == tmp_path / "env.yaml"
    assert config.init_target(None, None, {}) == isolated_home / ".config/biolog/config.yaml"


def test_config_init_command_default_location(isolated_home, capsys):
    assert main(["config", "init"]) == 0
    target = isolated_home / ".config/biolog/config.yaml"
    assert target.is_file()
    out = capsys.readouterr().out
    assert f"Wrote {target}" in out and "mkdir -p" in out
    assert main(["config"]) == 0  # now picked up by default
    assert f"config file: {target}" in capsys.readouterr().out
    assert main(["config", "init"]) == 2
    assert "already exists" in capsys.readouterr().err


def test_config_init_with_missing_config_flag_target(tmp_path, monkeypatch, capsys):
    # --config naming a file that doesn't exist yet is where init writes, not an error.
    monkeypatch.chdir(tmp_path)
    target = tmp_path / "new.yaml"
    assert main(["--config", str(target), "config", "init", "--data-root", "store"]) == 0
    assert load_config(target).data_root == tmp_path / "store"  # relative to the cwd


def test_config_show_subcommand(capsys):
    assert main(["config", "show"]) == 0
    assert "none (built-in defaults)" in capsys.readouterr().out
