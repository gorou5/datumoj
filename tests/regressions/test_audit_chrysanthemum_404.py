"""CHRYSANTHEMUM-404: a series published in the currency the demand names is not penalised for being the national one.

301 reads the USA's "USD" as XDC; the score compared only that reading with a USD demand and took 0.05 off, while
compatibility said "same".
"""

import pytest

from datumoj.eltiro.testing.samples import make_profile, make_series
from tests.eltiro.test_matching import consumer, demand, matching  # noqa: F401  (fixture)


def score(matching, wanted, *, unit="USD ×10^6", areas=("USA",), source="intl-oecd", **changes):  # noqa: F811
    profile = make_profile(unit=unit, areas=list(areas), scale={"multiplier": 1000000, "evidence": "UNIT_MULT=6"},
                           series=make_series(source_id=source), **changes)
    matching.seed([profile])
    config = consumer(allowed_sources=[source],
                      models={"consumer": "example-consumer", "authorized_sources": [source]})
    record, = matching(demand("Nominal GDP", unit=wanted), [profile], consumer=config).records
    return record.confidence, record.compatibility.unit, record.reason


@pytest.mark.parametrize("wanted", ["USD", "XDC"])  # as written, and as the country's national currency
def test_us_dollar_series_agrees_with_both_readings(matching, wanted):  # noqa: F811
    assert score(matching, wanted) == (0.85, "same", "keyword overlap; unit same +0.05")


@pytest.mark.parametrize("wanted,unit,areas", [("USD", "JPY ×10^6", ("JPN",)), ("USD", "EUR ×10^6", ("DEU",))])
def test_another_national_currency_is_still_different(matching, wanted, unit, areas):  # noqa: F811
    assert score(matching, wanted, unit=unit, areas=areas) == (0.75, "different", "keyword overlap; unit different -0.05")


@pytest.mark.parametrize("changes", [
    {"areas": ("JPN", "USA")},  # not one country
    {"model_generated_fields": ["areas"]},  # the country is not source metadata
    {"source": "intl-wdi", "unit": "USD"},  # an unlisted unit of a source that is not currency-coded
])
def test_unlisted_units_are_still_not_inferred(matching, changes):  # noqa: F811
    confidence, _, reason = score(matching, "USD", **changes)
    assert (confidence, reason) == (0.8, "keyword overlap")
