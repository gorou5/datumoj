"""WISTERIA checkpoint m3 (904), offline part: the four pilot demands as written, end to end, no model.

Real recorded bytes go through the real parsers and the real registered source configs: m1's helpers give WDI, Eurostat,
IMF WEO (SDMX samples, plus the four 2009-2010 archive files through ``wiring.import_observation_release``) and OECD;
this file adds UN Comtrade (the six synthetic files, whole), the WTO bulk excerpt and the e-Stat population table. All of
it is written into ONE retained Rikolto generation. Eltiro then runs intake (the four demand files byte-for-byte from
eval/eltiro/demands, one consumer authorized for all seven sources), profiles, deterministic matching (``vector=False,
model=False``), a simulated person who confirms only what gold marks ``verified`` + ``positive`` (and rejects every
other candidate), one fixed-generation run per demand, the license gate with the real registry levels, gap reports and
the offline scorer.

What m3 CAN show:
- All four demands are accepted as written; the generation holds every recorded source; every candidate is a
  deterministic one and nothing auto-binds; candidates stay far under ``MAX_K`` here (the cut is not reached).
- #002 and V07 are confirmed from gold (8 of 14 and 5 of 5 verified positives exist in the samples), run once, and their
  values equal the recorded bytes with citations that resolve to the recorded snapshot digests.
- #003 and #004 have no verified positive in gold, so nothing is confirmed (no series is picked for them): their runs are
  empty and their gaps say so. The samples hold no Japan-USA Comtrade pair and no 毎月勤労統計 table.
- The license gate refuses #002 (no_outflow: WDI, OECD, Eurostat in its lineage) and V07 (no_outflow: Eurostat) as a
  whole and writes nothing; the audit file records the refusal.
- The score of the matcher (candidates as proposed) and of the person's decisions is reported, never gated (0.4).

What m3 can NOT show (details and the owner of each fix are in results/DATUMOJ-WISTERIA-904/summary.md):
- No output package is delivered at all: #002 and V07 are refused by the real licenses; #003 and #004 cannot be packaged
  because the package step does not support their output fields (reporter, partner, valuation, month). So differences
  (diff.json), a delivered gap report, and the WTO attribution / ODbL notice in a real package are not shown.
- #003's mirror difference is empty: the samples hold no Japan-USA Comtrade pair, and nothing is confirmed for it.
- DEVIATION from "all samples in one generation": the two census CSVs (48,350 series each) are parsed but not written into
  the generation. A first run that wrote them had not finished after 20 minutes (which step is slow was not located), one
  without them takes about 20 seconds. Their parse is still used to show there is no wage table among the e-Stat samples.
- No model and no vector recall (that is 903); no real R2 generation (the real-run list is in the summary).
- Gold of #003 and #004 is ``pending_h2`` entirely, so their scores are not evaluable; #002 and V07 are verified against
  R2 generation 92 and only those two are asserted as evaluable. Nothing asserts ``passed``.
- Tests whose comment starts with ``Finding:`` assert today's behaviour that is not what the demand text asks for; each
  names who should fix it.
"""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from decimal import Decimal

import httpx
import pyarrow.parquet as pq
import pytest
import yaml

from datumoj.eltiro.eval import load_gold, load_thresholds, score_matches
from datumoj.eltiro.executor import run_registered
from datumoj.eltiro.gaps import gap_report
from datumoj.eltiro.intake import IntakeService, load_consumers
from datumoj.eltiro.license_gate import IDENTIFIERS, NUMBERS, RAW_TEXT, UNITS, LicenseGateError, check_rows
from datumoj.eltiro.match_store import SQLiteMatchStore
from datumoj.eltiro.matching import MAX_K, match_demand
from datumoj.eltiro.models import OutputManifest
from datumoj.eltiro.package import package_run
from datumoj.eltiro.profile_store import SQLiteProfileStore
from datumoj.eltiro.profiles import generate_profiles
from datumoj.eltiro.registry_store import SQLiteDemandRegistry
from datumoj.rikolto import wiring
from datumoj.rikolto.core.models import Outflow
from datumoj.rikolto.core.registry import load_registry
from datumoj.rikolto.parsers.estat_tables import EstatTableParser
from datumoj.rikolto.parsers.un_comtrade import UnComtradeParser, read_releases
from datumoj.rikolto.parsers.wto_bulk import WTOBulkParser
from datumoj.rikolto.testing.fakes import FakeRegistry
from datumoj.rikolto.testing.samples import make_snapshot, sha
from datumoj.rikolto.wiring import open_generation_views
from tests.integration.test_wisteria_m1 import (
    ARCHIVE,
    ARCHIVE_RELEASES,
    CONSUMER,
    DEMANDS,
    FIX,
    GOLD,
    IMF,
    ROOT,
    _by_key,
    _deficit_2009,
    _eurostat_values,
    _evidence_dir,
    _lineage,
    _oecd_values,
    _parsed,
    _retain,
    _write,
)
from tests.parsers.test_un_comtrade import release_bytes

COMTRADE, WTO, ESTAT = "intl-comtrade", "intl-wto", "jp-estat-files"
OECD, WDI, EUROSTAT = "intl-oecd", "intl-wdi", "eu-eurostat"
# Sorted: ConsumerModelConfig.authorized_sources must be sorted and unique. Every source a pilot demand prefers.
REGISTERED = (EUROSTAT, COMTRADE, IMF, OECD, WDI, WTO, ESTAT)
GDP, V07, V13, MIRROR = ("three-gdp-reconciliation", "greece-deficit-revision-chain",
                         "japan-monthly-earnings-revisions", "trade-mirror")
PILOTS = (GDP, V07, V13, MIRROR)
COMTRADE_FILES = ((842, 156), (156, 842), (276, 251), (251, 276), (392, 410), (410, 392))
ESTAT_FILES = {"000013168605": ("000013168605_jinsui_pref_population_2000-2020.xlsx", 4),
               "000031720773": ("000031720773_ecensus2016_t02_tokyo.csv", 1),
               "000031721271": ("000031721271_ecensus2016_t02_osaka.csv", 1)}
POPULATION = "000013168605"
# The gold entries (ids) the person confirms in each pilot: exactly gold's verified positives that the recorded
# samples hold. #002's other six (OECD DEU/FRA/GBR) exist only in R2 generation 92, the OECD sample has JPN and USA.
GDP_CONFIRMED = {"wdi-gdp_usd", "wdi-gdp_lcu", "oecd-gdp_usd-jpn", "oecd-gdp_usd-usa", "oecd-gdp_lcu-jpn",
                 "oecd-gdp_lcu-usa", "eurostat-gdp_lcu-deu", "eurostat-gdp_lcu-fra"}
