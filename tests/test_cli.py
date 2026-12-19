"""The phase 1 CLI: `config` and `rebuild`, called through `main(argv)`."""

from __future__ import annotations

from biolog.cli import main

from conftest import place, make_dataset


def test_config_shows_values_and_origins(tmp_path, capsys):
    cfg_file = tmp_path / "c.yaml"
    cfg_file.write_text(f"data_root: {tmp_path}/root\n")
    assert main(["--config", str(cfg_file), "config"]) == 0
    out = capsys.readouterr().out
    assert f"config file: {cfg_file}" in out
    assert f"data_root" in out and f"{tmp_path}/root  ({cfg_file})" in out
    assert f"{tmp_path}/root/.biolog/registry.db  (default)" in out


def test_config_without_file(capsys):
    assert main(["config"]) == 0
    assert "none (built-in defaults)" in capsys.readouterr().out


def test_rebuild_success(tmp_path, data_root, capsys):
    (tmp_path / "c.yaml").write_text(f"data_root: {data_root}\n")
    place(data_root, make_dataset(1))
    assert main(["--config", str(tmp_path / "c.yaml"), "rebuild"]) == 0
    assert "1 dataset(s), 2 file(s)" in capsys.readouterr().out


def test_rebuild_with_skipped_manifest_exits_1(tmp_path, data_root, capsys):
    (tmp_path / "c.yaml").write_text(f"data_root: {data_root}\n")
    bad = data_root / "x/y/z"
    bad.mkdir(parents=True)
    (bad / "biolog.yaml").write_text("nonsense: true\n")
    assert main(["--config", str(tmp_path / "c.yaml"), "rebuild"]) == 1
    err = capsys.readouterr().err
    assert "skipped:" in err and "1 manifest(s) skipped" in err


def test_errors_exit_2_with_a_message(tmp_path, capsys):
    assert main(["--config", str(tmp_path / "missing.yaml"), "config"]) == 2
    assert "biolog: error: config file not found" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# add
# --------------------------------------------------------------------------- #

import pytest  # noqa: E402

from biolog import cli  # noqa: E402


@pytest.fixture
def cfg_file(tmp_path, data_root):
    f = tmp_path / "c.yaml"
    f.write_text(f"data_root: {data_root}\n")
    return str(f)


def download(tmp_path, name="SRR1234567"):
    src = tmp_path / "dl" / name
    src.mkdir(parents=True)
    (src / f"{name}_1.fastq.gz").write_bytes(b"@r1")
    (src / f"{name}_2.fastq.gz").write_bytes(b"@r2")
    return src


def test_bare_path_falls_through_to_add_and_guesses(cfg_file, data_root, tmp_path, capsys):
    src = download(tmp_path)
    assert main(["--config", cfg_file, str(src), "--yes"]) == 0
    out = capsys.readouterr().out
    assert "Registered SRR1234567" in out
    assert (data_root / "sra" / "reads" / "SRR1234567" / "SRR1234567_1.fastq.gz").exists()
    assert not src.exists()


def test_fall_through_only_for_existing_non_command_paths(tmp_path):
    p = str(tmp_path)
    assert cli._fall_through_to_add(["--config", "c.yaml", p, "-y"]) == [
        "--config", "c.yaml", "add", p, "-y"]
    assert cli._fall_through_to_add(["rebuild"]) == ["rebuild"]
    assert cli._fall_through_to_add(["add", p]) == ["add", p]
    assert cli._fall_through_to_add(["no-such-thing"]) == ["no-such-thing"]


def test_dry_run_prints_plan_and_changes_nothing(cfg_file, data_root, tmp_path, capsys):
    src = download(tmp_path)
    assert main(["--config", cfg_file, "add", str(src), "--dry-run", "--copy"]) == 0
    out = capsys.readouterr().out
    assert "Would copy" in out and "Dry run: nothing was changed." in out
    assert f"-> {data_root}/sra/reads/SRR1234567" in out
    assert src.exists() and not (data_root / "sra").exists()


def test_yes_with_missing_metadata_fails(cfg_file, tmp_path, capsys):
    src = tmp_path / "unnamed"
    src.mkdir()
    (src / "x.fa").write_text(">x")
    assert main(["--config", cfg_file, "add", str(src), "-y"]) == 2
    assert "missing required: accession, source, data_type" in capsys.readouterr().err
    assert src.exists()


def test_interactive_prompts_and_confirm(cfg_file, data_root, tmp_path, monkeypatch, capsys):
    src = tmp_path / "unnamed"
    src.mkdir()
    (src / "proteins.faa").write_text(">p")
    monkeypatch.setattr(cli, "_stdin_is_tty", lambda: True)
    answers = iter(["UP000005640", "proteome", "Homo sapiens", "y"])  # source is implied
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    assert main(["--config", cfg_file, "add", str(src)]) == 0
    assert (data_root / "uniprot" / "proteome" / "UP000005640" / "proteins.faa").exists()


