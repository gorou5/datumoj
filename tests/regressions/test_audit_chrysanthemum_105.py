"""CHRYSANTHEMUM-105: three edge cases of the series-identity/2 -> /3 migration script.

``year`` was dropped even where nothing showed it was the observation's time; two bindings that differ only in a removed
key became identical without being reported (``load_bindings`` then rejects the whole file); the gold collision key
ignored the indicator, unlike ``GoldSet._unique``. Offline: temporary eval trees only.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from datumoj.eltiro.eval import load_gold

ROOT = Path(__file__).resolve().parents[2]


def load_script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / f"scripts/{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


migrate = load_script("eltiro_identity_migrate")
with pytest.MonkeyPatch.context() as patch:  # eltiro_cloud imports its sibling scripts by name
    patch.syspath_prepend(str(ROOT / "scripts"))
    cloud = load_script("eltiro_cloud")


def run(tmp_path, sub, text):
    root, out = tmp_path / "old", tmp_path / "new"
    (root / sub).mkdir(parents=True)
    (root / sub / "x.yaml").write_text(text, encoding="utf-8")
    return migrate.migrate(root, out), out / sub / "x.yaml"


def test_a_year_that_cannot_be_compared_with_the_observation_time_is_kept_and_listed(tmp_path):
    text = ('bindings:\n'
            '  - {demand: d, indicator: i, source_id: eu-eurostat, indicator_code: B9, '
            'dimensions: {year: "2015", fobvalue: "1", unit: PC_GDP}}\n'
            '  - {demand: d, indicator: j, source_id: eu-eurostat, indicator_code: B9, dimensions: {year: "2015"}}\n')
    entries, target = run(tmp_path, "bindings", text)
    assert [(e["removed_keys"], e["new"]["dimensions"], e["unmatched"]) for e in entries] == [
        (["fobvalue"], {"year": "2015", "unit": "PC_GDP"}, "year_unconfirmed"),
        ([], {"year": "2015"}, "year_unconfirmed")]
    assert target.read_text(encoding="utf-8") == text.replace('fobvalue: "1", ', "")
    _, unmatched = migrate.render(entries)
    assert [e["unmatched"] for e in json.loads(unmatched)["entries"]] == ["year_unconfirmed"] * 2


def binding(indicator, extra, demand="d"):
    return (f'  - {{demand: {demand}, indicator: {indicator}, source_id: intl-comtrade, indicator_code: X, '
            f'dimensions: {{flow: X{extra}}}}}\n')


def test_bindings_that_become_identical_are_listed_and_both_stay(tmp_path):
    text = "bindings:\n" + "".join([binding("i", ', fobvalue: "1"'), binding("i", ', fobvalue: "2"'),
                                    binding("j", ', fobvalue: "1"'), binding("i", ', fobvalue: "1"', demand="e")])
    entries, target = run(tmp_path, "bindings", text)
    assert [e["unmatched"] for e in entries] == ["collision", "collision", None, None]
    assert target.read_text(encoding="utf-8").count("indicator: i,") == 3  # nothing deleted
    original = tmp_path / "old/bindings/x.yaml"
    assert len(cloud.load_bindings(original, original.parent, {"d", "e"})) == 4
    with pytest.raises(cloud.Failure, match="invalid_bindings"):  # why a person has to resolve it
        cloud.load_bindings(target, target.parent, {"d", "e"})


def test_bindings_emptied_into_duplicates_are_listed_as_collision(tmp_path):
    text = "bindings:\n" + "".join(
        f'  - {{demand: d, indicator: i, source_id: intl-comtrade, indicator_code: X, '
        f'dimensions: {{datasetChecksum: "{n}"}}}}\n' for n in (1, 2))
    entries, _ = run(tmp_path, "bindings", text)
    assert [e["unmatched"] for e in entries] == ["collision", "collision"]


def gold_entry(ident, indicator, checksum):
    series = {"source_id": "intl-comtrade", "table_key": "total_842_156", "indicator": "Exports",
              "indicator_code": "X", "fixed_dimensions": {"reporter": "842", "datasetChecksum": checksum}}
    return (f'  - id: "{ident}"\n    series: {json.dumps(series)}\n    indicator_key: "{indicator}"\n'
            '    expected: "positive"\n    status: "verified"\n'
            '    evidence: {reference: "r", locator: "l", note: "n"}\n')


GOLD_HEAD = 'schema: "eltiro.eval.gold/v1"\ndemand_id: "d"\ndemand_version: 1\nentries:\n'


def test_one_series_under_two_gold_indicators_is_not_a_collision(tmp_path):
    entries, target = run(tmp_path, "gold", GOLD_HEAD + gold_entry("a", "exports", "1") + gold_entry("b", "other", "2"))
    assert [e["unmatched"] for e in entries] == [None, None]
    assert len(load_gold(target).entries) == 2


def test_a_merge_is_listed_even_when_the_entries_already_have_a_reason(tmp_path):
    text = GOLD_HEAD + gold_entry("a", "exports", "1") + gold_entry("b", "exports", "2")
    text = text.replace("intl-comtrade", "eu-eurostat").replace('"reporter": "842"', '"year": "2015"')
    entries, _ = run(tmp_path, "gold", text)
    assert [e["unmatched"] for e in entries] == ["collision", "collision"]


def test_a_real_merge_within_one_gold_indicator_is_still_listed(tmp_path):
    entries, target = run(tmp_path, "gold", GOLD_HEAD + gold_entry("a", "exports", "1") + gold_entry("b", "exports", "2"))
    assert [e["unmatched"] for e in entries] == ["collision", "collision"]
    with pytest.raises(ValueError, match="duplicate or contradictory"):
        load_gold(target)