GDP_ABSENT = {f"oecd-{key}-{area}" for key in ("gdp_usd", "gdp_lcu") for area in ("deu", "fra", "gbr")}
V07_CONFIRMED = {"eurostat-deficit_pct_gdp", "eurostat-debt_eur", "eurostat-deficit_eur", "imf-balance",
                 "imf-balance-archive"}


# ---------------------------------------------------------------- recorded bytes through the real parsers


def _comtrade_items():
    """The six synthetic files, whole (2022 and 2023 in one response, as recorded); getDA records give the releases.

    Only 2023 getDA files are recorded: the 2022 record is the 2023 sample rewritten by the parser tests' helper
    (``release_bytes``), so the 2022 release identities are as synthetic as the values."""
    base = datetime.fromisoformat("2026-11-17T08:00:00+09:00")
    out = []
    for index, (reporter, partner) in enumerate(COMTRADE_FILES):
        body = (FIX / "comtrade" / f"data_{reporter}_{partner}_2022-2023.json").read_bytes()
        releases = [r for year in (2022, 2023) for r in read_releases(release_bytes(reporter, year), reporter, year)]
        url = (f"https://comtradeapi.un.org/data/v1/get/C/A/HS?reporterCode={reporter}&partnerCode={partner}"
               "&period=2022,2023&flowCode=X,M&cmdCode=TOTAL&partner2Code=0&customsCode=C00&motCode=0")
        snapshot = make_snapshot(COMTRADE, url, body, fetched_at=base + timedelta(seconds=index))
        out.append((COMTRADE, snapshot, UnComtradeParser().parse(snapshot, body, {"releases": releases})))
    return out


def _wto_item(spec):
    name = "merchandise_values_annual_dataset_excerpt.zip"
    source = json.loads((FIX / "wto_bulk" / "_responses.json").read_bytes())[name]["derived_from"]
    body = (FIX / "wto_bulk" / name).read_bytes()
    snapshot = make_snapshot(WTO, source["url"], body, fetched_at=datetime.fromisoformat(source["fetched_at"]),
                             etag=source["headers"]["etag"], last_modified=source["headers"]["last-modified"])
    scope = {key: spec.scope[key] for key in ("indicators", "partner", "product", "reporters", "start_year", "end_year")}
    return WTO, snapshot, WTOBulkParser().parse(snapshot, body, {"request_type": "bulk", **scope})


def _estat_items(spec):
    """The three recorded e-Stat files with the registered table entries as parser meta: {stat_inf_id: item}."""
    out = {}
    for index, table in enumerate(spec.scope["tables"]):
        name, kind = ESTAT_FILES[table["stat_inf_id"]]
        body = (FIX / "estat_files" / name).read_bytes()
        url = f"https://www.e-stat.go.jp/stat-search/file-download?statInfId={table['stat_inf_id']}&fileKind={kind}"
        fetched = datetime.fromisoformat("2026-10-20T21:00:00+09:00") + timedelta(seconds=index)
        snapshot = make_snapshot(ESTAT, url, body, fetched_at=fetched)
        out[table["stat_inf_id"]] = (ESTAT, snapshot, EstatTableParser().parse(
            snapshot, body, {"area_code": None, **table}))
    return out


def _consumers_yaml():
    # Model authorization is what #002's original text needs (max_tier medium, allow_cloud true); no model is called.
    return yaml.safe_dump({"consumers": [{
        "id": CONSUMER, "inbox": "consumer/inbox", "outbox": "consumer/outbox",
        "allowed_sources": sorted(REGISTERED), "accept_outflow": ["raw_ok", "derived_only"],
        "models": {"consumer": CONSUMER, "authorized_sources": sorted(REGISTERED), "max_tier": "medium",
                   "allow_cloud": True, "allowed_providers": ["none", "claude_plan"]},
        "max_active_demands": 10, "max_calls_per_run": 200}]})


def _gold_key(series):
    return (series.source_id, series.table_key, series.indicator, series.indicator_code,
            tuple(sorted(series.fixed_dimensions.items())))


def _gold(demand_id):
    return load_gold(GOLD / f"{demand_id}.yaml")


def _verified_positive_ids(gold):
    """{(indicator key, full series identity): gold id} of the entries that are verified and positive."""
    return {(e.indicator_key, _gold_key(e.series)): e.id for e in gold.entries
            if e.status == "verified" and e.expected == "positive"}


@pytest.fixture(scope="module")
def m3(tmp_path_factory):
    def forbidden(*args, **kwargs):
        pytest.fail("checkpoint m3 must never access the network")

    root = tmp_path_factory.mktemp("wisteria-m3").resolve()
    real_registry = load_registry(ROOT / "sources")
    specs = {sid: real_registry.get(sid) for sid in REGISTERED}
    registry = FakeRegistry(list(specs.values()))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
        patch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", forbidden)
        patch.setenv("DATUMOJ_RAW_BACKEND", "local")
        patch.setenv("DATUMOJ_VECTORS", "off")
        parsed, wdi_rows = _parsed(specs, codelists=True)
        estat = _estat_items(specs[ESTAT])
        # The census CSVs have 48,350 series each: parsed (see test_estat_samples_hold_no_wage_table) but not written.
        parsed += _comtrade_items() + [_wto_item(specs[WTO]), estat[POPULATION]]
        _write(root, parsed)
        # The four archive files are imported as history with the real registered source (as m1 does).
        deps = wiring.build(root, {"registry": FakeRegistry([specs[IMF]])})
        try:
            for name, release_id, released_at, *_ in ARCHIVE_RELEASES:
                wiring.import_observation_release(deps, IMF, ARCHIVE / name, release_id, date.fromisoformat(released_at))
        finally:
            for part in ("manifest", "chunks", "keyword", "catalog", "change_log"):
                getattr(deps, part).close()
        token = _retain(root)
        (root / "eltiro").mkdir()
        (root / "eltiro" / "consumers.yaml").write_text(_consumers_yaml(), encoding="utf-8")
        inbox = root / "consumer" / "inbox"
        inbox.mkdir(parents=True)
        for path in sorted(DEMANDS.glob("*.yaml")):
            (inbox / path.name).write_bytes(path.read_bytes())
        injected = {p.name: sha(p.read_bytes()) for p in sorted(inbox.glob("*.yaml"))}  # intake consumes the files
        with SQLiteDemandRegistry(root / "eltiro" / "demands.sqlite3") as demands:
            intake = IntakeService(root, demands, registry).scan()
            receipts = {r["demand_id"]: r["reason_code"] for r in (
                json.loads(p.read_text()) for p in (root / "consumer" / "outbox").glob("*.json"))}
            consumer = IntakeService(root, demands, registry).consumer(CONSUMER)
            with (open_generation_views(root, token) as views, SQLiteProfileStore(root) as profiles,
                  SQLiteMatchStore(root) as matches):
                profile_list = generate_profiles(1, observations=views.observations, catalog=views.catalog,
                                                 chunks=views.chunks, registry=registry, store=profiles)
                results = {demand.id: match_demand(
                    demand, 1, profiles=profiles, consumer=consumer, observations=views.observations,
                    catalog=views.catalog, chunks=views.chunks, store=matches, vector=False, model=False)
                    for demand in demands.list_active()}
        yield {"root": root, "token": token, "registry": registry, "real_registry": real_registry, "specs": specs,
               "wdi_rows": wdi_rows, "intake": intake, "receipts": receipts, "profiles": profile_list,
               "results": results, "estat": estat, "parsed": parsed, "injected": injected}


