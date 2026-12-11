"""CHRYSANTHEMUM-106: 104 retired the yearly Comtrade projections before the merged projection was published.

Offline, whole chain on the synthetic samples: the first crawl is parsed into the old per-year tables, the second
one by the real parser, with one step of the merged publication (or of the cleanup) failing once.
"""

from datetime import timedelta

import httpx
import pytest

from datumoj.rikolto import wiring
from datumoj.rikolto.core.http import PoliteHttpFetcher
from datumoj.rikolto.core.runner import CrawlDeps
from datumoj.rikolto.parsers.un_comtrade import UnComtradeParser
from datumoj.rikolto.testing.fakes import FakeRegistry
from datumoj.rikolto.testing.samples import T0
from tests.crawlers.test_un_comtrade import KEY_ENV
from tests.regressions.test_audit_chrysanthemum_103 import ONE_PAIR, responses
from tests.regressions.test_audit_chrysanthemum_104 import yearly_keys

OLD = [f"{ONE_PAIR.id}:{key}" for key in ("total_156_842_2022", "total_842_156_2022")]
MERGED = [f"{ONE_PAIR.id}:{key}" for key in ("total_156_842", "total_842_156")]


@pytest.fixture
def chain(tmp_path, monkeypatch):
    monkeypatch.setenv(KEY_ENV, "offline-test-key")
    monkeypatch.setenv("DATUMOJ_RAW_BACKEND", "local")
    monkeypatch.setenv("DATUMOJ_VECTORS", "off")
    deps = wiring.build(tmp_path / "data", {"registry": FakeRegistry([ONE_PAIR])})

    def crawl(week, released):
        now = T0 + timedelta(days=7 * week)
        pages = responses(released=released)

        def handler(request):
            if request.url.path == "/robots.txt":
                return httpx.Response(404)
            return httpx.Response(200, headers={"content-type": "application/json"},
                                  stream=httpx.ByteStream(pages[str(request.url)]))

        with PoliteHttpFetcher.from_spec(ONE_PAIR, transport=httpx.MockTransport(handler), now=lambda: now,
                                         clock=lambda: 0.0, sleep=lambda _: None) as fetcher:
            report = deps.run_crawl(ONE_PAIR, deps.crawler_classes[ONE_PAIR.kind](), CrawlDeps(
                raw=deps.raw, manifest=deps.manifest, fetcher=fetcher, now=lambda: now,
                clock=lambda: 0.0, sleep=lambda _: None))
        assert not report.failures and report.stop_reason is None, report

    def parse():
        return deps.parse_pending(deps.pipeline_deps, ONE_PAIR.id)

    with monkeypatch.context() as patch:
        patch.setattr(UnComtradeParser, "parse", yearly_keys(UnComtradeParser.parse))
        crawl(0, (2022,))
        assert not parse().failed
    assert entries(deps) == {key: (True, True, True) for key in OLD}
    crawl(1, (2022, 2023))
    yield deps, parse
    for name in ("manifest", "chunks", "keyword", "catalog", "change_log"):
        getattr(deps, name).close()


def entries(deps):
    """{dataset_key: (catalog entry, current document, keywords)} for every key that has any of them."""
    keyword = {hit.doc_key for hit in deps.keyword.search("Comtrade", k=100).items}
    out = {key: (deps.catalog.get_dataset(key) is not None, deps.chunks.get_document(key) is not None,
                 key in keyword) for key in [*OLD, *MERGED]}
    return {key: state for key, state in out.items() if any(state)}


def fail_for(patch, store, name, keys, doc_keys_of):
    real = getattr(store, name)

    def broken(*args, **kwargs):
        if set(doc_keys_of(args, kwargs)) & set(keys):
            raise OSError("synthetic failure")
        return real(*args, **kwargs)

    patch.setattr(store, name, broken)


@pytest.mark.parametrize("store, name, doc_keys_of", [
    ("chunks", "put_document", lambda a, k: [a[0].doc_key] if k.get("publish") is False else []),
    ("chunks", "publish_current", lambda a, k: [a[0]]),
    ("keyword", "add", lambda a, k: [c.doc_key for c in a[0]]),
], ids=["stage", "publish", "index"])
def test_yearly_projection_survives_until_the_merged_one_is_published(chain, monkeypatch, store, name, doc_keys_of):
    deps, parse = chain
    with monkeypatch.context() as patch:
        fail_for(patch, getattr(deps, store), name, MERGED, doc_keys_of)
        assert parse().failed
    left = entries(deps)
    assert {key: left.get(key) for key in OLD} == {key: (True, True, True) for key in OLD}

    assert not parse().failed
    assert entries(deps) == {key: (True, True, True) for key in MERGED}


@pytest.mark.parametrize("store, name", [("keyword", "delete"), ("chunks", "unpublish"), ("catalog", "delete_dataset")])
def test_a_cleanup_that_fails_halfway_is_finished_by_the_next_run(chain, monkeypatch, store, name):
    deps, parse = chain
    with monkeypatch.context() as patch:
        fail_for(patch, getattr(deps, store), name, OLD, lambda a, k: [a[0]])
        assert parse().failed
    assert set(entries(deps)) & set(OLD)  # something is left over

    assert not parse().failed
    assert entries(deps) == {key: (True, True, True) for key in MERGED}
