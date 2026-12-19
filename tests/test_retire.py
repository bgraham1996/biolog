"""retire (design D5): status flag in manifest and index; files untouched."""

from __future__ import annotations

import pytest

from biolog import manifest
from biolog.query import NotFound
from biolog.rebuild import rebuild
from biolog.retire import retire
from biolog.verify import verify


def test_retire_and_undo(cfg, registry):
    path = registry["reads"].path
    files_before = sorted(p.name for p in path.iterdir())
    result = retire(cfg, "SRR1234567", "superseded by a deeper run")
    assert result.changed and result.entry.dataset.status == "retired"
    ds = manifest.read(path)
    assert ds.status == "retired"
    assert ds.notes.splitlines()[0] == "pilot run, 100% lane"
    assert ds.notes.splitlines()[1].endswith(": superseded by a deeper run")
    assert sorted(p.name for p in path.iterdir()) == files_before
    assert verify(cfg).ok  # manifest and index still agree
    again = retire(cfg, "SRR1234567")
    assert not again.changed and "already retired" in again.warnings[0]
    back = retire(cfg, "SRR1234567", undo=True)
    assert back.entry.dataset.status == "active"
    assert "Un-retired" in manifest.read(path).notes


def test_retire_survives_rebuild(cfg, registry):
    retire(cfg, "SRR1234567")
    rebuild(cfg)
    assert verify(cfg, ["SRR1234567"]).ok
    from biolog import query
    c = query.open_registry(cfg)
    assert query.resolve(c, "SRR1234567").dataset.status == "retired"
    c.close()


def test_retiring_a_parent_warns_about_active_children(cfg, registry):
    result = retire(cfg, "GCF_000001405.40")  # the slug, so not ambiguous
    assert any("GRCh38_star_2.7.11b" in w for w in result.warnings)


def test_retire_unknown(cfg, registry):
    with pytest.raises(NotFound):
        retire(cfg, "nope")