def _decide(m3, demand_id):
    """Simulated person (as `eltiro matches confirm/reject` records it): confirm gold's verified positives that are
    among the candidates, reject every other candidate. Returns the gold ids confirmed."""
    wanted = _verified_positive_ids(_gold(demand_id))
    confirmed = set()
    with SQLiteDemandRegistry(m3["root"] / "eltiro" / "demands.sqlite3") as demands, SQLiteMatchStore(m3["root"]) as matches:
        demand = next(d for d in demands.list_active() if d.id == demand_id)
        for record in matches.for_demand(demand.id, demand.version, 1):
            key = (record.indicator_key, _gold_key(record.series))
            matches.set_confirmation(demand.id, demand.version, record.indicator_key, record.series, 1,
                                     "confirmed" if key in wanted else "rejected")
            if key in wanted:
                confirmed.add(wanted[key])
    return confirmed


@pytest.fixture(scope="module")
def decisions(m3):
    # Only #002 and V07 have verified positives; #003 and #004 get no decision (nothing is picked for them).
    return {demand_id: _decide(m3, demand_id) for demand_id in (GDP, V07)}


@pytest.fixture(scope="module")
def runs(m3, decisions):
    """One fixed-generation run per pilot demand: (record, rows, citations, gaps)."""
    root, out = m3["root"], {}
    with SQLiteDemandRegistry(root / "eltiro" / "demands.sqlite3") as demands:
        for demand_id in PILOTS:
            record = run_registered(demand_id, generation_token=m3["token"], data_root=root,
                                    registry=m3["registry"], demands=demands)
            run = root / "eltiro" / "runs" / record["run_id"]
            out[demand_id] = (record, pq.read_table(run / "data.parquet").to_pylist(),
                              json.loads((run / "citations.json").read_bytes()),
                              json.loads((run / "gaps.json").read_bytes()))
    return out


def _outbox_files(m3):
    return sorted(p.relative_to(m3["root"]).as_posix() for p in (m3["root"] / "consumer" / "outbox").rglob("*"))


@pytest.fixture(scope="module")
def packages(m3, runs):
    """Package every run with the REAL registry levels: {demand: ('refused', code, sources) | ('error', message)}."""
    root = m3["root"]
    before = _outbox_files(m3)
    consumers = {c.id: c for c in load_consumers(root).consumers}
    out = {}
    with SQLiteDemandRegistry(root / "eltiro" / "demands.sqlite3") as demands:
        for demand_id, run in runs.items():
            try:
                delivery = package_run(run[0]["run_id"], data_root=root, registry=m3["real_registry"],
                                       consumers=consumers, demands=demands)
            except LicenseGateError as error:
                out[demand_id] = ("refused", error.code, tuple(error.sources))
            except ValueError as error:
                out[demand_id] = ("error", str(error))
            else:
                out[demand_id] = ("delivered", delivery)
    out["outbox_unchanged"] = _outbox_files(m3) == before
    return out


def _nama_values(geo):
    """Recorded Eurostat nama_10_gdp B1GQ in CP_MEUR per year, read straight from the XML bytes (not the parser)."""
    ns = {"g": "http://www.sdmx.org/resources/sdmxml/schemas/v2_1/data/generic"}
    tree = ET.fromstring((FIX / "eurostat" / "nama_10_gdp_DE-FR-NL_2020-2024.xml").read_bytes())
    for series in tree.iterfind(".//g:Series", ns):
        key = {v.get("id"): v.get("value") for v in series.iterfind("g:SeriesKey/g:Value", ns)}
        if (key["geo"], key["na_item"], key["unit"]) == (geo, "B1GQ", "CP_MEUR"):
            return {int(o.find("g:ObsDimension", ns).get("value")): Decimal(o.find("g:ObsValue", ns).get("value"))
                    for o in series.iterfind("g:Obs", ns)}
    raise AssertionError(f"no recorded Eurostat series B1GQ/CP_MEUR for {geo}")


def _by_group(records):
    groups = {}
    for record in records:
        groups.setdefault((record.indicator_key, record.series.source_id, record.series.indicator_code), []).append(record)
    return groups


# ---------------------------------------------------------------- injection, authorization, generation


def test_real_license_levels_of_the_seven_sources(m3):
    levels = {sid: (spec.license.outflow, spec.license.cloud_model_ok) for sid, spec in m3["specs"].items()}
    assert levels == {EUROSTAT: (Outflow.no_outflow, False), COMTRADE: (Outflow.no_outflow, False),
                      IMF: (Outflow.raw_ok, False), OECD: (Outflow.no_outflow, False),
                      WDI: (Outflow.no_outflow, False), WTO: (Outflow.raw_ok, False),
                      ESTAT: (Outflow.no_outflow, False)}


def test_four_pilot_demands_are_injected_as_written_and_all_accepted(m3):
    files = sorted(DEMANDS.glob("*.yaml"))
    assert [p.stem for p in files] == sorted(PILOTS)
    # Byte-for-byte: the files put into the inbox are the original ones, no `_existing_part`-style rewriting.
    assert m3["injected"] == {p.name: sha(p.read_bytes()) for p in files}
    assert m3["intake"] == {"accepted": 4, "rejected": 0}
    assert m3["receipts"] == {demand_id: "accepted" for demand_id in PILOTS}
    # The consumer is authorized for exactly the sources the four texts prefer.
    preferred = {s for p in files for i in yaml.safe_load(p.read_text(encoding="utf-8"))["indicators"]
                 for s in i["preferred_sources"]}
    assert preferred == set(REGISTERED)
    consumer = next(c for c in load_consumers(m3["root"]).consumers if c.id == CONSUMER)
    assert set(consumer.allowed_sources) == preferred


