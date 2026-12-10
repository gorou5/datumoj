"""CHRYSANTHEMUM-201: trade demands could not be packaged, reporter/partner/flow/valuation/month were unsupported.

Offline: the recorded synthetic Comtrade sample (China as reporter, the USA as partner) goes through the real parser,
a retained generation, the real executor and the package step. The licence level is a fake one: the registered
Comtrade source is no_outflow.
"""

from __future__ import annotations

import csv
import json
from decimal import Decimal

import pyarrow.parquet as pq
import pytest

from datumoj.eltiro.executor import execute_demand
from datumoj.eltiro.license_gate import LicenseGateError
from datumoj.eltiro.match_store import SQLiteMatchStore
from datumoj.eltiro.package import package_run
from datumoj.eltiro.testing.fakes import FakeDemandRegistry
from datumoj.eltiro.testing.samples import make_demand
from datumoj.rikolto.parsers.un_comtrade import UnComtradeParser, read_releases
from datumoj.rikolto.testing.samples import make_snapshot
from tests.eltiro.test_executor import consumer
from tests.eltiro.test_package import context, sources, write_run
from tests.integration.test_wisteria_m1 import FIX, _publish
from tests.parsers.test_un_comtrade import release_bytes

SOURCE = "intl-comtrade"
SAMPLE = FIX / "comtrade" / "data_156_842_2022-2023.json"
FIELDS = ["year", "month", "source", "reporter", "partner", "flow", "valuation", "exports_usd", "imports_usd",
          "balance", "citation_id"]


def demand():
    return make_demand(
        entities={"countries": ["CHN"]}, period={"from": "2022", "to": "2023", "frequency": "annual"},
        indicators=[{"key": "exports_usd", "concept": "Exports", "unit": "USD", "preferred_sources": [SOURCE]},
                    {"key": "imports_usd", "concept": "Imports", "unit": "USD", "preferred_sources": [SOURCE]}],
        align={"keys": ["year", "source"], "require_same_unit": True},
        operations=[{"id": "balance", "op": "diff", "left": "exports_usd", "right": "imports_usd"}],
        output={"fields": FIELDS, "format": ["parquet", "csv"]}, accept_outflow=["raw_ok", "derived_only"])


@pytest.fixture(scope="module")
def executed(tmp_path_factory):
    """(root, run record) of one real run with the sample's export and import series confirmed."""
    root = tmp_path_factory.mktemp("chrysanthemum-201").resolve()
    body = SAMPLE.read_bytes()
    releases = [r for year in (2022, 2023) for r in read_releases(release_bytes(156, year), 156, year)]
    snapshot = make_snapshot(SOURCE, "https://comtradeapi.un.org/data/v1/get/C/A/HS?reporterCode=156", body)
    token = _publish(root, [(SOURCE, snapshot, UnComtradeParser().parse(snapshot, body, {"releases": releases}))])
    spec, config = demand(), consumer((SOURCE,), accept_outflow=["raw_ok", "derived_only"])

    def execute():
        return execute_demand(spec, data_root=root, registry=sources({SOURCE: "derived_only"}), consumer=config,
                              generation_token=token)

    execute()  # builds profiles and candidates; nothing is bound yet
    wanted = {"exports_usd": "X", "imports_usd": "M"}
    with SQLiteMatchStore(root) as matches:
        for record in matches.for_demand(spec.id, spec.version, 1):
            matches.set_confirmation(
                spec.id, spec.version, record.indicator_key, record.series, 1,
                "confirmed" if record.series.indicator_code == wanted[record.indicator_key] else "rejected")
    return root, execute()


def package(root, record, level):
    demands = FakeDemandRegistry()
    demands.register(demand())
    config = consumer((SOURCE,), accept_outflow=["raw_ok", "derived_only"])
    return package_run(record["run_id"], data_root=root, registry=sources({SOURCE: level}),
                       consumers={config.id: config}, demands=demands)["path"]


@pytest.mark.parametrize("level", ["derived_only", "raw_ok"])
def test_comtrade_package_holds_identity_columns(executed, level, tmp_path):
    root, record = executed
    # A package is immutable per run, so each licence level gets its own copy of the host state.
    copy = tmp_path.resolve() / "data"
    (copy / "eltiro" / "runs").mkdir(parents=True)
    run = copy / "eltiro" / "runs" / record["run_id"]
    run.mkdir()
    for file in (root / "eltiro" / "runs" / record["run_id"]).iterdir():
        (run / file.name).write_bytes(file.read_bytes())
    path = package(copy, record, level)
    table = pq.read_table(path / "data.parquet")
    assert table.column_names == FIELDS
    assert {n: str(table.schema.field(n).type) for n in ("year", "month", "reporter", "partner", "flow", "valuation")} == {
        "year": "int64", "month": "string", "reporter": "string", "partner": "string", "flow": "string",
        "valuation": "string"}
    amounts = {(r["flowCode"], int(r["period"])): Decimal(str(r["primaryValue"]))
               for r in json.loads(SAMPLE.read_bytes())["data"]}
    expected = {}
    for year in (2022, 2023):
        expected["exports_usd", year] = ("156", "842", "X", amounts["X", year])
        expected["imports_usd", year] = ("156", "842", "M", amounts["M", year])
        # Two input series: reporter and partner agree, the flow does not.
        expected["balance", year] = ("156", "842", None, amounts["X", year] - amounts["M", year])
    found = {}
    for row in table.to_pylist():
        (symbol,) = [s for s in ("exports_usd", "imports_usd", "balance") if row[s] is not None]
        found[symbol, row["year"]] = (row["reporter"], row["partner"], row["flow"], row[symbol])
        # Annual data has no month; the Comtrade identity carries no valuation and none is guessed from the flow.
        assert row["month"] is None and row["valuation"] is None
    assert found == expected
    with (path / "data.csv").open(newline="") as stream:
        assert {(r["reporter"], r["partner"], r["flow"], r["month"], r["valuation"]) for r in csv.DictReader(stream)} == {
            ("156", "842", "X", "", ""), ("156", "842", "M", "", ""), ("156", "842", "", "", "")}
    provenance = json.loads((path / "provenance.json").read_bytes())
    assert {(r["reporter"], r["partner"]) for r in provenance} == {("156", "842")}
    assert all(("series" in r) is False for r in provenance)


def test_no_outflow_source_is_still_refused_with_the_new_columns(executed):
    root, record = executed
    with pytest.raises(LicenseGateError) as error:
        package(root, record, "no_outflow")
    assert (error.value.code, error.value.sources) == ("no_outflow", (SOURCE,))
    assert not (root / "consumer").exists()


@pytest.mark.parametrize("field", ["cmd", "partner2", "cifvalue", "fobvalue", "quarter"])
def test_unsupported_fields_are_still_refused(tmp_path, field):
    spec = make_demand(output={"fields": ["gdp", field, "citation_id"], "format": ["parquet"]},
                       accept_outflow=["raw_ok"])
    ctx = context(tmp_path, demand=spec)
    record = write_run(tmp_path, demand=spec)
    with pytest.raises(ValueError, match="unsupported output field"):
        package_run(record["run_id"], **ctx)
    assert not (tmp_path / "consumer").exists()
