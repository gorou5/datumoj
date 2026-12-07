"""CHRYSANTHEMUM 302: revision_diff over a series whose code changes between releases (synthetic, offline)."""

from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from datumoj.eltiro.executor import RevisionChainError
from datumoj.eltiro.match_store import SQLiteMatchStore
from datumoj.eltiro.registry_store import SQLiteDemandRegistry
from datumoj.eltiro.testing.samples import make_demand, make_match, make_series
from tests.eltiro.test_executor import observation, outputs, publish, run, seed

OLD = {"source_id": "intl-wdi", "table_key": "gdp-old", "indicator_code": "OLD"}
NEW = {"source_id": "intl-wdi", "table_key": "gdp-new", "indicator_code": "NEW"}


def release(member, release_id, month, value, *, year=2020):
    return observation(value, table=member["table_key"], indicator_code=member["indicator_code"], year=year,
                       release=release_id, released_at=None if month is None else date(2026, month, 1))


def demand(*, chain=(OLD, NEW), revisions="all", operations=()):
    indicator = {"key": "gdp", "concept": "Nominal GDP", "unit": "USD"}
    if chain:
        indicator["revision_chains"] = [list(chain)]
    return make_demand(revisions=revisions, indicators=[indicator],
                       operations=[{"id": "revision", "op": "revision_diff", "input": "gdp"}, *operations])


def execute(root, batches, spec):
    store, registry = seed(root, batches)
    publish(store)
    with SQLiteMatchStore(root) as matches:
        for member in (OLD, NEW):
            series = make_series(table_key=member["table_key"], indicator_code=member["indicator_code"])
            matches.put(make_match(series=series, confirmation="confirmed"))
    return outputs(root, run(root, registry, spec))


def values(rows, symbol, year=2020):
    return [(r["release_id"], r["value"]) for r in sorted(rows, key=lambda r: r["release_id"])
            if r["symbol"] == symbol and r["period"].year == year]


# The code changes at the third release.
CHANGED = [[release(OLD, "R1", 1, "-4")], [release(OLD, "R2", 2, "-6")],
           [release(NEW, "R3", 3, "-12")], [release(NEW, "R4", 4, "-15")]]


@pytest.mark.parametrize("first,then", [(OLD, NEW), (NEW, OLD)])  # the baseline never depends on fetch order
def test_declared_chain_runs_across_the_code_change(tmp_path, first, then):
    batches = [[release(first, "R1", 1, "-4")], [release(first, "R2", 2, "-6")],
               [release(then, "R3", 3, "-12")], [release(then, "R4", 4, "-15")]]
    rows, citations, gaps = execute(tmp_path, batches, demand())
    assert values(rows, "revision") == [("R1", Decimal(0)), ("R2", Decimal(-2)), ("R3", Decimal(-8)),
                                        ("R4", Decimal(-11))]
    assert values(rows, "gdp") == [("R1", Decimal(-4)), ("R2", Decimal(-6)), ("R3", Decimal(-12)), ("R4", Decimal(-15))]
    assert not gaps
    cited = {c["citation_id"]: c["citation"]["inputs"] for c in citations}
    last = next(r for r in rows if r["symbol"] == "revision" and r["release_id"] == "R4")
    assert {(i["table_key"], i["release_id"]) for i in cited[last["citation_id"]]} == {
        (then["table_key"], "R4"), (first["table_key"], "R1")}


def test_without_a_declaration_each_code_keeps_its_own_baseline(tmp_path):
    rows, _, gaps = execute(tmp_path, CHANGED, demand(chain=()))
    assert values(rows, "revision") == [("R1", Decimal(0)), ("R2", Decimal(-2)), ("R3", Decimal(0)),
                                        ("R4", Decimal(-3))]
    assert not gaps


def test_latest_keeps_one_result_per_chain_ordered_by_release_date_not_table_position(tmp_path):
    batches = [[release(OLD, "R1", 1, "-4")], [release(OLD, "R2", 2, "-6")], [release(OLD, "R3", 3, "-7")],
               [release(NEW, "R4", 4, "-15")]]  # position 0 of its table, yet the newest release of the chain
    rows, _, _ = execute(tmp_path, batches, demand(revisions="latest"))
    assert values(rows, "revision") == [("R4", Decimal(-11))]
    assert values(rows, "gdp") == [("R3", Decimal(-7)), ("R4", Decimal(-15))]  # indicator rows stay per series


