"""CHRYSANTHEMUM-110: two faults of the retirement added by 109.

It did not check who wrote the current version, so identical bytes at another address lost their document; and a
retired document could not come back from the same snapshot, because the publication watermark stayed.
Offline, synthetic data only.
"""

import pytest

from datumoj.rikolto import db_usage
from datumoj.rikolto.core.models import PublishState, SnapshotOrder, parse_context_fingerprint
from datumoj.rikolto.parsers.un_comtrade import SURVEY
from datumoj.rikolto.pipeline import parse_pending
from datumoj.rikolto.store.chunks import SqliteChunkStore
from datumoj.rikolto.testing.samples import T0, make_chunk, make_document, make_snapshot, sha
from tests.regressions import test_audit_chrysanthemum_109 as base
from tests.regressions.test_audit_chrysanthemum_109 import (
    A,
    B,
    Crash,
    NewParser,
    OldParser,
    add,
    current,
    indexed,
    upgrade,
)

deps, stores = base.deps, base.stores  # the 109 fixtures

ONE, TWO = "https://example.go.jp/one.txt", "https://example.go.jp/two.txt"


class ThirdParser(OldParser):
    version = "3"


def use(deps, parser):
    deps.parsers = {("fake", "text/plain"): parser}


def run(deps):
    summary = parse_pending(deps)
    assert not summary.failed
    return summary


def retired(deps):
    """One snapshot "a b": version 1 publishes both, version 2 drops A."""
    snap = add(deps, "s", "a b")
    run(deps)
    upgrade(deps)
    run(deps)
    assert current(deps, A) is None and not indexed(deps, A)
    return snap


def assert_served(deps, snap):
    assert current(deps, A) == snap.sha256 and indexed(deps, A)
    assert current(deps, B) == snap.sha256 and indexed(deps, B)
    assert deps.manifest.publish_state(snap.snapshot_id) is PublishState.published


# ---------- who wrote the current version ----------


class DropsAtOne(NewParser):
    def parse(self, snapshot, data, meta=None):
        type(self).rename = {"a": None} if snapshot.resource_url == ONE else {}
        return super().parse(snapshot, data, meta)


def test_the_document_another_url_wrote_last_is_left_alone(deps):
    add(deps, "one", "a", url=ONE)
    two = add(deps, "two", "a", url=TWO, seconds=1)
    run(deps)
    use(deps, DropsAtOne)

    run(deps)

    assert current(deps, A) == two.sha256 and indexed(deps, A)
    assert deps.manifest.publish_state("one") is PublishState.published


def test_writer_is_checked_again_inside_the_retraction(deps, monkeypatch):
    one = add(deps, "one", "a", url=ONE)
    two = add(deps, "two", "a", url=TWO, seconds=1)
    run(deps)
    records = {r.context_fingerprint: r for r in deps.manifest.parse_records(two.sha256)}
    deps.manifest.record_parse(records[parse_context_fingerprint(one, {})])  # "one" is the last writer for now
    use(deps, DropsAtOne)
    retract = deps.chunks.retract_current

    def two_writes_first(key, digest, before_commit):
        deps.manifest.record_parse(records[parse_context_fingerprint(two, {})])
        return retract(key, digest, before_commit)

    monkeypatch.setattr(deps.chunks, "retract_current", two_writes_first)

    run(deps)

    assert current(deps, A) == two.sha256 and indexed(deps, A)


# ---------- coming back from the same snapshot ----------


def test_a_later_version_brings_the_retired_document_back(deps):
    snap = retired(deps)
    use(deps, ThirdParser)

    run(deps)

    assert_served(deps, snap)


def test_switching_versions_back_and_forth_follows_the_running_one(deps):
    snap = retired(deps)
    for _ in range(2):
        use(deps, OldParser)  # reuses the record of version 1
        run(deps)
        assert_served(deps, snap)

        use(deps, NewParser)  # reuses the record of version 2
        run(deps)
        assert current(deps, A) is None and not indexed(deps, A)
        assert current(deps, B) == snap.sha256 and indexed(deps, B)
        assert deps.manifest.publish_state("s") is PublishState.published


@pytest.mark.parametrize("parser", [OldParser, ThirdParser], ids=["rollback", "upgrade"])
@pytest.mark.parametrize("error", [OSError, Crash])
def test_an_interrupted_restore_is_finished_by_the_next_run(deps, monkeypatch, parser, error):
    snap = retired(deps)
    use(deps, parser)

    def stop(*args):
        raise error("synthetic")

    with monkeypatch.context() as patch:
        patch.setattr(deps.keyword, "add", stop)
        if error is Crash:
            with pytest.raises(Crash):
                parse_pending(deps)
        else:
            parse_pending(deps)
    assert deps.manifest.publish_state("s") is PublishState.staged

    run(deps)

    assert_served(deps, snap)


class OldSnapshotOnly(NewParser):
    """Version 2 drops A from the content "a b" alone."""

    def parse(self, snapshot, data, meta=None):
        type(self).rename = {"a": None} if data == b"a b" else {}
        return super().parse(snapshot, data, meta)


def test_a_restore_never_covers_a_newer_snapshot(deps):
    add(deps, "old", "a b")
    run(deps)
    use(deps, OldSnapshotOnly)
    run(deps)
    newer = add(deps, "new", "a c", seconds=1)
    run(deps)
    assert current(deps, A) == newer.sha256

    for parser in (ThirdParser, OldParser):  # a new parse, then a reused record
        use(deps, parser)
        run(deps)
        run(deps)

        assert current(deps, A) == newer.sha256 and indexed(deps, A)