def test_generation_holds_every_recorded_source_from_the_real_parsers(m3):
    by_source = {}
    for p in m3["profiles"]:
        by_source.setdefault(p.series.source_id, []).append(p)
    assert {source: len(items) for source, items in by_source.items()} == {
        EUROSTAT: 7, COMTRADE: 24, IMF: 5, OECD: 4, WDI: 2, WTO: 2, ESTAT: 2}
    # Comtrade: 3 country pairs in both directions x 2 years x 2 flows; the synthetic samples have no Japan-USA pair.
    pairs = {(p.series.fixed_dimensions["reporter"], p.series.fixed_dimensions["partner"]) for p in by_source[COMTRADE]}
    assert pairs == {(str(a), str(b)) for a, b in COMTRADE_FILES}
    # WTO: ITS_MTV_AX / AM; the ten years are the time of each series, not an identity dimension (series-identity/3), so
    # there are two series, not twenty. The six reporters are the areas of each series (the reporter is not in the
    # series identity, the partner is the world: "000").
    assert {(p.series.indicator_code, p.series.fixed_dimensions["partner"]) for p in by_source[WTO]} == {
        ("ITS_MTV_AX", "000"), ("ITS_MTV_AM", "000")}
    assert all("year" not in p.series.fixed_dimensions for p in by_source[WTO])
    assert {tuple(p.areas) for p in by_source[WTO]} == {("156", "250", "276", "392", "410", "840")}
    assert {p.series.table_key for p in by_source[ESTAT]} == {POPULATION}
    # All of it is one generation, and every observation was read from recorded bytes (counts of the parsers).
    assert sum(len(result.observations) for sid, _, result in m3["parsed"] if sid == COMTRADE) == 24
    assert sum(len(result.observations) for sid, _, result in m3["parsed"] if sid == WTO) == 120


def test_estat_samples_hold_no_wage_table(m3):
    # The three recorded e-Stat files (the census CSVs are parsed here but not written, see the docstring): population and
    # the 2016 economic census only. No 毎月勤労統計 / 現金給与 anywhere, which is why #004 has nothing to bind.
    counts = {stat_inf_id: len(item[2].observations) for stat_inf_id, item in m3["estat"].items()}
    assert counts == {POPULATION: 2016, "000031720773": 48350, "000031721271": 48350}
    texts = {text for _, _, result in m3["estat"].values() for o in result.observations
             for text in (o.survey, o.indicator) if text}
    assert not any("毎月勤労" in text or "現金給与" in text for text in texts)
    assert {o.survey for _, _, result in m3["estat"].values() for o in result.observations} == {
        "人口推計", "平成28年経済センサス‐活動調査"}


# ---------------------------------------------------------------- matching and decisions


def test_matching_is_deterministic_only_never_auto_binds_and_stays_under_max_k(m3):
    results = m3["results"]
    assert {demand_id: len(result.records) for demand_id, result in results.items()} == {
        GDP: 30, V07: 19, V13: 2, MIRROR: 30}
    for result in results.values():
        assert {r.tier for r in result.records} == {"deterministic"}
        assert not any(r.auto_bind for r in result.records)  # no demand text carries an official code
        assert not result.missing_evidence
        # Not shown here: the MAX_K cut (907). The recorded samples never reach it (the largest group was 33 candidates,
        # #003's exports_usd, before the year left the series identity; the groups only shrank since), so no record
        # carries the cut note; only the real generation (R2) can exercise it.
        per_indicator = {}
        for r in result.records:
            per_indicator[r.indicator_key] = per_indicator.get(r.indicator_key, 0) + 1
        assert max(per_indicator.values()) < MAX_K
        assert not any("cut to top" in r.reason for r in result.records)


def test_gold_verified_positives_are_found_among_the_candidates(m3):
    for demand_id in PILOTS:
        positives = _verified_positive_ids(_gold(demand_id))
        candidates = {(r.indicator_key, _gold_key(r.series)) for r in m3["results"][demand_id].records}
        live = {_gold_key(p.series) for p in m3["profiles"]}
        found = {gid for key, gid in positives.items() if key in candidates}
        absent = {gid for key, gid in positives.items() if key[1] not in live}
        assert found | absent == set(positives.values())  # a series in the samples is always proposed
        assert found.isdisjoint(absent)
        expected = {GDP: (GDP_CONFIRMED, GDP_ABSENT), V07: (V07_CONFIRMED, set()), V13: (set(), set()),
                    MIRROR: (set(), set())}[demand_id]
        # Finding (samples, not Eltiro): OECD's DEU/FRA/GBR rows are only in R2 generation 92 (recall below 1 for #002).
        assert (found, absent) == expected


def test_decisions_confirm_only_gold_positives_and_leave_v13_and_trade_mirror_pending(m3, decisions):
    assert decisions == {GDP: GDP_CONFIRMED, V07: V07_CONFIRMED}
    with SQLiteDemandRegistry(m3["root"] / "eltiro" / "demands.sqlite3") as demands, SQLiteMatchStore(m3["root"]) as matches:
        for demand_id in PILOTS:
            demand = next(d for d in demands.list_active() if d.id == demand_id)
            states = [r.confirmation for r in matches.for_demand(demand.id, demand.version, 1)]
            if demand_id in decisions:
                assert states.count("confirmed") == len(decisions[demand_id]) and set(states) == {"confirmed", "rejected"}
            else:
                # Gold of #003 and #004 has no verified positive: no series is confirmed or rejected for them.
                assert set(states) == {"pending"}


