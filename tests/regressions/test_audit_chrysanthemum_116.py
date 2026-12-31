"""An empty or missing JMA feed <updated> means no cutoff (#133); offline, synthetic data."""

import pytest

from datumoj.rikolto.core.models import FetchOutcome
from datumoj.rikolto.crawlers.jma_feed import ATOM, FEED_URL, JmaFeedCrawler
from datumoj.rikolto.testing.fakes import FakeHttpFetcher, FakeManifest, FakeRawStore, drive_crawler
from datumoj.rikolto.testing.samples import T0, make_spec

HOST = "https://www.data.jma.go.jp/developer/xml/data"
URLS = [f"{HOST}/entry-{index}.xml" for index in range(3)]
BLANK = ["<updated/>", "<updated></updated>", "<updated>  \n </updated>", ""]


def _feed(header, urls=URLS):
    entries = "".join(
        f'<entry><id>{url}</id><updated>2000-01-0{index + 1}T00:00:00Z</updated></entry>'
        for index, url in enumerate(urls)
    )
    return f'<feed xmlns="{ATOM}">{header}{entries}</feed>'.encode()


def _run(feed, *, limit=None, manifest=None, raw=None):
    spec = make_spec("jp-jma", kind="jma_feed", base_url=FEED_URL, allowed_hosts=["www.data.jma.go.jp"],
                     scope={"feeds": [FEED_URL], "feed_lookback_days": 1})
    routes = {FEED_URL: feed, **{url: b"synthetic JMA message" for url in URLS}}
    steps = drive_crawler(JmaFeedCrawler(), spec, FakeHttpFetcher(routes, now=lambda: T0),
                          limit=limit, manifest=manifest, raw=raw, now=T0)
    assert all(step.snapshot.outcome is FetchOutcome.ok for step in steps)
    return [step.task.url for step in steps[1:]]


@pytest.mark.parametrize("header", BLANK)
def test_blank_feed_time_schedules_all_unsaved_entries(header):
    assert _run(_feed(header)) == URLS


@pytest.mark.parametrize("header", BLANK)
def test_blank_feed_time_skips_saved_entries_on_later_runs(header):
    manifest, raw = FakeManifest(), FakeRawStore()
    feed = _feed(header)
    assert _run(feed, limit=2, manifest=manifest, raw=raw) == URLS[:2]
    assert _run(feed, limit=2, manifest=manifest, raw=raw) == URLS[2:]
    assert _run(feed, limit=2, manifest=manifest, raw=raw) == []


@pytest.mark.parametrize("url", ["https://example.com/entry.xml", f"http{HOST[5:]}/entry.xml"])
def test_blank_feed_time_keeps_host_check(url):
    with pytest.raises(ValueError, match="允许 host"):
        _run(_feed("<updated/>", [url]))


def test_blank_feed_time_keeps_link_host_check():
    feed = (f'<feed xmlns="{ATOM}"><updated/><entry><id>{URLS[0]}</id>'
            '<link type="application/xml" href="https://example.com/x.xml"/></entry></feed>').encode()
    with pytest.raises(ValueError, match="允许 host"):
        _run(feed)


@pytest.mark.parametrize("entry", ["<entry/>", f'<entry><id>{URLS[0]}</id><link type="application/xml"/></entry>'])
def test_entry_without_id_or_link_still_fails(entry):
    with pytest.raises(ValueError, match="缺少 id 或 XML 链接"):
        _run(f'<feed xmlns="{ATOM}"><updated/>{entry}</feed>'.encode())


def test_readable_feed_time_still_cuts_off():
    assert _run(_feed("<updated>2000-01-03T00:00:00Z</updated>")) == URLS[1:]
