"""CHRYSANTHEMUM-108: a snapshot left staged by an older parser version stayed staged forever.

Recovery only looked up the current version's parse record, and the parse loop skips snapshots under recovery.
Offline, synthetic data only.
"""

from datetime import timedelta

import pytest

from datumoj.rikolto.core.contracts import ParseError, ParseStatus
from datumoj.rikolto.core.manifest import SqliteManifest
from datumoj.rikolto.core.models import PublishState, parse_context_fingerprint
from datumoj.rikolto.index.fts import SqliteKeywordIndex
from datumoj.rikolto.pipeline import PipelineDeps, parse_pending
from datumoj.rikolto.store.chunks import SqliteChunkStore
from datumoj.rikolto.testing.fakes import (
    FakeCatalogStore,
    FakeChangeLog,
    FakeObservationStore,
    FakeParser,
    FakeRawStore,
    FakeRegistry,
)
from datumoj.rikolto.testing.samples import T0, make_snapshot, make_spec

KEY = "jp-test:version.txt"


class OldParser(FakeParser):
    version = "1"


class NewParser(FakeParser):
    version = "2"
    broken = False

    def parse(self, snapshot, data, meta=None):
        if type(self).broken:
            raise ParseError("synthetic v2 failure")
        result = super().parse(snapshot, data, meta)
        return result.model_copy(update={
            "chunks": [c.model_copy(update={"text": f"rebuilt {c.text}"}) for c in result.chunks],
        })


class Crash(BaseException):
    """Ends the run the way a killed process would: no failure handling, the snapshot stays staged."""


@pytest.fixture
def deps(tmp_path):
    NewParser.broken = False
    value = PipelineDeps(
        manifest=SqliteManifest(tmp_path / "manifest.db"), chunks=SqliteChunkStore(tmp_path / "chunks.db"),
        keyword=SqliteKeywordIndex(tmp_path / "keyword.db"), raw=FakeRawStore(),
        registry=FakeRegistry([make_spec()]), catalog=FakeCatalogStore(), observations=FakeObservationStore(),
        change_log=FakeChangeLog(), parsers={("fake", "text/plain"): OldParser},
    )
    yield value
    for store in (value.manifest, value.chunks, value.keyword):
        store.close()


def add(deps, sid, text, *, seconds=0):
    data = text.encode()
    deps.raw.put(data)
    snap = make_snapshot(snapshot_id=sid, data=data, url="https://example.go.jp/version.txt",
                         fetched_at=T0 + timedelta(seconds=seconds))
    deps.manifest.record_snapshot(snap)
    return snap


def record(deps, snap, parser):
    return deps.manifest.get_parse(snap.sha256, parser.name, parser.version, parse_context_fingerprint(snap, {}))


def upgrade(deps):
    deps.parsers = {("fake", "text/plain"): NewParser}


def fail(*args, **kwargs):
    raise OSError("synthetic failure")


def stage_with_old_version(deps, monkeypatch):
    snap = add(deps, "stuck", "modern")
    with monkeypatch.context() as patch:
        patch.setattr(deps.keyword, "add", fail)
        parse_pending(deps)
    assert deps.manifest.publish_state("stuck") is PublishState.staged
    return snap


def test_staged_by_old_version_is_reparsed_and_published(deps, monkeypatch):
    snap = stage_with_old_version(deps, monkeypatch)
    upgrade(deps)

    summary = parse_pending(deps)

    assert deps.manifest.publish_state("stuck") is PublishState.published
    assert summary.parsed == ["stuck"] and not summary.failed
    assert record(deps, snap, NewParser).status is ParseStatus.ok
    assert [c.text for c in deps.chunks.chunks_for(KEY)] == ["rebuilt modern"]
    assert deps.keyword.search("rebuilt").items


def test_old_published_content_stays_until_the_new_version_succeeds(deps, monkeypatch):
    add(deps, "old", "ancient")
    parse_pending(deps)
    new = add(deps, "new", "modern", seconds=1)

    publish = deps.chunks.publish_current

    def crash(key, sha, order):
        if sha == new.sha256:
            raise Crash
        return publish(key, sha, order)

    with monkeypatch.context() as patch, pytest.raises(Crash):
        patch.setattr(deps.chunks, "publish_current", crash)
        parse_pending(deps)
    assert deps.manifest.publish_state("new") is PublishState.staged
    upgrade(deps)
    NewParser.broken = True

    summary = parse_pending(deps)

    assert "new" in summary.failed
    assert deps.manifest.publish_state("new") is PublishState.failed
    assert [c.text for c in deps.chunks.chunks_for(KEY)] == ["ancient"]
    assert deps.keyword.search("ancient").items

    NewParser.broken = False
    parse_pending(deps)

    assert deps.manifest.publish_state("new") is PublishState.published
    assert deps.chunks.get_document(KEY).snapshot_sha256 == new.sha256
    assert deps.keyword.search("rebuilt").items and not deps.keyword.search("ancient").items


def test_missing_optional_raw_keeps_reporting_the_stuck_snapshot(deps, monkeypatch):
    snap = stage_with_old_version(deps, monkeypatch)
    deps.manifest.mark_raw_optional(snap.sha256, T0)
    monkeypatch.setattr(deps.raw, "exists", lambda sha256: False)
    upgrade(deps)

    summary = parse_pending(deps)

    assert "stuck" in summary.failed
    assert deps.manifest.publish_state("stuck") is PublishState.staged