def test_interactive_cancel_changes_nothing(cfg_file, data_root, tmp_path, monkeypatch, capsys):
    src = download(tmp_path)
    monkeypatch.setattr(cli, "_stdin_is_tty", lambda: True)
    answers = iter(["n"])  # nothing missing, so only "Proceed?" is asked
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    assert main(["--config", cfg_file, "add", str(src)]) == 1
    assert "Cancelled" in capsys.readouterr().out
    assert src.exists() and not (data_root / "sra").exists()


def test_add_refuses_problem_sources(cfg_file, tmp_path, capsys):
    assert main(["--config", cfg_file, "add", str(tmp_path / "missing"), "-y"]) == 2
    assert "does not exist" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# list / search / show / path / verify / retire
# --------------------------------------------------------------------------- #

import json  # noqa: E402


def run(cfg, capsys, *argv):
    code = main(["--config", str(cfg.file), *argv])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_list_table_and_json(cfg, registry, capsys):
    code, out, _ = run(cfg, capsys, "list")
    assert code == 0
    lines = out.splitlines()
    assert lines[0].split()[:3] == ["SLUG", "SOURCE", "TYPE"]
    assert len(lines) == 4 and "Homo sapiens" in out
    code, out, _ = run(cfg, capsys, "list", "--type", "reads", "--json")
    data = json.loads(out)
    assert [d["slug"] for d in data] == ["SRR1234567"]


def test_search(cfg, registry, capsys):
    _, out, _ = run(cfg, capsys, "search", "musculus")
    assert "SRR1234567" in out and "GCF_" not in out
    _, out, _ = run(cfg, capsys, "search", "zebrafish")
    assert "No datasets match." in out


def test_show(cfg, registry, capsys):
    code, out, _ = run(cfg, capsys, "show", "GCF_000001405.40")
    assert code == 0
    assert "GRCh38_star_2.7.11b (active)" in out  # derived datasets are listed
    assert "GCA_000001405.29" in out and "(primary)" in out
    _, out, _ = run(cfg, capsys, "show", "GRCh38_star_2.7.11b", "--json")
    assert json.loads(out)["derived_from"] == registry["human"].dataset.id


def test_path_variants(cfg, registry, capsys):
    human = registry["human"].path
    assert run(cfg, capsys, "path", "GCA_000001405.29")[1].strip() == str(human)
    _, out, _ = run(cfg, capsys, "path", "GCF_000001405.40", "--format", "fasta")
    assert out.strip() == str(human / "GCF_000001405.40_genomic.fna.gz")
    _, out, _ = run(cfg, capsys, "path", "GCF_000001405.40", "genomic.gtf.gz")
    assert out.strip() == str(human / "genomic.gtf.gz")
    code, _, err = run(cfg, capsys, "path", "GCF_000001405.40", "nope.txt")
    assert code == 2 and "no file 'nope.txt'" in err
    code, _, err = run(cfg, capsys, "path", "nothing")
    assert code == 2 and "no dataset matches" in err


def test_path_of_retired_dataset_warns(cfg, registry, capsys):
    run(cfg, capsys, "retire", "SRR1234567", "--reason", "bad lane")
    code, out, err = run(cfg, capsys, "path", "SRR1234567")
    assert code == 0 and out.strip() == str(registry["reads"].path)
    assert "is retired" in err


def test_verify_exit_codes(cfg, registry, capsys):
    code, out, _ = run(cfg, capsys, "verify")
    assert code == 0 and "OK." in out
    (registry["reads"].path / "SRR1234567_2.fastq.gz").unlink()
    code, out, _ = run(cfg, capsys, "verify", "--quick")
    assert code == 1 and "missing file" in out and "1 problem(s)" in out
    code, out, _ = run(cfg, capsys, "verify", "--json")
    assert code == 1 and json.loads(out)["findings"][0]["kind"] == "missing_file"


def test_retire_command(cfg, registry, capsys):
    code, out, _ = run(cfg, capsys, "retire", "GCF_000001405.40")
    assert code == 0 and "now retired" in out and "still active" in out
    _, out, _ = run(cfg, capsys, "list", "--json")
    assert "GCF_000001405.40" not in [d["slug"] for d in json.loads(out)]
    _, out, _ = run(cfg, capsys, "list", "--all")
    assert "retired" in out


def test_query_commands_without_a_registry(cfg, capsys):
    code, _, err = run(cfg, capsys, "list")
    assert code == 2 and "no registry database" in err
