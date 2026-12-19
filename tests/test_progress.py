"""Progress reporting: the core reports every byte it reads; the terminal line renders it."""

from __future__ import annotations

import io

from biolog import ingest
from biolog.hashing import copy_hashing, hash_file
from biolog.progress import NullProgress, TerminalProgress, for_terminal, human_size
from biolog.verify import verify


class Recorder(NullProgress):
    def __init__(self):
        self.phases: list[dict] = []

    def start(self, label, total_bytes, total_files=0):
        self.phases.append({"label": label, "total": total_bytes, "files": [], "bytes": 0,
                            "finished": False})

    def file(self, name):
        self.phases[-1]["files"].append(name)

    def advance(self, n):
        self.phases[-1]["bytes"] += n

    def finish(self):
        if self.phases:
            self.phases[-1]["finished"] = True


def test_hashing_reports_every_byte(tmp_path):
    f = tmp_path / "x"
    f.write_bytes(b"a" * 12345)
    seen = []
    assert hash_file(f, on_bytes=seen.append).size == sum(seen) == 12345
    seen.clear()
    copy_hashing(f, tmp_path / "y", on_bytes=seen.append)
    assert sum(seen) == 12345


def download(tmp_path):
    src = tmp_path / "dl" / "SRR1234567"
    src.mkdir(parents=True)
    (src / "a_1.fastq.gz").write_bytes(b"@" * 1000)
    (src / "a_2.fastq.gz").write_bytes(b"@" * 500)
    return src


def req():
    return ingest.IngestRequest(accessions=["SRR1234567"], source="sra", data_type="reads")


def test_ingest_same_filesystem_reports_hashing(cfg, tmp_path):
    rec = Recorder()
    ingest.execute(cfg, ingest.plan(cfg, download(tmp_path), req()), progress=rec)
    [phase] = rec.phases
    assert phase["label"] == "hashing" and phase["total"] == phase["bytes"] == 1500
    assert phase["files"] == ["a_1.fastq.gz", "a_2.fastq.gz"] and phase["finished"]


def test_ingest_cross_filesystem_reports_copy_and_recheck(cfg, tmp_path, monkeypatch):
    src = download(tmp_path)
    real = ingest._device
    monkeypatch.setattr(ingest, "_device", lambda p: -1 if p == src else real(p))
    rec = Recorder()
    ingest.execute(cfg, ingest.plan(cfg, src, req()), progress=rec)
    assert [p["label"] for p in rec.phases] == ["copying + hashing", "re-checking copy"]
    assert all(p["bytes"] == p["total"] == 1500 and p["finished"] for p in rec.phases)


def test_verify_reports_one_phase_over_everything(cfg, registry):
    rec = Recorder()
    verify(cfg, progress=rec)
    [phase] = rec.phases
    assert phase["label"] == "verifying" and phase["bytes"] == phase["total"] > 0
    assert len(phase["files"]) == 6 and phase["finished"]
    rec = Recorder()
    verify(cfg, quick=True, progress=rec)
    assert rec.phases == []  # quick mode reads nothing


def test_terminal_line_and_clear():
    out = io.StringIO()
    p = TerminalProgress(out, interval=0)
    p.start("hashing", 2048, 2)
    p.file("a.fq.gz")
    p.advance(1024)
    line = p.line()
    assert line.startswith("hashing  1/2 files  1.0 KiB / 2.0 KiB  50%")
    assert line.endswith("a.fq.gz")
    p.finish()
    text = out.getvalue()
    assert "\r" in text and "50%" in text and text.endswith("\r")


def test_terminal_throttles_redraws():
    out = io.StringIO()
    p = TerminalProgress(out, interval=3600)
    p.start("verifying", 100)
    p.file("x")  # file changes always draw
    before = out.getvalue()
    for _ in range(50):
        p.advance(1)
    assert out.getvalue() == before


def test_for_terminal_is_silent_off_a_tty():
    assert type(for_terminal(io.StringIO())) is NullProgress


def test_human_size():
    assert human_size(512) == "512 B" and human_size(1536) == "1.5 KiB"
    assert human_size(5 * 1024**3) == "5.0 GiB"
