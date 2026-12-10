"""CHRYSANTHEMUM-402: declared dimensions filter candidates; the consumer's noise sources are not matched.

The trade-mirror text itself declares no dimensions (eval/eltiro/demands is outside this task), so they are added here to
the loaded demand. Profiles come from the recorded Comtrade and WTO samples through the real parsers (the fixture of
test_trade_mirror_matching). The samples hold no Japan-USA pair; 392 <-> 410 stands in for the bilateral constraint.
"""

import pytest
from pydantic import ValidationError

from datumoj.eltiro.match_store import SQLiteMatchStore
from datumoj.eltiro.matching import MAX_K, match_demand
from datumoj.eltiro.models import ConsumerConfig, DemandSpec, MatchEvidence, content_hash
from datumoj.eltiro.testing.fakes import FakeProfileStore
from datumoj.eltiro.testing.samples import make_demand, make_profile
from datumoj.rikolto.testing.fakes import FakeCatalogStore, FakeChunkStore, FakeEmbedder, FakeObservationStore
from tests.eltiro.test_trade_mirror_matching import demand, world  # noqa: F401  (module fixture)

KEYS = ("exports_usd", "imports_usd")


def constrained(**dimensions):
    """Trade-mirror with both flow words in both indicators, so without a constraint each gets both flows."""
    data = demand().model_dump(mode="json", by_alias=True)
    for indicator in data["indicators"]:
        indicator["examples"]["positive"].append("Exports and Imports")
        indicator["dimensions"] = dimensions.get(indicator["key"], {})
    return DemandSpec.model_validate(data)


def comtrade(result, key):
    return [r.series for r in result.records if r.indicator_key == key and r.series.source_id == "intl-comtrade"]


def wto(result, key):
    return {r.series.indicator_code: r.confidence for r in result.records
            if r.indicator_key == key and r.series.source_id == "intl-wto"}


def test_each_trade_mirror_indicator_gets_only_its_own_flow(world):  # noqa: F811
    free = world["run"](constrained())
    for key in KEYS:
        assert {s.fixed_dimensions["flow"] for s in comtrade(free, key)} == {"X", "M"}
    result = world["run"](constrained(exports_usd={"flow": "X"}, imports_usd={"flow": "M"}))
    for key, flow in zip(KEYS, ("X", "M")):
        series = comtrade(result, key)
        assert len(series) == 6 and {s.fixed_dimensions["flow"] for s in series} == {flow}
        # WTO series have no flow dimension (the flow is in the indicator code): kept, and scored as before.
        assert wto(result, key) == wto(free, key) and set(wto(result, key)) == {"ITS_MTV_AX", "ITS_MTV_AM"}


def test_partner_constraint_drops_other_partners_and_the_world_total(world):  # noqa: F811
    result = world["run"](constrained(
        exports_usd={"flow": "X", "reporter": "392", "partner": "410"},
        imports_usd={"flow": "M", "reporter": "410", "partner": "392"}))
    assert [(r.indicator_key, r.series.source_id, r.series.table_key, r.series.indicator_code) for r in result.records] == [
        ("exports_usd", "intl-comtrade", "total_392_410", "X"), ("imports_usd", "intl-comtrade", "total_410_392", "M")]


def test_demand_without_constraints_ranks_as_before_the_change(world):  # noqa: F811
    # Pinned from the run of the unchanged matcher (MATCH_ALGORITHM 3) on the same profiles.
    comtrade_tables = ("total_842_156", "total_276_251", "total_251_276", "total_410_392", "total_392_410", "total_156_842")
    expected = [("exports_usd", "merchandise_values_annual", "ITS_MTV_AX", 0.517778),
                ("exports_usd", "merchandise_values_annual", "ITS_MTV_AM", 0.508889),
                *(("exports_usd", table, "X", 0.428889) for table in comtrade_tables),
                ("imports_usd", "merchandise_values_annual", "ITS_MTV_AM", 0.504211),
                ("imports_usd", "merchandise_values_annual", "ITS_MTV_AX", 0.497193),
                *(("imports_usd", table, "M", 0.427018) for table in comtrade_tables)]
    assert [(r.indicator_key, r.series.table_key, r.series.indicator_code, r.confidence)
            for r in world["run"](demand()).records] == expected


