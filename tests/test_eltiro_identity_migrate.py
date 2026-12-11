"""scripts/eltiro_identity_migrate.py: when a ``year`` dimension counts as the observation's time."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("eltiro_identity_migrate", ROOT / "scripts/eltiro_identity_migrate.py")
migrate = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(migrate)


@pytest.mark.parametrize(("source", "period", "year", "kept"), [
    ("eu-eurostat", "2023", "2023", False),  # equals the row's own period
    ("eu-eurostat", "2023", "2015", True),
    ("intl-un-comtrade", "2023", "2015", True),  # a period to compare with beats the parser's habit
    ("intl-un-comtrade", None, "2023", False),  # this parser only ever wrote the observation's year
    ("intl-wto", None, "2023", False),
    ("eu-eurostat", None, "2023", True),
])
def test_year_is_removed_only_when_it_is_known_to_be_the_observation_time(tmp_path, source, period, year, kept):
    time = f'"period": "{period}", ' if period else ""
    (tmp_path / "values").mkdir()
    (tmp_path / "values/x.yaml").write_text(
        f'points:\n  - id: "p"\n    selector: {{"source_id": "{source}", {time}"year": "{year}"}}\n', encoding="utf-8")
    (entry,) = migrate.migrate(tmp_path, tmp_path / "out")
    assert ("year" in entry["new"], entry["unmatched"]) == (kept, "year_unconfirmed" if kept else None)
    assert ('"year"' in (tmp_path / "out/values/x.yaml").read_text(encoding="utf-8")) is kept
