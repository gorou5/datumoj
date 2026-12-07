"""CHRYSANTHEMUM-301: #002's local-currency spread was ``unit_mismatch`` wherever OECD (unit = currency code) was bound.

Runs the executor on a synthetic sample of the same shape as #002 (WDI "current LCU" full values, OECD millions with
the currency code in the unit): only a currency that is the observation's own country's may be subtracted.
"""

from decimal import Decimal

from datumoj.eltiro.match_store import SQLiteMatchStore
from datumoj.eltiro.testing.samples import make_demand, make_match, make_series
from datumoj.rikolto.store.catalog import SqliteCatalogStore
from datumoj.rikolto.testing.samples import make_dataset
from tests.eltiro.test_executor import observation, outputs, publish, run, seed

LCU = "current LCU（各国本币）"
# country -> (WDI full value, OECD value in millions, OECD unit)
VALUES = {
    "JPN": ("554074400000000", "554074300", "JPY ×10^6"),
    "USA": ("21375000000000", "21374000", "USD ×10^6"),
    "DEU": ("3449000000000", "3448000", "EUR ×10^6"),
    "FRA": ("2318000000000", "2317000", "USD ×10^6"),  # not France's currency: stays a mismatch
}


def test_source_spread_of_local_currency_subtracts_only_the_countrys_own_currency(tmp_path):
    wdi = [observation(full, unit=LCU, area_code=c, obs_id=c) for c, (full, _, _) in VALUES.items()]
    # One OECD series per country, as published (REF_AREA is a dimension): the unit text differs between them.
    dims = {c: {"valuation": "current", "REF_AREA": c} for c in VALUES}
    oecd = [observation(millions, source="intl-oecd", unit=unit, area_code=c, obs_id=c, dims=dims[c])
            for c, (_, millions, unit) in VALUES.items()]
    store, registry = seed(tmp_path, [wdi, oecd])
    catalog = SqliteCatalogStore(tmp_path / "catalog.sqlite")
    catalog.upsert([make_dataset(f"{source}:gdp", "Nominal GDP", extras={
        "area_code_scheme": "ISO3166-1-alpha3", "language": "en",
        "scale": {"multiplier": multiplier, "evidence": "Synthetic"}})
        for source, multiplier in (("intl-wdi", 1), ("intl-oecd", 1000000))])
    catalog.close()
    publish(store)
    with SQLiteMatchStore(tmp_path) as matches:
        for series in [make_series(), *(make_series(source_id="intl-oecd", fixed_dimensions=d) for d in dims.values())]:
            matches.put(make_match(series=series, confirmation="confirmed", evidence=[
                {"profile_field": "series", "source_id": series.source_id, "snapshot_sha256": "ab" * 32,
                 "locator": "row=1"}]))
    demand = make_demand(entities={"countries": sorted(VALUES)},
                         indicators=[{"key": "gdp", "concept": "NY.GDP.MKTP.CD"}],
                         operations=[{"id": "units", "op": "rescale", "input": "gdp", "target_scale": 1},
                                     {"id": "spread", "op": "source_spread", "input": "units"}])
    rows, _, gaps = outputs(tmp_path, run(tmp_path, registry, demand))

    assert {g["country"] for g in gaps if g["reason"] == "unit_mismatch"} == {"FRA"}
    assert {g["reason"] for g in gaps} == {"unit_mismatch"}
    spread = {(r["country"], r["source"]): r["value"] for r in rows if r["symbol"] == "spread"}
    # Two sources: the median is their mean, so each is half the difference away from it.
    for country, half in (("JPN", 50000000), ("USA", 500000000), ("DEU", 500000000)):
        assert spread[country, "intl-wdi"] == Decimal(half)
        assert spread[country, "intl-oecd"] == Decimal(-half)
    assert spread["FRA", "intl-wdi"] is None and spread["FRA", "intl-oecd"] is None
