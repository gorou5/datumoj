"""CHRYSANTHEMUM-102: a Comtrade series identity held a value, a release marker and the year.

The parser wrote ``cifvalue`` / ``fobvalue`` (amounts), ``datasetChecksum`` (release marker) and ``year`` into ``dims``;
Eltiro takes every dimension but TIME_PERIOD as series identity, so a revision or a new year made a new "series".
Rule series-identity/3 keeps identifiers only. Offline: the recorded synthetic Comtrade sample, an in-memory store,
DuckDB for the SQL twin, and temporary eval trees for the migration script.
"""

from __future__ import annotations

import importlib.util
import json
from datetime import date
from pathlib import Path

import duckdb
import pytest

from datumoj.eltiro import models
from datumoj.eltiro import profiles as profiles_module
from datumoj.eltiro.models import SERIES_IDENTITY_RULE, series_dimensions
from datumoj.eltiro.profile_store import SQLiteProfileStore
from datumoj.eltiro.profiles import generate_profiles
from datumoj.rikolto.parsers.un_comtrade import UnComtradeParser
from datumoj.rikolto.testing.fakes import FakeCatalogStore, FakeChunkStore, FakeObservationStore, FakeRegistry
from datumoj.rikolto.testing.samples import make_observation, make_snapshot, make_spec

ROOT = Path(__file__).resolve().parents[2]
SAMPLE = ROOT / "tests/fixtures/comtrade/data_842_156_2022-2023.json"
IDENTIFIERS = {"reporter", "partner", "partner2", "flow", "cmd", "customs", "mot", "classification"}

_spec = importlib.util.spec_from_file_location("eltiro_identity_migrate", ROOT / "scripts/eltiro_identity_migrate.py")
migrate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(migrate)


def release(year, checksum, day):
    return {"period": year, "classificationCode": "H6", "datasetCode": 842000 + year, "datasetChecksum": checksum,
            "lastReleased": f"{day}T00:00:00"}


def parse(data, releases):
    snapshot = make_snapshot("intl-comtrade", "https://comtradeapi.un.org/data/v1/get/C/A/HS?reporterCode=842", data)
    meta = {"request_type": "data", "reporter": 842, "partner": 156, "year": 2023, "releases": releases}
    return UnComtradeParser().parse(snapshot, data, meta).observations


def two_releases():
    """The same two-year sample twice: published first, then re-released with every amount moved."""
    original = SAMPLE.read_bytes()
    doc = json.loads(original)
    for row in doc["data"]:
        for key in ("primaryValue", "cifvalue", "fobvalue"):
            if isinstance(row.get(key), int | float) and row[key]:
                row[key] += 1000
    first = parse(original, [release(2022, 111, "2024-03-01"), release(2023, 222, "2024-03-01")])
    second = parse(json.dumps(doc).encode(), [release(2022, 333, "2024-09-01"), release(2023, 444, "2024-09-01")])
    return first, second


def identity(obs):
    # Deliberately without table_key: the parser still names the table total_<reporter>_<partner>_<year> (see summary.md),
    # so the profile-level SeriesIdentity differs per year; this is the part rule /3 governs (source, indicator, dims).
    return (obs.source_id, obs.indicator, obs.indicator_code,
            json.dumps(series_dimensions(obs.dims, obs.time_label), sort_keys=True))


def test_same_reporter_partner_flow_and_commodity_keep_one_identity_across_years_and_releases():
    first, second = two_releases()
    observations = first + second
    assert {o.time_label for o in observations} == {"2022", "2023"} and len(observations) == 8
    assert len({(o.time_label, o.release_id) for o in observations}) == 4  # two years x two releases
    by_flow = {}
    for obs in observations:
        by_flow.setdefault(obs.dims["flow"], set()).add(identity(obs))
    assert {flow: len(found) for flow, found in by_flow.items()} == {"X": 1, "M": 1}
    # The amounts did move between the releases, so the single identity is not an artefact of identical rows.
    assert {o.value for o in first} != {o.value for o in second}


def test_dimensions_hold_identifiers_only_no_amount_no_release_marker_no_year():
    first, second = two_releases()
    for obs in first + second:
        assert set(obs.dims) == IDENTIFIERS
        assert not {"cifvalue", "fobvalue", "primaryValue", "datasetChecksum", "year", "TIME_PERIOD"} & set(obs.dims)
        assert str(obs.value) not in obs.dims.values() and obs.dims == series_dimensions(obs.dims, obs.time_label)
    assert {o.release_id for o in first}.isdisjoint({o.release_id for o in second})


