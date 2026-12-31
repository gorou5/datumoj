"""#130: a stale holder's in-flight DELETE must not break a successor's generation."""

from contextlib import closing
from datetime import timedelta

import pytest

from datumoj.rikolto.core.contracts import ContractError, PreconditionFailed
from datumoj.rikolto.core.lease import LeaseError, LeaseManager
from datumoj.rikolto.core.manifest import SqliteManifest
from datumoj.rikolto.core.state import StateManager
from datumoj.rikolto.testing.fakes import FakeStateObjectStore
from datumoj.rikolto.testing.samples import T0, make_snapshot, make_spec

# One delete attempt with connect=10s (TCP, TLS, request body) and read=60s.
REQUEST = timedelta(seconds=90)


class BulkStore(FakeStateObjectStore):
    def delete_objects(self, keys):
        for key in keys:
            super().delete_if_match(key, self.get(key)[1])
        return set(keys)


def publish(store, root, bodies):
    """Publish a generation whose manifest references ``bodies``; return raw keys."""
    keys = []
    root.mkdir(parents=True, exist_ok=True)
    with closing(SqliteManifest(root / "manifest.sqlite")) as manifest:
        for index, body in enumerate(bodies):
            snapshot = make_snapshot(data=body, snapshot_id=f"synthetic-{index}")
            manifest.record_snapshot(snapshot)
            raw = root / "raw" / snapshot.sha256[:2] / snapshot.sha256
            raw.parent.mkdir(parents=True, exist_ok=True)
            raw.write_bytes(body)
            keys.append(f"raw/{snapshot.sha256[:2]}/{snapshot.sha256}")
    StateManager(store, root).push()
    return keys


def orphans(store, tmp_path, count):
    """A published generation plus ``count`` uploaded but unreferenced raw objects."""
    publish(store, tmp_path / "old", [])
    bodies = [f"synthetic interrupted upload {index}".encode() for index in range(count)]
    scratch = publish(FakeStateObjectStore(), tmp_path / "scratch", bodies)
    for key, body in zip(scratch, bodies, strict=True):
        store.put(key, body)
    return dict(zip(scratch, bodies, strict=True))


def cleanup(store, root, check):
    return StateManager(store, root).cleanup([make_spec()], now=T0, check=check,
                                             raw_enabled=True, orphan_raw_enabled=True)


def on_delete(store, monkeypatch, before):
    """Run ``before`` while a delete request is in flight, then let it complete."""
    name = "delete_objects" if isinstance(store, BulkStore) else "delete_if_match"
    original = getattr(store, name)

    def delete(*args):
        before()
        return original(*args)

    monkeypatch.setattr(store, name, delete)


@pytest.fixture
def leases():
    clock = [T0]

    def make(store):
        return LeaseManager(store, now=lambda: clock[0]), clock

    return make


@pytest.mark.parametrize("store_type", [BulkStore, FakeStateObjectStore], ids=["bulk", "single"])
@pytest.mark.parametrize("remaining", [timedelta(seconds=30), REQUEST], ids=["30s", "exactly-bound"])
def test_successor_generation_survives_stale_delete(tmp_path, monkeypatch, leases, store_type, remaining):
    store = store_type()
    [(key, body)] = orphans(store, tmp_path, 1).items()
    manager, clock = leases(store)
    old = manager.acquire("local/old")
    clock[0] = old.expires_at - remaining  # Heartbeat stopped; the lease is running out.
    succeeded = []

    def succeed():
        if succeeded:
            return
        clock[0] = max(clock[0], old.expires_at)
        manager.acquire("nas/new", force=True)
        assert publish(store, tmp_path / "new", [body]) == [key]  # Upload skips the existing key.
        succeeded.append(True)

    def in_flight():
        clock[0] += REQUEST
        succeed()

    on_delete(store, monkeypatch, in_flight)
    with manager.maintain(old) as check:
        report = cleanup(store, tmp_path / "old", check)
    succeed()

    assert store.get(key)[0] == body
    assert report["failures"] == 1 and report["orphan_raw_deleted"] == 0
    replica = tmp_path / "replica"  # No local cache: everything comes from the store.
    assert StateManager(store, replica).restore(replica, raw="local")["verified"]
    assert (replica / key).read_bytes() == body


