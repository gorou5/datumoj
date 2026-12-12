"""CHRYSANTHEMUM-109: documents only an older parser version produced stayed current after the reparse.

The new version published its own documents and recorded the snapshot published, so an old document whose keyword
indexing had never succeeded stayed current without keywords, and nothing would look at it again.
Offline, synthetic data only.
"""

import sqlite3
from datetime import timedelta

import pytest

from datumoj.rikolto.core.contracts import ParseError
from datumoj.rikolto.core.manifest import SqliteManifest
from datumoj.rikolto.core.models import PublishState
from datumoj.rikolto.index.fts import SqliteKeywordIndex
from datumoj.rikolto.pipeline import PipelineDeps, parse_pending
from datumoj.rikolto.store.chunks import SqliteChunkStore
from datumoj.rikolto.testing.fakes import (
    FakeCatalogStore,
    FakeChangeLog,
    FakeChunkStore,
    FakeManifest,
    FakeObservationStore,
    FakeParser,
    FakeRawStore,
    FakeRegistry,
)
from datumoj.rikolto.testing.samples import T0, make_chunk, make_document, make_snapshot, make_spec, sha

A, B, C = "jp-test:a", "jp-test:b", "jp-test:c"
URL = "https://example.go.jp/list.txt"


class OldParser(FakeParser):
    """One document per word of the text, keyed by the word."""

    version = "1"
    rename: dict = {}  # noqa: RUF012 -- word -> new word, or None to drop it; set per test.
    broken = False

    def parse(self, snapshot, data, meta=None):
        if type(self).broken:
            raise ParseError("synthetic failure")
        documents, chunks = [], []
        for word in data.decode().split():
            word = type(self).rename.get(word, word)
            if word is None:
                continue
            doc = make_document(f"jp-test:{word}", snapshot.sha256)
            documents.append(doc)
            chunks.append(make_chunk(doc.doc_key, snapshot.sha256, "section=1", f"keyword-{word} v{self.version}"))
        return super().parse(snapshot, data, meta).model_copy(update={"documents": documents, "chunks": chunks})


class NewParser(OldParser):
    version = "2"


class Crash(BaseException):
    """Ends the run the way a killed process would: no failure handling."""


@pytest.fixture
def deps(tmp_path):
    NewParser.rename, NewParser.broken = {"a": None}, False
    value = PipelineDeps(
        manifest=SqliteManifest(tmp_path / "manifest.db"), chunks=SqliteChunkStore(tmp_path / "chunks.db"),
        keyword=SqliteKeywordIndex(tmp_path / "keyword.db"), raw=FakeRawStore(),
        registry=FakeRegistry([make_spec()]), catalog=FakeCatalogStore(), observations=FakeObservationStore(),
        change_log=FakeChangeLog(), parsers={("fake", "text/plain"): OldParser},
    )
    yield value
    for store in (value.manifest, value.chunks, value.keyword):
        store.close()


def add(deps, sid, text, *, url=URL, seconds=0):
    data = text.encode()
    deps.raw.put(data)
    snap = make_snapshot(snapshot_id=sid, data=data, url=url, fetched_at=T0 + timedelta(seconds=seconds))
    deps.manifest.record_snapshot(snap)
    return snap


def upgrade(deps):
    deps.parsers = {("fake", "text/plain"): NewParser}


def fail(*args, **kwargs):
    raise OSError("synthetic failure")


def current(deps, key):
    doc = deps.chunks.get_document(key)
    return None if doc is None else doc.snapshot_sha256


def indexed(deps, key):
    return any(hit.doc_key == key for hit in deps.keyword.search("keyword", k=100).items)


def test_document_only_the_stuck_old_version_produced_is_retired(deps, monkeypatch):
    add(deps, "stuck", "a b")
    with monkeypatch.context() as patch:
        patch.setattr(deps.keyword, "add", fail)
        parse_pending(deps)
    assert deps.manifest.publish_state("stuck") is PublishState.staged
    assert current(deps, A) and not indexed(deps, A)
    upgrade(deps)

    summary = parse_pending(deps)

    assert not summary.failed
    assert deps.manifest.publish_state("stuck") is PublishState.published
    assert current(deps, A) is None and not indexed(deps, A)
    assert current(deps, B) and indexed(deps, B)