LEGACY = {"reporter": "842", "partner": "156", "partner2": "0", "flow": "X", "year": "2022", "cmd": "TOTAL",
          "customs": "C00", "mot": "0", "classification": "H6", "fobvalue": "4000000000.0", "cifvalue": "1.5",
          "datasetChecksum": "100842"}
IDENTITY = {k: v for k, v in LEGACY.items() if k in IDENTIFIERS}


def test_series_dimensions_drops_time_and_non_identity_fields_but_never_merges_a_foreign_year():
    assert SERIES_IDENTITY_RULE == "series-identity/3" == models.SERIES_IDENTITY_RULE
    assert series_dimensions(LEGACY, "2022") == IDENTITY
    assert series_dimensions({**LEGACY, "TIME_PERIOD": "2022"}, "2022") == IDENTITY
    # A year that is not the row's own time stays an identifier (e.g. a base year), as TIME_PERIOD does.
    assert series_dimensions(LEGACY, "2023") == {**IDENTITY, "year": "2022"}


@pytest.mark.parametrize("label", ["2022", "2023"])
def test_sql_twin_counts_the_same_dimensions_as_series_dimensions(label):
    def literal(text):
        return "'" + text.replace("'", "''") + "'"

    rows = [LEGACY, IDENTITY, {**LEGACY, "TIME_PERIOD": label}, {"year": label, "geo": "EL"}, {}]
    con = duckdb.connect()
    con.execute("CREATE TABLE observations (dims VARCHAR, time_label VARCHAR)")
    con.executemany("INSERT INTO observations VALUES (?, ?)", [(json.dumps(r), label) for r in rows])
    counted = con.execute(f"SELECT {models.series_dimension_count_sql(literal)} FROM observations").fetchall()
    assert [c for (c,) in counted] == [len(series_dimensions(r, label)) for r in rows]


def test_profiles_built_under_rule_2_are_rebuilt_not_mixed_with_rule_3(tmp_path, monkeypatch):
    def rule_2(dims, time_label):  # series-identity/2: only the row's own TIME_PERIOD left the identity
        return {k: v for k, v in dims.items() if not (k == "TIME_PERIOD" and v == time_label)}

    rows = [make_observation(f"c{year}", "1", indicator="Exports", indicator_code="X", time_label=str(year),
                             time_start=date(year, 1, 1), time_end=date(year, 12, 31),
                             dims={**IDENTITY, "year": str(year), "fobvalue": str(year), "datasetChecksum": str(year)})
            for year in (2022, 2023)]
    with SQLiteProfileStore(tmp_path) as store:
        inputs = {"observations": FakeObservationStore(), "catalog": FakeCatalogStore(), "chunks": FakeChunkStore(),
                  "registry": FakeRegistry([make_spec("jp-stat")]), "store": store}
        inputs["observations"].write_table("jp-stat", "t1", rows)
        with monkeypatch.context() as old:
            old.setattr(profiles_module, "series_dimensions", rule_2)
            old.setattr(profiles_module, "SERIES_IDENTITY_RULE", "series-identity/2")
            assert len(generate_profiles(1, **inputs)) == 2  # one "series" per year, as shipped
        rebuilt = generate_profiles(2, **inputs, previous_generation=1)
    assert [p.series.fixed_dimensions for p in rebuilt] == [IDENTITY]


# ---------------------------------------------------------------- scripts/eltiro_identity_migrate.py

