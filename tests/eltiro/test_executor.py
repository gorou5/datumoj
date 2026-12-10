"""Synthetic offline retained generations; execution never reads online stores."""

import json
from contextlib import contextmanager
from datetime import date
from decimal import Decimal

import pyarrow.parquet as pq
import pytest

from datumoj.eltiro import executor
from datumoj.eltiro.executor import ExecutionError, execute_demand
from datumoj.eltiro.match_store import SQLiteMatchStore
from datumoj.eltiro.models import ConsumerConfig
from datumoj.eltiro.profile_store import SQLiteProfileStore
from datumoj.eltiro.testing.samples import make_demand, make_match, make_series
from datumoj.rikolto.core.models import SnapshotOrder, StoreCopy
from datumoj.rikolto.store.catalog import SqliteCatalogStore
from datumoj.rikolto.store.chunks import SqliteChunkStore
from datumoj.rikolto.store.observations import DuckDBObservationStore, retain_generation
from datumoj.rikolto.testing.fakes import FakeRegistry
from datumoj.rikolto.testing.samples import T0, make_dataset, make_observation, make_spec, make_state_generation, sha


def observation(value="10", *, source="intl-wdi", table="gdp", year=2020, release="R1", **changes):
    return make_observation(
        changes.pop("obs_id", f"obs-{year}"), value, source_id=source, table_key=table,
        dataset_key=f"{source}:{table}", indicator=changes.pop("indicator", "Nominal GDP"),
        indicator_code=changes.pop("indicator_code", "NY.GDP.MKTP.CD"), dims=changes.pop("dims", {"valuation": "current"}),
        unit=changes.pop("unit", "USD"), area_code=changes.pop("area_code", "JPN"),
        time_start=date(year, 1, 1), time_end=date(year, 12, 31), release_id=release,
        released_at=changes.pop("released_at", date(2026, 1, 1)),
        snapshot_sha256=changes.pop("snapshot_sha256", sha(f"{source}-{table}-{release}".encode())), **changes)


def seed(root, batches, *, metadata=None):
    """Each batch is one exact table publication, in persisted SnapshotOrder."""
    root.mkdir(parents=True, exist_ok=True)
    store = DuckDBObservationStore(root)
    datasets = {}
    for seq, batch in enumerate(batches, 1):
        first = batch[0]
        datasets[first.dataset_key] = make_dataset(first.dataset_key, first.indicator, extras={
            "area_code_scheme": "ISO3166-1-alpha3", "language": "en",
            "scale": {"multiplier": 1, "evidence": "Synthetic source units"}, **(metadata or {}),
        })
        store.write_table(first.source_id, first.table_key, batch, SnapshotOrder(fetched_at=T0, seq=seq))
    catalog = SqliteCatalogStore(root / "catalog.sqlite")
    catalog.upsert(list(datasets.values()))
    catalog.close()
    SqliteChunkStore(root / "chunks.sqlite").close()
    sources = sorted({batch[0].source_id for batch in batches})
    return store, FakeRegistry([make_spec(s) for s in sources])


def publish(store, generation=1):
    paths = [store.root / "catalog.sqlite", store.root / "chunks.sqlite",
             *sorted((store.root / "parquet").glob("*/*.parquet"))]
    copies = []
    for path in paths:
        digest = sha(path.read_bytes())
        copies.append(StoreCopy(name=path.relative_to(store.root).as_posix(), key=f"copies/sha256/{digest}",
                                sha256=digest, size_bytes=path.stat().st_size,
                                format="sqlite" if path.suffix == ".sqlite" else "parquet"))
    generation = make_state_generation(generation).model_copy(update={"stores": copies})
    return retain_generation(store.root, generation.model_dump_json().encode(), store.root)


def consumer(sources=("intl-wdi",), **changes):
    return ConsumerConfig.model_validate({
        "id": "example-consumer", "inbox": "consumer/inbox", "outbox": "consumer/outbox",
        "allowed_sources": sources, "models": {"consumer": "example-consumer", "authorized_sources": sorted(sources)},
        "max_active_demands": 10, **changes,
    })


def run(root, registry, demand=None, **kwargs):
    sources = tuple(s.id for s in registry.all())
    return execute_demand(demand or make_demand(indicators=[{"key": "gdp", "concept": "NY.GDP.MKTP.CD", "unit": "USD"}]),
                          data_root=root, registry=registry, consumer=consumer(sources), **kwargs)


def outputs(root, record):
    path = root / "eltiro/runs" / record["run_id"]
    return (pq.read_table(path / "data.parquet").to_pylist(), json.loads((path / "citations.json").read_bytes()),
            json.loads((path / "gaps.json").read_bytes()))


