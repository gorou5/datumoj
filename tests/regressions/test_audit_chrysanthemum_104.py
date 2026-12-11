"""CHRYSANTHEMUM-104: after 103 merged the Comtrade tables, the old per-year tables stayed next to them.

Offline, whole chain on the synthetic samples: the first crawl is parsed into the old ``total_<r>_<p>_<year>``
tables, the second one by the real parser into ``total_<r>_<p>``.
"""

import json
import re
from datetime import timedelta

import httpx
import pyarrow.parquet as pq

from datumoj.eltiro.profile_store import SQLiteProfileStore
from datumoj.eltiro.profiles import generate_profiles
from datumoj.rikolto import wiring
from datumoj.rikolto.core.contracts import ParseResult
from datumoj.rikolto.core.http import PoliteHttpFetcher
from datumoj.rikolto.core.models import GenerationToken
from datumoj.rikolto.core.runner import CrawlDeps
from datumoj.rikolto.parsers.un_comtrade import SURVEY, UnComtradeParser
from datumoj.rikolto.store.observations import DuckDBObservationStore
from datumoj.rikolto.testing.fakes import FakeRegistry, FakeStateObjectStore
from datumoj.rikolto.testing.samples import T0, make_observation
from tests.crawlers.test_un_comtrade import KEY_ENV
from tests.regressions.test_audit_chrysanthemum_103 import ONE_PAIR, responses

OLD_KEY = re.compile(r"total_\d+_\d+_\d{4}")


def yearly_keys(real):
    """The pre-103 table keys, produced from what the current parser reads."""
    def parse(self, snapshot, data, meta=None):
        result = real(self, snapshot, data, meta)
        datasets, observations = {}, []
        for o in result.observations:
            table = f"{o.table_key}_{o.time_label}"
            key = f"{o.source_id}:{table}"
            base = next(d for d in result.datasets if d.dataset_key == o.dataset_key)
            datasets[key] = base.model_copy(update={"dataset_key": key})
            observations.append(o.model_copy(update={"table_key": table, "dataset_key": key}))
        return result.model_copy(update={"datasets": list(datasets.values()), "observations": observations})
    return parse


