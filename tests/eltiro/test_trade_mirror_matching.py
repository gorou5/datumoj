"""#003 (trade-mirror) against UN Comtrade and WTO profiles made from the recorded samples (WISTERIA-907).

Samples go through the real parsers and the real profile generator; nothing is stubbed. On the R2 generation 97 the
two #003 indicators had 1809 candidates each and not one of them was Comtrade or WTO. Findings reproduced here:

* A Comtrade profile's text is its indicator alone ("Exports" / "Imports"): the dataset title that carries reporter,
  partner and year ("UN Comtrade 货物贸易合计：报告方 392，伙伴 410，2023") is not a profile name (profiles.py only takes a
  dataset text as the name when the title equals the indicator), and there is no description. The Chinese concept and
  positive examples therefore share no word with it, and the series was never a keyword hit.
* A positive example that spells the source and flow in English ("UN Comtrade: Exports, ...") shares the word
  "exports"/"imports" with it. That puts every Comtrade series of that flow on the candidate list.
* The reporter and partner are only in the series identity (fixed dimensions), not in the text the matcher compares, so
  the candidates of one flow all score alike and are ordered by series identity.
"""

from itertools import count
from pathlib import Path

import pytest
import yaml

from datumoj.eltiro.match_store import SQLiteMatchStore
from datumoj.eltiro.matching import match_demand
from datumoj.eltiro.models import ConsumerConfig, DemandSpec
from datumoj.eltiro.profile_store import SQLiteProfileStore
from datumoj.eltiro.profiles import generate_profiles
from datumoj.rikolto.core.registry import load_registry
from datumoj.rikolto.testing.fakes import FakeCatalogStore, FakeChunkStore, FakeObservationStore, FakeRegistry
from tests.crawlers.test_un_comtrade import PARTNER, REPORTERS, YEARS
from tests.parsers.test_un_comtrade import parse as parse_comtrade
from tests.parsers.test_un_comtrade import sample as comtrade_sample
from tests.parsers.test_wto_bulk import parse as parse_wto

ROOT = Path(__file__).parents[2]
DEMAND = ROOT / "eval/eltiro/demands/trade-mirror.yaml"
SOURCES = ("intl-comtrade", "intl-wto")


def demand(*, english=True):
    data = yaml.safe_load(DEMAND.read_text(encoding="utf-8"))
    if not english:  # the examples as they were before the English wordings were added
        for indicator in data["indicators"]:
            indicator["examples"]["positive"] = [t for t in indicator["examples"]["positive"] if not t.isascii()
                                                 and "UN Comtrade" not in t and "WTO" not in t]
    return DemandSpec.model_validate(data)


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    root = tmp_path_factory.mktemp("trade-mirror")
    observations, catalog = FakeObservationStore(), FakeCatalogStore()
    parsed = [parse_comtrade(comtrade_sample(r, PARTNER[r], y)) for r in REPORTERS for y in YEARS]
    parsed.append(parse_wto())
    for result in parsed:
        catalog.upsert(result.datasets)
        tables = {}
        for row in result.observations:
            tables.setdefault((row.source_id, row.table_key), []).append(row)
        for (source, table), rows in tables.items():
            observations.write_table(source, table, rows)
    registry = load_registry(ROOT / "sources")
    with SQLiteProfileStore(root) as profiles:
        generate_profiles(1, observations=observations, catalog=catalog, chunks=FakeChunkStore(),
                          registry=FakeRegistry([registry.get(s) for s in SOURCES]), store=profiles)
        consumer = ConsumerConfig.model_validate({
            "id": "example-analysis-site", "inbox": "consumer/inbox", "outbox": "consumer/outbox",
            "allowed_sources": list(SOURCES), "models": {"consumer": "example-analysis-site",
            "authorized_sources": list(SOURCES)}, "max_active_demands": 5})

        runs = count()

        def run(spec):
            with SQLiteMatchStore(root / f"run{next(runs)}") as matches:  # a stored result belongs to one demand text
                return match_demand(spec, 1, profiles=profiles, consumer=consumer, observations=observations,
                                    catalog=catalog, chunks=FakeChunkStore(), store=matches, vector=False)

        yield {"profiles": profiles.list(1), "run": run}


def by_indicator(result):
    found = {}
    for record in result.records:
        found.setdefault(record.indicator_key, []).append(record)
    return found


def test_profiles_exist_for_both_sources_and_the_sample_has_no_japan_us_pair(world):
    found = {s: [p for p in world["profiles"] if p.series.source_id == s] for s in SOURCES}
    assert all(found.values())
    comtrade = found["intl-comtrade"]
    assert {p.series.indicator_code for p in comtrade} == {"X", "M"}
    # The cause: only the flow name is text. Reporter and partner (392/410 ...) are identity dimensions, not words.
    # This pins the current profile generator: when profiles start to carry the dataset title (the proper fix), this
    # assertion and the "without English wordings" test below are expected to change; that is not a regression.
    assert {p.names["und"] for p in comtrade} == {"Exports", "Imports"} and all(not p.descriptions for p in comtrade)
    pairs = {(p.series.fixed_dimensions["reporter"], p.series.fixed_dimensions["partner"]) for p in comtrade}
    assert ("392", "842") not in pairs and ("842", "392") not in pairs  # recorded samples: 392<->410, 842<->156, 276<->251
    assert ("392", "410") in pairs


def test_without_english_wordings_no_comtrade_series_is_a_candidate(world):
    result = by_indicator(world["run"](demand(english=False)))
    for key in ("exports_usd", "imports_usd"):
        assert "intl-comtrade" not in {r.series.source_id for r in result.get(key, [])}


def test_both_indicators_have_comtrade_candidates_of_the_right_flow(world):
    result = by_indicator(world["run"](demand()))
    for key, flow in (("exports_usd", "X"), ("imports_usd", "M")):
        comtrade = [r for r in result[key] if r.series.source_id == "intl-comtrade"]
        # Every Comtrade series of that flow: one per reporter in the sample (the year is not in the table key). The
        # Japan-US pair is not one of them (not recorded), so "a Comtrade candidate" is asserted, not that pair.
        assert comtrade and {r.series.indicator_code for r in comtrade} == {flow}
        assert len(comtrade) == len(REPORTERS)
        assert all(r.reason.startswith("keyword overlap") and "preferred source +0.02" in r.reason for r in comtrade)


def test_wto_series_reach_the_candidates_of_both_indicators(world):
    result = by_indicator(world["run"](demand()))
    for key in ("exports_usd", "imports_usd"):
        wto = [r for r in result[key] if r.series.source_id == "intl-wto"]
        assert wto, f"{key}: no WTO candidate"
