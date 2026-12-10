"""CHRYSANTHEMUM-403: a confirmation entry may say ``indicator_code: null`` for a series without an indicator code.

Offline: a retained generation holding only the 毎月勤労統計 series of #004 (the real parser on the recorded long CSVs,
with the synthetic rows of the 901 checkpoint), run through the cloud script with a list written as YAML text.
"""

from __future__ import annotations

import importlib
import json

import pytest
import yaml

from datumoj.eltiro.match_store import SQLiteMatchStore
from datumoj.rikolto.core.registry import load_registry
from tests.integration import test_chrysanthemum_m1 as chry

FILTERS = {"産業分類": "TL", "規模": "T", "就業形態": "0"}


def _write_list(folder, code):
    entry = chry._entry(chry.V13, "cash_earnings_jpy", chry.ESTAT, code, **FILTERS)
    folder.mkdir()
    path = folder / "list.yaml"
    path.write_text(yaml.safe_dump({"bindings": [entry]}, allow_unicode=True), encoding="utf-8")
    return path


@pytest.fixture(scope="module")
def cloud():
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("DATUMOJ_RAW_BACKEND", "local")
        patch.setenv("DATUMOJ_VECTORS", "off")
        patch.syspath_prepend(str(chry.ROOT / "scripts"))
        module = importlib.import_module("eltiro_cloud")
        patch.setattr(module, "restore_latest", lambda root: chry.GENERATION)
        yield module


@pytest.fixture(scope="module")
def confirmed(cloud, tmp_path_factory):
    """One cloud run of #004 with a null entry: (result, summary item, match records, the loaded list entry)."""
    work = tmp_path_factory.mktemp("chrysanthemum-403").resolve()
    data, out = work / "data", work / "out"
    data.mkdir()
    chry.m1._write(data, chry._maikin(load_registry(chry.ROOT / "sources").get(chry.ESTAT)))
    chry.m1._retain(data, chry.GENERATION)
    path = _write_list(work / "bindings", None)
    assert "indicator_code: null" in path.read_text(encoding="utf-8")
    result = cloud.run(data, chry.V13, str(path), out, bindings_dir=path.parent)
    assert result["exit_status"] == 0, result
    (item,) = json.loads((out / "summary.json").read_text(encoding="utf-8"))["demands"]
    with SQLiteMatchStore(data) as matches:
        records = matches.for_demand(chry.V13, item["version"], chry.GENERATION)
    (entry,) = cloud.load_bindings(path, path.parent, [chry.V13])
    return result, item, records, entry


def test_null_entry_confirms_the_series_without_a_code(confirmed):
    result, item, records, _ = confirmed
    assert {(r.series.table_key, r.series.indicator_code, r.confirmation) for r in records} == {
        (chry.GENKOU, None, "confirmed"), (chry.JUURAI, None, "confirmed")}
    assert result["confirmed"] == 2
    (binding,) = item["bindings"]
    assert binding["indicator_code"] is None and binding["candidates_hit"] == 2


def test_null_entry_does_not_match_a_series_with_a_code(cloud, confirmed):
    _, _, records, entry = confirmed
    for record in records:
        coded = record.model_copy(update={"series": record.series.model_copy(update={"indicator_code": "CODE"})})
        assert cloud.hit(record, entry) and not cloud.hit(coded, entry)


def test_string_entry_does_not_match_a_series_without_a_code(cloud, confirmed, tmp_path):
    _, _, records, _ = confirmed
    for number, code in enumerate(("現金給与総額", "None", "null")):  # the words are strings, not the null value
        path = _write_list(tmp_path / str(number), code)
        (entry,) = cloud.load_bindings(path, path.parent, [chry.V13])
        assert entry["indicator_code"] == code
        assert records and not any(cloud.hit(record, entry) for record in records)


def test_empty_string_is_still_invalid(cloud, tmp_path):
    path = _write_list(tmp_path / "empty", "")
    with pytest.raises(cloud.Failure, match="^invalid_bindings$"):
        cloud.load_bindings(path, path.parent, [chry.V13])
