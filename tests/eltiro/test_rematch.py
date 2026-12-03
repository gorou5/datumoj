"""Complete identities and demand-version boundaries in the reverse index."""

from datetime import date

import pytest

from datumoj.eltiro import matching
from datumoj.eltiro.alerts import SQLiteAlertStore
from datumoj.eltiro.match_store import MatchResult, SQLiteMatchStore
from datumoj.eltiro.models import ConsumerConfig, SeriesProfile
from datumoj.eltiro.rematch import _digest, _ReverseIndex, refresh
from datumoj.eltiro.testing.fakes import FakeDemandRegistry, FakeProfileStore
from datumoj.eltiro.testing.samples import make_demand, make_match, make_profile, make_series
from datumoj.rikolto.testing.fakes import FakeCatalogStore, FakeChunkStore, FakeObservationStore
from datumoj.rikolto.testing.samples import make_observation


def test_profile_hash_excludes_only_generation():
    profile = make_profile()
    assert _digest(profile) == _digest(profile.model_copy(update={"generation": 2}))
    assert _digest(profile) != _digest(profile.model_copy(update={"unit": "USD"}))


def test_historical_series_index_uses_complete_identity():
    index = _ReverseIndex()
    demand = make_demand(indicators=[{"key": "gdp", "concept": "unrelated words"}])
    index.add(demand, [make_match(confirmation="rejected")], MatchResult([], [], False))
    profile = make_profile(names={"en": "Output total"})
    assert index.affected(profile) == {demand.id}
    different = profile.model_copy(update={"series": make_series(fixed_dimensions={"valuation": "constant"})})
    assert index.affected(different) == set()


def test_codes_positive_examples_and_preferred_sources_are_indexed():
    index = _ReverseIndex()
    demand = make_demand(indicators=[{"key": "gdp", "concept": "unrelated words", "examples": {
        "positive": ["NY.GDP.MKTP.CD"]}, "preferred_sources": ["jp-example"]}])
    index.add(demand, [], MatchResult([], [], False))
    assert index.affected(make_profile(names={"en": "Output total"})) == {demand.id}
    assert index.affected(make_profile(names={"en": "Output total"}, series=make_series(
        source_id="jp-example", indicator_code=None))) == {demand.id}


def test_generic_words_do_not_mark_a_demand_as_affected_but_a_real_word_does():
    index = _ReverseIndex()
    demand = make_demand(indicators=[{"key": "debt", "concept": "Total gross debt of the general government",
                                      "examples": {"positive": ["Net lending (+)/net borrowing (-), general government"]}}])
    index.add(demand, [], MatchResult([], [], False))
    generic = make_profile(names={"en": "Gross domestic product, total, government and general data"},
                           series=make_series(indicator_code=None))
    assert index.affected(generic) == set()
    # "debt" is a real word and "general government" is the listed term (a profile named just so is a hit).
    assert index.affected(make_profile(names={"en": "Consolidated debt"}, series=make_series(indicator_code=None))) == {
        demand.id}
    assert index.affected(make_profile(names={"en": "General government balance"},
                                       series=make_series(indicator_code=None))) == {demand.id}


@pytest.mark.parametrize("algorithm_changed", [False, True])
def test_a_result_made_by_another_matching_algorithm_is_not_carried(tmp_path, monkeypatch, algorithm_changed):
    consumer = ConsumerConfig.model_validate({
        "id": "example-consumer", "inbox": "inbox", "outbox": "outbox", "allowed_sources": ["intl-wdi"],
        "models": {"consumer": "example-consumer", "authorized_sources": ["intl-wdi"]}, "max_active_demands": 5})
    registry, profiles = FakeDemandRegistry(), FakeProfileStore()
    demand = make_demand()
    registry.register(demand)
    profile = make_profile(unit="USD")
    observations = FakeObservationStore()
    observations.write_table("intl-wdi", "gdp", [make_observation(
        "1", "1", source_id="intl-wdi", dataset_key="intl-wdi:synthetic", table_key="gdp", indicator="Nominal GDP",
        indicator_code="NY.GDP.MKTP.CD", dims=profile.series.fixed_dimensions, unit="USD", survey="synthetic",
        snapshot_sha256="ab" * 32, locator="row=1")])
    views = {"observations": observations, "catalog": FakeCatalogStore(), "chunks": FakeChunkStore()}
    options = {"deterministic": True, "vector": False}
    with SQLiteMatchStore(tmp_path) as store, SQLiteAlertStore(tmp_path) as alerts:
        for generation in (1, 2):
            profiles.write_generation(generation, [SeriesProfile.model_validate({**profile.model_dump(),
                                                                                "generation": generation})])
        # Generation 1 was matched by the previous algorithm version (when it changed), generation 2 is refreshed now.
        with monkeypatch.context() as old:
            if algorithm_changed:
                old.setattr(matching, "MATCH_ALGORITHM", matching.MATCH_ALGORITHM - 1)
            matching.match_demand(demand, 1, profiles=profiles, consumer=consumer, store=store, **views, **options)
        counts = refresh(2, 1, registry=registry, profiles=profiles, consumers={consumer.id: consumer}, store=store,
                         alerts=alerts, as_of=date(2026, 3, 1), **views, **options)
        # Nothing about the series changed; only the algorithm version decides between carrying and matching again.
        assert (counts.added, counts.modified, counts.deleted) == (0, 0, 0)
        assert (counts.rematched, counts.carried) == ((1, 0) if algorithm_changed else (0, 1))
        assert store.load_result(demand.id, 1, 2, matching._matching_config(
            demand, consumer, True, False, None, 10)[0]).records