def test_later_operations_on_the_result_follow_the_chain(tmp_path):
    batches = [[release(OLD, "R1", 1, "-4", year=2019), release(OLD, "R1", 1, "-4")],
               [release(OLD, "R2", 2, "-5", year=2019), release(OLD, "R2", 2, "-6")],
               [release(NEW, "R3", 3, "-12")]]
    rows, _, _ = execute(tmp_path, batches, demand(
        operations=[{"id": "lagged", "op": "diff_lag", "input": "revision", "lag": 1}]))
    # R3: revision 2020 is -8; the latest 2019 revision published by then is the old code's -1.
    assert values(rows, "lagged")[-1] == ("R3", Decimal(-7))


def test_a_code_published_again_after_the_other_one_is_a_change_of_the_chain(tmp_path):
    batches = [[release(OLD, "R1", 1, "-4")], [release(NEW, "R2", 2, "-6")], [release(OLD, "R3", 3, "-4")]]
    rows, _, _ = execute(tmp_path, batches, demand())
    assert values(rows, "revision") == [("R1", Decimal(0)), ("R2", Decimal(-2)), ("R3", Decimal(0))]


def test_two_releases_of_one_code_on_the_same_day_are_not_a_conflict(tmp_path):
    batches = [[release(OLD, "R1", 1, "-4")], [release(OLD, "R2", 1, "-6")], [release(NEW, "R3", 3, "-12")]]
    rows, _, _ = execute(tmp_path, batches, demand())
    assert values(rows, "revision") == [("R1", Decimal(0)), ("R2", Decimal(-2)), ("R3", Decimal(-8))]


@pytest.mark.parametrize("revisions", ["all", "latest"])
@pytest.mark.parametrize("restated", ["-6", "-4"])  # -4: unchanged since R1, which "all" would otherwise drop
def test_two_codes_at_one_release_time_are_a_fixed_error(tmp_path, revisions, restated):
    batches = [[release(OLD, "R1", 1, "-4")], [release(OLD, "R2", 2, restated)], [release(NEW, "R3", 2, "-12")]]
    with pytest.raises(RevisionChainError, match=r"^revision_chain_conflict$"):
        execute(tmp_path, batches, demand(revisions=revisions))
    assert not list((tmp_path / "eltiro").glob("runs/*"))


def test_a_chain_without_release_dates_is_never_ordered_by_guess(tmp_path):
    batches = [[release(OLD, "R1", 1, "-4")], [release(NEW, None, None, "-6")]]  # like Eurostat: no id, no date
    with pytest.raises(RevisionChainError, match=r"^revision_chain_release_time_unknown$"):
        execute(tmp_path, batches, demand())


def test_declared_member_without_data_is_reported(tmp_path):
    typo = {**OLD, "table_key": "gdp-odl"}
    _, _, gaps = execute(tmp_path, CHANGED, demand(chain=(typo, NEW)))
    assert [(g["symbol"], g["reason"], g["table_key"]) for g in gaps] == [("gdp", "missing_baseline", "gdp-odl")]


def test_declaration_is_validated_and_absent_declarations_leave_the_demand_unchanged(tmp_path):
    plain = demand(chain=())
    assert "revision_chains" not in plain.model_dump()["indicators"][0]
    assert "revision_chains" not in plain.model_dump_json()
    with SQLiteDemandRegistry(tmp_path / "demands.sqlite3") as registry:
        registry.register(demand())
        assert registry.get("example-demand", 1) == demand()
    for chain in ([OLD], [OLD, OLD]):
        with pytest.raises(ValidationError):
            demand(chain=chain)
    indicator = {"key": "gdp", "concept": "Nominal GDP", "revision_chains": [[OLD, NEW], [NEW, {**NEW, "table_key": "x"}]]}
    with pytest.raises(ValidationError, match="duplicate revision chain member"):
        make_demand(indicators=[indicator])
