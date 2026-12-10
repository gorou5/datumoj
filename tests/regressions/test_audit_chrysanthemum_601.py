"""Retained generations stay restorable after cleanup; synthetic data and clocks only."""

import json
from datetime import timedelta

from datumoj.rikolto.core.state import RETENTION_WINDOW
from datumoj.rikolto.testing.samples import T0
from tests.regressions.test_audit_131 import DAY, cleanup, publish, raw_key, record
from tests.regressions.test_audit_131 import archive as archive  # noqa: PLC0414 -- Offline fixture.

HOUR = timedelta(hours=1)
FEED = "https://www.data.jma.go.jp/replaced-feed.xml"


def test_replaced_snapshot_stays_until_its_generation_expires(archive, monkeypatch):
    old = record(archive, "old-feed", resource_type="feed", url=FEED)
    publish(archive, T0, monkeypatch)  # Marks the hash; one day later the marker is old enough.
    first, _ = publish(archive, T0 + 3 * DAY, monkeypatch)
    new = record(archive, "new-feed", when=T0 + 3 * DAY + HOUR, resource_type="feed", url=FEED)
    second, _ = publish(archive, T0 + 3 * DAY + HOUR, monkeypatch)

    boundary = first.created_at + RETENTION_WINDOW  # Inclusive: the first generation is still retained.
    estimate = archive.manager.retained_raw_estimate(archive.specs, now=boundary)
    assert estimate == {"objects": 1, "bytes": old.size, "unreadable": False}
    report = cleanup(archive, boundary, raw_enabled=True)
    assert report["failures"] == report["raw_deleted"] == report["reclaimable_raw"] == 0
    assert [g.generation for g in archive.manager.list()] == [second.generation, first.generation]
    for mode in ("local", "remote"):
        target = archive.root / f"first-{mode}"
        assert archive.manager.restore(target, first.generation, raw=mode)["verified"]
    assert (archive.root / "first-local" / raw_key(old)).read_bytes() == archive.deps.raw.get(old.sha256)
    print("RETAINED_RAW_ESTIMATE", json.dumps(estimate))

    expired = boundary + timedelta(microseconds=1)
    assert archive.manager.retained_raw_estimate(archive.specs, now=expired)["bytes"] == 0
    report = cleanup(archive, expired, raw_enabled=True)
    assert report["failures"] == 0 and report["raw_deleted"] == report["raw_deleted_by_age"] == 1
    assert not archive.store.exists(raw_key(old)) and archive.store.exists(raw_key(new))
    assert [g.generation for g in archive.manager.list()] == [second.generation]
    assert archive.manager.restore(archive.root / "current", raw="local")["verified"]