def test_trade_mirror_candidates_findings(m3):
    records = m3["results"][MIRROR].records
    groups = _by_group(records)
    # Comtrade: one group per flow; the series of one flow all get the same score (907: reporter and partner are only in
    # the dimensions, the table key is split by year), so the order among them is the identity order, not a decision.
    exports, imports = groups["exports_usd", COMTRADE, "X"], groups["imports_usd", COMTRADE, "M"]
    assert (len(exports), len(imports)) == (12, 12)
    assert len({r.confidence for r in exports}) == 1 and len({r.confidence for r in imports}) == 1
    # The samples hold no Japan-USA pair (392/842 either way): the demand's own pair is a gap before any decision.
    pairs = {(r.series.fixed_dimensions["reporter"], r.series.fixed_dimensions["partner"]) for r in exports + imports}
    assert pairs == {(str(a), str(b)) for a, b in COMTRADE_FILES}
    assert ("392", "842") not in pairs and ("842", "392") not in pairs
    # Finding (UN Comtrade parser 305 + `series_dimensions`, fixed by series-identity/3): the parser used to put `fobvalue`
    # (the value text) and `datasetChecksum` (the getDA release) into the dimensions, so the identity of a Comtrade series
    # held a value and a release marker. Now the dimensions are identifiers only (no value field, no release marker, and
    # the year is the time, not a dimension); the table key still carries the year, hence 24 Comtrade series, while WTO's
    # ten years are one series per indicator (2, not 20).
    assert not any({"fobvalue", "cifvalue", "datasetChecksum", "year"} & set(r.series.fixed_dimensions)
                   for r in exports + imports)
    # Finding (deterministic matching): the keyword tier cannot tell flows or partners apart. WTO's import series
    # (ITS_MTV_AM, partner 000 = world) are proposed for exports_usd and its export series for imports_usd, the negative
    # examples ("全球伙伴合计", "美国对日本出口") match no profile text, and e-Stat population tables come along as noise.
    # A person (or 0.5 matching) rejects them; WTO has no bilateral series at all, as the demand text already says.
    wto = {key: group for key, group in groups.items() if key[1] == WTO}
    assert {(key[0], key[2]) for key in wto} == {(i, c) for i in ("exports_usd", "imports_usd")
                                                  for c in ("ITS_MTV_AX", "ITS_MTV_AM")}
    assert all(r.series.fixed_dimensions["partner"] == "000" for group in wto.values() for r in group)
    assert not any("counterexample" in r.reason for group in wto.values() for r in group)
    assert {key[1] for key in groups} == {COMTRADE, WTO, ESTAT}


def test_wto_trade_series_come_along_as_gdp_and_debt_candidates(m3):
    # Finding (deterministic matching, 0.5): the recorded WTO series (merchandise exports and imports, a trade topic) are
    # proposed for the GDP and debt indicators too, the main reason precision is low for #002 and V07: 4 of #002's 30 and 2
    # of V07's 19 candidates (V07 had 17 without WTO, as m1 asserts); before the year left the series identity they were
    # one series per year: 40 of 66 and 20 of 37. I did not trace which keyword brings them in. A person
    # rejects them (the simulated one does, see the decisions test); no gold entry lists them.
    results = m3["results"]
    wto = {demand_id: [r for r in result.records if r.series.source_id == WTO] for demand_id, result in results.items()}
    assert {demand_id: len(records) for demand_id, records in wto.items()} == {GDP: 4, V07: 2, V13: 0, MIRROR: 4}
    assert {r.indicator_key for r in wto[GDP]} == {"gdp_usd", "gdp_lcu"}
    assert {r.indicator_key for r in wto[V07]} == {"debt_eur"}
    assert len(results[V07].records) - len(wto[V07]) == 17


def test_japan_monthly_earnings_has_only_population_tables_as_candidates(m3):
    # Finding (samples + keyword matching): the gold's candidates (OECD earnings, ILO) are not recorded and jp-estat-files
    # has no wage table, so the only candidates the keyword tier finds are the two e-Stat population series (noise a person
    # rejects). #004 cannot be bound from these samples, whoever decides; the recording is what is missing.
    records = m3["results"][V13].records
    assert {(r.series.source_id, r.series.table_key, r.series.indicator) for r in records} == {
        (ESTAT, POPULATION, "総人口"), (ESTAT, POPULATION, "日本人人口")}
    assert {r.indicator_key for r in records} == {"cash_earnings_jpy"}
    assert not any(r.series.source_id == OECD for r in records)


# ---------------------------------------------------------------- #002 three GDPs


def test_gdp_run_values_equal_the_recorded_bytes_per_source(m3, runs):
    record, rows, _, _ = runs[GDP]
    assert record["generation"] == 1 and record["generation_token"] == m3["token"] and record["row_count"] == 150
    expected = {}
    for symbol, code in (("gdp_usd", "NY.GDP.MKTP.CD"), ("gdp_lcu", "NY.GDP.MKTP.CN")):
        for item in m3["wdi_rows"]:
            if item["indicator"]["id"] == code and item["value"] is not None:
                expected[(symbol, WDI, item["countryiso3code"], int(item["date"]))] = Decimal(str(item["value"]))
    expected.update({("gdp_usd", OECD, c, y): v for (c, y), v in _oecd_values("USD_EXC").items()})
    expected.update({("gdp_lcu", OECD, c, y): v for (c, y), v in _oecd_values("XDC").items()})
    # Eurostat (confirmed from gold for gdp_lcu only): geo DE / FR are read as DEU / FRA (Eurostat-geo scheme).
    for geo, country in (("DE", "DEU"), ("FR", "FRA")):
        expected.update({("gdp_lcu", EUROSTAT, country, y): v for y, v in _nama_values(geo).items()})
    raw = [r for r in rows if r["symbol"] in ("gdp_usd", "gdp_lcu")]
    assert len(expected) == len(raw) == 50
    assert _by_key(raw, ("gdp_usd", "gdp_lcu")) == expected
    # IMF is not in the output: gold's IMF entries are pending_h2, so the person (who follows gold) confirms none.
    assert {r["source"] for r in rows} == {WDI, OECD, EUROSTAT}
    assert {(r["symbol"], r["source"]) for r in raw} == {
        ("gdp_usd", WDI), ("gdp_usd", OECD), ("gdp_lcu", WDI), ("gdp_lcu", OECD), ("gdp_lcu", EUROSTAT)}
    assert {r["symbol"]: sum(1 for x in rows if x["symbol"] == r["symbol"]) for r in rows} == {
        "gdp_usd": 20, "gdp_lcu": 30, "gdp_usd_units": 20, "gdp_lcu_units": 30, "spread_usd": 20, "spread_lcu": 30}


