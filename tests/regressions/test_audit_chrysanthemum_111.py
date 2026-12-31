"""111 source health names the HTTP status behind http_error, using only a local server."""

import importlib.util
from datetime import timedelta
from pathlib import Path

import pytest

from datumoj.rikolto import wiring
from datumoj.rikolto.core.models import FetchOutcome
from tests.test_cloud_run import invoke, world  # noqa: F401 -- world is a fixture.

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/source_issues.py"
SPEC = importlib.util.spec_from_file_location("source_issues_111", SCRIPT)
source_issues = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(source_issues)


def serve(world, httpserver, *statuses, keep_ok=False):  # noqa: F811
    """Point jp-cloud0 at local URLs answering with the given statuses."""
    urls = world.specs[0].scope["urls"]
    if not keep_ok:
        urls.clear()
    for index, status in enumerate(statuses):
        path = f"/error{index}-{status}.txt"
        httpserver.expect_request(path).respond_with_data("synthetic remote error text", status=status)
        urls.append(httpserver.url_for(path))


def health_of(result):
    return next(row for row in result["source_health"] if row["source_id"] == "jp-cloud0")


def test_403_reaches_source_health_and_issue_text(world, httpserver):  # noqa: F811
    serve(world, httpserver, 403)
    result, _ = invoke(world)
    health = health_of(result)
    assert health["categories"] == {"http_error": 1, "http_403": 1}
    assert health["status"] == "failed" and health["phase"] == "crawl"
    record = next(row for row in result["sources"] if row["source_id"] == "jp-cloud0")
    assert record["failures"] == {"crawl_failed": 1}
    body = source_issues.issue_text(health, result["generation"])[1]
    assert '"http_403": 1' in body
    assert "synthetic remote error text" not in body and "/error0" not in body


@pytest.mark.parametrize("keep_ok,status", [(False, "failed"), (True, "degraded")])
def test_statuses_counted_separately_without_changing_verdict(world, httpserver, keep_ok, status):  # noqa: F811
    if keep_ok:
        # Enough successes that the three errors stay a minority.
        for index in range(3):
            path = f"/ok{index}.txt"
            httpserver.expect_request(path).respond_with_data(f"ok {index}", content_type="text/plain")
            world.specs[0].scope["urls"].append(httpserver.url_for(path))
    serve(world, httpserver, 403, 403, 503, keep_ok=keep_ok)
    result, _ = invoke(world)
    health = health_of(result)
    assert health["categories"] == {"http_error": 3, "http_403": 2, "http_503": 1}
    assert health["status"] == status
    record = next(row for row in result["sources"] if row["source_id"] == "jp-cloud0")
    assert record["failures"] == {"crawl_failed": 3}


def test_previous_round_snapshots_are_not_recounted(world, httpserver):  # noqa: F811
    serve(world, httpserver, 403)
    invoke(world, "first")
    world.clock[0] += timedelta(hours=2)
    serve(world, httpserver, 503)
    result, work = invoke(world, "second")
    # The round closed its manifest; reopen it to prove the old 403 is still there.
    stored = wiring.build(work).manifest.snapshots_for("jp-cloud0")
    assert sorted(snap.http_status for snap in stored) == [403, 503]
    assert health_of(result)["categories"] == {"http_error": 1, "http_503": 1}


@pytest.mark.parametrize("bad_status", [None, 99, 600])
def test_unusable_status_adds_no_category(world, httpserver, monkeypatch, bad_status):  # noqa: F811
    serve(world, httpserver, 403)
    build = wiring.build

    def corrupted(root):
        deps = build(root)
        read = deps.manifest.snapshots_for
        # model_copy skips validation, which otherwise forbids these values.
        monkeypatch.setattr(deps.manifest, "snapshots_for", lambda source_id: [
            snap.model_copy(update={"http_status": bad_status}) if snap.outcome is FetchOutcome.http_error else snap
            for snap in read(source_id)
        ])
        return deps

    monkeypatch.setattr(wiring, "build", corrupted)
    result, _ = invoke(world)
    assert health_of(result)["categories"] == {"http_error": 1}
