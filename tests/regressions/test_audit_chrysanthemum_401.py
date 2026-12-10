"""CHRYSANTHEMUM-401: precision counts the candidates that would be used, not every non-rejected one."""

import pytest

from datumoj.eltiro.eval import GoldSet, Thresholds, score_matches
from datumoj.eltiro.testing.samples import make_match, make_series

THRESHOLDS = Thresholds.model_validate({
    "schema": "eltiro.eval.thresholds/v1", "deterministic": {"precision": 0.95, "recall": 0.8},
    "overall": {"precision": 0.95, "recall": 0.8}, "max_counterexample_bindings": 0, "rationale": "synthetic"})
AUTO = {"auto_bind": True, "compatibility": {"methodology": "same", "unit": "same", "survey": "same"}}


def gold(positives, negatives=(), pending=()):
    entries = [{
        "id": name, "indicator_key": "gdp", "series": make_series(table_key=name), "expected": expected,
        "status": status, "pending_reason": "open" if status == "pending_h2" else None,
        "evidence": {"reference": "synthetic", "locator": name, "note": "synthetic"},
    } for names, expected, status in ((positives, "positive", "verified"), (negatives, "negative", "verified"),
                                      (pending, "positive", "pending_h2")) for name in names]
    return GoldSet.model_validate({"schema": "eltiro.eval.gold/v1", "demand_id": "example-demand",
                                   "demand_version": 1, "entries": entries})


def match(name, confidence=0.5, **changes):
    return make_match(series=make_series(table_key=name), confidence=confidence, **changes)


def counts(metrics):
    return metrics.true_positives, metrics.false_positives, metrics.false_negatives


def test_only_confirmed_candidates_are_predictions_and_the_old_rule_is_unchanged():
    records = [match("a", 0.4, confirmation="confirmed"), match("noise1", 0.9), match("noise2"), match("noise3")]
    report = score_matches([gold(["a"])], records, THRESHOLDS)
    assert report.prediction_rule == "bound_else_top1" and report.passed
    assert counts(report.overall) == (1, 0, 0) and report.overall.precision == 1
    old = report.by_rule["not_rejected"]
    assert counts(old.overall) == (1, 3, 0) and old.overall.precision == 0.25 and not old.passed
    assert report.by_rule["bound_else_top1"].overall == report.overall
    chosen = score_matches([gold(["a"])], records, THRESHOLDS, prediction_rule="not_rejected")
    assert chosen.prediction_rule == "not_rejected" and not chosen.passed
    assert chosen.overall == old.overall and chosen.deterministic == old.deterministic
    assert chosen.by_rule == report.by_rule
    assert report.model_dump(mode="json")["by_rule"]["not_rejected"]["overall"]["precision"] == 0.25
    with pytest.raises(ValueError):
        score_matches([gold(["a"])], records, THRESHOLDS, prediction_rule="top1")


def test_fourteen_confirmed_positives_all_count_for_recall():
    names = [f"p{n:02}" for n in range(14)]
    report = score_matches([gold(names)], [match(n, confirmation="confirmed") for n in names]
                           + [match("noise", 0.9)], THRESHOLDS)
    assert counts(report.overall) == (14, 0, 0)
    assert report.overall.recall == report.overall.precision == 1


def test_unlisted_automatic_binding_beside_a_confirmed_positive_is_a_false_positive():
    records = [match("a", confirmation="confirmed"), match("b", **AUTO)]
    report = score_matches([gold(["a"])], records, THRESHOLDS)
    assert counts(report.overall) == (1, 1, 0) and report.overall.precision == 0.5


def test_automatically_bound_counterexample_fails_the_gate_beside_a_confirmed_positive():
    names = [f"p{n:02}" for n in range(20)]  # precision 20/21 meets the threshold: only the binding gate can fail
    records = [match(n, confirmation="confirmed") for n in names] + [match("bad", **AUTO)]
    for rule in ("bound_else_top1", "not_rejected"):
        report = score_matches([gold(names, ["bad"])], records, THRESHOLDS, prediction_rule=rule)
        assert report.overall.precision >= 0.95 and report.overall.recall == 1
        assert report.overall.counterexample_bindings == report.deterministic.counterexample_bindings == 1
        assert "counterexample auto-bindings: 1" in report.overall.failures
        assert not report.overall.passed and not report.passed


def test_fallback_is_the_first_non_rejected_candidate_of_each_indicator_in_any_input_order():
    records = [match("a", 0.9, confirmation="rejected"), match("c", 0.7), match("b", 0.7), match("d", 0.1),
               match("other", 0.2, indicator_key="cpi")]
    for ordered in (records, records[::-1]):
        report = score_matches([gold(["b"])], ordered, THRESHOLDS)
        assert counts(report.overall) == (1, 1, 0)  # "b" wins the tie by identity; cpi has its own first place
        assert any("unexpected example-demand/cpi" in f for f in report.overall.failures)


def test_tiers_filter_the_same_selection_without_a_fallback_of_their_own():
    records = [match("a", 0.9, tier="model"), match("b", 0.8)]
    report = score_matches([gold(["a"])], records, THRESHOLDS)
    assert counts(report.overall) == (1, 0, 0) and counts(report.deterministic) == (0, 0, 1)


@pytest.mark.parametrize("changes", [{"confirmation": "confirmed"}, {"confidence": 0.9}])
def test_pending_binding_or_first_place_is_ignored_and_not_replaced(changes):
    records = [match("later", **changes), match("noise", 0.1)]
    report = score_matches([gold(["a"], pending=["later"])], records, THRESHOLDS)
    assert counts(report.overall) == (0, 0, 1) and report.overall.precision is None
    assert report.skipped_predictions == 1


def test_failures_show_whitelisted_dimensions_only():
    series = make_series(table_key="unlisted", fixed_dimensions={
        "REF_AREA": "JPN", "fobvalue": "123456789", "datasetChecksum": "987654321"})
    report = score_matches([gold(["a"])], [make_match(series=series)], THRESHOLDS)
    for rule in report.by_rule.values():
        for metrics in (rule.overall, rule.deterministic):
            text = "\n".join(metrics.failures)
            assert "unlisted" in text and "'REF_AREA': 'JPN'" in text and "omitted=2" in text
            assert not any(word in text for word in ("123456789", "987654321", "fobvalue", "datasetChecksum"))