def test_gdp_rows_resolve_to_recorded_snapshots(m3, runs):
    _, rows, citations, _ = runs[GDP]
    digest = {WDI: m3["parsed"][0][1].sha256,  # the two recorded WDI pages joined into one response (see m1 `_parsed`)
              OECD: sha((FIX / "oecd_sdmx" / "namain10_JPN-USA_2020-2024.csv").read_bytes()),
              EUROSTAT: sha((FIX / "eurostat" / "nama_10_gdp_DE-FR-NL_2020-2024.xml").read_bytes())}
    by_id = {c["citation_id"]: c["citation"] for c in citations}
    checked = 0
    for row in rows:
        if row["symbol"] not in ("gdp_usd", "gdp_lcu"):
            continue
        inputs = by_id[row["citation_id"]]["inputs"]
        assert [(i["source_id"], i["snapshot_sha256"]) for i in inputs] == [(row["source"], digest[row["source"]])]
        assert all(i["table_key"] and i["obs_id"] for i in inputs)
        checked += 1
    assert checked == 50
    assert _lineage(runs[GDP]) == {WDI, OECD, EUROSTAT}


def test_gdp_gaps_report_what_the_samples_and_the_verified_gold_lack(runs):
    _, rows, _, gaps = runs[GDP]
    assert {(g["symbol"], g["reason"]) for g in gaps} == {
        # DEU, FRA, GBR have no USD series (OECD's European rows are not recorded; Eurostat is bound for gdp_lcu only),
        # and GBR has no local-currency series either.
        ("gdp_usd", "entity_unavailable"), ("gdp_lcu", "entity_unavailable"),
        # Only two sources are bound for gdp_usd (WDI, OECD) but the demand wants 3: IMF's gold entries are pending_h2, so a
        # person who follows gold confirms none. These two records are indicator-level (symbol and reason only, no country).
        # Finding (Eltiro gaps, not traced): gdp_lcu has three bound sources (min 2) and the gap report below shows no gap
        # for it, yet the run reports insufficient_sources for it; Germany and France have Eurostat alone, which is probably
        # what is counted, but the run's gap carries no country to say so.
        ("gdp_usd", "insufficient_sources"), ("gdp_lcu", "insufficient_sources"),
        # WDI's NY.GDP.MKTP.CD has no recorded metadata, so its scale is unconfirmed (as in m1) and the USD spread is empty.
        ("gdp_usd_units", "unconfirmed_scale"), ("spread_usd", "missing_input"),
        # Finding (units.py, as m1): OECD's local-currency unit is a currency code ("JPY x10^6") that units.py does not map
        # to XDC, so the local-currency spread is a unit_mismatch wherever OECD is bound next to WDI.
        ("spread_lcu", "unit_mismatch"), ("spread_lcu", "insufficient_sources")}
    assert {(g["symbol"], g["entity"]) for g in gaps if g["reason"] == "entity_unavailable"} == {
        ("gdp_usd", "DEU"), ("gdp_usd", "FRA"), ("gdp_usd", "GBR"), ("gdp_lcu", "GBR")}
    assert all(set(g) == {"symbol", "reason"} for g in gaps if g["reason"] == "insufficient_sources"
               and g["symbol"] in ("gdp_usd", "gdp_lcu"))
    where = {key: {g["country"] for g in gaps if (g["symbol"], g["reason"]) == key} for key in (
        ("spread_lcu", "insufficient_sources"), ("spread_lcu", "unit_mismatch"))}
    assert where == {("spread_lcu", "insufficient_sources"): {"DEU", "FRA"},
                     ("spread_lcu", "unit_mismatch"): {"JPN", "USA"}}
    # Gaps are reported, never filled: the cells are empty, not zero.
    assert all(r["value"] is None for r in rows if r["symbol"] == "spread_usd")
    assert all(r["value"] is None for r in rows if r["symbol"] == "gdp_usd_units" and r["source"] == WDI)
    assert all(r["value"] is None for r in rows if r["symbol"] == "spread_lcu" and r["source"] == OECD)


# ---------------------------------------------------------------- V07 Greek deficit revision chain


def test_greek_run_orders_the_seven_imf_releases_and_keeps_the_eurostat_values(runs):
    record, rows, citations, gaps = runs[V07]
    assert record["row_count"] == 262
    deficit = _deficit_2009(rows)
    assert {key: value for key, (value, _) in deficit.items()} == {
        ("WEO-2009-APR", "2009-04-22"): Decimal("-4.509"), ("WEO-2009-OCT", "2009-10-01"): Decimal("-6.398"),
        ("WEO-2010-APR", "2010-04-21"): Decimal("-12.866"), ("WEO-2010-OCT", "2010-10-06"): Decimal("-13.584"),
        ("WEO-2025-OCT", "2025-10-14"): Decimal("-15.424"), ("WEO-2026-APR", "2026-04-14"): Decimal("-15.423608"),
        ("WEO-2026-OCT", "2026-10-13"): Decimal("-15.423608")}
    assert all(("代码对应" in note) == release.startswith("WEO-2009") for (release, _), (_, note) in deficit.items())
    by_id = {c["citation_id"]: c["citation"] for c in citations}
    digest = {release: sha((ARCHIVE / name).read_bytes()) for name, release, *_ in ARCHIVE_RELEASES} | {
        "WEO-2025-OCT": sha((FIX / "imf_weo" / "weo_2025_oct_GRC_GGXCNL_NGDP_2000-2015.csv").read_bytes()),
        "WEO-2026-APR": sha((FIX / "imf_weo" / "weo_2026_apr_GRC_GGXCNL_NGDP_2000-2015.csv").read_bytes()),
        "WEO-2026-OCT": sha((FIX / "imf_weo" / "weo_GRC_GGXCNL_NGDP_2000-2015.csv").read_bytes())}
    for row in rows:
        if row["symbol"] == "deficit_pct_gdp" and row["source"] == IMF and row["period"].year == 2009:
            (item,) = by_id[row["citation_id"]]["inputs"]
            assert (item["source_id"], item["release_id"], item["snapshot_sha256"]) == (
                IMF, row["release_id"], digest[row["release_id"]])
    # Eurostat: three series of Greece, 2000-2015, equal to the recorded XML values (geo EL is read as GRC).
    eurostat = {"deficit_pct_gdp": ("B9", "PC_GDP"), "debt_eur": ("GD", "MIO_EUR"), "deficit_eur": ("B9", "MIO_EUR")}
    for symbol, (item, unit) in eurostat.items():
        mine = [r for r in rows if r["symbol"] == symbol and r["source"] == EUROSTAT]
        assert {r["country"] for r in mine} == {"GRC"}
        assert len(mine) == 16 and {r["period"].year: r["value"] for r in mine} == _eurostat_values(item, unit)
    eurostat_sha = sha((FIX / "eurostat" / "gov_10dd_edpt1_EL_2000-2015.xml").read_bytes())
    assert {i["snapshot_sha256"] for c in citations for i in c["citation"]["inputs"] if i["source_id"] == EUROSTAT} == {
        eurostat_sha}
    assert {r["source"] for r in rows} == {IMF, EUROSTAT} and _lineage(runs[V07]) == {IMF, EUROSTAT}
    # The only gaps: 2000 has no previous year (never filled with zero).
    assert {(g["symbol"], g["reason"], g["period"]) for g in gaps} == {
        ("debt_change", "incomplete_window", "2000-01-01"), ("stock_flow_adjustment", "missing_input", "2000-01-01")}
    # Finding (Eltiro, design; same as m1): an indicator cannot bind two series as one revision chain, so revision_delta
    # restarts at the code change (GGB_NGDP -> GGXCNL_NGDP) instead of running from 2009-04.
    delta = {r["release_id"]: r["value"] for r in rows if r["symbol"] == "revision_delta" and r["source"] == IMF
             and r["period"].year == 2009}
    assert delta["WEO-2009-APR"] == 0 and delta["WEO-2010-APR"] == 0