@pytest.mark.parametrize("store_type", [BulkStore, FakeStateObjectStore], ids=["bulk", "single"])
def test_request_sent_with_enough_time_finishes_before_takeover(tmp_path, monkeypatch, leases, store_type):
    store = store_type()
    [(key, body)] = orphans(store, tmp_path, 1).items()
    manager, clock = leases(store)
    old = manager.acquire("local/old")
    clock[0] = old.expires_at - REQUEST - timedelta(seconds=1)

    def in_flight():
        clock[0] += REQUEST
        with pytest.raises(LeaseError, match="占用"):
            manager.acquire("nas/new", force=True)

    on_delete(store, monkeypatch, in_flight)
    with manager.maintain(old) as check:
        report = cleanup(store, tmp_path / "old", check)
    assert report["failures"] == 0 and report["orphan_raw_deleted"] == 1

    clock[0] = old.expires_at
    manager.acquire("nas/new", force=True)
    publish(store, tmp_path / "new", [body])  # The deletion is visible, so it uploads again.
    replica = tmp_path / "replica"
    assert StateManager(store, replica).restore(replica, raw="local")["verified"]
    assert (replica / key).read_bytes() == body


@pytest.mark.parametrize("store_type,count,first", [(BulkStore, 201, 200), (FakeStateObjectStore, 3, 1)],
                         ids=["bulk", "single"])
def test_short_lease_stops_and_leaves_rest_for_next_round(tmp_path, monkeypatch, leases, store_type, count, first):
    store = store_type()
    objects = orphans(store, tmp_path, count)
    manager, clock = leases(store)
    old = manager.acquire("local/old")

    def in_flight():
        clock[0] = old.expires_at - timedelta(seconds=30)

    with monkeypatch.context() as patch:
        on_delete(store, patch, in_flight)
        with manager.maintain(old) as check:
            report = cleanup(store, tmp_path / "old", check)
    assert report["failures"] == 1 and report["timed_out"] is False
    assert report["orphan_raw_deleted"] == first
    assert sum(map(store.exists, objects)) == count - first

    manager.release(old.holder, old.token)
    successor = manager.acquire("actions/next")
    with manager.maintain(successor) as check:
        report = cleanup(store, tmp_path / "old", check)
    assert report["failures"] == 0 and report["orphan_raw_deleted"] == count - first
    assert not any(map(store.exists, objects))


@pytest.mark.parametrize("store_type", [BulkStore, FakeStateObjectStore], ids=["bulk", "single"])
@pytest.mark.parametrize("error", [ContractError, KeyboardInterrupt, SystemExit])
def test_unknown_delete_result_keeps_the_lease_until_expiry(tmp_path, monkeypatch, leases, store_type, error):
    store = store_type()
    [(key, body)] = orphans(store, tmp_path, 1).items()
    manager, clock = leases(store)
    old = manager.acquire("local/old")
    name = "delete_objects" if store_type is BulkStore else "delete_if_match"
    original, pending = getattr(store, name), []

    def time_out(*args):
        pending.append(lambda: original(*args))  # The server has the request and runs it later.
        raise error("synthetic timeout or interrupt")

    with monkeypatch.context() as patch:
        patch.setattr(store, name, time_out)
        with manager.maintain(old) as check:
            if error is ContractError:
                assert cleanup(store, tmp_path / "old", check)["failures"] == 1
            else:  # Ctrl-C and exit are not swallowed by cleanup.
                with pytest.raises(error):
                    cleanup(store, tmp_path / "old", check)
    manager.release(old.holder, old.token)  # What every cloud round does on its way out.

    def succeed():
        manager.acquire("nas/new", force=True)
        publish(store, tmp_path / "new", [body])

    early = True
    try:
        succeed()
    except LeaseError:
        early = False
    pending.pop()()  # The old request lands.
    if not early:
        clock[0] = old.expires_at
        succeed()
    replica = tmp_path / "replica"
    assert StateManager(store, replica).restore(replica, raw="local")["verified"]
    assert (replica / key).read_bytes() == body
    assert not early


@pytest.mark.parametrize("error", [OSError, PreconditionFailed])
def test_delete_with_a_definite_outcome_still_releases(tmp_path, monkeypatch, leases, error):
    store = BulkStore()
    orphans(store, tmp_path, 1)
    manager, _ = leases(store)
    old = manager.acquire("local/old")

    def fail(keys):
        raise error("synthetic")

    monkeypatch.setattr(store, "delete_objects", fail)
    with manager.maintain(old) as check:
        assert cleanup(store, tmp_path / "old", check)["failures"] == 1
    manager.release(old.holder, old.token)
    assert manager.status() == {"held": False}
