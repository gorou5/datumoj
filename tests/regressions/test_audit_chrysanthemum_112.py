"""Cleanup after rollbacks keeps every retained generation restorable (#131); fake storage only."""

from datetime import datetime, timedelta

import pytest

from datumoj.rikolto.core import state as state_module
from datumoj.rikolto.core.nas_receipt import RECEIPT_KEY
from datumoj.rikolto.core.state import RETENTION_WINDOW, StateManager
from datumoj.rikolto.testing.samples import T0
from tests.core.test_nas_receipt import receipt_bytes
from tests.regressions.test_audit_131 import DAY, publish, raw_key, record
from tests.regressions.test_audit_131 import archive as archive  # noqa: PLC0414 -- Offline fixture.

HOUR = timedelta(hours=1)
NOW = T0 + RETENTION_WINDOW + HOUR + HOUR / 2  # Raw expired at T0 + 24h; only the rollbacks' publications survive.


def at(monkeypatch, when):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return when

    monkeypatch.setattr(state_module, "datetime", Clock)


def roll_back(archive, monkeypatch, generation, when):
    """Restore an older generation into a new directory and publish it forward."""
    target = archive.root / f"rollback-{generation}"
    StateManager(archive.store, archive.root / "unused", specs=archive.specs).restore(target, generation)
    at(monkeypatch, when)
    manager = StateManager(archive.store, target, specs=archive.specs)
    return manager, manager.push()


@pytest.fixture
def twice_rolled_back(archive, monkeypatch):
    # Two-day retention in the fixture spec: fetched a day before T0, so expired at T0 + 24h.
    snap = record(archive, "entry", when=T0 - DAY)
    at(monkeypatch, T0)
    unmarked = archive.manager.push()  # A publication that predates marking.
    marked, _ = publish(archive, T0 + HOUR / 2, monkeypatch)
    _, newer = roll_back(archive, monkeypatch, unmarked.generation, T0 + 2 * HOUR)
    manager, current = roll_back(archive, monkeypatch, marked.generation, T0 + 3 * HOUR)
    assert current.generation == 4 and archive.deps.manifest.raw_markers().keys() == {snap.sha256}
    return snap, manager, newer


def assert_restorable(archive, snap, generation):
    fresh = StateManager(archive.store, archive.root / "no-cache", specs=archive.specs)
    assert fresh.cache_dir is None
    target = archive.root / f"fresh-{generation}"
    assert fresh.restore(target, generation, raw="local")["verified"]
    assert (target / raw_key(snap)).read_bytes() == archive.deps.raw.get(snap.sha256)


def test_cleanup_after_two_rollbacks_keeps_the_newer_unmarked_generation_restorable(archive, twice_rolled_back):
    snap, manager, newer = twice_rolled_back
    report = manager.cleanup(archive.specs, now=NOW, check=lambda: None, raw_enabled=True)
    assert report["failures"] == 0 and report["generations_deleted"] == 2
    assert_restorable(archive, snap, newer.generation)
    assert report["reclaimable_raw"] == report["raw_deleted"] == 0
    assert manager.retained_raw_estimate(archive.specs, now=NOW) == {
        "objects": 1, "bytes": snap.size, "unreadable": False}


def test_every_retained_generation_is_read_not_only_the_newest(archive, twice_rolled_back, monkeypatch):
    snap, _, needing = twice_rolled_back
    # A newer publication makes the marked generation 4 non-current, with a manifest of its own.
    record(archive, "later", when=T0, resource_type="feed")
    current, _ = publish(archive, T0 + 4 * HOUR, monkeypatch)
    history = {g.generation: g for g in archive.manager.list()}
    refs = archive.manager.generation_raw_references
    assert current.generation == 5 and needing.generation == 3
    assert snap.sha256 not in refs(history[4], archive.specs) and snap.sha256 in refs(history[3], archive.specs)
    report = archive.manager.cleanup(archive.specs, now=NOW, check=lambda: None, raw_enabled=True)
    assert report["failures"] == 0 and report["generations_deleted"] == 2
    assert_restorable(archive, snap, needing.generation)
    assert report["raw_deleted"] == 0


def test_held_raw_is_released_when_the_unmarked_generation_expires(archive, twice_rolled_back):
    snap, manager, newer = twice_rolled_back
    later = newer.created_at + RETENTION_WINDOW + timedelta(microseconds=1)
    report = manager.cleanup(archive.specs, now=later, check=lambda: None, raw_enabled=True)
    assert report["failures"] == 0 and report["raw_deleted"] == 1
    assert not archive.store.exists(raw_key(snap))


def test_receipt_still_deletes_early_after_two_rollbacks(archive, twice_rolled_back):
    snap, manager, _ = twice_rolled_back
    archive.store.put(RECEIPT_KEY, receipt_bytes([snap.sha256], NOW))
    report = manager.cleanup(archive.specs, now=NOW, check=lambda: None, raw_enabled=True)
    assert report["failures"] == 0 and report["raw_deleted"] == 1
    assert not archive.store.exists(raw_key(snap))


def test_without_rollback_expired_raw_is_still_deleted(archive, monkeypatch):
    snap = record(archive, "entry", when=T0 - DAY)
    publish(archive, T0, monkeypatch)
    publish(archive, T0 + 2 * HOUR, monkeypatch)
    publish(archive, T0 + 3 * HOUR, monkeypatch)
    report = archive.manager.cleanup(archive.specs, now=NOW, check=lambda: None, raw_enabled=True)
    assert report["failures"] == 0 and report["raw_deleted"] == 1
    assert not archive.store.exists(raw_key(snap))