# ---------------------------------------------------------------- #004 and #003: nothing confirmed


def test_japan_monthly_earnings_and_trade_mirror_run_empty_and_say_why(runs):
    # Finding (gold, not Eltiro): both gold files are pending_h2 entirely, so no series may be confirmed for them (and
    # none is picked here). The runs write empty outputs; their gaps list what waits for a person and what the samples lack.
    for demand_id, entities, symbols in ((V13, {"JPN"}, ("cash_earnings_jpy",)),
                                         (MIRROR, {"JPN", "USA"}, ("exports_usd", "imports_usd"))):
        record, rows, citations, gaps = runs[demand_id]
        assert record["row_count"] == 0 and rows == [] and citations == []
        reasons = {(g["symbol"], g["reason"]) for g in gaps}
        for symbol in symbols:
            assert {(symbol, "pending_confirmation"), (symbol, "unbound_indicator"), (symbol, "entity_unavailable"),
                    (symbol, "insufficient_sources")} <= reasons
            assert {g["entity"] for g in gaps if g["symbol"] == symbol and g["reason"] == "entity_unavailable"} == entities
    assert ("revision_delta", "no_aligned_inputs") in {(g["symbol"], g["reason"]) for g in runs[V13][3]}
    assert ("mirror_gap", "no_aligned_inputs") in {(g["symbol"], g["reason"]) for g in runs[MIRROR][3]}


# ---------------------------------------------------------------- license gate and package


def test_license_gate_refuses_gdp_and_v07_as_a_whole_and_writes_nothing(m3, runs, packages):
    # Real levels: #002's lineage is WDI, OECD, Eurostat (all no_outflow); V07's is IMF (raw_ok) and Eurostat (no_outflow).
    # check_rows collects the violations of all rows, so every no_outflow source of the lineage is named (sorted).
    assert packages[GDP] == ("refused", "no_outflow", (EUROSTAT, "intl-oecd", WDI))
    assert packages[V07] == ("refused", "no_outflow", (EUROSTAT,))
    assert packages["outbox_unchanged"]  # the receipts of intake are the only outbox files
    assert not (m3["root"] / "consumer" / "outbox" / GDP).exists() and not (m3["root"] / "consumer" / "outbox" / V07).exists()
    for demand_id in (GDP, V07):
        audit = json.loads((m3["root"] / "eltiro" / "runs" / f'{runs[demand_id][0]["run_id"]}.package-audit.json').read_bytes())
        assert audit["status"] == "blocked" and audit["code"] == "no_outflow"


def test_gate_passes_the_raw_ok_rows_of_v07_and_refuses_its_no_outflow_rows(m3, runs):
    # The "all raw_ok" branch with the real levels and no control demand: V07's own rows checked one source at a time (as
    # m1 does for #002). IMF (raw_ok) rows pass; Eurostat (no_outflow) rows are refused.
    root = m3["root"]
    _, rows, citations, _ = runs[V07]
    consumer = next(c for c in load_consumers(root).consumers if c.id == CONSUMER)
    with SQLiteDemandRegistry(root / "eltiro" / "demands.sqlite3") as demands:
        demand = next(d for d in demands.list_active() if d.id == V07)
    by_id = {c["citation_id"]: c for c in citations}
    kwargs = {"registry": m3["real_registry"], "demand": demand, "consumer": consumer}
    for source in (IMF, EUROSTAT):
        mine = [r for r in rows if r["source"] == source and r["symbol"] == "deficit_pct_gdp"]
        assert mine and all(by_id[r["citation_id"]]["citation"]["inputs"][0]["source_id"] == source for r in mine)
        if source == IMF:
            clean, _, summary = check_rows(mine, [by_id[r["citation_id"]] for r in mine], **kwargs)
            assert len(clean) == len(mine) and summary.by_source == {IMF: Outflow.raw_ok}
        else:
            with pytest.raises(LicenseGateError) as error:
                check_rows(mine, [by_id[r["citation_id"]] for r in mine], **kwargs)
            assert (error.value.code, error.value.sources) == ("no_outflow", (EUROSTAT,))


def test_trade_mirror_and_v13_cannot_be_packaged_whatever_the_license(m3, runs, packages):
    # Finding (Eltiro package step, 805): `_data_table` accepts only the identifier, number, unit and raw-text columns of the
    # license gate plus the demand's own symbols and `year`. #003 asks for reporter, partner and valuation, #004 for month,
    # so `package_run` raises ValueError("unsupported output field") for them even with an empty run, before any license
    # check of data (there is none to check) and before the audit file is written. Fix: Eltiro's package step (and the
    # executor's rows) should support these fields; until then neither demand can be delivered, with or without data.
    for demand_id in (V13, MIRROR):
        assert packages[demand_id] == ("error", "unsupported output field")
    symbols = {}
    for demand_id in (V13, MIRROR):
        demand = yaml.safe_load((DEMANDS / f"{demand_id}.yaml").read_text(encoding="utf-8"))
        known = {i["key"] for i in demand["indicators"]} | {o["id"] for o in demand.get("operations", [])} | {"year"}
        symbols[demand_id] = [f for f in demand["output"]["fields"]
                              if f not in known and f not in IDENTIFIERS + NUMBERS + UNITS + RAW_TEXT]
    assert symbols == {V13: ["month"], MIRROR: ["reporter", "partner", "valuation"]}
    assert packages["outbox_unchanged"]
    for demand_id in (V13, MIRROR):
        assert not (m3["root"] / "eltiro" / "runs" / f'{runs[demand_id][0]["run_id"]}.package-audit.json').exists()