class Evidence:
    def __init__(self, *_):
        pass

    def for_profile(self, profile):
        return [MatchEvidence(profile_field="series", source_id=profile.series.source_id,
                              snapshot_sha256=content_hash(profile.series.table_key), locator="row=1")]


def synthetic(tmp_path, monkeypatch, series, *, consumer=None, **options):
    """series: (source, table_key, fixed_dimensions); every one is a keyword hit for the one GDP indicator."""
    monkeypatch.setattr("datumoj.eltiro.matching._EvidenceReader", Evidence)
    profiles = FakeProfileStore()
    profiles.write_generation(2, [make_profile(names={"en": "Gross domestic product"}, generation=2, series={
        "source_id": source, "table_key": table, "indicator": "gdp", "fixed_dimensions": dimensions})
        for source, table, dimensions in series])
    sources = sorted({"intl-wdi", *(s for s, _, _ in series)})
    config = ConsumerConfig.model_validate({
        "id": "example-consumer", "inbox": "inbox", "outbox": "outbox", "allowed_sources": sources,
        "models": {"consumer": "example-consumer", "authorized_sources": sources}, "max_active_demands": 5,
        **(consumer or {})})
    request = make_demand(indicators=[{"key": "gdp", "concept": "Gross domestic product",
                                       "dimensions": options.pop("dimensions", {})}], operations=[])
    with SQLiteMatchStore(tmp_path / "matches") as matches:
        return match_demand(request, 2, profiles=profiles, consumer=config, observations=FakeObservationStore(),
                            catalog=FakeCatalogStore(), chunks=FakeChunkStore(), store=matches,
                            **{"vector": False, **options})


@pytest.mark.parametrize("vector", [False, True])
def test_conflicting_series_take_no_place_in_the_cut_or_the_vector_recall(tmp_path, monkeypatch, vector):
    series = [("intl-wdi", f"a{n:03}", {"flow": "X"}) for n in range(MAX_K + 5)]
    series += [("intl-wdi", "z-match", {"flow": "M"}), ("intl-wdi", "z-missing", {})]
    options = {"deterministic": False, "vector": True, "embedder": FakeEmbedder(), "k": 2} if vector else {}
    result = synthetic(tmp_path, monkeypatch, series, dimensions={"flow": "M"}, **options)
    assert sorted(r.series.table_key for r in result.records) == ["z-match", "z-missing"]


def test_match_excluded_sources_are_skipped(tmp_path, monkeypatch):
    series = [("intl-wdi", "kept", {}), ("eu-data-europa", "noise", {}), ("fr-data-gouv", "noise", {})]
    result = synthetic(tmp_path, monkeypatch, series,
                       consumer={"match_excluded_sources": ["eu-data-europa", "fr-data-gouv"]})
    assert [r.series.source_id for r in result.records] == ["intl-wdi"]


def test_new_fields_are_additive():
    indicator = make_demand().indicators[0]
    assert "dimensions" not in indicator.model_dump(mode="json")  # registered content and cache keys do not change
    data = make_demand().model_dump(mode="json", by_alias=True)
    data["indicators"][0]["dimensions"] = {"partner": 842}  # codes are strings: unquoted YAML would turn "036" into 30
    with pytest.raises(ValidationError):
        DemandSpec.model_validate(data)
    consumer = {"id": "example-consumer", "inbox": "inbox", "outbox": "outbox", "allowed_sources": ["intl-wdi"],
                "models": {"consumer": "example-consumer", "authorized_sources": ["intl-wdi"]}, "max_active_demands": 1}
    assert "match_excluded_sources" not in ConsumerConfig.model_validate(consumer).model_dump(mode="json")
    for excluded in (["jp-other"], ["intl-wdi", "intl-wdi"]):
        with pytest.raises(ValidationError):
            ConsumerConfig.model_validate({**consumer, "match_excluded_sources": excluded})
