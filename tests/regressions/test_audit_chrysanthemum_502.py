"""CHRYSANTHEMUM-502: why the current WEO release (GDP) never reached a real generation.

The real runs' api.imf.org/robots.txt answered 502, which the fetcher reads as "everything disallowed"
(RFC 9309), so none of the planned data requests is sent. The crawler must say why; it must not work
around it. Offline: ReplayTransport with synthetic robots.txt statuses and the recorded Greek samples.
"""

import logging

import pytest

from datumoj.rikolto.core.http import PoliteHttpFetcher, Recorded, ReplayTransport
from datumoj.rikolto.core.runner import CrawlDeps, run_crawl
from datumoj.rikolto.crawlers.imf_sdmx import ImfSdmxCrawler
from datumoj.rikolto.testing.fakes import FakeManifest, FakeRawStore
from datumoj.rikolto.testing.samples import T0
from tests.crawlers.test_imf_sdmx import FIXTURES, GRC_FILES, GRC_SPEC, GRC_URLS, SPEC

ROBOTS = "https://api.imf.org/robots.txt"
LOGGER = "datumoj.rikolto.crawlers.imf_sdmx"


def crawl(spec, routes, caplog):
    transport = ReplayTransport(routes)
    with caplog.at_level(logging.WARNING, logger=LOGGER), PoliteHttpFetcher.from_spec(
            spec, transport=transport, now=lambda: T0, clock=lambda: 0.0, sleep=lambda _: None) as fetcher:
        report = run_crawl(spec, ImfSdmxCrawler(), CrawlDeps(
            raw=FakeRawStore(), manifest=FakeManifest(), fetcher=fetcher,
            now=lambda: T0, clock=lambda: 0.0, sleep=lambda _: None))
    return report, transport, [r.getMessage() for r in caplog.records if r.name == LOGGER]


def test_unreadable_robots_blocks_every_registered_series_and_the_log_says_why(caplog):
    report, transport, messages = crawl(SPEC, {ROBOTS: Recorded(status=502)}, caplog)
    assert report.failures == {"blocked_by_robots": 9} and report.new == 0 and report.stop_reason is None
    assert set(transport.requests) == {ROBOTS}  # not one data request leaves
    assert len(messages) == 9
    assert all("outcome=blocked_by_robots" in m and "HTTP 502" in m for m in messages)
    for key in (entry["query"] for entry in SPEC.scope["series"]):
        for flow in SPEC.scope["dataflows"]:
            assert sum(f"dataflow={flow} key={key} " in m for m in messages) == 1


@pytest.mark.parametrize("status, failed", [(500, 1), (200, 0)])
def test_only_failed_data_requests_are_logged(caplog, status, failed):
    routes = {ROBOTS: Recorded(status=404)}
    routes.update({url: Recorded(FIXTURES / GRC_FILES[flow]) for flow, url in GRC_URLS.items()})
    if status != 200:
        routes[GRC_URLS["WEO"]] = Recorded(status=status)
    report, _, messages = crawl(GRC_SPEC, routes, caplog)
    assert report.new == 3 - failed and len(messages) == failed
    assert all("dataflow=WEO key=GRC.GGXCNL_NGDP.A outcome=http_error" in m and "HTTP 500" in m for m in messages)
