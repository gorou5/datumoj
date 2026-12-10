"""CHRYSANTHEMUM-405: incremental vector re-matching uses the candidate rules of full matching.

An excluded or dimension-conflicting series with the best cosine used to take the only top-k place on both sides of the
comparison in refresh, so a better eligible newcomer went unnoticed and the old match was carried.
"""

from datetime import date

import pytest

from datumoj.eltiro.alerts import SQLiteAlertStore
from datumoj.eltiro.match_store import SQLiteMatchStore
from datumoj.eltiro.matching import _matching_config, match_demand
from datumoj.eltiro.models import ConsumerConfig, MatchEvidence, content_hash
from datumoj.eltiro.rematch import refresh
from datumoj.eltiro.testing.fakes import FakeDemandRegistry, FakeProfileStore
from datumoj.eltiro.testing.samples import make_demand, make_profile
from datumoj.rikolto.testing.fakes import FakeCatalogStore, FakeChunkStore, FakeObservationStore

# Cosines against the query: x 1.0, b 0.8, a 0.5. No text shares a keyword with the query: recall is vector only.
VECTORS = {"query": [1.0, 0.0], "xray": [1.0, 0.0], "bravo": [0.8, 0.6], "alfa": [0.5, 0.75 ** 0.5]}


class Embedder:
    model, dim = "table", 2

    def embed(self, texts):
        return [VECTORS[text] for text in texts]


class Evidence:
    def __init__(self, *_):
        pass

    def for_profile(self, profile):
        return [MatchEvidence(profile_field="series", source_id=profile.series.source_id,
                              snapshot_sha256=content_hash(profile.series.table_key), locator="row=1")]


def profile(generation, name, source="intl-wdi", flow="M"):
    return make_profile(names={"en": name}, generation=generation, series={
        "source_id": source, "table_key": name, "indicator": name, "fixed_dimensions": {"flow": flow}})


@pytest.mark.parametrize("shadow", [{"source": "eu-data-europa"}, {"flow": "X"}],
                         ids=["excluded-source", "conflicting-dimension"])
def test_ineligible_series_do_not_hide_a_better_newcomer_from_refresh(tmp_path, monkeypatch, shadow):
    monkeypatch.setattr("datumoj.eltiro.matching._EvidenceReader", Evidence)
    monkeypatch.setattr("datumoj.eltiro.rematch._EvidenceReader", Evidence)
    sources = ["eu-data-europa", "intl-wdi"]
    consumer = ConsumerConfig.model_validate({
        "id": "example-consumer", "inbox": "inbox", "outbox": "outbox", "allowed_sources": sources,
        "match_excluded_sources": ["eu-data-europa"], "max_active_demands": 5,
        "models": {"consumer": "example-consumer", "authorized_sources": sources}})
    demand = make_demand(indicators=[{"key": "gdp", "concept": "query", "dimensions": {"flow": "M"}}], operations=[])
    registry, profiles = FakeDemandRegistry(), FakeProfileStore()
    registry.register(demand)
    profiles.write_generation(1, [profile(1, "xray", **shadow), profile(1, "alfa")])
    profiles.write_generation(2, [profile(2, "xray", **shadow), profile(2, "alfa"), profile(2, "bravo")])
    views = {"observations": FakeObservationStore(), "catalog": FakeCatalogStore(), "chunks": FakeChunkStore()}
    options = {"deterministic": False, "vector": True, "embedder": Embedder(), "k": 1}
    config = _matching_config(demand, consumer, False, True, Embedder(), 1)[0]
    with SQLiteMatchStore(tmp_path / "incremental") as store, SQLiteAlertStore(tmp_path / "incremental") as alerts:
        first = match_demand(demand, 1, profiles=profiles, consumer=consumer, store=store, **views, **options)
        assert [r.series.table_key for r in first.records] == ["alfa"]
        counts = refresh(2, 1, registry=registry, profiles=profiles, consumers={consumer.id: consumer}, store=store,
                         alerts=alerts, as_of=date(2026, 3, 1), **views, **options)
        incremental = store.load_result(demand.id, demand.version, 2, config)
    with SQLiteMatchStore(tmp_path / "full") as store:
        full = match_demand(demand, 2, profiles=profiles, consumer=consumer, store=store, **views, **options)
    assert [r.series.table_key for r in full.records] == ["bravo"]
    assert (counts.rematched, counts.carried) == (1, 0)
    assert incremental.records == full.records
