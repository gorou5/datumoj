"""CHRYSANTHEMUM-304: mirror_diff joined on the observation's country, so A's exports never met B's imports (901, B2).

Registered source config and the real Comtrade parser over the recorded samples (amounts are synthetic, see
tests/fixtures/comtrade/README.md). The Japan - USA pair is the 901 one, made in memory from the recorded files.
"""

import json
from decimal import Decimal

import pytest

from datumoj.eltiro.models import load_demand
from tests.integration.test_chrysanthemum_m1 import AMOUNTS, _comtrade_japan_usa
from tests.regressions.test_audit_chrysanthemum_303 import COMTRADE, DEMANDS, FIXTURES, REGISTRY, _comtrade, _execute


def _mirror(root, left, right, countries=("JPN", "USA")):
    demand = load_demand(DEMANDS / "trade-mirror.yaml")
    demand = demand.model_copy(update={"entities": demand.entities.model_copy(update={"countries": list(countries)})})
    rows, gaps = _execute(root, demand, REGISTRY.get(COMTRADE), [left, right],
                          [("exports_usd", left, "X"), ("imports_usd", right, "M")])
    return [r for r in rows if r["symbol"] == "mirror_gap"], {(g["symbol"], g["reason"]) for g in gaps}


def _partners(row):
    return [json.loads(series)["fixed_dimensions"]["partner"] for series in json.loads(row["series"])]


def _amounts(name, flow):
    data = json.loads((FIXTURES / "comtrade" / name).read_bytes())["data"]
    return {int(r["period"]): Decimal(str(r["primaryValue"])) for r in data if r["flowCode"] == flow}


def test_japan_korea_mirror_difference(tmp_path):
    japan, korea = "data_392_410_2022-2023.json", "data_410_392_2022-2023.json"
    rows, gaps = _mirror(tmp_path / "data", _comtrade(japan), _comtrade(korea), ("JPN", "KOR"))
    exports, imports = _amounts(japan, "X"), _amounts(korea, "M")
    assert {(r["country"], r["period"].year): r["value"] for r in rows} == {
        ("JPN", year): exports[year] - imports[year] for year in (2022, 2023)}
    assert [_partners(r) for r in rows] == [["410", "392"]] * 2
    assert not {reason for symbol, reason in gaps if symbol == "mirror_gap"}


def test_trade_mirror_japan_usa_mirror_difference(tmp_path):
    japan, usa = _comtrade_japan_usa()
    rows, gaps = _mirror(tmp_path / "data", japan, usa)
    assert {(r["country"], r["period"].year): r["value"] for r in rows} == {
        ("JPN", 2022): Decimal(-2666666666), ("JPN", 2023): Decimal(-1777555778)}
    assert AMOUNTS[392, 842]["X", "2022"] - AMOUNTS[842, 392]["M", "2022"] == -2666666666
    assert [_partners(r) for r in rows] == [["842", "392"]] * 2
    assert not {reason for symbol, reason in gaps if symbol == "mirror_gap"}


def _without_partner(item):
    source, snapshot, result = item
    observations = [o.model_copy(update={"dims": {k: v for k, v in o.dims.items() if k != "partner"}})
                    for o in result.observations]
    return source, snapshot, result.model_copy(update={"observations": observations})


@pytest.mark.parametrize("side", [0, 1])
def test_a_side_without_the_partner_dimension_is_a_gap(tmp_path, side):
    pair = list(_comtrade_japan_usa())
    pair[side] = _without_partner(pair[side])
    rows, gaps = _mirror(tmp_path / "data", *pair)
    assert len(rows) == 2 and all(r["value"] is None for r in rows)
    assert ("mirror_gap", "partner_unmapped") in gaps and ("mirror_gap", "alignment_missing") not in gaps
