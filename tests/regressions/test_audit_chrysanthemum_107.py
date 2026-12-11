"""CHRYSANTHEMUM-107: the gold rewrite read ``id`` only when double-quoted, so another spelling inherited the previous
entry's id and ``indicator_key``, and a real collision went unreported. Offline: temporary eval trees only.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("eltiro_identity_migrate", ROOT / "scripts/eltiro_identity_migrate.py")
migrate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(migrate)


def gold_entry(ident, indicator, checksum=None):
    dims = {"reporter": "842"} | ({"datasetChecksum": checksum} if checksum else {})
    series = {"source_id": "intl-comtrade", "table_key": "total_842_156", "indicator": "Exports",
              "indicator_code": "X", "fixed_dimensions": dims}
    return (f'  - id: {ident}  # kept\n    series: {json.dumps(series)}\n    indicator_key: {indicator}\n'
            '    expected: positive\n')


def run(tmp_path, entries):
    text = "entries:\n" + "".join(entries)
    (tmp_path / "old/gold").mkdir(parents=True)
    (tmp_path / "old/gold/x.yaml").write_text(text, encoding="utf-8")
    found = migrate.migrate(tmp_path / "old", tmp_path / "new")
    return found, text, (tmp_path / "new/gold/x.yaml").read_text(encoding="utf-8")


@pytest.mark.parametrize("quote", ["", "'", '"'], ids=["plain", "single", "double"])
def test_id_and_indicator_key_come_from_the_entry_of_the_series(tmp_path, quote):
    entries, text, written = run(tmp_path, [gold_entry('"a"', "exports", "1"), gold_entry('"b"', "other"),
                                            gold_entry(f"{quote}c{quote}", "exports", "2")])
    assert [(e["id"], e["indicator_key"], e["unmatched"]) for e in entries] == [
        ("a", "exports", "collision"), ("b", "other", None), ("c", "exports", "collision")]
    assert [e["id"] for e in json.loads(migrate.render(entries)[1])["entries"]] == ["a", "c"]
    expected = text.replace(', "datasetChecksum": "1"', "").replace(', "datasetChecksum": "2"', "")
    assert written == expected  # only the series lines changed


def test_id_need_not_be_the_first_key_of_its_entry(tmp_path):
    series = gold_entry("b", "other").splitlines(keepends=True)[1]
    second = "  - indicator_key: other\n" + series
    entries, _, _ = run(tmp_path, [gold_entry("a", "exports"), second + "    id: b\n"])
    assert [(e["id"], e["indicator_key"]) for e in entries] == [("a", "exports"), ("b", "other")]
