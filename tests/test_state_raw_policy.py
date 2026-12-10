"""Raw held for retained generations: unreadable manifests, receipts and previews; fake storage only."""

from datetime import timedelta

import pytest

from datumoj.rikolto.capacity import inventory
from datumoj.rikolto.core.models import PublishState
from datumoj.rikolto.core.nas_receipt import RECEIPT_KEY, read_receipt
from datumoj.rikolto.core.state import plan_cleanup
from datumoj.rikolto.testing.samples import T0
from tests.core.test_nas_receipt import receipt_bytes
from tests.regressions.test_audit_131 import DAY, cleanup, publish, raw_key, record
from tests.regressions.test_audit_131 import archive as archive  # noqa: PLC0414 -- Offline fixture.

HOUR = timedelta(hours=1)
NOW = T0 + 3 * DAY + HOUR


def two_generations(archive, monkeypatch, *, failed=False):
    """``old`` is needed by the previous generation only; ``plain`` (expiring type) by no generation."""
    plain = record(archive, "plain")
    old = record(archive, "old", resource_type="entry" if failed else "feed", url="https://www.data.jma.go.jp/f.xml")
    if failed:
        archive.deps.manifest.record_publish_state(old.snapshot_id, PublishState.failed)
    publish(archive, T0, monkeypatch)
    previous, _ = publish(archive, T0 + 3 * DAY, monkeypatch)
    if failed:
        archive.deps.manifest.record_publish_state(old.snapshot_id, PublishState.published)
    else:
        record(archive, "new", when=NOW, resource_type="feed", url=old.resource_url)
    current, _ = publish(archive, NOW, monkeypatch)
    return plain, old, previous, current


@pytest.mark.parametrize("failed", [False, True])
def test_only_what_a_retained_restore_needs_is_held(archive, monkeypatch, failed):
    plain, old, previous, _ = two_generations(archive, monkeypatch, failed=failed)
    before = archive.store.list_objects("")
    assert archive.manager.retained_raw_estimate(archive.specs, now=NOW) == {
        "objects": 1, "bytes": old.size, "unreadable": False}
    assert archive.store.list_objects("") == before  # Estimation writes nothing.
    usage = inventory(before, archive.manager.list(), 3, archive.manager.data_dir / "manifest.sqlite",
                      archive.specs, now=NOW, retained_refs=archive.manager.generation_raw_references)
    report = cleanup(archive, NOW, raw_enabled=True)
    assert report["failures"] == 0 and report["raw_deleted"] == usage["reclaimable"]["raw"]["objects"] == 1
    assert archive.store.exists(raw_key(old)) and not archive.store.exists(raw_key(plain))
    assert archive.manager.restore(archive.root / "previous", previous.generation, raw="local")["verified"]


@pytest.mark.parametrize("damage", ["missing", "corrupt", "no_reader"])
def test_unreadable_retained_manifest_protects_all_unconfirmed_raw(archive, monkeypatch, damage):
    plain, old, previous, current = two_generations(archive, monkeypatch)
    reader = archive.manager.generation_raw_references
    if damage == "no_reader":
        reader = None
    else:
        shared = {copy.key for copy in current.stores}
        block = next(copy for copy in previous.stores
                     if copy.name.startswith("manifest.sqlite.blocks/") and copy.key not in shared)
        if damage == "missing":
            archive.store.delete_if_match(block.key, archive.store.get(block.key)[1])
        else:
            archive.store.put(block.key, bytes(block.size_bytes))

    def plan():
        return plan_cleanup(archive.store.list_objects(""), archive.manager.list(), current.generation,
                            archive.manager.data_dir / "manifest.sqlite", archive.specs, now=NOW,
                            receipt=read_receipt(archive.store, now=NOW)[1], retained_refs=reader)

    result = plan()
    assert result["raw"] == [] and result["held_raw_unreadable"]
    assert {obj.key for obj in result["held_raw"]} == {raw_key(plain), raw_key(old)}
    if reader is not None:
        assert archive.manager.retained_raw_estimate(archive.specs, now=NOW)["unreadable"]
        report = cleanup(archive, NOW, raw_enabled=True)
        assert report["failures"] == report["raw_deleted"] == 0
    # The existing early deletion right of a NAS receipt is unchanged.
    archive.store.put(RECEIPT_KEY, receipt_bytes([plain.sha256], NOW))
    assert [obj.key for obj in plan()["raw"]] == [raw_key(plain)]


def test_receipt_confirmed_raw_is_not_held(archive, monkeypatch):
    plain, old, _, _ = two_generations(archive, monkeypatch)
    archive.store.put(RECEIPT_KEY, receipt_bytes([old.sha256], NOW))
    assert archive.manager.retained_raw_estimate(archive.specs, now=NOW)["objects"] == 0
    assert cleanup(archive, NOW, raw_enabled=True)["raw_deleted"] == 2
    assert not archive.store.exists(raw_key(old)) and not archive.store.exists(raw_key(plain))


def test_expired_generation_holds_nothing_and_is_not_read(archive, monkeypatch):
    two_generations(archive, monkeypatch)

    def forbidden(*_args):
        pytest.fail("an expired generation must not be read")

    plan = plan_cleanup(archive.store.list_objects(""), archive.manager.list(), 3,
                        archive.manager.data_dir / "manifest.sqlite", archive.specs, now=NOW + 2 * DAY,
                        retained_refs=forbidden)
    assert len(plan["raw"]) == 2 and plan["held_raw"] == [] and not plan["held_raw_unreadable"]