def test_end_to_end_numeric_values_come_only_from_checked_sql_and_no_write_interfaces(tmp_path, monkeypatch):
    store, registry = seed(tmp_path, [[observation("123.45")]])
    token = publish(store)
    real_open = executor.open_generation_views
    calls = []

    @contextmanager
    def opened(root, fixed):
        with real_open(root, fixed) as views:
            query = views.observations.query_readonly

            def tracked(sql, *args, **kwargs):
                assert kwargs["generation_token"] == token
                calls.append(sql)
                result = query(sql, *args, **kwargs)
                # Poison the metadata/provenance numeric values. Results must use SQL rows.
                return result.model_copy(update={"provenance": [r.model_copy(update={"value": Decimal(999999)})
                                                                 for r in result.provenance]})

            monkeypatch.setattr(views.observations, "query_readonly", tracked)
            for name in ("write_table", "import_release"):
                monkeypatch.setattr(views.observations, name, lambda *a, **k: pytest.fail("Rikolto write"))
            monkeypatch.setattr(views.catalog, "upsert", lambda *a, **k: pytest.fail("Rikolto write"))
            monkeypatch.setattr(views.chunks, "put_document", lambda *a, **k: pytest.fail("Rikolto write"))
            yield views

    monkeypatch.setattr(executor, "open_generation_views", opened)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    record = run(tmp_path, registry)
    rows, citations, gaps = outputs(tmp_path, record)
    assert [r["value"] for r in rows] == [Decimal("123.45")]
    assert not gaps and calls and record["generation_token"] == token
    assert citations[0]["citation"]["inputs"][0] == {
        "source_id": "intl-wdi", "table_key": "gdp", "obs_id": "obs-2020",
        "snapshot_sha256": observation().snapshot_sha256, "release_id": "R1"}
    assert all(p.read_bytes() == contents for p, contents in before.items())
    assert not (tmp_path / "consumer").exists()


def test_full_series_identity_filters_same_obs_id_across_tables_indicators_and_dimensions(tmp_path):
    batch = [observation("10", obs_id="same"), observation("999", obs_id="other-dim", dims={"valuation": "constant"}),
             observation("888", obs_id="other-code", indicator_code="OTHER")]
    store, registry = seed(tmp_path, [batch, [observation("777", table="other", obs_id="same", indicator="Other")]])
    publish(store)
    # Carry a human rejection for each otherwise lexical candidate.
    with SQLiteMatchStore(tmp_path) as matches:
        matches.put(make_match(series=make_series(table_key="other", indicator="Other"), confirmation="rejected"))
        matches.put(make_match(series=make_series(fixed_dimensions={"valuation": "constant"}), confirmation="rejected"))
    record = run(tmp_path, registry)
    rows, citations, _ = outputs(tmp_path, record)
    assert [r["value"] for r in rows] == [Decimal(10)]
    assert all(c["citation"]["inputs"][0]["table_key"] == "gdp" for c in citations)


def test_rows_carrying_their_own_time_period_form_one_series(tmp_path):
    # SDMX sources (Eurostat) keep TIME_PERIOD in dims; it must not split the series.
    dims = {"valuation": "current"}
    batch = [observation(str(10 + year - 2020), year=year, obs_id=f"y{year}", time_label=str(year),
                         dims=dims | {"TIME_PERIOD": str(year)}) for year in (2020, 2021, 2022)]
    # Same table, but TIME_PERIOD is not the row's own period: a different series, never mixed in.
    batch.append(observation("999", year=2023, obs_id="base", time_label="2023", dims=dims | {"TIME_PERIOD": "2015"}))
    store, registry = seed(tmp_path, [batch])
    publish(store)
    record = run(tmp_path, registry)
    rows, citations, _ = outputs(tmp_path, record)
    by_series = {}
    for row in rows:
        by_series.setdefault(json.loads(row["series"])["fixed_dimensions"].get("TIME_PERIOD"), []).append(
            (row["period"].year, row["value"]))
    assert by_series == {None: [(2020, Decimal(10)), (2021, Decimal(11)), (2022, Decimal(12))],
                         "2015": [(2023, Decimal(999))]}
    cited = {c["citation_id"]: c["citation"]["inputs"][0]["obs_id"] for c in citations}
    assert sorted(cited[r["citation_id"]] for r in rows) == ["base", "y2020", "y2021", "y2022"]


