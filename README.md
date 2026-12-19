# biolog

A registry for biological datasets (genomes, annotations, reads, proteomes, indexes, …) kept
on disk. Every dataset is one directory under a single data root, described by a small
`biolog.yaml` manifest; a SQLite index built from those manifests answers "what do we have,
and where is it?". biolog records data. It doesn't download it and never serves file contents.

Design and as-built notes: [`project/design/registry.md`](project/design/registry.md).

## Install (on the server)

biolog runs where the data is. Install it as a uv tool:

```bash
uv tool install /path/to/biolog          # from a checkout
uv tool install git+<repo-url>           # or straight from git
uv tool upgrade biolog                   # later, to pick up changes
                                         # (from a checkout: uv tool install --reinstall /path/to/biolog)
biolog --version
```

Then write a config and create the data root:

```bash
biolog config init                       # writes ~/.config/biolog/config.yaml (data root ~/biosets)
biolog config init --data-root /data/biosets   # or choose another data root
mkdir -p ~/biosets
biolog config                            # the effective config and where each value came from
```

Keep the database on a local disk (the default is `<data_root>/.biolog/registry.db`): SQLite
locking over NFS/SMB is unreliable.

## Use

```bash
biolog ~/Downloads/GCF_000001405.40 --organism "Homo sapiens" --taxid 9606   # ingest (moves it)
biolog add ./reads --copy -a SRR1234567 -t reads --dry-run                    # preview a copy
biolog list                              # active datasets
biolog search musculus
biolog show GCF_000001405.40
biolog path GCF_000001405.40 -f fasta    # file paths for pipelines, one per line
biolog verify                            # check everything against the disk (reports only)
biolog retire SRR1234567 --reason "superseded"
biolog rebuild                           # regenerate the index from the manifests
```

`biolog <path>` is short for `biolog add <path>`. Run `biolog <command> --help` for every option.
Ingest guesses the primary accession, source and data type from the folder and file names, adds
other accessions it finds (e.g. the `GCF_` twin of a `GCA_` assembly) as secondary ones, and leaves
macOS metadata (`._*`, `.DS_Store`, `__MACOSX/`) out of the dataset. For an NCBI `datasets` download
it also reads organism, taxid and assembly name from the download's `assembly_data_report.jsonl`,
so `biolog <folder> -y` usually needs no other flags.
Long ingests and full verifies show a progress line (bytes, %, speed, current file) when run in a
terminal; piped or scripted output stays clean.

### Undo an ingest

There's no unregister command yet. To take a dataset back out (its files are kept):

```bash
mkdir -p ~/incoming                                   # make sure the target exists first, or mv renames
mv ~/biosets/<source>/<type>/<slug> ~/incoming/
mv ~/incoming/<slug>/biolog.yaml ~/incoming/<slug>.old-biolog.yaml   # keep the old manifest aside
biolog rebuild                                        # the index forgets it
```

For a dataset that's simply superseded, use `biolog retire` instead: it stays registered (so recorded
paths keep working) but is flagged and hidden from `list`.

## HTTP API (read-only)

```bash
biolog serve                             # 0.0.0.0:8765 by default (api.host / api.port in the config)
curl http://server:8765/datasets?q=grch38
curl http://server:8765/datasets/GCF_000001405.40/path?format=fasta
curl http://server:8765/datasets/SRR1234567/verify?quick=true
```

Interactive docs are at `/docs`. The API returns metadata and **server** paths only: it never
serves file contents and never writes. There's no authentication, so keep it on the LAN.

### Run it as a service

`deploy/biolog.service` is a systemd **user** unit, so it runs as the user who owns the data root
and needs no root except to enable lingering:

```bash
mkdir -p ~/.config/systemd/user
cp deploy/biolog.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now biolog
sudo loginctl enable-linger "$USER"      # keep it running after you log out
systemctl --user status biolog
journalctl --user -u biolog -f           # logs
```

After `uv tool upgrade biolog`, run `systemctl --user restart biolog`.

If the server runs a firewall (ufw), open the port to your LAN only, for example
`sudo ufw allow from 10.0.0.0/24 to any port 8765 proto tcp`. The API has no authentication, so
don't open it to every interface.

## Develop

```bash
uv sync
uv run biolog --help                     # or: uv run python -m biolog --help
uv run pytest --ignore tests/test_devenv.py
```

`main.py` is the project scaffold's router (`doctor | add-lib | container | setup`), not the
biolog CLI.