def test_wto_attribution_and_odbl_notice_have_no_place_in_the_output_package(m3):
    # The plan (sources doc 4.5) asks for WTO's attribution and an ODbL notice in the output. The registry carries the text...
    wto = m3["specs"][WTO].license
    assert "WTO" in wto.attribution and "ODbL" in wto.attribution and wto.outflow is Outflow.raw_ok
    # Finding (Eltiro output schema, 805/806): ... but nothing in Eltiro carries it into a package. The manifest and the
    # citation entries have no attribution, notice or license-text field (models forbid extra fields), and the gate keeps
    # only the level per source (`license_summary.by_source`). No WTO package can be shown here anyway (#003 has no
    # confirmed series and cannot be packaged, see above). Fix: add a notice carrier to OutputManifest / package step and
    # fill it from the registry's attribution; owner: Eltiro package.
    fields = set(OutputManifest.model_fields)
    assert fields == {"demand_id", "demand_version", "generation", "generation_token", "run_at", "models",
                      "license_summary", "files", "citation_index"}
    assert not {f for f in fields if any(word in f for word in ("attribution", "notice", "licen"))} - {"license_summary"}
    assert set(OutputManifest.model_fields["license_summary"].annotation.model_fields) == {"outflow", "by_source"}


# ---------------------------------------------------------------- gap reports, scores, evidence


def test_gap_reports_scores_and_evidence(m3, runs, decisions, packages):
    root = m3["root"]
    consumers = {c.id: c for c in load_consumers(root).consumers}
    thresholds = load_thresholds(ROOT / "eval/eltiro/thresholds.yaml")
    golds = {demand_id: _gold(demand_id) for demand_id in PILOTS}
    with (SQLiteDemandRegistry(root / "eltiro" / "demands.sqlite3") as demands, SQLiteProfileStore(root) as profiles,
          SQLiteMatchStore(root) as matches):
        active = {d.id: d for d in demands.list_active()}
        reports = {name: gap_report(active[name], 1, consumer=consumers[CONSUMER], matches=matches, profiles=profiles,
                                    registry=m3["registry"], data_dir=root) for name in PILOTS}
        decided = {name: matches.for_demand(active[name].id, active[name].version, 1) for name in PILOTS}
    kinds = {name: {i["key"]: sorted({g["kind"] for g in i["gaps"]}) for i in report["indicators"]}
             for name, report in reports.items()}
    bound = {name: {i["key"]: sorted(i["bound_sources"]) for i in report["indicators"]} for name, report in reports.items()}
    # #002: IMF is not bound (gold pending), so gdp_usd has two of its three sources; V07 binds IMF and Eurostat as asked.
    assert kinds[GDP] == {"gdp_usd": ["below_min_sources"], "gdp_lcu": []}
    assert bound[GDP] == {"gdp_usd": [OECD, WDI], "gdp_lcu": [EUROSTAT, OECD, WDI]}
    assert kinds[V07] == {"deficit_pct_gdp": [], "debt_eur": [], "deficit_eur": []}
    assert bound[V07] == {"deficit_pct_gdp": [EUROSTAT, IMF], "debt_eur": [EUROSTAT], "deficit_eur": [EUROSTAT]}
    # #003 and #004: nothing is bound, candidates wait for a person (pending_confirmation) and min_sources is not met.
    for name, keys in ((V13, ("cash_earnings_jpy",)), (MIRROR, ("exports_usd", "imports_usd"))):
        assert {key: kinds[name][key] for key in keys} == {key: ["below_min_sources", "pending_confirmation"] for key in keys}
        assert all(bound[name][key] == [] for key in keys)

    def metrics(report):
        keep = ("true_positives", "false_positives", "false_negatives", "precision", "recall", "evaluated", "failures")
        return {tier: {k: getattr(getattr(report, tier), k) for k in keep} for tier in ("overall", "deterministic")}

    # Two readings, both only reported: the matcher's candidates before any decision (all pending, so every candidate is a
    # prediction), and the person's decisions (rejected candidates are not predictions any more).
    scores = {"candidates": {}, "after_decisions": {}}
    for name in PILOTS:
        scores["candidates"][name] = metrics(score_matches([golds[name]], m3["results"][name].records, thresholds))
        scores["after_decisions"][name] = metrics(score_matches([golds[name]], decided[name], thresholds))
    scores["candidates"]["all four"] = metrics(score_matches(
        list(golds.values()), [r for name in PILOTS for r in m3["results"][name].records], thresholds))
    # Only #002 and V07 can be evaluated (they have verified positives); nothing here asserts `passed` (0.4 reports only).
    for stage in scores.values():
        for name in (GDP, V07):
            assert stage[name]["overall"]["evaluated"] is True and stage[name]["deterministic"]["evaluated"] is True
            assert stage[name]["overall"]["precision"] is not None and stage[name]["overall"]["recall"] is not None
    evidence = _evidence_dir()
    evidence.mkdir(parents=True, exist_ok=True)
    path = evidence / "wisteria-m3.json"
    path.write_text(json.dumps({
        "generation_token": m3["token"], "intake": m3["intake"], "receipts": m3["receipts"],
        "candidates": {name: len(m3["results"][name].records) for name in PILOTS},
        "confirmed": {name: sorted(ids) for name, ids in decisions.items()},
        "runs": {name: {"row_count": run[0]["row_count"], "gaps": sorted({(g["symbol"], g["reason"]) for g in run[3]})}
                 for name, run in runs.items()},
        "packages": {name: list(value) if value[0] != "delivered" else ["delivered"]
                     for name, value in packages.items() if name != "outbox_unchanged"},
        "gap_report_kinds": kinds, "gap_report_bound": bound, "scores": scores,
    }, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
    print(f"m3 evidence: {path}")
    for stage, by_demand in scores.items():
        for name, item in by_demand.items():
            overall, deterministic = item["overall"], item["deterministic"]
            print(f"m3 score [{stage}] {name}: overall precision={overall['precision']} recall={overall['recall']} "
                  f"evaluated={overall['evaluated']} failures={len(overall['failures'])}; deterministic "
                  f"precision={deterministic['precision']} recall={deterministic['recall']} "
                  f"evaluated={deterministic['evaluated']} failures={len(deterministic['failures'])}")
