"""Matching at scale (WISTERIA-907): keyword-only hits are cut to MAX_K per indicator before any evidence is read.

On the real generations #004 had ~10^5 profiles and ten thousand keyword hits per indicator; reading evidence for
every hit ran past the workflow limit. Evidence reads are replaced by a counting stub here (the cut happens before
them); everything else is the real matcher on synthetic Japanese/Chinese profile names.
"""

import time

import pytest

from datumoj.eltiro import matching as matching_module
from datumoj.eltiro.match_store import SQLiteMatchStore, series_key
from datumoj.eltiro.matching import MAX_K, match_demand
from datumoj.eltiro.models import ConsumerConfig, MatchEvidence
from datumoj.eltiro.testing.fakes import FakeProfileStore
from datumoj.eltiro.testing.samples import make_demand, make_match, make_profile, make_series
from datumoj.rikolto.testing.fakes import FakeCatalogStore, FakeChunkStore, FakeObservationStore

COUNT = 20400  # profiles that share Japanese/Chinese bigrams with the concepts
OFFICIAL = ("ZZ.ALPHA", "ZZ.BETA", "ZZ.GAMMA")  # codes (a separator makes a code) that no profile name shares a word with
CONCEPT = "ZZ.CONCEPT"
NAMES = ("人口統計調査 第{n}表", "人口の推移 {n}", "統計表 {n}", "人口统计 年度{n}")


def consumer():
    return ConsumerConfig.model_validate({
        "id": "example-consumer", "inbox": "consumer/inbox", "outbox": "consumer/outbox",
        "allowed_sources": ["cn-stat", "jp-stat"], "models": {"consumer": "example-consumer",
        "authorized_sources": ["cn-stat", "jp-stat"]}, "max_active_demands": 5})


def profile(n, **changes):
    names = {"zh" if n % 4 == 3 else "ja": NAMES[n % 4].format(n=n)}
    series = make_series(source_id="cn-stat" if n % 4 == 3 else "jp-stat", table_key=f"t{n:05d}", indicator=f"i{n}",
                         indicator_code=None, fixed_dimensions={})
    return make_profile(series=series, names=names, generation=2, **changes)


def demand():
    return make_demand(indicators=[
        {"key": "pop", "concept": "人口統計", "examples": {"positive": [" ".join((*OFFICIAL, CONCEPT))]}},
        {"key": "move", "concept": "人口の推移"}])


@pytest.fixture
def reads(monkeypatch):
    calls = []

    def for_profile(self, p):  # the cut must happen before this
        calls.append(p.series.table_key)
        return [MatchEvidence(profile_field="series", source_id=p.series.source_id,
                              snapshot_sha256="ab" * 32, locator="row=1")]

    monkeypatch.setattr(matching_module._EvidenceReader, "for_profile", for_profile)
    return calls


def run(root, profiles, decided):
    with SQLiteMatchStore(root) as store:
        for p, confirmation in decided:
            store.put(make_match(
                demand_id="example-demand", indicator_key="pop", series=p.series, confirmation=confirmation,
                generation=1, evidence=[{"profile_field": "series", "source_id": p.series.source_id,
                                         "snapshot_sha256": "cd" * 32, "locator": "row=1"}]))
        started = time.perf_counter()
        result = match_demand(demand(), 2, profiles=profiles, consumer=consumer(), observations=FakeObservationStore(),
                              catalog=FakeCatalogStore(), chunks=FakeChunkStore(), store=store, vector=False)
        return result, time.perf_counter() - started


