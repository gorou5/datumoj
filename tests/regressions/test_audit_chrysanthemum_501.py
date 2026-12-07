"""CHRYSANTHEMUM-501: generation 97 had no intl-wto profile. Offline evidence per stage, and the parse diagnostic.

The cloud state of generation 97 is not in the repository, so the cause is not fixed here by guessing: these tests
pin what the code rules out, and the ``wto_parse`` line a real run needs (cloud runs hide all logging).
"""

import io
import json
import zipfile
from datetime import timedelta

import pytest

from datumoj.eltiro.profile_store import SQLiteProfileStore
from datumoj.eltiro.profiles import generate_profiles
from datumoj.rikolto import wiring
from datumoj.rikolto.cloud import _quiet
from datumoj.rikolto.core.contracts import ParseError
from datumoj.rikolto.core.http import PoliteHttpFetcher, Recorded, ReplayTransport
from datumoj.rikolto.core.runner import CrawlDeps
from datumoj.rikolto.core.schedule import Scheduler, write_control
from datumoj.rikolto.parsers.wto_bulk import WTOBulkParser
from datumoj.rikolto.testing.fakes import FakeRegistry
from datumoj.rikolto.testing.samples import T0
from tests.parsers.test_wto_bulk import ETAG, HEADER, LAST_MODIFIED, META, SPEC, URL, ZIP, sample, zipped

HEADERS = {"content-type": "application/x-zip-compressed", "etag": ETAG, "last-modified": LAST_MODIFIED}


def parse_as_the_cloud_does(s):
    with _quiet():  # logging disabled, stdout and stderr redirected
        return WTOBulkParser().parse(s.snapshot, s.data, s.meta)


def expected_line(s, **fields):
    return {"event": "wto_parse", "source_id": "intl-wto", "sha256": s.snapshot.sha256, **fields}


def timed_line(err):
    """The one printed line, with its duration checked and taken out."""
    line = json.loads(err)
    elapsed = line.pop("elapsed_s")
    assert isinstance(elapsed, float) and elapsed >= 0
    return line


@pytest.mark.parametrize("meta,observations", [(META, 120), ({**META, "reporters": ["000"]}, 0)])
def test_parse_line_survives_the_cloud_quiet_block(capfd, meta, observations):
    s = sample(meta=meta)
    parse_as_the_cloud_does(s)
    assert timed_line(capfd.readouterr().err) == expected_line(
        s, status="ok", csv_rows=124, observations=observations)


def _bad_encoding() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("data.csv", b"\x81")  # undefined in cp1252
    return buffer.getvalue()


_BAD_ROW = f"{HEADER}\r\nITS_MTV_AX,Exports,840,USA,000,SITC3,TO,Million US dollar,2024,,,CELL-TEXT\r\n"


@pytest.mark.parametrize("data,meta,stage,csv_rows", [
    (None, {}, "scope", 0),
    (b"not a zip", None, "zip", 0),
    (_bad_encoding(), None, "decode", 0),
    (zipped("a,b\r\n1,2\r\n"), None, "header", 0),
    (zipped(_BAD_ROW), None, "rows", 1),
], ids=["scope", "zip", "decode", "header", "rows"])
def test_parse_failure_line_names_stage_and_row_but_no_source_text(capfd, data, meta, stage, csv_rows):
    s = sample(data, meta)
    with pytest.raises(ParseError):
        parse_as_the_cloud_does(s)
    err = capfd.readouterr().err
    assert "CELL-TEXT" not in err
    assert timed_line(err) == expected_line(s, status="failed", error="ParseError", stage=stage, csv_rows=csv_rows)


@pytest.fixture
def chain(tmp_path, monkeypatch):
    """Real runner, pipeline and stores; recorded ZIP, synthetic robots.txt, no network."""
    monkeypatch.setenv("DATUMOJ_RAW_BACKEND", "local")
    monkeypatch.setenv("DATUMOJ_VECTORS", "off")
    deps = wiring.build(tmp_path / "data", {"registry": FakeRegistry([SPEC])})
    robot = tmp_path / "robots.synthetic.txt"
    robot.write_text("User-agent: *\nAllow: /assets/\n")
    clock = [T0]

    def crawl(route, spec=SPEC):
        transport = ReplayTransport({"https://stats.wto.org/robots.txt": Recorded(robot), URL: route})
        with PoliteHttpFetcher.from_spec(spec, transport=transport, now=lambda: clock[0],
                                         clock=lambda: 0.0, sleep=lambda _: None) as fetcher:
            report = deps.run_crawl(spec, deps.crawler_classes[spec.kind](), CrawlDeps(
                raw=deps.raw, manifest=deps.manifest, fetcher=fetcher, now=lambda: clock[0],
                clock=lambda: 0.0, sleep=lambda _: None,
            ))
        assert not report.failures and report.stop_reason is None, report
        return report

    def profiles(generation):
        with SQLiteProfileStore(tmp_path / "data") as store:
            return generate_profiles(generation, observations=deps.observations, catalog=deps.catalog,
                                     chunks=deps.chunks, registry=deps.registry, store=store)

    try:
        yield deps, crawl, profiles, clock
    finally:
        for name in ("manifest", "chunks", "keyword", "catalog", "change_log"):
            getattr(deps, name).close()


def test_failed_first_parse_leaves_no_profile_and_is_retried_after_a_304(chain, monkeypatch):
    deps, crawl, profiles, clock = chain

    def broken(*args):
        raise ParseError("synthetic")

    with monkeypatch.context() as patch:
        patch.setattr(WTOBulkParser, "parse", broken)
        assert crawl(Recorded(ZIP, headers=HEADERS)).new == 1
        assert deps.parse_pending(deps.pipeline_deps, SPEC.id).failed
    assert profiles(1) == []  # what generation 97 showed for intl-wto

    clock[0] += timedelta(days=7)
    report = crawl(Recorded(None, status=304, headers=HEADERS))
    assert (report.new, report.unchanged) == (0, 1)
    assert not deps.parse_pending(deps.pipeline_deps, SPEC.id).failed
    assert deps.observations.query_readonly("SELECT count(*) FROM observations").rows == [(120,)]
    assert any(p.availability == "observations" for p in profiles(2))


def test_a_parse_with_no_row_in_scope_still_leaves_a_profile(chain):
    """So "no profile of any kind" means no parse result ever reached the stores, not an over-narrow filter."""
    deps, crawl, profiles, _ = chain
    crawl(Recorded(ZIP, headers=HEADERS), SPEC.model_copy(update={"scope": {**SPEC.scope, "reporters": ["000"]}}))
    assert not deps.parse_pending(deps.pipeline_deps, SPEC.id).failed
    assert "catalog_only" in {p.availability for p in profiles(1) if p.series.source_id == SPEC.id}


def test_source_without_a_switch_in_control_json_is_never_due(tmp_path):
    """cloud run writes control.json once; a source registered later stays off until someone enables it."""
    def due(sources):
        write_control(tmp_path, {"enabled": True, "sources": sources}, now=T0)
        return Scheduler(tmp_path, [SPEC], lambda spec: None).due()

    assert due({"intl-comtrade": {"enabled": True}}) == []
    assert due({SPEC.id: {"enabled": True}}) == [SPEC.id]