def test_published_document_the_new_version_drops_is_retired(deps):
    snap = add(deps, "s", "a b")
    parse_pending(deps)
    upgrade(deps)

    parse_pending(deps)

    assert deps.manifest.publish_state("s") is PublishState.published
    assert current(deps, A) is None and not indexed(deps, A)
    assert current(deps, B) == snap.sha256 and indexed(deps, B)
    assert deps.chunks.get_document(A, snap.sha256) is not None  # the version itself stays readable


def test_new_version_without_any_document_retires_all_and_survives_a_failed_cleanup(deps, monkeypatch):
    add(deps, "s", "a")
    parse_pending(deps)
    upgrade(deps)
    with monkeypatch.context() as patch:
        patch.setattr(deps.keyword, "delete", fail)
        summary = parse_pending(deps)
    assert "s" in summary.failed
    assert deps.manifest.publish_state("s") is PublishState.staged
    assert current(deps, A) and indexed(deps, A)

    parse_pending(deps)

    assert deps.manifest.publish_state("s") is PublishState.published
    assert current(deps, A) is None and not indexed(deps, A)


@pytest.mark.parametrize("error", [OSError, Crash])
def test_cleanup_stopped_halfway_is_finished_by_the_next_run(deps, monkeypatch, error):
    NewParser.rename = {"a": None, "c": None}
    add(deps, "s", "a b c")
    parse_pending(deps)
    upgrade(deps)
    delete = deps.keyword.delete

    def stop_on_c(key):
        if key == C:
            raise error("synthetic")
        delete(key)

    with monkeypatch.context() as patch:
        patch.setattr(deps.keyword, "delete", stop_on_c)
        if error is Crash:
            with pytest.raises(Crash):
                parse_pending(deps)
        else:
            parse_pending(deps)
    assert deps.manifest.publish_state("s") is PublishState.staged
    assert current(deps, A) is None and current(deps, C)

    parse_pending(deps)

    assert deps.manifest.publish_state("s") is PublishState.published
    assert current(deps, C) is None and not indexed(deps, C)
    assert indexed(deps, B)


def test_crash_right_after_the_new_parse_record_still_retires(deps, monkeypatch):
    add(deps, "s", "a b")
    parse_pending(deps)
    upgrade(deps)
    record = deps.manifest.record_parse

    def record_then_crash(value):
        record(value)
        raise Crash

    with monkeypatch.context() as patch, pytest.raises(Crash):
        patch.setattr(deps.manifest, "record_parse", record_then_crash)
        parse_pending(deps)
    assert deps.manifest.publish_state("s") is PublishState.staged

    parse_pending(deps)

    assert deps.manifest.publish_state("s") is PublishState.published
    assert current(deps, A) is None and not indexed(deps, A)


@pytest.mark.parametrize("step", ["parse", "publish", "index"])
def test_old_documents_stay_readable_when_the_new_version_fails(deps, monkeypatch, step):
    NewParser.rename = {"a": "c"}
    snap = add(deps, "s", "a")
    parse_pending(deps)
    upgrade(deps)
    with monkeypatch.context() as patch:
        if step == "parse":
            NewParser.broken = True
        elif step == "publish":
            patch.setattr(deps.chunks, "publish_current", fail)
        else:
            patch.setattr(deps.keyword, "add", fail)
        for _ in range(2):  # the second round goes through recovery: it must not retire before publishing either
            parse_pending(deps)
            assert current(deps, A) == snap.sha256 and indexed(deps, A)
            assert deps.manifest.publish_state("s") is not PublishState.published
    NewParser.broken = False

    parse_pending(deps)

    assert deps.manifest.publish_state("s") is PublishState.published
    assert current(deps, A) is None and not indexed(deps, A)
    assert indexed(deps, C)


def test_same_name_from_another_snapshot_is_left_alone(deps):
    class DropsBesideB(NewParser):
        def parse(self, snapshot, data, meta=None):
            type(self).rename = {"a": None} if b"b" in data else {}
            return super().parse(snapshot, data, meta)

    add(deps, "first", "a b")
    newer = add(deps, "second", "a", seconds=1)
    parse_pending(deps)
    deps.parsers = {("fake", "text/plain"): DropsBesideB}
    assert current(deps, A) == newer.sha256

    parse_pending(deps)

    # "first" no longer produces A, but A is served by "second".
    assert deps.manifest.publish_state("first") is PublishState.published
    assert current(deps, A) == newer.sha256 and indexed(deps, A)