def test_pending_and_rejected_never_compute_confirmed_can_compute(tmp_path):
    store, registry = seed(tmp_path, [[observation()]])
    publish(store)
    demand = make_demand()  # lexical match alone needs human confirmation
    first = run(tmp_path, registry, demand)
    assert outputs(tmp_path, first)[0] == []
    assert "pending_confirmation" in {g["reason"] for g in outputs(tmp_path, first)[2]}
    with SQLiteMatchStore(tmp_path) as matches:
        matches.set_confirmation(demand.id, 1, "gdp", make_series(), 1, "confirmed")
    second = run(tmp_path, registry, demand)
    assert len(outputs(tmp_path, second)[0]) == 1
    with SQLiteMatchStore(tmp_path) as matches:
        matches.set_confirmation(demand.id, 1, "gdp", make_series(), 1, "rejected")
    third = run(tmp_path, registry, demand)
    assert outputs(tmp_path, third)[0] == []


def test_all_releases_exact_same_day_dedup_and_revision_against_first(tmp_path):
    batches = [[observation(value, release=release)] for value, release in [("10", "R1"), ("12", "R2"),
                                                                                        ("12", "R3"), ("15", "R4")]]
    store, registry = seed(tmp_path, batches)
    token = publish(store)
    demand = make_demand(revisions="all", indicators=[{"key": "gdp", "concept": "NY.GDP.MKTP.CD", "unit": "USD"}],
                         align={"keys": ["country", "year", "release"], "require_same_unit": True},
                         operations=[{"id": "revision", "op": "revision_diff", "input": "gdp"}])
    record = run(tmp_path, registry, demand, generation_token=token)
    rows, citations, _ = outputs(tmp_path, record)
    assert [(r["release_id"], r["value"]) for r in rows if r["symbol"] == "revision"] == [
        ("R1", Decimal(0)), ("R2", Decimal(2)), ("R4", Decimal(5))]
    assert {obs["release_id"] for obs in citations[-1]["citation"]["inputs"]} == {"R1", "R4"}
    assert citations[-1]["citation"]["operation_chain"][0]["op"] == "revision_diff"


@pytest.mark.parametrize("metadata,changes,reason", [
    ({"scale": None}, {}, "unconfirmed_scale"),
    ({"area_code_scheme": None}, {"area_code": "ZZZ"}, "unknown_area_scheme"),
    ({"area_code_scheme": "ISO3166-1-alpha3"}, {"area_code": "ZZZ"}, "no_matching_observations"),
    ({}, {"granularity": "month"}, "frequency_mismatch"),
])
def test_safe_gaps(tmp_path, metadata, changes, reason):
    store, registry = seed(tmp_path, [[observation(**changes)]], metadata=metadata)
    publish(store)
    demand = make_demand(indicators=[{"key": "gdp", "concept": "NY.GDP.MKTP.CD", "unit": "USD"}],
                         operations=[{"id": "units", "op": "rescale", "input": "gdp", "target_scale": 1}])
    rows, _, gaps = outputs(tmp_path, run(tmp_path, registry, demand))
    assert all(r["value"] is None for r in rows if r["symbol"] == "units")
    assert reason in {g["reason"] for g in gaps}


@pytest.mark.parametrize("scheme,expected", [("ISO3166-1-alpha3", None), (None, "unknown_area_scheme")])
def test_series_with_more_areas_than_the_cap_needs_a_declared_scheme(tmp_path, scheme, expected):
    rows = [observation(obs_id=f"obs-{i}", area_code=f"Z{i:04d}") for i in range(257)]
    rows.append(observation(obs_id="obs-jpn", area_code="JPN"))
    store, registry = seed(tmp_path, [rows], metadata={"area_code_scheme": scheme})
    publish(store)
    data, _, gaps = outputs(tmp_path, run(tmp_path, registry))
    if expected is None:
        assert [r["value"] for r in data] == [Decimal(10)] and not gaps
    else:
        assert expected in {g["reason"] for g in gaps}


def test_explicit_rescale_and_source_spread_with_full_citations(tmp_path):
    store, registry = seed(tmp_path, [[observation("10")], [observation("20", source="intl-oecd")]])
    publish(store)
    demand = make_demand(indicators=[{"key": "gdp", "concept": "NY.GDP.MKTP.CD", "unit": "USD", "min_sources": 2}],
                         operations=[{"id": "units", "op": "rescale", "input": "gdp", "target_scale": 1},
                                     {"id": "spread", "op": "source_spread", "input": "units"}])
    record = run(tmp_path, registry, demand)
    rows, citations, gaps = outputs(tmp_path, record)
    assert not gaps
    spreads = [r for r in rows if r["symbol"] == "spread"]
    assert {r["value"] for r in spreads} == {Decimal(-5), Decimal(5)}
    assert {r["spread_range"] for r in spreads} == {Decimal(10)}
    assert len(citations[-1]["citation"]["inputs"]) == 2
    assert all(c["steps"][0]["details"]["evidence"] == "Synthetic source units" for c in citations if c["steps"])


