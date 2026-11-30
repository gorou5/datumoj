"""WISTERIA checkpoint m2 (903), offline part: two generations, incremental rematch, alerts, gaps, model tiers.

Pilot demands #002 (three-gdp-reconciliation) and V07 (greece-deficit-revision-chain) are put into the inbox exactly as
written in eval/eltiro/demands (no ``_existing_part`` rewrite). Recorded bytes go through the real parsers and the real
registered source configs (m1's helpers are only imported). Generation 1 holds IMF WEO (SDMX samples plus the four
2009-2010 archive files imported as history releases), WDI and OECD; generation 2 adds the recorded Eurostat tables, the
same growth the real store went through between generations 86 and 90 (V07 gained its Eurostat candidates). A simulated
person confirms V07's two IMF series and #002's WDI and OECD series in generation 1; ``refresh`` then rematches the
demands the new series can affect, raises the alerts each demand subscribed to, and the gap report changes.

What m2 CAN show (offline, deterministic matching ``vector=False, model=False`` for the generations):
- The pilot texts are accepted as written; generation 1 lacks Eurostat and V07 has no Eurostat candidate, generation 2
  adds seven Eurostat series and V07's ``debt_eur`` / ``deficit_eur`` gain pending candidates and ``gap_filled`` alerts.
- ``refresh`` counts added/modified/deleted series, rematches only demands the new series can reach (a synthetic control
  demand shows a carried one), emits each alert once with the right generation and demand, and a retried ``refresh``
  reuses the saved results and raises nothing again.
- ``binding_stale`` comes out of the recorded samples directly; ``definition_changed`` (the recorded WDI indicator
  metadata arrives in the second generation) and ``new_candidate`` (the recorded IMF tables arrive in the second
  generation) are built from recorded samples in small scenarios of their own. Nothing here is hand-edited data.
- Model tiers use ``FakeModelProvider`` against the real registry licenses (all ``cloud_model_ok: false``; WDI, OECD and
  Eurostat ``no_outflow``): a cloud route is refused and the router steps down to a local one, an all-cloud policy leaves
  every candidate with a human, and a local judgment is labelled model-generated and never binds.

What m2 can NOT show:
- No real model is called and no model output quality is measured; the "model" is a fixed synthetic answer.
- No real two-generation R2 data: the growth here is the recorded samples split over two generations, not a refresh over
  stores that two real runs produced. The real-run list is in results/DATUMOJ-WISTERIA-903/summary.md.
- Vector recall is off (``DATUMOJ_VECTORS=off``); a vector-affected rematch is not exercised.
- A deleted or vanished bound series (no alert by design, see ``generate_alerts``) is not built here.
- Tests whose comment starts with ``Finding:`` assert today's behaviour that is not what the demand text asks for.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import date

import httpx
import pytest
import yaml

from datumoj.eltiro.alerts import SQLiteAlertStore
from datumoj.eltiro.gaps import gap_report
from datumoj.eltiro.intake import IntakeService, load_consumers
from datumoj.eltiro.match_store import SQLiteMatchStore, series_key
from datumoj.eltiro.matching import match_demand
from datumoj.eltiro.models import ConsumersConfig, RoutingPolicy
from datumoj.eltiro.profile_store import SQLiteProfileStore
from datumoj.eltiro.profiles import generate_profiles
from datumoj.eltiro.registry_store import SQLiteDemandRegistry
from datumoj.eltiro.rematch import refresh
from datumoj.eltiro.routing import SQLiteModelRouter
from datumoj.eltiro.testing.fakes import FakeModelCache, FakeModelProvider
from datumoj.rikolto import wiring
from datumoj.rikolto.core.models import GenerationToken
from datumoj.rikolto.core.registry import load_registry
from datumoj.rikolto.testing.fakes import FakeRegistry
from datumoj.rikolto.wiring import open_generation_views
from tests.integration.test_wisteria_m1 import (
    ARCHIVE,
    ARCHIVE_RELEASES,
    CONSUMER,
    DEMANDS,
    GDP_BINDINGS,
    IMF,
    REGISTERED,
    ROOT,
    _consumers_yaml,
    _control_demand,
    _evidence_dir,
    _parsed,
    _publish,
    _retain,
    _wanted,
    _write,
)

GDP = "three-gdp-reconciliation"
V07 = "greece-deficit-revision-chain"
CONTROL = "m2-control-unaffected"
EUROSTAT, WDI, OECD = "eu-eurostat", "intl-wdi", "intl-oecd"
AS_OF = date(2026, 11, 5)
# What the simulated person confirms in generation 1: V07's two IMF series (Greece) and #002's WDI and OECD series.
V07_GEN1 = (("deficit_pct_gdp", IMF, "GGXCNL_NGDP", {"COUNTRY": "GRC"}),
            ("deficit_pct_gdp", IMF, "GGB_NGDP", {"COUNTRY": "GRC"}))
GDP_GEN1 = tuple(binding for binding in GDP_BINDINGS if binding[1] != IMF)
WDI_ONLY = (("gdp_usd", WDI, "NY.GDP.MKTP.CD", {}), ("gdp_lcu", WDI, "NY.GDP.MKTP.CN", {}))


@contextmanager
def _offline():
    def forbidden(*args, **kwargs):
        pytest.fail("checkpoint m2 must never access the network")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(httpx.HTTPTransport, "handle_request", forbidden)
        patch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", forbidden)
        patch.setenv("DATUMOJ_RAW_BACKEND", "local")
        patch.setenv("DATUMOJ_VECTORS", "off")
        yield


@pytest.fixture(scope="module")
def recorded():
    """Recorded bytes through the real parsers, with the real registered source configs (parsed once)."""
    with _offline():
        real = load_registry(ROOT / "sources")
        specs = {sid: real.get(sid) for sid in REGISTERED}
        parsed, _ = _parsed(specs, codelists=True)
    wdi = [item for item in parsed if item[0] == WDI]
    assert len(wdi) == 2  # the data pages first, then the NY.GDP.MKTP.CN indicator metadata
    return {"specs": specs, "registry": FakeRegistry(list(specs.values())), "wdi_data": wdi[:1], "wdi_meta": wdi[1:],
            "imf": [item for item in parsed if item[0] == IMF], "oecd": [item for item in parsed if item[0] == OECD],
            "eurostat": [item for item in parsed if item[0] == EUROSTAT]}


def _views_profiles(root, token, generation, registry, previous=None):
    with open_generation_views(root, token) as views, SQLiteProfileStore(root) as profiles:
        assert GenerationToken.parse(views.generation_token).generation == generation
        return generate_profiles(generation, observations=views.observations, catalog=views.catalog,
                                 chunks=views.chunks, registry=registry, store=profiles,
                                 previous_generation=previous)


def _gaps(root, demand, generation, registry):
    consumers = {c.id: c for c in load_consumers(root).consumers}
    with SQLiteProfileStore(root) as profiles, SQLiteMatchStore(root) as matches:
        report = gap_report(demand, generation, consumer=consumers[CONSUMER], matches=matches,
                            profiles=profiles, registry=registry, data_dir=root)
    return {item["key"]: sorted(g["kind"] for g in item["gaps"]) for item in report["indicators"]}


def _grow(root, recorded, texts, first, second, *, archive=False, decide=lambda demand_id, record: None,
          as_of=AS_OF):
    """Generation 1 from ``first``; the simulated person decides; generation 2 adds ``second``; ``refresh`` twice.

    ``texts`` maps demand id to the bytes put into the inbox. ``decide(demand_id, record)`` returns "confirmed",
    "rejected" or None (left pending), as ``eltiro matches confirm/reject`` would record it.
    """
    registry, specs = recorded["registry"], recorded["specs"]
    with _offline():
        _write(root, first)
        if archive:  # The four 2009-2010 archive files are history releases of the real registered IMF source.
            deps = wiring.build(root, {"registry": FakeRegistry([specs[IMF]])})
            try:
                for name, release_id, released_at, *_ in ARCHIVE_RELEASES:
                    wiring.import_observation_release(deps, IMF, ARCHIVE / name, release_id,
                                                      date.fromisoformat(released_at))
            finally:
                for part in ("manifest", "chunks", "keyword", "catalog", "change_log"):
                    getattr(deps, part).close()
        token1 = _retain(root, 1)
        profiles1 = _views_profiles(root, token1, 1, registry)
        (root / "eltiro").mkdir(exist_ok=True)
        (root / "eltiro" / "consumers.yaml").write_text(
            _consumers_yaml("medium", True, ["none", "claude_plan"]), encoding="utf-8")
        inbox = root / "consumer" / "inbox"
        inbox.mkdir(parents=True)
        for name, data in texts.items():
            (inbox / f"{name}.yaml").write_bytes(data)
        with SQLiteDemandRegistry(root / "eltiro" / "demands.sqlite3") as demands:
            intake = IntakeService(root, demands, registry).scan()
            consumer = IntakeService(root, demands, registry).consumer(CONSUMER)
            active = {d.id: d for d in demands.list_active()}
            with (open_generation_views(root, token1) as views, SQLiteProfileStore(root) as profiles,
                  SQLiteMatchStore(root) as matches):
                for demand in active.values():
                    match_demand(demand, 1, profiles=profiles, consumer=consumer, observations=views.observations,
                                 catalog=views.catalog, chunks=views.chunks, store=matches, vector=False, model=False)
                for demand in active.values():
                    for record in matches.for_demand(demand.id, demand.version, 1):
                        status = decide(demand.id, record)
                        if status is not None:
                            matches.set_confirmation(demand.id, demand.version, record.indicator_key, record.series,
                                                     1, status)
            with SQLiteMatchStore(root) as matches:
                rec1 = {k: matches.for_demand(d.id, d.version, 1) for k, d in active.items()}
            gaps1 = {k: _gaps(root, d, 1, registry) for k, d in active.items()}
            # Generation 2: the store grows by the recorded tables of ``second``.
            token2 = _publish(root, second, generation=2)
            profiles2 = _views_profiles(root, token2, 2, registry, previous=1)
            consumers = {c.id: c for c in load_consumers(root).consumers}
            with (open_generation_views(root, token2) as views, SQLiteProfileStore(root) as profiles,
                  SQLiteMatchStore(root) as matches, SQLiteAlertStore(root) as alerts):
                def run():
                    return refresh(2, 1, registry=demands, profiles=profiles, consumers=consumers, store=matches,
                                   alerts=alerts, observations=views.observations, catalog=views.catalog,
                                   chunks=views.chunks, as_of=as_of, vector=False, model=False)

                counts = run()
                raised = alerts.list_alerts()
                rec2 = {k: matches.for_demand(d.id, d.version, 2) for k, d in active.items()}
                again = run()  # an interrupted/retried refresh
                raised_again = alerts.list_alerts()
            gaps2 = {k: _gaps(root, d, 2, registry) for k, d in active.items()}
    return {"root": root, "demands": active, "intake": intake, "tokens": (token1, token2),
            "profiles": (profiles1, profiles2), "counts": counts, "again": again, "alerts": raised,
            "alerts_again": raised_again, "rec": (rec1, rec2), "gaps": (gaps1, gaps2)}


def _original(name):
    return (DEMANDS / f"{name}.yaml").read_bytes()


def _decide_main(demand_id, record):
    if demand_id == GDP:
        if _wanted(record, GDP_GEN1):
            return "confirmed"
        return None if record.series.source_id == IMF else "rejected"  # IMF's GDP series wait for a later decision
    return "confirmed" if _wanted(record, V07_GEN1) else "rejected"


@pytest.fixture(scope="module")
def grown(recorded, tmp_path_factory):
    root = tmp_path_factory.mktemp("wisteria-m2").resolve()
    result = _grow(root, recorded, {GDP: _original(GDP), V07: _original(V07)},
                   recorded["imf"] + recorded["wdi_data"] + recorded["wdi_meta"] + recorded["oecd"],
                   recorded["eurostat"], archive=True, decide=_decide_main)
    return result | {"specs": recorded["specs"], "registry": recorded["registry"]}


@pytest.fixture(scope="module")
def control(recorded, tmp_path_factory):
    """SYNTHETIC control demand next to V07 (not a pilot text): only V07 can be reached by the Eurostat tables."""
    plan = yaml.safe_load(_control_demand())
    plan["id"] = CONTROL
    plan["purpose"] = "m2 合成对照：只关心 IMF 的失业率说明文字，Eurostat 新序列碰不到它。不是试点原文。"
    plan["source_case"] = "m2 rematch control (not a pilot case)"
    # Only IMF's series descriptions mention "unemployment"; no Eurostat series text shares a word with this indicator.
    plan["indicators"][0].update({"key": "unemployment_rate", "concept": "失业率", "unit": "percent",
                                  "examples": {"positive": ["Unemployment rates"], "negative": []}})
    plan["output"]["fields"] = ["country", "year", "source", "unemployment_rate", "release_id", "citation_id"]
    text = yaml.safe_dump(plan, allow_unicode=True, sort_keys=False).encode()
    root = tmp_path_factory.mktemp("wisteria-m2-control").resolve()
    return _grow(root, recorded, {V07: _original(V07), CONTROL: text},
                 recorded["imf"] + recorded["wdi_data"] + recorded["wdi_meta"] + recorded["oecd"],
                 recorded["eurostat"])


@pytest.fixture(scope="module")
def definition(recorded, tmp_path_factory):
    """Generation 1: WDI data pages only. Generation 2: the recorded NY.GDP.MKTP.CN metadata arrives (recorded bytes)."""
    root = tmp_path_factory.mktemp("wisteria-m2-definition").resolve()
    return _grow(root, recorded, {GDP: _original(GDP)}, recorded["wdi_data"], recorded["wdi_meta"],
                 decide=lambda demand_id, record: "confirmed" if _wanted(record, WDI_ONLY) else "rejected")


@pytest.fixture(scope="module")
def better(recorded, tmp_path_factory):
    """Generation 1: WDI only, both WDI GDP series confirmed. Generation 2: the recorded IMF tables arrive."""
    root = tmp_path_factory.mktemp("wisteria-m2-better").resolve()
    return _grow(root, recorded, {GDP: _original(GDP)}, recorded["wdi_data"] + recorded["wdi_meta"], recorded["imf"],
                 decide=lambda demand_id, record: "confirmed" if _wanted(record, WDI_ONLY) else "rejected")


def _ident(alert):
    return (alert.demand, alert.kind, alert.indicator_key, series_key(alert.series))


def _of_kind(result, kind):
    return [a for a in result["alerts"] if a.kind == kind]


def _assert_once_and_stable(result):
    """Every alert identity is unique, generation 2, and a retried refresh adds nothing."""
    idents = [a.alert_id for a in result["alerts"]]
    assert len(idents) == len(set(idents)) == result["counts"].alerts > 0
    assert all(a.generation == 2 and a.consumer == CONSUMER for a in result["alerts"])
    assert result["again"].alerts == 0 and [a.alert_id for a in result["alerts_again"]] == idents


# ---------------------------------------------------------------- injection and generation 1


def test_pilot_texts_are_injected_as_written_and_accepted(grown):
    assert grown["intake"] == {"accepted": 2, "rejected": 0}
    # Not the 2026-11-05 subset: the stored demands keep the original model authorization asks and all sources.
    models = {name: (d.models.max_tier, d.models.allow_cloud) for name, d in grown["demands"].items()}
    assert models == {GDP: ("medium", True), V07: ("low", False)}
    assert grown["demands"][GDP].indicators[0].preferred_sources == [IMF, OECD, WDI]
    assert grown["demands"][V07].indicators[0].preferred_sources == [EUROSTAT, IMF]
    assert grown["demands"][V07].indicators[0].min_sources == 2
    # Intake moves an accepted file to inbox/processed/<ticket>/ untouched: the bytes are the original files.
    processed = grown["root"] / "consumer" / "inbox" / "processed"
    assert {name: [p.read_bytes() for p in processed.glob(f"*/{name}.yaml")] for name in (GDP, V07)} == {
        name: [_original(name)] for name in (GDP, V07)}


def test_generation_one_has_no_eurostat_and_v07_has_no_candidate_from_it(grown):
    profiles1, profiles2 = grown["profiles"]
    assert {p.series.source_id for p in profiles1} == {IMF, OECD, WDI}
    assert {p.series.source_id for p in profiles2} == {EUROSTAT, IMF, OECD, WDI}
    rec1 = grown["rec"][0]
    assert [r for r in rec1[V07] if r.series.source_id == EUROSTAT] == []
    # The person confirmed exactly V07's two IMF series, and #002's WDI and OECD series.
    confirmed = {name: sorted((r.indicator_key, r.series.source_id, r.series.indicator_code)
                              for r in records if r.confirmation == "confirmed") for name, records in rec1.items()}
    assert confirmed[V07] == [("deficit_pct_gdp", IMF, "GGB_NGDP"), ("deficit_pct_gdp", IMF, "GGXCNL_NGDP")]
    assert {source for _, source, _ in confirmed[GDP]} == {OECD, WDI}
    gaps1 = grown["gaps"][0]
    # 814: generic words no longer propose unrelated GDP series from IMF, OECD and WDI for debt_eur and deficit_eur (903
    # finding), so nothing from OECD or WDI is a V07 candidate in generation 1.
    rec_v07 = {key: {r.series.source_id for r in rec1[V07] if r.indicator_key == key}
               for key in ("debt_eur", "deficit_eur")}
    assert rec_v07 == {"debt_eur": {IMF}, "deficit_eur": {IMF}}
    # Finding: "general government" (the IMF series "General government balance" for deficit_pct_gdp, GGB_NGDP, has no other
    # word in common with the examples) is kept as a keyword, and all three V07 indicators spell it. So IMF's two
    # general-government series are still proposed for debt_eur and deficit_eur, the person rejected them, and the gap
    # kind is rejected_only instead of missing. The deterministic tier cannot separate them; only V07's examples (a demand
    # file, out of scope here) or the vector/model tier could.
    assert gaps1[V07] == {"deficit_pct_gdp": ["below_min_sources"],
                          "debt_eur": ["below_min_sources", "rejected_only"],
                          "deficit_eur": ["below_min_sources", "rejected_only"]}
    # #002: WDI and OECD are bound for gdp_usd (3 wanted); for gdp_lcu 814 made OECD's XDC series a candidate, so WDI and
    # OECD are bound there too (2 wanted, min 2) and its gap is gone; IMF still waits.
    assert gaps1[GDP] == {"gdp_usd": ["below_min_sources"], "gdp_lcu": []}


# ---------------------------------------------------------------- generation 2: incremental rematch


def test_growth_rematches_the_reachable_demands_and_reuses_results_on_retry(grown):
    counts = grown["counts"]
    # Seven Eurostat series (four gov_10dd_edpt1, three nama_10_gdp) are added; nothing is modified or deleted.
    assert (counts.added, counts.modified, counts.deleted) == (7, 0, 0)
    # V07 prefers eu-eurostat, so it is affected.
    # #002 is rematched as well (no demand is carried here; the synthetic control below shows one that is), and that is
    # now the right behaviour, not noise (814; it was a 903 finding about generic words): `rematch._ReverseIndex` shares
    # `_keywords` with matching, and Eurostat's "Gross domestic product at market prices" (nama_10_gdp, CP_MEUR for DE/FR/NL
    # is nominal GDP in national currency, euro) shares the non-generic words "domestic" and "product" with the gdp_lcu
    # examples. So #002 gains pending Eurostat candidates for gdp_lcu (and for gdp_usd, by the same words) that a person
    # decides on. The generic words alone ("gross") would not have reached it.
    assert (counts.rematched, counts.carried) == (2, 0)
    rec1, rec2 = grown["rec"]
    gdp_new = {(r.indicator_key, r.series.source_id, r.series.indicator_code) for r in rec2[GDP]
               if r.series.source_id == EUROSTAT}
    assert gdp_new and {r.confirmation for r in rec2[GDP] if r.series.source_id == EUROSTAT} == {"pending"}
    # Human decisions of generation 1 are carried into generation 2 unchanged.
    for name in (GDP, V07):
        before = {(r.indicator_key, series_key(r.series)): r.confirmation for r in rec1[name]}
        after = {(r.indicator_key, series_key(r.series)): r.confirmation for r in rec2[name]}
        assert before.items() <= after.items()
    # A retried refresh reuses the saved runs: nothing rematched, carried or alerted again.
    again = grown["again"]
    assert (again.added, again.modified, again.deleted) == (7, 0, 0)
    assert (again.rematched, again.carried, again.alerts) == (0, 0, 0)


def test_growth_raises_gap_filled_for_v07_only_where_there_was_nothing_and_updates_the_gap_report(grown):
    counts = grown["counts"]
    # The 903 definition: gap_filled follows the demand's notify_on. V07 subscribes to it, #002 too, but #002 had bound
    # candidates for both indicators so nothing is "filled" there; V07's deficit_pct_gdp is bound by IMF either.
    filled = _of_kind(grown, "gap_filled")
    assert filled and {a.demand for a in filled} == {V07}
    assert {a.indicator_key for a in filled} == {"debt_eur", "deficit_eur"}
    assert all(a.generation == 2 and a.details == ("observations_available",) for a in filled)
    assert all(a.series.source_id == EUROSTAT for a in filled)
    # 814 (was a 903 finding): gap_filled is raised for every new candidate of an emptied indicator, and generic words no
    # longer bring unrelated Eurostat series (debt_eur used to get the DE/FR/NL GDP series B1GQ, deficit_eur the debt
    # series GD: 2 of 9 alerts were the target series). Now only the target series, one per unit dimension (MIO_EUR and
    # PC_GDP): debt_eur <- GD, deficit_eur <- B9.
    assert {(a.indicator_key, a.series.indicator_code, a.series.fixed_dimensions["unit"]) for a in filled} == {
        ("debt_eur", "GD", "MIO_EUR"), ("debt_eur", "GD", "PC_GDP"),
        ("deficit_eur", "B9", "MIO_EUR"), ("deficit_eur", "B9", "PC_GDP")}
    assert not any(a.series.indicator_code == "B1GQ" for a in filled)
    # Every alert of this refresh is either that or the stale bindings below; the total matches the refresh count.
    assert {a.kind for a in grown["alerts"]} == {"gap_filled", "binding_stale"}
    assert len(grown["alerts"]) == counts.alerts
    # The gap report changes: Eurostat candidates now wait for a person where there were none.
    gaps1, gaps2 = grown["gaps"]
    assert gaps1[V07]["debt_eur"] == ["below_min_sources", "rejected_only"]
    assert gaps2[V07]["debt_eur"] == ["below_min_sources", "pending_confirmation"]
    assert gaps2[V07]["deficit_eur"] == ["below_min_sources", "pending_confirmation"]
    pending = {(r.indicator_key, r.series.indicator_code, r.series.fixed_dimensions["unit"])
               for r in grown["rec"][1][V07] if r.series.source_id == EUROSTAT and r.confirmation == "pending"}
    assert {("debt_eur", "GD", "MIO_EUR"), ("deficit_eur", "B9", "MIO_EUR")} <= pending
    # deficit_pct_gdp is bound by IMF only (min 2): the Eurostat candidates pending for it do not change the kinds.
    assert gaps2[V07]["deficit_pct_gdp"] == gaps1[V07]["deficit_pct_gdp"] == ["below_min_sources"]
    assert gaps2[GDP] == gaps1[GDP]
    _assert_once_and_stable(grown)


def test_growth_raises_neither_new_candidate_nor_definition_alerts_here(grown):
    # V07 does not subscribe to new_candidate. #002 does, but the new Eurostat candidates score below its bound series,
    # and no bound series changed its definition between the two generations.
    assert _of_kind(grown, "new_candidate") == [] and _of_kind(grown, "definition_changed") == []
    best_bound = max(r.confidence for r in grown["rec"][1][GDP] if r.confirmation == "confirmed")
    assert all(r.confidence <= best_bound for r in grown["rec"][1][GDP] if r.series.source_id == EUROSTAT)


def test_synthetic_control_demand_the_new_series_cannot_reach_is_carried_not_rematched(control):
    """SYNTHETIC control demand (m2-control-unaffected, not a pilot text) shows what "only the affected" means."""
    counts = control["counts"]
    assert control["intake"] == {"accepted": 2, "rejected": 0}
    assert (counts.added, counts.rematched, counts.carried) == (7, 1, 1)
    rec1, rec2 = control["rec"]
    assert rec1[CONTROL] and {r.series.source_id for r in rec1[CONTROL]} == {IMF}  # it has candidates to carry
    def keyed(records):
        return [(r.indicator_key, series_key(r.series), r.confirmation, r.confidence) for r in records]

    assert keyed(rec2[CONTROL]) == keyed(rec1[CONTROL])
    assert all(r.generation == 2 for r in rec2[CONTROL])
    # V07 was reached and gained its Eurostat candidates; the control got nothing and raised nothing.
    assert [r for r in rec2[V07] if r.series.source_id == EUROSTAT]
    assert [a for a in control["alerts"] if a.demand == CONTROL] == []
    # Here the person decided nothing for V07, so its unrelated generation-1 candidates still wait (not rejected): the
    # indicators are not "empty" and gap_filled is not raised, unlike the main scenario where they were rejected.
    assert _of_kind(control, "gap_filled") == []
    assert control["again"].rematched == control["again"].carried == control["again"].alerts == 0


# ---------------------------------------------------------------- the other alert kinds


def test_binding_stale_comes_from_the_recorded_samples_once_per_bound_series(grown):
    """Not synthetic: no new data for any bound series (WDI/OECD to 2024, IMF to 2015, archive to 2010), as_of 2026-11-05."""
    stale = _of_kind(grown, "binding_stale")
    bound = {(name, r.indicator_key, series_key(r.series)) for name, records in grown["rec"][1].items()
             for r in records if r.confirmation == "confirmed"}
    assert {(a.demand, a.indicator_key, series_key(a.series)) for a in stale} == bound
    assert len(stale) == len(bound) == 8 and all(a.details == ("time_end", "frequency") for a in stale)
    assert all(a.generation == 2 for a in stale)
    # Both demands subscribe to binding_stale; V07's two IMF series (one is archive-only) and #002's WDI and OECD ones.
    assert {a.demand for a in stale} == {GDP, V07}
    assert sorted(a.series.indicator_code for a in stale if a.demand == V07) == ["GGB_NGDP", "GGXCNL_NGDP"]
    # 814: OECD's B1GQ is bound for gdp_usd (USD_EXC) and for gdp_lcu (XDC), one series per country (JPN, USA) each.
    assert sorted((a.series.source_id, a.series.indicator_code) for a in stale if a.demand == GDP) == [
        (OECD, "B1GQ"), (OECD, "B1GQ"), (OECD, "B1GQ"), (OECD, "B1GQ"), (WDI, "NY.GDP.MKTP.CD"), (WDI, "NY.GDP.MKTP.CN")]
    assert sorted(a.series.fixed_dimensions["UNIT_MEASURE"] for a in stale if a.series.source_id == OECD) == [
        "USD_EXC", "USD_EXC", "XDC", "XDC"]


def test_definition_changed_when_recorded_wdi_metadata_arrives_in_the_second_generation(definition):
    """Built from recorded samples, not synthetic: generation 2 adds the recorded NY.GDP.MKTP.CN metadata."""
    changed = _of_kind(definition, "definition_changed")
    assert [(a.demand, a.indicator_key, a.series.source_id, a.series.indicator_code) for a in changed] == [
        (GDP, "gdp_lcu", WDI, "NY.GDP.MKTP.CN")]
    # Generation 1 knew no scale for it (317: scales come from declared metadata); generation 2 confirms 1.0.
    assert changed[0].details == ("scale.multiplier",) and changed[0].generation == 2
    old = {p.series.indicator_code: p.scale.multiplier for p in definition["profiles"][0]}
    new = {p.series.indicator_code: p.scale.multiplier for p in definition["profiles"][1]}
    assert old == {"NY.GDP.MKTP.CD": None, "NY.GDP.MKTP.CN": None} and new == {
        "NY.GDP.MKTP.CD": None, "NY.GDP.MKTP.CN": 1.0}
    # The unchanged CD series raises no definition alert; the only other kind is the stale binding.
    assert {a.kind for a in definition["alerts"]} <= {"definition_changed", "binding_stale"}
    assert (definition["counts"].modified, definition["counts"].added) == (1, 0)
    _assert_once_and_stable(definition)


def test_new_candidate_when_recorded_imf_tables_arrive_beside_bound_wdi_series(better):
    """Built from recorded samples, not synthetic: generation 2 adds the recorded IMF tables to a WDI-only binding."""
    new = _of_kind(better, "new_candidate")
    assert new and {a.demand for a in new} == {GDP} and all(a.generation == 2 for a in new)
    assert all(a.details == ("higher_confidence",) and a.series.source_id == IMF for a in new)
    # IMF's nominal USD GDP out-scores the confirmed WDI series for gdp_usd; nothing weaker than the bound one is raised.
    by_key = {(a.indicator_key, a.series.indicator_code) for a in new}
    assert ("gdp_usd", "NGDPD") in by_key
    rec2 = better["rec"][1][GDP]
    best_bound = {key: max(r.confidence for r in rec2 if r.indicator_key == key and r.confirmation == "confirmed")
                  for key in ("gdp_usd", "gdp_lcu")}
    scores = {(r.indicator_key, r.series.indicator_code): r.confidence for r in rec2 if r.series.source_id == IMF}
    assert all(scores[key] > best_bound[key[0]] for key in by_key)
    assert all(scores[key] <= best_bound[key[0]] for key in scores if key not in by_key)
    _assert_once_and_stable(better)


# ---------------------------------------------------------------- model tiers (synthetic provider)


def _model_run(grown, policy, tmp_path):
    root = grown["root"]
    token2 = grown["tokens"][1]
    # The consumer is widened in memory only (providers); the stored consumers.yaml is never rewritten.
    stored = next(c for c in load_consumers(root).consumers if c.id == CONSUMER)
    consumer = type(stored).model_validate(stored.model_dump() | {"models": stored.models.model_dump() | {
        "allow_cloud": True, "allowed_providers": ("none", "ollama", "cloud_api")}})
    consumers = ConsumersConfig(consumers=[consumer])
    licenses = {sid: spec.license for sid, spec in grown["specs"].items()}  # Real registry licenses.
    provider_local = FakeModelProvider('{"verdict":"relevant","reason":"Same current-price GDP concept."}')
    provider_cloud = FakeModelProvider('{"verdict":"relevant","reason":"Should never be called."}')
    with (SQLiteDemandRegistry(root / "eltiro" / "demands.sqlite3") as demands,
          SQLiteModelRouter(tmp_path, consumers=consumers) as router,
          open_generation_views(root, token2) as views, SQLiteProfileStore(root) as profiles):
        demand = demands.get(GDP, 1)  # #002 exactly as injected: max_tier medium, allow_cloud true
        assert (demand.models.max_tier, demand.models.allow_cloud) == ("medium", True)
        store = SQLiteMatchStore(tmp_path)
        try:
            result = match_demand(
                demand, 2, profiles=profiles, consumer=consumer, observations=views.observations,
                catalog=views.catalog, chunks=views.chunks, store=store, vector=False, model=True, router=router,
                cache=FakeModelCache(), licenses=licenses, policy=policy,
                generation_token=GenerationToken.parse(views.generation_token),
                providers={"ollama": provider_local, "cloud_api": provider_cloud})
        finally:
            store.close()
    return result, provider_local, provider_cloud


LOCAL = {"provider": "ollama", "identity": {"model": "synthetic-local", "version": "v1"}}
CLOUD = {"provider": "cloud_api", "identity": {"model": "synthetic-cloud", "version": "v1"},
         "credential_env": "SYNTHETIC_MODEL_API_KEY"}


def _policy(low, medium, high):
    routes = {step: {"low": low, "medium": medium, "high": high} for step in ("match_judge", "concept_note")}
    return RoutingPolicy.model_validate({"routes": routes})


def test_cloud_route_is_refused_by_registry_licenses_and_downgrades_to_local(grown, tmp_path):
    result, local, cloud = _model_run(grown, _policy(LOCAL, CLOUD, CLOUD), tmp_path)
    # #002's candidates are "high" or "medium" difficulty (none of them has the official code, so methodology is unknown).
    # The demand allows medium at most, and the real licenses (cloud_model_ok false; WDI, OECD, Eurostat no_outflow)
    # block the cloud route for medium, so the router steps down to the local low route.
    assert cloud.calls == [] and len(local.calls) == len(result.records) > 0
    assert all(call.downgraded and call.tier == "low" for call in local.calls)
    assert all({"cloud_model_forbidden", "no_outflow"} <= set(call.reasons) for call in local.calls
               if call.request.parts[0].source_id != IMF)
    assert all("cloud_model_forbidden" in call.reasons for call in local.calls)  # IMF: raw_ok, still no cloud models
    assert all(not r.auto_bind for r in result.records)


def test_no_eligible_route_keeps_candidates_with_a_human(grown, tmp_path):
    result, local, cloud = _model_run(grown, _policy(CLOUD, CLOUD, CLOUD), tmp_path)
    assert cloud.calls == [] and local.calls == []
    assert result.records and all(r.tier == "deterministic" and not r.auto_bind for r in result.records)
    assert {r.series.source_id for r in result.records} == {EUROSTAT, IMF, OECD, WDI}  # generation 2's candidates


def test_local_route_returns_labelled_model_judgment_without_binding(grown, tmp_path):
    result, local, cloud = _model_run(grown, _policy(LOCAL, LOCAL, LOCAL), tmp_path)
    assert cloud.calls == [] and len(local.calls) == len(result.records) > 0
    # The original text allows medium at most: a "high" candidate is judged at medium (reason max_tier), never at high.
    assert {call.tier for call in local.calls} == {"medium"}
    assert all(call.reasons == ("max_tier",) for call in local.calls if call.downgraded)
    judged = [r for r in result.records if r.tier == "model"]
    assert judged and all(not r.auto_bind and r.confirmation == "pending" for r in judged)
    audit = json.loads(judged[0].reason)
    assert audit["label"] == "模型生成"
    assert audit["model_use"]["provider"] == "ollama" and audit["model_use"]["model"] == "synthetic-local"


# ---------------------------------------------------------------- evidence


def test_evidence_file_describes_the_two_generations(grown, control, definition, better):
    evidence = _evidence_dir()
    evidence.mkdir(parents=True, exist_ok=True)

    def summary(result):
        return {"generation_tokens": result["tokens"], "refresh": str(result["counts"]), "retry": str(result["again"]),
                "alerts": sorted((a.demand, a.kind, a.indicator_key, a.series.source_id, a.series.indicator_code)
                                 for a in result["alerts"])}

    (evidence / "wisteria-m2.json").write_text(json.dumps({
        "main": summary(grown) | {"gaps": {"generation_1": grown["gaps"][0], "generation_2": grown["gaps"][1]}},
        "control_synthetic": summary(control), "definition_changed": summary(definition),
        "new_candidate": summary(better),
    }, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