def test_merged_table_retires_the_yearly_tables_and_keeps_their_history(tmp_path, monkeypatch):
    monkeypatch.setenv(KEY_ENV, "offline-test-key")
    monkeypatch.setenv("DATUMOJ_RAW_BACKEND", "local")
    monkeypatch.setenv("DATUMOJ_VECTORS", "off")
    root = tmp_path / "data"
    deps = wiring.build(root, {"registry": FakeRegistry([ONE_PAIR])})
    manager = wiring._ReleaseStateManager(FakeStateObjectStore(), root)

    def crawl_and_parse(week, **kwargs):
        now = T0 + timedelta(days=7 * week)
        pages = responses(**kwargs)

        def handler(request):  # the whole network: any other URL is a KeyError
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
        parsed = deps.parse_pending(deps.pipeline_deps, ONE_PAIR.id)
        assert not parsed.failed and not parsed.no_parser, parsed

    def tables(**kwargs):
        sql = "SELECT DISTINCT table_key FROM observations ORDER BY table_key"
        return [row[0] for row in deps.observations.query_readonly(sql, **kwargs).rows]

    def tables_live():  # the live store, not the pinned publication
        return [t.table_key for t in deps.observations.describe().tables]

    def profiles(number):
        with SQLiteProfileStore(tmp_path / f"profiles{number}") as store:
            return generate_profiles(number, observations=deps.observations, catalog=deps.catalog,
                                     chunks=deps.chunks, registry=deps.registry, store=store)

    merged = ["total_156_842", "total_842_156"]
    old = ["total_156_842_2022", "total_842_156_2022"]
    try:
        with monkeypatch.context() as patch:
            patch.setattr(UnComtradeParser, "parse", yearly_keys(UnComtradeParser.parse))
            crawl_and_parse(0, released=(2022,))
        assert tables() == old
        snapshots = deps.manifest.snapshots_for(ONE_PAIR.id)

        crawl_and_parse(1, released=(2022, 2023))

        assert tables() == merged
        # Every profile of any availability: observation, catalog-only and document ones.
        dumped = json.dumps([p.model_dump(mode="json") for p in profiles(1)], ensure_ascii=False)
        assert "total_842_156" in dumped
        assert not OLD_KEY.search(dumped), sorted(set(OLD_KEY.findall(dumped)))
        assert not [c for c in deps.chunks.iter_chunks() if OLD_KEY.search(c.doc_key)]
        assert not [h for h in deps.catalog.search("", k=100) if OLD_KEY.search(h.dataset.dataset_key)]

        manager.push()
        token = deps.observations.pin_generation()
        assert tables(generation_token=token) == merged
        # History survives: releases, raw and the manifest's snapshot records.
        for key in old:
            assert deps.observations.list_releases(generation_token=token, source_id=ONE_PAIR.id, table_key=key)
        assert deps.manifest.snapshots_for(ONE_PAIR.id)[:len(snapshots)] == snapshots
        assert all(deps.raw.get(s.sha256) for s in snapshots)
        # The published generation says which old keys were retired, and why.
        data = root / ".observation-generations" / str(GenerationToken.parse(token).generation) / "data"
        for key in old:
            path = data / "parquet" / ONE_PAIR.id / deps.observations.path_for(ONE_PAIR.id, key).name
            record = json.loads(pq.read_schema(path).metadata[b"datumoj.retired"])
            assert record["table_key"] == key and record["superseded_by"] == key.removesuffix("_2022")
            assert record["reason"]

        # Through the whole publication flow: only a Comtrade merged table retires anything.
        snap = deps.manifest.snapshots_for(ONE_PAIR.id)[-1]

        def publish(number, key, survey):
            data = f"synthetic {number}".encode()
            new = snap.model_copy(update={"snapshot_id": f"synthetic-{number}", "sha256": deps.raw.put(data),
                                          "size": len(data), "fetched_at": snap.fetched_at + timedelta(hours=number),
                                          "resource_url": f"{snap.resource_url}&synthetic={number}"})
            deps.manifest.record_snapshot(new)
            row = make_observation(key, 1, source_id=ONE_PAIR.id, dataset_key=f"{ONE_PAIR.id}:{key}", table_key=key,
                                   survey=survey, snapshot_sha256=new.sha256, fetched_at=new.fetched_at)
            with monkeypatch.context() as patch:
                patch.setattr(UnComtradeParser, "parse", lambda *args: ParseResult(observations=[row]))
                parsed = deps.parse_pending(deps.pipeline_deps, ONE_PAIR.id)
            assert parsed.parsed == [new.snapshot_id] and not parsed.failed, parsed

        publish(1, "total_1_2_2021", "other survey")
        publish(2, "total_1_2", "other survey")
        assert {"total_1_2", "total_1_2_2021"} <= set(tables_live())
        publish(3, "total_1_2", SURVEY)
        assert "total_1_2" in tables_live() and "total_1_2_2021" not in tables_live()
    finally:
        for name in ("manifest", "chunks", "keyword", "catalog", "change_log"):
            getattr(deps, name).close()


def test_only_yearly_tables_of_the_same_source_and_pair_are_retired(tmp_path):
    from datumoj.rikolto.core.models import SnapshotOrder
    from datumoj.rikolto.parsers.un_comtrade import retired_table_pattern

    store = DuckDBObservationStore(tmp_path)

    def write(source_id, key, seq):
        row = make_observation(f"{source_id}-{key}", 1, source_id=source_id, dataset_key=f"{source_id}:{key}",
                               table_key=key)
        assert store.write_table(source_id, key, [row], order=SnapshotOrder(fetched_at=T0, seq=seq))

    pattern = retired_table_pattern("total_842_156")
    assert store.retire_tables("intl-comtrade", "total_842_156", pattern) == {}
    write("intl-comtrade", "total_842_156_2021", 1)
    # No merged table yet: nothing supersedes the old one.
    assert store.retire_tables("intl-comtrade", "total_842_156", pattern) == {}
    write("intl-comtrade", "total_842_156_2023", 9)  # newer than the merged table: kept
    keep = [("intl-comtrade", "total_156_842_2021"), ("intl-comtrade", "total_842_156_x"),
            ("jp-other", "total_842_156_2021")]
    for source_id, key in keep:
        write(source_id, key, 1)
    write("intl-comtrade", "total_842_156", 5)

    for _ in range(2):  # a rerun reports the same keys, so an interrupted cleanup can finish
        assert store.retire_tables("intl-comtrade", "total_842_156", pattern) == {
            "total_842_156_2021": ["intl-comtrade:total_842_156_2021"]}
    left = {(t.source_id, t.table_key) for t in store.describe().tables}
    assert left == {*keep, ("intl-comtrade", "total_842_156"), ("intl-comtrade", "total_842_156_2023")}