GOLD = '''schema: "eltiro.eval.gold/v1"
entries:
  - id: "a"
    series: {"source_id": "intl-comtrade", "table_key": "total_842_156", "indicator": "Exports", "indicator_code": "X", "fixed_dimensions": {"reporter": "842", "year": "2022", "fobvalue": "4000000000.0", "datasetChecksum": "1"}}
  - id: "same-as-a"
    series: {"source_id": "intl-comtrade", "table_key": "total_842_156", "indicator": "Exports", "indicator_code": "X", "fixed_dimensions": {"reporter": "842", "year": "2023", "fobvalue": "5.0"}}
  - id: "placeholder"
    series: {"source_id": "intl-un-comtrade", "table_key": "UN Comtrade (adapter table key unresolved)", "indicator": "primaryValue", "indicator_code": null, "fixed_dimensions": {"reporter": "392"}}
  - id: "foreign-keys"
    series: {"source_id": "intl-comtrade", "table_key": "total_1", "indicator": "Exports", "indicator_code": "X", "fixed_dimensions": {"reporterCode": "392", "year": "2022"}}
  - id: "untouched"
    series: {"source_id": "eu-eurostat", "table_key": "nama_10_gdp", "indicator": "B1GQ", "indicator_code": "B1GQ", "fixed_dimensions": {"geo": "DE", "unit": "CP_MEUR"}}
'''
BINDINGS = '''# comment, kept
bindings:
  - {demand: d, indicator: i, source_id: intl-comtrade, indicator_code: X, dimensions: {reporter: "842", year: "2022", fobvalue: "1.5", flow: X}}
  - {demand: d, indicator: i, source_id: intl-comtrade, indicator_code: X, dimensions: {year: "2022", datasetChecksum: "1"}}
  - {demand: d, indicator: j, source_id: eu-eurostat, indicator_code: B9, dimensions: {unit: PC_GDP}}
'''
VALUES = '''schema: "eltiro.eval.values/v1"
points:
  - id: "p"
    selector: {"demand_id": "d", "period": "2023", "reporter": "USA", "fobvalue": "9"}
'''


def write_tree(root: Path) -> None:
    for sub, text in (("gold", GOLD), ("bindings", BINDINGS), ("values", VALUES)):
        (root / sub).mkdir(parents=True)
        (root / sub / "x.yaml").write_text(text, encoding="utf-8")


def test_migration_rewrites_only_the_removed_keys_and_lists_what_does_not_map(tmp_path):
    root, out = tmp_path / "old", tmp_path / "new"
    write_tree(root)
    entries = migrate.migrate(root, out)
    gold, bindings, values = ((out / s / "x.yaml").read_text(encoding="utf-8") for s in ("gold", "bindings", "values"))
    assert '"fixed_dimensions": {"reporter": "842"}}' in gold and '"fixed_dimensions": {"reporterCode": "392"}}' in gold
    assert GOLD.count("\n") == gold.count("\n") and "fobvalue" not in gold and "datasetChecksum" not in gold
    assert "dimensions: {reporter: \"842\", flow: X}}" in bindings and "dimensions: {}}" in bindings
    assert bindings.startswith("# comment, kept\n") and "dimensions: {unit: PC_GDP}}" in bindings
    assert 'selector: {"demand_id": "d", "period": "2023", "reporter": "USA"}' in values
    by_id = {e["id"]: e for e in entries if e["file"] == "gold/x.yaml"}
    assert {k: (e["status"], e["unmatched"]) for k, e in by_id.items()} == {
        "a": ("rewritten", "collision"), "same-as-a": ("rewritten", "collision"),
        "placeholder": ("unchanged", "placeholder"), "foreign-keys": ("rewritten", "unknown_keys"),
        "untouched": ("unchanged", None)}
    assert by_id["a"]["removed_keys"] == ["datasetChecksum", "fobvalue", "year"]
    assert by_id["a"]["old"]["fixed_dimensions"]["year"] == "2022" and by_id["a"]["new"]["fixed_dimensions"] == {"reporter": "842"}
    flow = [e for e in entries if e["file"] == "bindings/x.yaml"]
    assert [e["unmatched"] for e in flow] == [None, "empty", None]
    assert {e["unmatched"] for e in entries if e["file"] == "values/x.yaml"} == {None}
    # Run again on the output: nothing left to remove, same table apart from the unchanged status.
    again = migrate.migrate(out, tmp_path / "again")
    assert not any(e["removed_keys"] for e in again) and (tmp_path / "again/gold/x.yaml").read_text(encoding="utf-8") == gold


def test_the_repository_eval_files_hold_no_series_identity_2_key(tmp_path):
    # The migrated files are the repository files: the script finds nothing left to remove and rewrites nothing.
    entries = migrate.migrate(ROOT / "eval/eltiro", tmp_path)
    assert entries and not any(e["removed_keys"] for e in entries)
    for path in sorted((ROOT / "eval/eltiro").glob("*/*.yaml")):
        if path.parent.name in ("bindings", "gold", "values"):
            assert (tmp_path / path.parent.name / path.name).read_bytes() == path.read_bytes(), path