def test_units_not_aligned_and_source_notes_retained(tmp_path):
    store, registry = seed(tmp_path, [[observation(None, note="秘匿")], [observation("20", source="intl-oecd", unit="EUR")]])
    publish(store)
    demand = make_demand(indicators=[{"key": "gdp", "concept": "NY.GDP.MKTP.CD"}],
                         operations=[{"id": "spread", "op": "source_spread", "input": "gdp"}])
    with SQLiteMatchStore(tmp_path) as matches:
        for source in ("intl-wdi", "intl-oecd"):
            matches.put(make_match(series=make_series(source_id=source), confirmation="confirmed",
                                   evidence=[{"profile_field": "series", "source_id": source,
                                              "snapshot_sha256": "ab" * 32, "locator": "row=1"}]))
    rows, _, gaps = outputs(tmp_path, run(tmp_path, registry, demand))
    assert any(r["note"] == "秘匿" and r["value"] is None for r in rows)
    assert all(r["value"] is None for r in rows if r["symbol"] == "spread")
    assert "unit_mismatch" in {g["reason"] for g in gaps}


def test_temporal_operations_calendar_windows_forward_references_and_binary_chains(tmp_path):
    store, registry = seed(tmp_path, [[observation(str(v), year=y) for y, v in [(2018, 1), (2019, 2), (2020, 4), (2022, 8)]]])
    publish(store)
    operations = [
        {"id": "twice", "op": "diff", "left": "delta", "right": "delta", "sign": "plus"},
        {"id": "delta", "op": "diff_lag", "input": "gdp", "lag": 1},
        {"id": "growth", "op": "growth_rate", "input": "gdp", "lag": 1},
        {"id": "average", "op": "moving_average", "input": "gdp", "window": 2},
        {"id": "corr", "op": "lead_lag_corr", "left": "gdp", "right": "gdp", "lag": 1, "window": 2},
        {"id": "mirror", "op": "mirror_diff", "left": "gdp", "right": "average"},
        {"id": "residual", "op": "residual", "left": "gdp", "right": "average"},
        {"id": "ratio", "op": "ratio", "left": "gdp", "right": "delta"},
    ]
    demand = make_demand(indicators=[{"key": "gdp", "concept": "NY.GDP.MKTP.CD", "unit": "USD"}], operations=operations)
    rows, citations, _gaps = outputs(tmp_path, run(tmp_path, registry, demand))
    values = {(r["symbol"], r["period"].year): r["value"] for r in rows}
    assert values["delta", 2020] == 2 and values["growth", 2020] == 100
    assert values["average", 2020] == 3 and values["corr", 2020] == 1
    assert values["twice", 2020] == 4 and values["ratio", 2020] == 2
    assert values["residual", 2020] == 1
    # mirror_diff pairs by reporter and partner (CHRYSANTHEMUM-304): these series have no partner dimension.
    assert values["mirror", 2020] is None
    assert "partner_unmapped" in {g["reason"] for g in _gaps if g["symbol"] == "mirror"}
    assert values["delta", 2022] is None  # Do not bridge the absent 2021.
    assert values["average", 2022] is None and values["corr", 2022] is None
    row = next(r for r in rows if r["symbol"] == "twice" and r["period"].year == 2020)
    citation = next(c["citation"] for c in citations if c["citation_id"] == row["citation_id"])
    assert {i["obs_id"] for i in citation["inputs"]} == {"obs-2019", "obs-2020"}
    assert [o["id"] for o in citation["operation_chain"]] == ["delta", "twice"]


def test_latest_revision_diff_still_uses_first_release_as_baseline(tmp_path):
    store, registry = seed(tmp_path, [[observation("10")], [observation("12", release="R2")],
                                    [observation("12", release="R3")]])
    publish(store)
    demand = make_demand(indicators=[{"key": "gdp", "concept": "NY.GDP.MKTP.CD", "unit": "USD"}],
                         operations=[{"id": "revision", "op": "revision_diff", "input": "gdp"}])
    rows, citations, _ = outputs(tmp_path, run(tmp_path, registry, demand))
    assert [(r["symbol"], r["release_id"], r["value"]) for r in rows] == [
        ("gdp", "R3", Decimal(12)), ("revision", "R3", Decimal(2))]
    assert {i["release_id"] for i in citations[-1]["citation"]["inputs"]} == {"R1", "R3"}


@pytest.mark.parametrize("code,scheme", [("JP", "ISO3166-1-alpha2"), ("392", "ISO3166-1-numeric")])
def test_declared_iso_schemes_align_to_demand_alpha3(tmp_path, code, scheme):
    store, registry = seed(tmp_path, [[observation(area_code=code)]], metadata={"area_code_scheme": scheme})
    publish(store)
    rows, _, gaps = outputs(tmp_path, run(tmp_path, registry))
    assert len(rows) == 1 and rows[0]["country"] == "JPN" and not gaps