def test_twenty_thousand_profiles_read_a_bounded_number_of_evidence_and_repeat_exactly(tmp_path, reads, monkeypatch):
    plain = [profile(n) for n in range(COUNT)]
    official = [make_profile(series=make_series(source_id="jp-stat", table_key=f"official{i}", indicator=f"o{i}",
                                                indicator_code=code, fixed_dimensions={}),
                             names={"ja": f"公式 {i}"}, generation=2) for i, code in enumerate(OFFICIAL)]
    # A concept-code hit: only concept_ids (no indicator_code), and a name that shares no word with the demand.
    by_concept = make_profile(series=make_series(source_id="jp-stat", table_key="concept", indicator="c",
                                                 indicator_code=None, fixed_dimensions={}),
                              names={"ja": "概念"}, concept_ids=[{"scheme": "x", "code": CONCEPT}], generation=2)
    official.append(by_concept)
    # Low-ranked keyword hits (one shared bigram only) that carry a human decision in an earlier generation.
    decided = [(plain[1], "confirmed"), (plain[5], "rejected")]
    store = FakeProfileStore()
    store.write_generation(2, plain + official)

    first, seconds_first = run(tmp_path / "a", store, decided)
    reads_first = len(reads)
    reads.clear()
    second, seconds_second = run(tmp_path / "b", store, decided)  # a second, independent result store
    reads_second = len(reads)
    # Reference for the record only: the same input with the cut switched off (what matching did before 907).
    reads.clear()
    with monkeypatch.context() as patch:
        patch.setattr(matching_module, "MAX_K", 10**9)
        _, seconds_uncut = run(tmp_path / "c", store, decided)
    reads_uncut = len(reads)
    print(f"\nWISTERIA-907 scale: {COUNT + len(official)} profiles; with the cut {reads_first} evidence reads, "
          f"{seconds_first:.1f}s and {seconds_second:.1f}s; without it {reads_uncut} reads, {seconds_uncut:.1f}s "
          f"(stubbed reads, times not asserted)")
    assert reads_uncut > reads_first

    retained = len(official) + len(decided)  # official includes the concept-code profile
    assert reads_first == reads_second <= MAX_K * 2 + retained
    assert [r.model_dump() for r in first.records] == [r.model_dump() for r in second.records]
    assert first.missing_evidence == second.missing_evidence

    pop = [r for r in first.records if r.indicator_key == "pop"]
    keys = {r.series.table_key: r for r in pop}
    # Kept without taking a place: official code hits and series with a human decision.
    assert {f"official{i}" for i in range(3)} | {"concept"} <= keys.keys()
    assert keys["concept"].reason.startswith("concept code exact") and keys["concept"].confidence >= 0.85
    assert keys["t00001"].confirmation == "confirmed" and keys["t00005"].confirmation == "rejected"
    # The cut keeps the highest scores (3 shared bigrams: every fourth profile), ties by series identity.
    keyword = sorted(k for k, r in keys.items() if r.reason.startswith("keyword overlap") and "decision" not in r.reason)
    top = sorted((p for p in plain[::4]), key=lambda p: series_key(p.series))[:MAX_K]  # score ties: series identity
    assert keyword == sorted(p.series.table_key for p in top)
    # The cut count is on every record of the indicator, kept ones included; the other indicator had its own cut.
    ranked = COUNT - len(decided)
    assert all(f"cut to top {MAX_K} before reading evidence: {ranked - MAX_K} of {ranked} not read" in r.reason
               for r in pop)
    assert len([r for r in first.records if r.indicator_key == "move"]) == MAX_K


def test_keywords_are_cut_once_per_profile_and_once_per_indicator(tmp_path, reads, monkeypatch):
    calls = []
    original = matching_module._keywords
    monkeypatch.setattr(matching_module, "_keywords", lambda text: calls.append(text) or original(text))
    profiles = FakeProfileStore()
    profiles.write_generation(2, [profile(n) for n in range(40)])
    with SQLiteMatchStore(tmp_path) as matches:
        match_demand(demand(), 2, profiles=profiles, consumer=consumer(), observations=FakeObservationStore(),
                     catalog=FakeCatalogStore(), chunks=FakeChunkStore(), store=matches, vector=False)
    assert len(calls) == 40 + 2  # profiles + indicators (it was profiles x indicators + indicators)


def test_algorithm_version_is_three():
    assert matching_module.MATCH_ALGORITHM == 3  # 907: the cut changes which candidates exist, so old results are not reused


def test_cut_order_is_score_then_preferred_source_then_series_identity(tmp_path, reads, monkeypatch):
    monkeypatch.setattr(matching_module, "MAX_K", 2)
    one = make_demand(indicators=[{"key": "pop", "concept": "人口統計", "preferred_sources": ["cn-stat"]}])
    mix = [make_profile(series=make_series(source_id=s, table_key=t, indicator=t, indicator_code=None,
                                           fixed_dimensions={}), names={"ja": name}, generation=2)
           for s, t, name in (("jp-stat", "a", "人口統計"), ("jp-stat", "b", "人口統計"), ("jp-stat", "c", "人口統計"),
                              ("cn-stat", "z", "人口統計"), ("jp-stat", "d", "人口"))]
    store = FakeProfileStore()
    store.write_generation(2, mix)
    with SQLiteMatchStore(tmp_path) as matches:
        result = match_demand(one, 2, profiles=store, consumer=consumer(), observations=FakeObservationStore(),
                              catalog=FakeCatalogStore(), chunks=FakeChunkStore(), store=matches, vector=False, k=1)
    # z (preferred +0.02) first, then a (same score as b and c, earlier identity); d scores lower; b, c, d are cut.
    assert sorted(reads) == ["a", "z"]
    assert [r.series.table_key for r in result.records] == ["z", "a"]
    assert all("cut to top 2 before reading evidence: 3 of 5 not read" in r.reason for r in result.records)
