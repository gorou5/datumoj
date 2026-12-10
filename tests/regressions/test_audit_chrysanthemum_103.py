"""CHRYSANTHEMUM-103: the Comtrade table key held the year, so every year was a series of its own in the profiles.

Offline, whole chain: crawler → runner → parser → real stores → profiles, on the synthetic samples. 2022 is released
first, 2023 later, then 2023 is revised. Writing a table replaces it, so every data fetch must hold all years.
"""

from datetime import date, timedelta
from decimal import Decimal

import httpx

from datumoj.eltiro.profile_store import SQLiteProfileStore
from datumoj.eltiro.profiles import generate_profiles
from datumoj.rikolto import wiring
from datumoj.rikolto.core.http import PoliteHttpFetcher
from datumoj.rikolto.core.runner import CrawlDeps
from datumoj.rikolto.testing.fakes import FakeRegistry, FakeStateObjectStore
from datumoj.rikolto.testing.samples import T0
from tests.crawlers.test_un_comtrade import KEY_ENV, SPEC
from tests.parsers.test_un_comtrade import (
    RELEASE_842_2023,
    data_bytes,
    data_url,
    empty_release_bytes,
    release_bytes,
    release_url,
)

PAIR = ((842, 156), (156, 842))
ONE_PAIR = SPEC.model_copy(update={"scope": {**SPEC.scope, "pairs": [[842, 156]]}})
SELECT = ("SELECT source_id, table_key, obs_id, snapshot_sha256, release_id, time_label, value FROM observations "
          "WHERE area_code='842' AND indicator_code='X' ORDER BY time_label")


def responses(*, released, revised=False):
    """``released``: the years getDA lists and the data endpoint returns."""
    out = {}
    for reporter, partner in PAIR:
        moved = revised and reporter == 842
        for year in (2022, 2023):
            body = release_bytes(reporter, year, revised=moved and year == 2023) if year in released else (
                empty_release_bytes())
            out[release_url(reporter, year)] = body
        data = data_bytes(reporter, partner, *released)
        if moved:
            data = data.replace(b"4000000000.0", b"4100000000.0")  # the 2023 export of 842
        out[data_url(reporter, partner, 2022, 2023)] = data
    return out


def test_two_years_and_two_releases_are_one_series_and_no_fetch_drops_a_year(tmp_path, monkeypatch):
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

    def exports(**kwargs):
        rows = deps.observations.query_readonly(SELECT, **kwargs).rows
        return [(table, year, Decimal(str(value))) for _, table, _, _, _, year, value in rows]

    try:
        crawl_and_parse(0, released=(2022,))
        assert exports() == [("total_842_156", "2022", Decimal(2000000000))]
        crawl_and_parse(1, released=(2022, 2023))
        both = [("total_842_156", "2022", Decimal(2000000000)), ("total_842_156", "2023", Decimal(4000000000))]
        assert exports() == both
        crawl_and_parse(2, released=(2022, 2023), revised=True)
        latest = [both[0], ("total_842_156", "2023", Decimal(4100000000))]
        assert exports() == latest

        manager.push()
        token = deps.observations.pin_generation()
        assert exports(generation_token=token) == latest
        # The revision chain of 2023 holds under the new table key, and 2022 is there at both ends of it.
        assert exports(generation_token=token, as_of_release=RELEASE_842_2023) == both
        keys = [e.release_key for e in deps.observations.list_releases(
            generation_token=token, source_id=ONE_PAIR.id, table_key="total_842_156")]
        revised_2023 = "2084220230120219@2024-06-01T00:00:00"
        assert keys.index(RELEASE_842_2023) < keys.index(revised_2023)

        with SQLiteProfileStore(tmp_path / "profiles") as store:
            profiles = generate_profiles(1, observations=deps.observations, catalog=deps.catalog, chunks=deps.chunks,
                                         registry=deps.registry, store=store)
        series = [p for p in profiles if p.series.source_id == ONE_PAIR.id and p.availability == "observations"]
        # One series per direction and flow, over both years: identity (table_key included) does not hold the year.
        assert sorted((p.series.table_key, p.series.indicator_code) for p in series) == [
            ("total_156_842", "M"), ("total_156_842", "X"), ("total_842_156", "M"), ("total_842_156", "X")]
        assert {(p.time_start, p.time_end) for p in series} == {(date(2022, 1, 1), date(2023, 12, 31))}
    finally:
        for name in ("manifest", "chunks", "keyword", "catalog", "change_log"):
            getattr(deps, name).close()