@pytest.mark.parametrize("code,expected", [("EL", "GRC"), ("GR", None)])
def test_source_declared_eurostat_geo_maps_el_to_grc_and_not_gr(tmp_path, code, expected):
    # The declaration is on the source (scope), the dataset declares nothing.
    store, _ = seed(tmp_path, [[observation(area_code=code)]], metadata={"area_code_scheme": None})
    publish(store)
    registry = FakeRegistry([make_spec("intl-wdi", scope={"area_code_scheme": "Eurostat-geo"})])
    demand = make_demand(entities={"countries": ["GRC"]},
                         indicators=[{"key": "gdp", "concept": "NY.GDP.MKTP.CD", "unit": "USD"}])
    rows, _, gaps = outputs(tmp_path, run(tmp_path, registry, demand))
    if expected:
        assert [(r["country"], r["value"]) for r in rows] == [(expected, Decimal(10))] and not gaps
    else:
        assert not rows and "no_matching_observations" in {g["reason"] for g in gaps}


@pytest.mark.parametrize("scheme,codes,country,kept", [
    ("UN-Comtrade", ("842", "840"), "USA", "842"),  # 840 is ISO's USA, not Comtrade's
    ("JP-estat-area", ("00000", "13000"), "JPN", "00000"),  # a prefecture is never read as the country
])
def test_source_declared_area_scheme_reads_only_its_own_country_code(tmp_path, scheme, codes, country, kept):
    rows_in = [observation(str(n), area_code=code, obs_id=code) for n, code in enumerate(codes, 1)]
    store, _ = seed(tmp_path, [rows_in], metadata={"area_code_scheme": None})
    publish(store)
    registry = FakeRegistry([make_spec("intl-wdi", scope={"area_code_scheme": scheme})])
    demand = make_demand(entities={"countries": [country]},
                         indicators=[{"key": "gdp", "concept": "NY.GDP.MKTP.CD", "unit": "USD"}])
    rows, _, gaps = outputs(tmp_path, run(tmp_path, registry, demand))
    assert [(r["country"], r["value"]) for r in rows] == [(country, Decimal(codes.index(kept) + 1))] and not gaps


def test_model_suggested_scale_is_not_source_confirmation(tmp_path):
    store, registry = seed(tmp_path, [[observation()]])
    publish(store)
    demand = make_demand(indicators=[{"key": "gdp", "concept": "NY.GDP.MKTP.CD", "unit": "USD"}],
                         operations=[{"id": "units", "op": "rescale", "input": "gdp", "target_scale": 1}])
    run(tmp_path, registry, demand)
    with SQLiteProfileStore(tmp_path) as profiles:
        profiles.write_generation(1, [p.model_copy(update={"model_generated_fields": ["scale"]}) for p in profiles.list(1)])
    rows, _, gaps = outputs(tmp_path, run(tmp_path, registry, demand))
    assert next(r["value"] for r in rows if r["symbol"] == "units") is None
    assert "unconfirmed_scale" in {g["reason"] for g in gaps}


IMF_USD = ("5189197544000", "USD")  # full value, unit as the IMF SDMX UNIT column writes it
WDI_USD = ("5189197000000", "current US$")  # full value, unit as configured for NY.GDP.MKTP.CD
OECD_USD = ("5189197.544", "USD_EXC ×10^6")  # UNIT_MULT=6: the value is in millions, unit text carries the suffix
FULL = {"multiplier": 1.0, "evidence": "Synthetic: values are full values"}
MILLIONS = {"multiplier": 1000000.0, "evidence": "Synthetic: UNIT_MULT=6"}
RESCALE_SPREAD = [{"id": "units", "op": "rescale", "input": "gdp", "target_scale": 1},
                  {"id": "spread", "op": "source_spread", "input": "units"}]


def reconcile(tmp_path, rows, scales, operations=RESCALE_SPREAD):
    """Confirmed bindings for one GDP series per source; rows/scales are keyed by source id."""
    store, registry = seed(tmp_path, [[observation(value, source=source, unit=unit)] for source, (value, unit) in rows.items()])
    catalog = SqliteCatalogStore(tmp_path / "catalog.sqlite")
    catalog.upsert([make_dataset(f"{source}:gdp", "Nominal GDP", extras={
        "area_code_scheme": "ISO3166-1-alpha3", "language": "en", "scale": scales.get(source)}) for source in rows])
    catalog.close()
    publish(store)
    with SQLiteMatchStore(tmp_path) as matches:
        for source in rows:
            matches.put(make_match(series=make_series(source_id=source), confirmation="confirmed",
                                   evidence=[{"profile_field": "series", "source_id": source,
                                              "snapshot_sha256": "ab" * 32, "locator": "row=1"}]))
    demand = make_demand(indicators=[{"key": "gdp", "concept": "NY.GDP.MKTP.CD"}], operations=operations)
    return outputs(tmp_path, run(tmp_path, registry, demand))