def test_a_document_retired_from_the_newer_snapshot_does_not_return_as_the_old_one(deps):
    class DropsFromNew(ThirdParser):
        def parse(self, snapshot, data, meta=None):
            type(self).rename = {"a": None} if data == b"a c" else {}
            return super().parse(snapshot, data, meta)

    add(deps, "old", "a b")
    run(deps)
    use(deps, OldSnapshotOnly)
    run(deps)
    add(deps, "new", "a c", seconds=1)
    run(deps)
    use(deps, DropsFromNew)

    run(deps)
    run(deps)

    assert current(deps, A) is None and not indexed(deps, A)


def test_another_url_with_the_same_bytes_does_not_bring_it_back(deps):
    class OnlyOneHasIt(ThirdParser):
        def parse(self, snapshot, data, meta=None):
            type(self).rename = {"a": None} if snapshot.resource_url == TWO else {}
            return super().parse(snapshot, data, meta)

    add(deps, "one", "a", url=ONE)
    add(deps, "two", "a", url=TWO, seconds=1)
    run(deps)
    upgrade(deps)  # both drop A; "two" wrote it last, so it is the one that retires it
    run(deps)
    assert current(deps, A) is None
    use(deps, OnlyOneHasIt)

    run(deps)

    assert current(deps, A) is None and not indexed(deps, A)


# ---------- the yearly Comtrade tables of 104 and 106 stay retired ----------

YEARLY, MERGED = "jp-test:total_1_2_2020", "jp-test:total_1_2"


class Yearly(OldParser):
    """The word names the content; the version decides which tables it yields."""

    def parse(self, snapshot, data, meta=None):
        type(self).rename = {"data": "total_1_2_2020"}
        return super().parse(snapshot, data, meta)


class Neither(NewParser):
    def parse(self, snapshot, data, meta=None):
        type(self).rename = {"data": None}
        return super().parse(snapshot, data, meta)


class Merged(ThirdParser):
    def parse(self, snapshot, data, meta=None):
        type(self).rename = {"data": "total_1_2"}
        result = super().parse(snapshot, data, meta)
        chunks = [c.model_copy(update={"title_path": [SURVEY]}) for c in result.chunks]
        return result.model_copy(update={"chunks": chunks})


@pytest.mark.parametrize("retired_first_by_109", [False, True], ids=["104-alone", "109-then-104"])
def test_retired_yearly_tables_are_not_restored(deps, retired_first_by_109):
    deps.observations.retire_tables = lambda source_id, table, pattern: {table: [YEARLY]}
    use(deps, Yearly)
    add(deps, "s", "data")
    run(deps)
    assert current(deps, YEARLY)
    if retired_first_by_109:
        use(deps, Neither)
        run(deps)
    use(deps, Merged)
    run(deps)
    assert current(deps, YEARLY) is None and current(deps, MERGED)
    use(deps, Yearly)

    run(deps)
    run(deps)

    assert current(deps, YEARLY) is None and not indexed(deps, YEARLY)


# ---------- store contract ----------


def test_only_a_noted_retraction_can_be_restored(stores):
    chunks, manifest = stores
    one, two, context, other = sha(b"one"), sha(b"two"), sha(b"context"), sha(b"other")
    for seconds, digest in enumerate((one, two)):
        chunks.put_document(make_document(A, digest), [make_chunk(A, digest, "section=1", "text")], publish=False)
        manifest.record_snapshot(make_snapshot(snapshot_id=str(seconds), data=str(seconds).encode()))
    assert chunks.publish_current(A, one, manifest.snapshot_order("0"))
    chunks.note_retraction(B, one, context)  # never published: nothing to remember
    assert not chunks.retracted(B, one, context)

    chunks.note_retraction(A, one, context)
    assert chunks.retracted(A, one, context)
    assert not chunks.restore_retracted(A, one, context)  # still current
    assert chunks.retract_current(A, one, lambda: None)
    assert not chunks.restore_retracted(A, two, context)
    assert not chunks.restore_retracted(A, one, other)
    assert chunks.restore_retracted(A, one, context)
    assert chunks.get_document(A).snapshot_sha256 == one

    chunks.retract_current(A, one, lambda: None)
    chunks.forget_retraction(A)
    assert not chunks.restore_retracted(A, one, context)

    chunks.note_retraction(A, one, context)
    assert chunks.publish_current(A, two, manifest.snapshot_order("1"))  # the watermark moves on
    assert not chunks.retracted(A, one, context)
    chunks.retract_current(A, two, lambda: None)
    assert not chunks.restore_retracted(A, one, context)


def test_the_note_keeps_the_store_measurable(tmp_path):
    chunks = SqliteChunkStore(tmp_path / "chunks.sqlite")
    digest = sha(b"one")
    chunks.put_document(make_document(A, digest), [make_chunk(A, digest, "section=1", "text")], publish=False)
    chunks.publish_current(A, digest, SnapshotOrder(fetched_at=T0, seq=1))
    assert not chunks.retracted(A, digest, digest)  # a store that never retracted has no column yet
    chunks.note_retraction(A, digest, digest)
    chunks.close()

    assert db_usage.sqlite_usage(tmp_path / "chunks.sqlite")["tables"]["published_orders"]["rows"] == 1
