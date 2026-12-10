"""CHRYSANTHEMUM-203: the license gate reports every violating source in one refusal."""

from datetime import date
from decimal import Decimal

import pytest

from datumoj.eltiro.license_gate import LicenseGateError, check_rows
from datumoj.eltiro.testing.samples import make_demand
from tests.eltiro.test_executor import consumer
from tests.eltiro.test_package import sources

SOURCES = ("intl-wdi", "intl-oecd", "intl-missing")  # the last one is not in the registry (no license)


def test_all_violating_sources_are_listed_and_nothing_passes():
    rows = [{"citation_id": f"r{i}", "symbol": "gdp", "period": date(2020, 1, 1), "value": Decimal(1)}
            for i in range(len(SOURCES))]
    citations = [{"citation_id": f"r{i}", "citation": {"inputs": [{
        "source_id": s, "table_key": "t", "obs_id": "o", "release_id": "R1", "snapshot_sha256": "ab" * 32}]}}
        for i, s in enumerate(SOURCES)]
    registry = sources({"intl-wdi": "no_outflow", "intl-oecd": "no_outflow"})
    with pytest.raises(LicenseGateError) as exc:
        check_rows(rows, citations, registry=registry, demand=make_demand(accept_outflow=["raw_ok"]),
                   consumer=consumer(SOURCES, accept_outflow=["raw_ok"]))
    assert exc.value.code == "no_outflow"
    assert exc.value.sources == ("intl-missing", "intl-oecd", "intl-wdi")
    assert str(exc.value) == "no_outflow"


def test_violations_of_different_codes_are_all_listed():
    # One no_outflow source and one derived_only source the raw_ok demand refuses: both named in one refusal.
    mixed = ("intl-wdi", "intl-oecd")
    rows = [{"citation_id": f"r{i}", "symbol": "gdp", "period": date(2020, 1, 1), "value": Decimal(1)}
            for i in range(len(mixed))]
    citations = [{"citation_id": f"r{i}", "citation": {"inputs": [{
        "source_id": s, "table_key": "t", "obs_id": "o", "release_id": "R1", "snapshot_sha256": "ab" * 32}]}}
        for i, s in enumerate(mixed)]
    registry = sources({"intl-wdi": "no_outflow", "intl-oecd": "derived_only"})
    with pytest.raises(LicenseGateError) as exc:
        check_rows(rows, citations, registry=registry, demand=make_demand(accept_outflow=["raw_ok"]),
                   consumer=consumer(mixed, accept_outflow=["raw_ok", "derived_only"]))
    assert (exc.value.code, exc.value.sources) == ("no_outflow", ("intl-wdi",))
    assert exc.value.violations == {"no_outflow": ("intl-wdi",), "demand_outflow_forbidden": ("intl-oecd",)}