def test_rescale_then_source_spread_across_imf_wdi_and_oecd_units(tmp_path):
    # Three sources, three unit spellings: IMF "USD", WDI "current US$", OECD "USD_EXC ×10^6" (in millions).
    rows, citations, gaps = reconcile(tmp_path, {"intl-imf-weo": IMF_USD, "intl-wdi": WDI_USD, "intl-oecd": OECD_USD},
                                      {"intl-imf-weo": FULL, "intl-wdi": FULL, "intl-oecd": MILLIONS})
    assert not gaps
    units = {r["source"]: r["value"] for r in rows if r["symbol"] == "units"}
    assert units == {"intl-imf-weo": Decimal(5189197544000), "intl-wdi": Decimal(5189197000000),
                     "intl-oecd": Decimal(5189197544000)}  # 5189197.544 x 10^6, by hand
    # Sorted full values: 5189197000000, 5189197544000, 5189197544000 -> median 5189197544000, range 544000.
    spreads = {r["source"]: r for r in rows if r["symbol"] == "spread"}
    assert {s: r["value"] for s, r in spreads.items()} == {
        "intl-imf-weo": Decimal(0), "intl-wdi": Decimal(-544000), "intl-oecd": Decimal(0)}
    assert {r["spread_range"] for r in spreads.values()} == {Decimal(544000)}
    assert {r["source"]: r["value"] for r in rows if r["symbol"] == "gdp"} == {  # the inputs themselves are untouched
        "intl-imf-weo": Decimal(IMF_USD[0]), "intl-wdi": Decimal(WDI_USD[0]), "intl-oecd": Decimal(OECD_USD[0])}
    assert len(citations[-1]["citation"]["inputs"]) == 3


def test_unit_missing_from_the_table_is_still_a_unit_mismatch(tmp_path):
    # "US dollars" is not a listed WDI spelling: it is compared as written, so it differs from IMF "USD".
    rows, _, gaps = reconcile(tmp_path, {"intl-imf-weo": IMF_USD, "intl-wdi": ("5189197000000", "US dollars")},
                              {"intl-imf-weo": FULL, "intl-wdi": FULL})
    assert "unit_mismatch" in {g["reason"] for g in gaps}
    assert all(r["value"] is None for r in rows if r["symbol"] == "spread")


def test_oecd_suffix_is_only_ignored_when_its_scale_is_declared(tmp_path):
    # No declared scale: the OECD value cannot be rescaled and "USD_EXC ×10^6" is not "USD" for the spread.
    rows, _, gaps = reconcile(tmp_path, {"intl-imf-weo": IMF_USD, "intl-oecd": OECD_USD}, {"intl-imf-weo": FULL})
    assert "unconfirmed_scale" in {g["reason"] for g in gaps}
    assert next(r["value"] for r in rows if r["symbol"] == "units" and r["source"] == "intl-oecd") is None
    assert all(r["value"] is None for r in rows if r["symbol"] == "spread")


def test_different_declared_scales_without_rescale_are_a_scale_mismatch(tmp_path):
    # The units agree once the OECD suffix is dropped; the magnitudes do not, so only rescale may bridge them.
    rows, _, gaps = reconcile(tmp_path, {"intl-imf-weo": IMF_USD, "intl-oecd": OECD_USD},
                              {"intl-imf-weo": FULL, "intl-oecd": MILLIONS},
                              [{"id": "spread", "op": "source_spread", "input": "gdp"}])
    reasons = {g["reason"] for g in gaps}
    assert "scale_mismatch" in reasons and "unit_mismatch" not in reasons
    assert all(r["value"] is None for r in rows if r["symbol"] == "spread")


def test_same_currency_code_written_by_both_sources_is_still_one_unit(tmp_path):
    # OECD's "JPY" reads as Japan's XDC; a second source writing "JPY" must not become a mismatch because of that.
    rows, _, gaps = reconcile(tmp_path, {"intl-wdi": ("30", "JPY"), "intl-oecd": ("10", "JPY")},
                              {"intl-wdi": FULL, "intl-oecd": FULL},
                              [{"id": "spread", "op": "source_spread", "input": "gdp"}])
    assert not gaps
    assert {r["value"] for r in rows if r["symbol"] == "spread"} == {Decimal(-10), Decimal(10)}


