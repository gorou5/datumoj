"""CHRYSANTHEMUM-303: #003's USA side and #004 were dropped whole as ``unknown_area_scheme`` (901, finding B1).

Registered source configs and real parsers over the recorded samples (the Comtrade amounts are synthetic, see
tests/fixtures/comtrade/README.md), one retained generation, a confirmed binding, the executor.
"""

import json
from decimal import Decimal
from pathlib import Path

from datumoj.eltiro.executor import execute_demand
from datumoj.eltiro.match_store import SQLiteMatchStore
from datumoj.eltiro.models import SeriesIdentity, load_demand, series_dimensions
from datumoj.eltiro.testing.samples import make_match
from datumoj.rikolto.core.registry import load_registry
from datumoj.rikolto.parsers.estat_tables import EstatTableParser
from datumoj.rikolto.parsers.un_comtrade import UnComtradeParser
from datumoj.rikolto.testing.fakes import FakeRegistry
from datumoj.rikolto.testing.samples import make_snapshot
from tests.eltiro.test_executor import consumer, observation, outputs, publish, run, seed
from tests.integration.test_wisteria_m1 import _publish

ROOT = Path(__file__).parents[2]
FIXTURES, DEMANDS = ROOT / "tests/fixtures", ROOT / "eval/eltiro/demands"
REGISTRY = load_registry(ROOT / "sources")
COMTRADE, ESTAT = "intl-comtrade", "jp-estat-files"


def _comtrade(name):
    data = (FIXTURES / "comtrade" / name).read_bytes()
    snapshot = make_snapshot(COMTRADE, f"https://comtradeapi.un.org/{name}", data)
    return COMTRADE, snapshot, UnComtradeParser().parse(snapshot, data)


def _execute(root, demand, spec, parsed, bindings):
    """Publish the parsed samples, confirm the series each (indicator, parsed item, flow) holds, run: (rows, gaps)."""
    root.mkdir()
    _publish(root, parsed)
    with SQLiteMatchStore(root) as matches:
        for indicator, (source, _, result), code in bindings:
            row = next(o for o in result.observations if o.indicator_code == code)
            series = SeriesIdentity(source_id=source, table_key=row.table_key, indicator=row.indicator,
                                    indicator_code=code, fixed_dimensions=series_dimensions(row.dims, row.time_label))
            matches.put(make_match(demand_id=demand.id, demand_version=demand.version, indicator_key=indicator,
                                   series=series, confirmation="confirmed", evidence=[
                                       {"profile_field": "series", "source_id": source,
                                        "snapshot_sha256": row.snapshot_sha256, "locator": row.locator}]))
    who = consumer((spec.id,), id=demand.consumer,
                   models={"consumer": demand.consumer, "authorized_sources": [spec.id]})
    record = execute_demand(demand, data_root=root, registry=FakeRegistry([spec]), consumer=who)
    rows, _, gaps = outputs(root, record)
    return rows, gaps


def _trade_mirror(root, spec):
    demand = load_demand(DEMANDS / "trade-mirror.yaml")
    japan, usa = _comtrade("data_392_410_2022-2023.json"), _comtrade("data_842_156_2022-2023.json")
    return _execute(root, demand, spec, [japan, usa], [("exports_usd", japan, "X"), ("imports_usd", usa, "M")])


def test_trade_mirror_reads_the_rows_the_usa_reports(tmp_path):
    rows, gaps = _trade_mirror(tmp_path / "data", REGISTRY.get(COMTRADE))
    assert "unknown_area_scheme" not in {g["reason"] for g in gaps}
    sample = json.loads((FIXTURES / "comtrade/data_842_156_2022-2023.json").read_bytes())["data"]
    imports = {(r["country"], r["period"].year): r["value"] for r in rows if r["symbol"] == "imports_usd"}
    assert imports == {("USA", int(r["period"])): Decimal(str(r["primaryValue"]))
                       for r in sample if r["flowCode"] == "M"}
    assert len(imports) == 2
    assert {r["country"] for r in rows if r["symbol"] == "exports_usd"} == {"JPN"}


def test_without_the_declaration_the_usa_side_is_still_unknown(tmp_path):
    spec = REGISTRY.get(COMTRADE)
    scope = {k: v for k, v in spec.scope.items() if k != "area_code_scheme"}
    rows, gaps = _trade_mirror(tmp_path / "data", spec.model_copy(update={"scope": scope}))
    assert ("imports_usd", "unknown_area_scheme") in {(g["symbol"], g["reason"]) for g in gaps}
    assert not [r for r in rows if r["symbol"] == "imports_usd"]


def test_japan_monthly_earnings_reads_january_1990(tmp_path):
    spec = REGISTRY.get(ESTAT)
    entries = {t["stat_inf_id"]: t for t in spec.scope["tables"] if t["layout"] == "long_maikin"}
    parsed = []
    for stat_inf_id, name in (("000032189776", "000032189776_maikin_genkou.csv"),
                              ("000031981250", "000031981250_maikin_juurai.csv")):
        data = (FIXTURES / "estat_files" / name).read_bytes()
        url = f"https://www.e-stat.go.jp/stat-search/file-download?statInfId={stat_inf_id}&fileKind=1"
        snapshot = make_snapshot(ESTAT, url, data)
        parsed.append((ESTAT, snapshot, EstatTableParser().parse(snapshot, data, entries[stat_inf_id])))
    demand = load_demand(DEMANDS / "japan-monthly-earnings-revisions.yaml")
    # #004 asks for 2012-2018 and the recorded samples hold 1990 and the latest months: a test-only earlier start.
    demand = demand.model_copy(update={"period": demand.period.model_copy(update={"start": "1990-01"})})
    rows, gaps = _execute(tmp_path / "data", demand, spec, parsed,
                          [("cash_earnings_jpy", item, None) for item in parsed])
    assert "unknown_area_scheme" not in {g["reason"] for g in gaps}
    january = [(r["country"], r["release_id"], r["value"]) for r in rows
               if r["symbol"] == "cash_earnings_jpy" and r["period"].isoformat() == "1990-01-01"]
    assert sorted(january) == [("JPN", "maikin-genkou@2026-11-25", Decimal(266896)),
                               ("JPN", "maikin-juurai@2021-06-17", Decimal(266896))]


def test_source_with_mixed_codes_and_no_declaration_stays_unknown(tmp_path):
    batch = [observation(area_code=code, obs_id=code) for code in ("JPN", "842", "00000")]
    store, registry = seed(tmp_path, [batch], metadata={"area_code_scheme": None})
    publish(store)
    rows, _, gaps = outputs(tmp_path, run(tmp_path, registry))
    assert not rows and "unknown_area_scheme" in {g["reason"] for g in gaps}
