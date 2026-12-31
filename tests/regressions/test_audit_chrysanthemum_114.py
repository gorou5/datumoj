"""114 (#109): a backfill that hits the failure limit in run mode shows up in source_health."""

import importlib.util
from pathlib import Path

import pytest

from datumoj.rikolto import cloud
from tests.test_cloud_embed import invoke_embed
from tests.test_cloud_run import FlakyEmbedder, invoke, released, world  # noqa: F401 -- world is a fixture.

SCRIPT = Path(__file__).resolve().parents[2] / "scripts/source_issues.py"
SPEC = importlib.util.spec_from_file_location("source_issues_114", SCRIPT)
source_issues = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(source_issues)

SOURCES = {f"jp-cloud{index}" for index in range(3)}


def failing_backlog(world):  # noqa: F811
    """Two rounds, so that the next backfill attempt is every chunk's third failure."""
    world.overrides.pop("vectors")
    world.overrides["embedder"] = FlakyEmbedder(100)
    for name in ("round1", "round2"):
        result, _ = invoke(world, name)
        assert result["exit_status"] == 0


def test_backfill_limit_adds_source_health_row_for_source_not_due(world, monkeypatch):  # noqa: F811
    failing_backlog(world)
    result, _ = invoke(world, "round3")
    assert result["due"] == 0 and result["sources"] == []
    assert result["exit_status"] == 1 and result["reason"] == "source_failed"
    assert {row["source_id"]: row["reasons"] for row in result["failed_sources"]} == {
        source_id: {"embedding_failed": 1} for source_id in SOURCES
    }
    rows = {row["source_id"]: row for row in result["source_health"]}
    assert set(rows) == SOURCES and len(result["source_health"]) == 3
    for row in rows.values():
        assert (row["status"], row["phase"], row["categories"]) == ("failed", "embedding", {"embedding_failed": 1})
        body = source_issues.issue_text(row, result["generation"])[1]
        assert 'categories: {"embedding_failed": 1}' in body and "phase: embedding" in body
        assert row["consecutive_failures"] == cloud.VECTOR_FAILURE_LIMIT and row["first_failure_at"] is None

    created = []

    def fake_gh(self, *args, read_json=False):
        if args[:2] == ("issue", "create"):
            created.append(args[args.index("--title") + 1])
        return [] if read_json else True

    monkeypatch.setattr(source_issues.GitHub, "call", fake_gh)
    assert source_issues.sync_issues(result) == 0
    assert sorted(created) == [f"[source-broken] {source_id}" for source_id in sorted(SOURCES)]
    released(world)


@pytest.mark.parametrize("before,phase,categories,after,after_phase", [
    ("ok", None, {}, "degraded", "embedding"),
    ("deadline", "crawl", {}, "degraded", "crawl"),
    ("degraded", "crawl", {"http_error": 1}, "degraded", "crawl"),
    ("failed", "embedding", {"embedding_failed": 2}, "failed", "embedding"),
])
def test_backfill_limit_merges_into_this_rounds_row(world, monkeypatch, before, phase, categories,  # noqa: F811
                                                    after, after_phase):
    failing_backlog(world)
    backfill = cloud._backfill

    def with_round_row(deps, remaining, started, max_minutes, check, result, *args, **kwargs):
        result["source_health"].append({"source_id": "jp-cloud0", "status": before, "phase": phase,
                                        "categories": dict(categories), "consecutive_failures": 0,
                                        "first_failure_at": None})
        return backfill(deps, remaining, started, max_minutes, check, result, *args, **kwargs)

    monkeypatch.setattr(cloud, "_backfill", with_round_row)
    result, _ = invoke(world, "round3")
    [row] = [row for row in result["source_health"] if row["source_id"] == "jp-cloud0"]
    assert (row["status"], row["phase"]) == (after, after_phase)
    assert row["categories"] == {**categories, "embedding_failed": categories.get("embedding_failed", 0) + 1}
    assert row["consecutive_failures"] == 0  # A row from this round keeps its ledger count.
    released(world)


def test_embed_only_failure_leaves_source_health_empty(world):  # noqa: F811
    failing_backlog(world)
    result = invoke_embed(world)
    assert result["exit_status"] == 1 and result["reason"] == "embedding_failed"
    assert result["embedding_failed"] > 0
    assert "failed_sources" not in result and "source_health" not in result  # embed has neither field.
    released(world)