def test_large_window_fails_without_dropping_required_citations(tmp_path):
    # Contract conflict: MovingAverage.window <= 1200 but CitationEntry.inputs <= 256.
    # Preserve fail-closed behavior while the task owner resolves the contract.
    store, registry = seed(tmp_path, [[observation("1", year=y) for y in range(1700, 1957)]])
    publish(store)
    demand = make_demand(period={"from": "1700", "to": "1956", "frequency": "annual"},
                         indicators=[{"key": "gdp", "concept": "NY.GDP.MKTP.CD", "unit": "USD"}],
                         operations=[{"id": "average", "op": "moving_average", "input": "gdp", "window": 257}])
    with pytest.raises(ExecutionError):
        run(tmp_path, registry, demand)
    assert not (tmp_path / "eltiro/runs").exists()


def test_checked_reads_and_run_sequence_use_the_batch_timeout_and_a_timeout_still_propagates(tmp_path, monkeypatch):
    from datumoj.eltiro.contracts import BATCH_QUERY_TIMEOUT_S
    from datumoj.rikolto.core.contracts import QueryTimeout

    store, registry = seed(tmp_path, [[observation("5")]])
    publish(store)
    real_open, timeouts, statements = executor.open_generation_views, [], []
    seconds = [BATCH_QUERY_TIMEOUT_S - 1]

    @contextmanager
    def opened(root, fixed):
        with real_open(root, fixed) as views:
            query = views.observations.query_readonly

            def tracked(sql, max_rows=1000, timeout_s=10, **kwargs):
                timeouts.append(timeout_s)
                statements.append(sql)
                if seconds[0] > timeout_s:
                    raise QueryTimeout("timeout")
                return query(sql, max_rows, timeout_s, **kwargs)

            monkeypatch.setattr(views.observations, "query_readonly", tracked)
            yield views

    monkeypatch.setattr(executor, "open_generation_views", opened)
    run(tmp_path, registry)  # no profiles yet: validate, profiles, matching, describe and series reads
    assert set(timeouts) == {BATCH_QUERY_TIMEOUT_S}
    assert any("ORDER BY time_start,area_code,obs_id" in s for s in statements)  # series read
    assert any("GROUP BY source_id,table_key" in s for s in statements)  # describe
    assert any("WHERE false" in s for s in statements)  # validate
    assert executor.CheckedObservations.query_readonly.__defaults__[1] == BATCH_QUERY_TIMEOUT_S
    before = len(timeouts)
    seconds[0] = BATCH_QUERY_TIMEOUT_S + 1
    with pytest.raises(ExecutionError):  # the public boundary maps the timeout to its fixed error
        run(tmp_path, registry)
    assert len(timeouts) == before + 1 and timeouts[-1] == BATCH_QUERY_TIMEOUT_S  # validate hit the timeout


def trade(reporter, partner, value, flow, *, release="R1", released_at=date(2026, 1, 1), **dims):
    """One 2020 row of a bilateral series; one table per reporter, partner None leaves the dimension out."""
    return observation(value, table=f"t{reporter}", release=release, released_at=released_at, indicator="Trade",
                       indicator_code=flow, area_code=reporter, obs_id="-".join([reporter, flow, *dims.values()]),
                       snapshot_sha256=sha(f"{reporter}-{release}-{value}".encode()),
                       dims=dims | ({} if partner is None else {"partner": partner}))


def mirrored(tmp_path, publications, *, scheme="UN-Comtrade", revisions="latest", extra=(), call=execute_demand):
    """Confirm every published series (flow X: exports, M: imports) and run mirror = exports - imports."""
    store, _ = seed(tmp_path, publications, metadata={"area_code_scheme": None})
    publish(store)
    with SQLiteMatchStore(tmp_path) as matches:
        for row in {(o.table_key, o.indicator_code, json.dumps(o.dims)): o for b in publications for o in b}.values():
            matches.put(make_match(
                indicator_key="exports" if row.indicator_code == "X" else "imports", confirmation="confirmed",
                series=make_series(table_key=row.table_key, indicator="Trade", indicator_code=row.indicator_code,
                                   fixed_dimensions=row.dims),
                evidence=[{"profile_field": "series", "source_id": "intl-wdi", "snapshot_sha256": "ab" * 32,
                           "locator": "row=1"}]))
    demand = make_demand(
        entities={"countries": ["JPN", "USA"]}, revisions=revisions, align={"keys": ["year", "source"]},
        # The concept names the series (matching must propose them); only the confirmed ones bind.
        indicators=[{"key": "exports", "concept": "Trade"}, {"key": "imports", "concept": "Trade"}],
        operations=[{"id": "mirror", "op": "mirror_diff", "left": "exports", "right": "imports"}, *extra])
    registry = FakeRegistry([make_spec("intl-wdi", **({"scope": {"area_code_scheme": scheme}} if scheme else {}))])
    record = call(demand, data_root=tmp_path, registry=registry, consumer=consumer(("intl-wdi",)), generation_token=None)
    rows, citations, gaps = outputs(tmp_path, record)
    return [r for r in rows if r["symbol"] == "mirror"], citations, {g["reason"] for g in gaps if g["symbol"] == "mirror"}