def test_another_snapshot_publishing_between_check_and_retire_wins(deps, monkeypatch):
    add(deps, "s", "a b")
    parse_pending(deps)
    upgrade(deps)
    other = sha(b"another snapshot")
    retract = deps.chunks.retract_current

    def publish_first(key, digest, before_commit):
        chunk = make_chunk(A, other, "section=1", "keyword-other")
        deps.chunks.put_document(make_document(A, other), [chunk])
        deps.keyword.delete(A)
        deps.keyword.add([chunk])
        return retract(key, digest, before_commit)

    monkeypatch.setattr(deps.chunks, "retract_current", publish_first)

    parse_pending(deps)

    assert current(deps, A) == other
    assert indexed(deps, A)
    assert deps.chunks.chunks_for(A)[0].text == "keyword-other"
    assert deps.manifest.publish_state("s") is PublishState.published


def test_identical_bytes_at_another_url_keep_their_documents(deps):
    class PerUrl(OldParser):
        def parse(self, snapshot, data, meta=None):
            name = snapshot.resource_url.rsplit("/", 1)[-1].removesuffix(".txt")
            return super().parse(snapshot, f"{data.decode()}{name}".encode(), meta)

    class NewPerUrl(PerUrl):
        version = "2"

    deps.parsers = {("fake", "text/plain"): PerUrl}
    add(deps, "one", "x-", url="https://example.go.jp/one.txt")
    add(deps, "two", "x-", url="https://example.go.jp/two.txt", seconds=1)
    parse_pending(deps)
    deps.parsers = {("fake", "text/plain"): NewPerUrl}

    parse_pending(deps)

    for key in ("jp-test:x-one", "jp-test:x-two"):
        assert current(deps, key) and indexed(deps, key)


def test_parse_budget_changed_along_with_the_version_still_retires(deps):
    add(deps, "s", "a b")
    parse_pending(deps)
    deps.registry = FakeRegistry([make_spec(scope={"parse_budget": {"max_output_chunks": 50}})])
    upgrade(deps)

    parse_pending(deps)

    assert current(deps, A) is None and current(deps, B)


@pytest.fixture(params=["fake", "sqlite"])
def stores(request, tmp_path):
    if request.param == "fake":
        yield FakeChunkStore(), FakeManifest()
        return
    chunks, manifest = SqliteChunkStore(tmp_path / "chunks.db"), SqliteManifest(tmp_path / "manifest.db")
    yield chunks, manifest
    chunks.close()
    manifest.close()


def test_retract_current_compares_before_it_retracts(stores):
    chunks, _ = stores
    one, two = sha(b"one"), sha(b"two")
    chunks.put_document(make_document(A, one), [make_chunk(A, one, "section=1", "text")])
    called = []

    assert chunks.retract_current(A, two, lambda: called.append(1)) is False
    assert chunks.retract_current(B, one, lambda: called.append(1)) is False
    assert not called and chunks.get_document(A).snapshot_sha256 == one

    with pytest.raises(OSError, match="synthetic"):
        chunks.retract_current(A, one, fail)
    assert chunks.get_document(A).snapshot_sha256 == one

    assert chunks.retract_current(A, one, lambda: called.append(1)) is True
    assert called == [1] and chunks.get_document(A) is None
    assert chunks.get_document(A, one) is not None


def test_no_publication_can_slip_in_while_retracting(tmp_path):
    first = SqliteChunkStore(tmp_path / "chunks.db")
    second = SqliteChunkStore(tmp_path / "chunks.db", timeout=0.05)
    one, two = sha(b"one"), sha(b"two")
    first.put_document(make_document(A, one), [make_chunk(A, one, "section=1", "text")])

    def publish_elsewhere():
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            second.put_document(make_document(A, two), [make_chunk(A, two, "section=1", "other")])

    assert first.retract_current(A, one, publish_elsewhere)
    first.close()
    second.close()


def test_parse_records_lists_every_version_of_one_content(stores):
    from datumoj.rikolto.core.contracts import ParseRecord, ParseStatus

    _, manifest = stores
    digest = sha(b"content")
    records = [ParseRecord(sha256=digest, parser="p", version=v, status=ParseStatus.ok, doc_keys=[f"jp-test:{v}"],
                           context_fingerprint=sha(b"context")) for v in ("1", "2")]
    for record in [*records, records[0].model_copy(update={"sha256": sha(b"else")})]:
        manifest.record_parse(record)

    assert sorted(manifest.parse_records(digest), key=lambda r: r.version) == records
    assert manifest.parse_records(sha(b"unknown")) == []
