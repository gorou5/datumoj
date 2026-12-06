"""CHRYSANTHEMUM-101: the cloud summary carried a no_outflow trade amount out through ``fixed_dimensions``.

The Comtrade parser puts ``fobvalue``, ``cifvalue`` and ``datasetChecksum`` into ``dims``. A candidate of that source is
never confirmed and never packaged, so no run holds its value; the old summary printed the dimensions as they were.
Offline: the candidate is built in memory, the observation store is a recording stand-in.
"""

from __future__ import annotations

import importlib
import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from datumoj.eltiro.models import SeriesIdentity

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
FOB = "6000000000.0"
CHECKSUM = "100842"


@pytest.fixture
def cloud(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    return importlib.import_module("eltiro_cloud")


def comtrade_record(**changes):
    dimensions = {"reporter": "842", "partner": "156", "partner2": "0", "flow": "X", "year": "2022", "cmd": "TOTAL",
                  "customs": "C00", "mot": "0", "classification": "H6", "fobvalue": FOB, "datasetChecksum": CHECKSUM,
                  **changes}
    series = SeriesIdentity(source_id="intl-comtrade", table_key="total_842_156_2022", indicator="Export",
                            indicator_code="X", fixed_dimensions=dimensions)
    return SimpleNamespace(indicator_key="exports", series=series, tier="deterministic", confidence=0.85,
                           reason="official code exact", confirmation="pending", auto_bind=False)


class Store:
    """Stand-in for the observation store: the values it holds, and the SQL it was asked."""

    def __init__(self, *values):
        self.rows, self.sql = [(Decimal(v),) for v in values], []

    def query_readonly(self, sql, max_rows=1000, timeout_s=10, **kwargs):
        self.sql.append(sql)
        return SimpleNamespace(rows=self.rows)


def old_view(record):
    """candidate_view before this task: the dimensions exactly as the series has them."""
    return {"fixed_dimensions": dict(sorted(record.series.fixed_dimensions.items()))}


def render(cloud, view):
    summary = {"demands": [{"demand_id": "d", "indicators": [{"key": "exports", "candidates": [view]}]}]}
    return json.dumps(summary, sort_keys=True) + cloud.markdown(summary)


def test_the_old_summary_carried_the_trade_amount_and_the_new_one_does_not(cloud):
    record = comtrade_record()
    assert FOB in json.dumps(old_view(record)) and CHECKSUM in json.dumps(old_view(record))
    view = cloud.candidate_view(record, None)
    assert "fobvalue" not in json.dumps(view) and FOB not in json.dumps(view) and CHECKSUM not in json.dumps(view)
    assert view["fixed_dimensions"] == {"classification": "H6", "cmd": "TOTAL", "customs": "C00", "flow": "X",
                                        "mot": "0", "partner": "156", "partner2": "0", "reporter": "842", "year": "2022"}
    assert view["omitted_dimensions"] == 2


def test_the_check_sees_the_old_summary_and_passes_the_new_one(cloud):
    record = comtrade_record()
    needles = cloud.summary_needles(Store(), [record])  # the amount is a dimension value: no store row needed
    assert needles == {"6000000000"}
    with pytest.raises(cloud.Failure, match="^summary_has_observation_value$"):
        cloud.check_summary(render(cloud, old_view(record)), needles)
    cloud.check_summary(render(cloud, cloud.candidate_view(record, None)), needles)


def test_the_check_catches_a_value_the_whitelist_lets_through(cloud):
    # A whitelisted key that holds the observation value (a parser that puts the amount in ``reporter``).
    record = comtrade_record(reporter="8421234567")
    store = Store("8421234567.00")
    needles = cloud.summary_needles(store, [record])
    assert "8421234567" in needles
    view = cloud.candidate_view(record, None)
    assert view["fixed_dimensions"]["reporter"] == "8421234567"
    with pytest.raises(cloud.Failure, match="^summary_has_observation_value$"):
        cloud.check_summary(render(cloud, view), needles)


def test_values_come_from_the_observation_store_for_every_candidate_not_only_the_packaged_ones(cloud):
    record = comtrade_record(fobvalue="5.5")
    store = Store("1234567890123", "0.5")
    needles = cloud.summary_needles(store, [record, comtrade_record(fobvalue="5.5")])
    assert needles == {"1234567890123"}  # the short value is not a needle; the same series is asked once
    assert len(store.sql) == 1
    assert "table_key = 'total_842_156_2022'" in store.sql[0] and "indicator_code = 'X'" in store.sql[0]
    assert "json_extract_string(dims, '/fobvalue') = '5.5'" in store.sql[0] and "value IS NOT NULL" in store.sql[0]
    with pytest.raises(cloud.Failure, match="^summary_has_observation_value$"):
        cloud.check_summary('{"row_count": 1234567890123}', needles)


@pytest.mark.parametrize("text", [
    '"year": "2022", "partner2": "0", "mot": "0", "customs": "C00", "classification": "H6", "reporter": "842"',
    '"table_key": "total_842_156_2022", "run_id": "run-20221231", "cmd": "270900", "confidence": 0.85',
    '"fixed_dimensions": {"REF_AREA": "JPN", "UNIT_MEASURE": "USD_EXC", "geo": "EL", "TIME_PERIOD": "2020-Q1"}',
    '"row_count": 4321, "rows": 120, "multiplier": 1000.0, "generation": 7, "sha": "a1234567b"',
])
def test_identifiers_and_short_numbers_are_not_mistaken_for_values(cloud, text):
    needles = {"6000000000", "5189196607000", "1234567"}
    cloud.check_summary(text, needles)


def test_values_equal_to_a_year_or_a_code_are_no_needles_and_the_new_view_passes(cloud):
    # A value that happens to read like an identifier cannot be told from it: below the digit threshold it is not scanned.
    record = comtrade_record()
    needles = cloud.summary_needles(Store("2022", "842", "270900", "0", "1234.5"), [record])
    assert needles == {"6000000000"}  # only the fobvalue dimension, which the whitelist hides
    cloud.check_summary(render(cloud, cloud.candidate_view(record, None)), needles)
    assert cloud.summary_needles(Store("2022", "842", "270900", "0"), [comtrade_record(fobvalue="12")]) == set()


@pytest.mark.parametrize("text", ['"x": "6000000000.0"', '"x": 6000000000', '"x": "6000000000.000"', "x=-6000000000.",
                                  '"x": 6e0, "y": "5189196607000"', "総額6000000000円", "約6000000000円。", "金额：6000000000"])
def test_every_way_of_writing_a_value_is_found(cloud, text):
    with pytest.raises(cloud.Failure):
        cloud.check_summary(text, {"6000000000", "5189196607000"})


def test_a_failed_check_creates_no_output_and_a_passed_one_writes_both_files(cloud, tmp_path):
    packages = tmp_path / "package"
    packages.mkdir()
    (packages / "data.csv").write_text("x\n", encoding="utf-8")
    out = tmp_path / "out"
    with pytest.raises(cloud.Failure):
        cloud.write_outputs(out, {"leak": "6000000000", "demands": []}, {"6000000000"}, [("d", packages)])
    assert not out.exists()
    cloud.write_outputs(out, {"fine": "2022", "demands": []}, {"6000000000"}, [("d", packages)])
    assert sorted(p.name for p in out.iterdir()) == ["packages", "summary.json", "summary.md"]
    assert json.loads((out / "summary.json").read_text(encoding="utf-8")) == {
        "fine": "2022", "demands": [], "no_observation_values": True}