def test_mirror_pairs_swapped_reporter_and_partner_and_names_the_partner(tmp_path):
    rows, citations, gaps = mirrored(tmp_path, [[trade("392", "842", "100", "X")], [trade("842", "392", "60", "M")]])
    assert [(r["country"], r["value"]) for r in rows] == [("JPN", Decimal(40))] and not gaps
    assert [json.loads(s)["fixed_dimensions"]["partner"] for s in json.loads(rows[0]["series"])] == ["842", "392"]
    cited = next(c for c in citations if c["citation_id"] == rows[0]["citation_id"])
    assert cited["steps"][-1]["details"] == {"reporter": "JPN", "partner": "USA"}


@pytest.mark.parametrize("left,right,scheme,reason", [
    ("USA", "JPN", None, "partner_unmapped"),  # codes that detection would read are still not read without a declaration
    ("840", "392", "UN-Comtrade", "partner_unmapped"),  # ISO's USA is not Comtrade's
    (None, "392", "UN-Comtrade", "partner_unmapped"),
    ("842", None, "UN-Comtrade", "partner_unmapped"),
    ("842", "410", "UN-Comtrade", "alignment_missing"),  # the USA reports another partner
    ("410", "392", "UN-Comtrade", "alignment_missing"),  # no rows of the partner as reporter
])
def test_mirror_without_a_pair_is_an_empty_row_and_a_gap(tmp_path, left, right, scheme, reason):
    # Without a declaration the areas must be ISO ones to be read at all.
    reporters = ("392", "842") if scheme else ("JPN", "USA")
    publications = [[trade(reporters[0], left, "100", "X")], [trade(reporters[1], right, "60", "M")]]
    rows, _, gaps = mirrored(tmp_path, publications, scheme=scheme)
    assert [(r["country"], r["value"]) for r in rows] == [("JPN", None)]
    assert {"partner_unmapped", "alignment_missing"} & gaps == {reason}


@pytest.mark.parametrize("side", ["X", "M"])
def test_mirror_refuses_two_series_on_either_side(tmp_path, side):
    exports = [trade("392", "842", "100", "X")] + ([trade("392", "842", "1", "X", cmd="other")] if side == "X" else [])
    imports = [trade("842", "392", "60", "M")] + ([trade("842", "392", "2", "M", cmd="other")] if side == "M" else [])
    # executor._execute: the public boundary replaces every failure with one message.
    with pytest.raises(ExecutionError, match="ambiguous mirror alignment"):
        mirrored(tmp_path, [exports, imports], call=executor._execute)


@pytest.mark.parametrize("revisions,extra,expected", [
    # latest: the newest release of each side, even one published after the left side's.
    ("latest", [{"id": "revision", "op": "revision_diff", "input": "imports"}], [("L1", Decimal(30))]),
    # all: per left release the newest release published not after it.
    ("all", [], [("L1", Decimal(40))]),
])
def test_mirror_selects_one_release_per_side(tmp_path, revisions, extra, expected):
    publications = [[trade("392", "842", "100", "X", release="L1", released_at=date(2026, 2, 1))],
                    [trade("842", "392", "60", "M", release="R1", released_at=date(2026, 1, 1))],
                    [trade("842", "392", "70", "M", release="R2", released_at=date(2026, 3, 1))]]
    rows, _, _ = mirrored(tmp_path, publications, revisions=revisions, extra=extra)
    assert [(r["release_id"], r["value"]) for r in rows] == expected


def test_mirror_all_skips_a_single_release_published_after_the_left(tmp_path):
    # One right release only, newer than the left one: nothing to pair with, not a pick from the future.
    publications = [[trade("392", "842", "100", "X", release="L1", released_at=date(2026, 1, 10))],
                    [trade("842", "392", "60", "M", release="R1", released_at=date(2026, 2, 10))]]
    rows, _, gaps = mirrored(tmp_path, publications, revisions="all")
    assert [(r["release_id"], r["value"]) for r in rows] == [("L1", None)] and "alignment_missing" in gaps


def test_mirror_cannot_order_undated_releases_of_two_sides(tmp_path):
    # No source release at all (Comtrade without getDA): versions are told apart by snapshot and carry no date.
    publications = [[trade("392", "842", "100", "X", release=None, released_at=None)],
                    [trade("842", "392", "60", "M", release=None, released_at=None)],
                    [trade("842", "392", "70", "M", release=None, released_at=None)]]
    with pytest.raises(ExecutionError, match="ambiguous mirror alignment"):
        mirrored(tmp_path, publications, revisions="all", call=executor._execute)
