"""Offline tests for scripts/eltiro_cloud.py: recorded samples (the m1 construction) in a retained generation 7.

The read-only restore itself is cloud_qa's (tests/test_cloud_qa.py covers it against a fake store); here it is replaced by
a function that returns the generation of a pre-built data directory, so what runs for real is: intake, profiles,
deterministic matching, confirmation, execution, packaging behind the license gate and the gap report.
"""

from __future__ import annotations

import contextlib
import importlib
import importlib.util
import json
import shutil
from decimal import Decimal
from pathlib import Path

import boto3
import pyarrow.parquet as pq
import pytest
import yaml

from datumoj.eltiro.intake import IntakeService
from datumoj.eltiro.match_store import SQLiteMatchStore
from datumoj.eltiro.models import ConsumersConfig
from datumoj.eltiro.registry_store import SQLiteDemandRegistry
from datumoj.rikolto import wiring
from datumoj.rikolto.core.models import GenerationToken
from datumoj.rikolto.core.registry import load_registry
from tests.integration import test_wisteria_m1 as m1
from tests.integration.test_wisteria_m1 import CONTROL_ID, IMF, REGISTERED, _control_demand, _parsed, _retain, _write

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
# The fake remote store and the published synthetic generation of the QA tests (moto S3), used for the real restore.
QA_SPEC = importlib.util.spec_from_file_location("eltiro_cloud_qa_tests", ROOT / "tests/test_cloud_qa.py")
qa_tests = importlib.util.module_from_spec(QA_SPEC)
QA_SPEC.loader.exec_module(qa_tests)
remote, published_qa = qa_tests.remote, qa_tests.published_qa
CONSUMERS = ROOT / "eval/eltiro/consumers-cloud.yaml"
SAMPLE = ROOT / "eval/eltiro/bindings/sample-three-gdp-for-tests-only.yaml"
GDP = "three-gdp-reconciliation"
GENERATION = 7


@pytest.fixture
def cloud(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    module = importlib.import_module("eltiro_cloud")
    monkeypatch.setattr(module, "restore_latest", lambda root: GENERATION)
    return module


@pytest.fixture(scope="module")
def base(tmp_path_factory):
    root = tmp_path_factory.mktemp("eltiro-cloud-base").resolve() / "data"
    root.mkdir()
    registry = load_registry(ROOT / "sources")
    specs = {sid: registry.get(sid) for sid in REGISTERED}
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("DATUMOJ_RAW_BACKEND", "local")
        patch.setenv("DATUMOJ_VECTORS", "off")
        parsed, _ = _parsed(specs, codelists=True)
        _write(root, parsed)
        _retain(root, GENERATION)
    return root


@pytest.fixture
def data(base, tmp_path):
    """A fresh copy of the restored data directory (what a workflow run starts from)."""
    target = tmp_path / "data"
    shutil.copytree(base, target, symlinks=True)
    return target.resolve()


def go(cloud, data, tmp_path, demands=GDP, bindings=None, **dirs):
    return cloud.run(data, demands, None if bindings is None else str(bindings), tmp_path / "out", **dirs)


def load(tmp_path):
    return json.loads((tmp_path / "out/summary.json").read_text(encoding="utf-8"))


def plain(value):
    """The digits of a Decimal without exponent or padding zeros after the point: '5189196607000.000' -> '5189196607000'."""
    return format(value.normalize(), "f")


def all_values(data):
    """Every non-null value any run of this data directory produced, as plain strings (>= 7 digits)."""
    found = set()
    for path in (data / "eltiro/runs").glob("run-*/data.parquet"):
        for row in pq.read_table(path).to_pylist():
            for name in ("value", "spread_range"):
                if row[name] is not None and len(plain(row[name]).lstrip("-")) >= 7:
                    found.add(plain(row[name]))
    return found


def assert_public(text, data, tmp_path, *, runs_with_values):
    values = all_values(data)
    # The scan below is not vacuous when the runs hold values (the confirmed run of #002 does; an unconfirmed run is empty).
    assert bool(values) is runs_with_values
    assert not [value for value in values if value in text]
    assert str(tmp_path) not in text and str(data) not in text and str(ROOT) not in text


def test_first_trigger_lists_candidates_and_runs_unconfirmed(cloud, data, tmp_path, capfd):
    result = go(cloud, data, tmp_path)
    captured = capfd.readouterr()
    assert captured.err == ""
    assert result["exit_status"] == 0 and result["error_code"] is None and result["generation"] == GENERATION
    assert (result["demands"], result["accepted"], result["runs"], result["confirmed"], result["packages"]) == (1, 1, 1, 0, 0)
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == ["summary.json", "summary.md"]
    summary = load(tmp_path)
    assert GenerationToken.parse(summary["generation_token"]).generation == GENERATION == summary["generation"]
    assert summary["mode"] == "candidates_only" and summary["models"]["calls"] == 0
    (demand,) = summary["demands"]
    assert demand["intake"] == {"conclusion": "accepted", "reason_code": "accepted"}
    assert demand["unconfirmed_run"]["row_count"] == 0 and "confirmed_run" not in demand and "license_gate" not in demand
    indicators = {i["key"]: i for i in demand["indicators"]}
    assert set(indicators) == {"gdp_usd", "gdp_lcu"}
    candidates = [c for i in indicators.values() for c in i["candidates"]]
    assert candidates and {c["confirmation"] for c in candidates} == {"pending"}
    assert {c["tier"] for c in candidates} == {"deterministic"}
    wdi = {c["indicator_code"]: c for c in indicators["gdp_usd"]["candidates"] if c["source_id"] == "intl-wdi"}
    # Scale and its basis come from the parser's declaration only: CN has recorded metadata, CD has none.
    assert wdi["NY.GDP.MKTP.CN"]["scale"]["multiplier"] == 1.0 and wdi["NY.GDP.MKTP.CN"]["scale"]["evidence"]
    assert wdi["NY.GDP.MKTP.CD"]["scale"] == {"multiplier": None, "evidence": None}
    assert {"source_id", "indicator_code", "fixed_dimensions", "unit", "reason", "confidence"} <= set(candidates[0])
    assert {(g["symbol"], g["reason"]) for g in demand["unconfirmed_run"]["gaps"]} >= {
        ("gdp_usd", "pending_confirmation"), ("gdp_usd", "unbound_indicator")}
    assert "pending_confirmation" in indicators["gdp_usd"]["gap_report"]["gaps"]
    assert indicators["gdp_usd"]["gap_report"]["bound_sources"] == []
    preferred = demand["preferred_sources"]
    assert set(preferred) == {"intl-imf-weo", "intl-oecd", "intl-wdi"}
    assert preferred["intl-wdi"]["profiles"].get("observations", 0) > 0
    assert all(set(v) == {"profiles", "missing_evidence", "missing_evidence_tables"} for v in preferred.values())
    text = json.dumps(summary, ensure_ascii=False) + (tmp_path / "out/summary.md").read_text(encoding="utf-8")
    assert_public(text + captured.out, data, tmp_path, runs_with_values=False)


def test_confirmation_list_confirms_runs_and_the_gate_refuses_without_output(cloud, data, tmp_path):
    result = go(cloud, data, tmp_path, bindings=SAMPLE)
    assert result["exit_status"] == 0 and result["error_code"] is None
    assert result["runs"] == 2 and result["refused"] == 1 and result["packages"] == 0
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == ["summary.json", "summary.md"]
    summary = load(tmp_path)
    (demand,) = summary["demands"]
    entries = yaml.safe_load(SAMPLE.read_text(encoding="utf-8"))["bindings"]
    assert [b["candidates_hit"] >= 1 for b in demand["bindings"]] == [True] * len(entries)
    candidates = [c for i in demand["indicators"] for c in i["candidates"]]
    wanted = {(e["indicator"], e["source_id"], e["indicator_code"]) for e in entries}
    confirmed = [c for c in candidates if c["confirmation"] == "confirmed"]
    assert confirmed and result["confirmed"] == len(confirmed)
    assert all((c["indicator"], c["source_id"], c["indicator_code"]) in wanted for c in confirmed)
    assert {c["confirmation"] for c in candidates if c not in confirmed} == {"rejected"}
    run = demand["confirmed_run"]
    assert run["row_count"] > 0 and {s["source"] for s in run["series"] if s["kind"] == "indicator"} == {
        IMF, "intl-oecd", "intl-wdi"}
    assert all(s["non_null"] <= s["rows"] for s in run["series"])
    gate = demand["license_gate"]
    # #002's lineage has two no_outflow sources: the whole package is refused, nothing is copied out. The gate collects
    # the violations of all rows and names both sources.
    assert gate["status"] == "refused" and gate["code"] == "no_outflow" and gate["sources"] == ["intl-oecd", "intl-wdi"]
    assert gate["lineage"] == {IMF: "raw_ok", "intl-oecd": "no_outflow", "intl-wdi": "no_outflow"}
    assert "package" not in gate
    assert not (data / "consumer/outbox" / GDP).exists()
    usd = {i["key"]: i for i in demand["indicators"]}["gdp_usd"]["gap_report"]
    assert usd["bound_sources"] == [IMF, "intl-oecd", "intl-wdi"]
    text = json.dumps(summary, ensure_ascii=False) + (tmp_path / "out/summary.md").read_text(encoding="utf-8")
    assert "5189196607000" in all_values(data)
    assert_public(text, data, tmp_path, runs_with_values=True)


def test_only_raw_ok_sources_deliver_the_package_with_the_artifact(cloud, data, tmp_path):
    demands, bindings = tmp_path / "demands", tmp_path / "bindings"
    demands.mkdir()
    bindings.mkdir()
    (demands / f"{CONTROL_ID}.yaml").write_text(_control_demand(), encoding="utf-8")
    entry = {"demand": CONTROL_ID, "indicator": "gdp_usd", "source_id": IMF, "indicator_code": "NGDPD", "dimensions": {}}
    (bindings / "control.yaml").write_text(yaml.safe_dump({"bindings": [entry]}), encoding="utf-8")
    result = go(cloud, data, tmp_path, CONTROL_ID, bindings / "control.yaml", demands_dir=demands, bindings_dir=bindings)
    assert result["exit_status"] == 0 and result["packages"] == 1 and result["refused"] == 0
    summary = load(tmp_path)
    gate = summary["demands"][0]["license_gate"]
    assert gate["status"] == "passed" and gate["uploaded"] is True and gate["package"] == f"packages/{CONTROL_ID}"
    assert gate["lineage"] == {IMF: "raw_ok"} and gate["row_count"] == 10
    package = tmp_path / "out/packages" / CONTROL_ID
    manifest = json.loads((package / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["models"] == [] and manifest["license_summary"]["by_source"] == {IMF: "raw_ok"}
    provenance = json.loads((package / "provenance.json").read_text(encoding="utf-8"))
    assert len(provenance) == 10 and {p["source"] for p in provenance} == {IMF}
    assert Decimal(next(p["value"] for p in provenance if p["country"] == "JPN" and p["period"].startswith("2020"))) == Decimal(5189196607000)
    assert (package / "data.parquet").is_file() and (package / "data.csv").is_file()
    # The values are in the package (allowed: raw_ok) but never in the summary.
    text = json.dumps(summary, ensure_ascii=False) + (tmp_path / "out/summary.md").read_text(encoding="utf-8")
    assert not [p["value"] for p in provenance if len(plain(Decimal(p["value"])).lstrip("-")) >= 7
                and plain(Decimal(p["value"])) in text]
    assert str(tmp_path) not in text and str(data) not in text


def test_upload_decision_needs_rows_and_only_raw_ok_sources(cloud):
    assert cloud.upload_decision({IMF: "raw_ok"}, 3) == (True, None, [])
    assert cloud.upload_decision({IMF: "raw_ok"}, 0) == (False, "no_rows", [])
    assert cloud.upload_decision({IMF: "raw_ok", "x": "derived_only", "a": "no_outflow"}, 3) == (
        False, "non_raw_ok_source", ["a", "x"])


def test_unmatched_entry_fails_before_any_run_or_decision(cloud, data, tmp_path):
    bindings = tmp_path / "bindings"
    bindings.mkdir()
    entries = yaml.safe_load(SAMPLE.read_text(encoding="utf-8"))["bindings"]
    # OECD's local-currency series is a gdp_lcu candidate since WISTERIA-814 (it was the m1 finding), so the unmatched
    # entry is one that no series has: an indicator code the recorded OECD table does not contain.
    entries.append({"demand": GDP, "indicator": "gdp_lcu", "source_id": "intl-oecd", "indicator_code": "NO_SUCH_CODE",
                    "dimensions": {"UNIT_MEASURE": "XDC"}})
    (bindings / "wrong.yaml").write_text(yaml.safe_dump({"bindings": entries}), encoding="utf-8")
    result = go(cloud, data, tmp_path, bindings=bindings / "wrong.yaml", bindings_dir=bindings)
    assert (result["exit_status"], result["error_code"]) == (1, "bindings_unmatched")
    assert result["runs"] == 0 and not list((data / "eltiro").glob("runs/run-*"))
    assert not (tmp_path / "out").exists()
    with SQLiteMatchStore(data) as matches:
        records = matches.for_demand(GDP, 1, GENERATION)
    assert records and {r.confirmation for r in records} == {"pending"}


@pytest.mark.parametrize("value", ["", "A", "a b", "a;b", "a$b", "../x", "a/b", "-x", "a,,b", ",a", "a,", "a,a", "ü",
                                   "a\n", ",".join(f"d{i}" for i in range(11))])
def test_invalid_demand_ids_fail_before_restore(cloud, data, tmp_path, monkeypatch, value):
    def forbidden(root):
        pytest.fail("the restore must not start for invalid arguments")

    monkeypatch.setattr(cloud, "restore_latest", forbidden)
    result = go(cloud, data, tmp_path, value)
    assert (result["exit_status"], result["error_code"]) == (1, "invalid_demands")
    assert not (tmp_path / "out").exists()


def test_non_empty_output_directory_is_refused_before_restore(cloud, data, tmp_path, monkeypatch):
    def forbidden(root):
        pytest.fail("the restore must not start when an old artifact could ride along")

    monkeypatch.setattr(cloud, "restore_latest", forbidden)
    (tmp_path / "out/packages/old").mkdir(parents=True)
    result = go(cloud, data, tmp_path)
    assert (result["exit_status"], result["error_code"]) == (1, "output_not_empty")


def test_demand_must_be_a_file_of_the_repository_demand_directory(cloud, data, tmp_path):
    assert go(cloud, data, tmp_path, "no-such-demand")["error_code"] == "demand_not_found"
    assert go(cloud, data, tmp_path, f"{GDP},no-such-demand")["error_code"] == "demand_not_found"
    demands = tmp_path / "demands"
    demands.mkdir()
    outside = tmp_path / "outside.yaml"
    outside.write_bytes((ROOT / f"eval/eltiro/demands/{GDP}.yaml").read_bytes())
    (demands / f"{GDP}.yaml").symlink_to(outside)
    assert go(cloud, data, tmp_path, demands_dir=demands)["error_code"] == "demand_not_found"
    assert not (data / "consumer").exists()


def _lists(tmp_path):
    folder = tmp_path / "bindings"
    folder.mkdir()
    good = {"demand": GDP, "indicator": "gdp_usd", "source_id": IMF, "indicator_code": "NGDPD", "dimensions": {}}
    return folder, good


def test_confirmation_list_path_must_be_a_yaml_file_of_the_bindings_directory(cloud, data, tmp_path):
    folder, good = _lists(tmp_path)
    text = yaml.safe_dump({"bindings": [good]})
    (folder / "ok.yaml").write_text(text, encoding="utf-8")
    (folder / "sub").mkdir()
    (folder / "sub/nested.yaml").write_text(text, encoding="utf-8")
    (folder / "list.txt").write_text(text, encoding="utf-8")
    (tmp_path / "outside.yaml").write_text(text, encoding="utf-8")
    (folder / "link.yaml").symlink_to(tmp_path / "outside.yaml")
    for path in (tmp_path / "outside.yaml", folder / "sub/nested.yaml", folder / "list.txt", folder / "link.yaml",
                 folder / "missing.yaml", folder):
        result = go(cloud, data, tmp_path, bindings=path, bindings_dir=folder)
        assert result["error_code"] == "invalid_bindings_path", path
    assert not (tmp_path / "out").exists() and not (data / "consumer").exists()


def _entry(demand=GDP, code="NGDPD", tail="dimensions: {}", anchor=""):
    return (f"bindings:\n- {anchor}{{demand: {demand}, indicator: gdp_usd, source_id: intl-imf-weo, "
            f"indicator_code: {code}" + (f", {tail}" if tail else "") + "}")


@pytest.mark.parametrize("content", [
    "not: [valid", "- a", "bindings: []", "bindings: {}", "bindings: [1]", "extra: 1\nbindings: []",
    _entry(tail=""),  # no dimensions
    _entry(tail="dimensions: {}, extra: 1"),
    _entry(tail="dimensions: {COUNTRY: 1}"),
    _entry(code='""'),
    _entry(code="1"),
    _entry(code="false"),
    _entry(code="[]"),
    _entry(code="x" * 201),
    _entry().replace("indicator_code: NGDPD, ", ""),  # the key itself is required, even to say null
    _entry(demand="other-demand"),
    _entry(anchor="&a ") + "\n- *a",
])
def test_confirmation_list_entries_are_checked_one_by_one(cloud, data, tmp_path, content):
    folder, _ = _lists(tmp_path)
    (folder / "bad.yaml").write_text(content, encoding="utf-8")
    result = go(cloud, data, tmp_path, bindings=folder / "bad.yaml", bindings_dir=folder)
    assert (result["exit_status"], result["error_code"]) == (1, "invalid_bindings")
    assert result["runs"] == 0 and not (tmp_path / "out").exists()


def test_duplicate_entries_are_refused(cloud, data, tmp_path):
    folder, good = _lists(tmp_path)
    (folder / "dup.yaml").write_text(yaml.safe_dump({"bindings": [good, dict(good)]}), encoding="utf-8")
    assert go(cloud, data, tmp_path, bindings=folder / "dup.yaml", bindings_dir=folder)["error_code"] == "invalid_bindings"


def test_null_code_entry_names_no_series_that_has_a_code(cloud, data, tmp_path):
    folder, good = _lists(tmp_path)
    (folder / "null.yaml").write_text(yaml.safe_dump({"bindings": [{**good, "indicator_code": None}]}), encoding="utf-8")
    result = go(cloud, data, tmp_path, bindings=folder / "null.yaml", bindings_dir=folder)
    assert (result["exit_status"], result["error_code"]) == (1, "bindings_unmatched")
    assert result["runs"] == 0 and not (tmp_path / "out").exists()


def test_rejected_intake_is_a_result_not_a_failure(cloud, data, tmp_path):
    # V13 v1 named intl-ilo (not registered: 304 is on hold) and was rejected; v2 dropped it, so the rejected demand
    # here is that v1 text in a test-only demand directory.
    demands = tmp_path / "demands"
    demands.mkdir()
    (demands / f"{GDP}.yaml").write_bytes((ROOT / f"eval/eltiro/demands/{GDP}.yaml").read_bytes())
    v13 = (ROOT / "eval/eltiro/demands/japan-monthly-earnings-revisions.yaml").read_text(encoding="utf-8")
    v13 = v13.replace("preferred_sources: [jp-estat-files, intl-oecd]", "preferred_sources: [jp-estat-files, intl-ilo]")
    (demands / "japan-monthly-earnings-revisions.yaml").write_text(v13, encoding="utf-8")
    result = go(cloud, data, tmp_path, f"{GDP},japan-monthly-earnings-revisions", demands_dir=demands)
    assert result["exit_status"] == 0 and result["accepted"] == 1
    by_id = {d["demand_id"]: d for d in load(tmp_path)["demands"]}
    assert by_id["japan-monthly-earnings-revisions"]["intake"]["conclusion"] == "rejected"
    assert "indicators" not in by_id["japan-monthly-earnings-revisions"]
    assert by_id[GDP]["intake"]["conclusion"] == "accepted"


def test_restore_failures_report_only_fixed_codes(cloud, data, tmp_path, monkeypatch, capfd):
    def unverified(root):
        raise cloud.Failure("unverified_generation")

    def broken(root):
        raise RuntimeError(f"secret-endpoint {root}")

    monkeypatch.setattr(cloud, "restore_latest", unverified)
    assert go(cloud, data, tmp_path)["error_code"] == "unverified_generation"
    monkeypatch.setattr(cloud, "restore_latest", broken)
    result = go(cloud, data, tmp_path)
    captured = capfd.readouterr()
    assert (result["exit_status"], result["error_code"], result["phase"]) == (1, "restore_failed", "restore")
    assert "secret-endpoint" not in captured.out + captured.err and not (tmp_path / "out").exists()
    assert result["error_type"] == "RuntimeError" and result["error_at"].startswith("scripts/eltiro_cloud.py:")
    assert "secret-endpoint" not in json.dumps(result)


def test_token_of_another_generation_is_refused(cloud, data, tmp_path, monkeypatch):
    monkeypatch.setattr(cloud, "restore_latest", lambda root: GENERATION + 1)
    result = go(cloud, data, tmp_path)
    assert (result["exit_status"], result["error_code"]) == (1, "generation_mismatch")
    assert result["runs"] == 0 and not (tmp_path / "out").exists()


def test_command_line_writes_only_phases_counts_and_codes(cloud, data, tmp_path, capfd):
    status = cloud.main([str(data), str(tmp_path / "out"), f"--demands={GDP}"])
    captured = capfd.readouterr()
    assert status == 0 and captured.err == ""
    *phase_lines, last = captured.out.splitlines()
    final = json.loads(last)
    assert set(final) == {"phase", "generation", "error_code", "exit_status", "demands", "accepted", "profiles",
                          "candidates", "confirmed", "runs", "refused", "packages", "skipped_units"}
    assert [json.loads(line)["phase"] for line in phase_lines] == ["restore", "intake", "matching", "run", "gaps",
                                                                   "artifacts"]
    for line in phase_lines:
        assert all(type(v) in {int, float, str} for v in json.loads(line).values())
    assert str(tmp_path) not in captured.out and str(data) not in captured.out
    assert cloud.main([str(data), str(tmp_path / "other"), "--demands=BAD"]) == 1
    assert json.loads(capfd.readouterr().out.splitlines()[-1])["error_code"] == "invalid_demands"


def test_consumer_config_matches_the_registry_and_needs_the_model_ceiling_for_the_original_demand(tmp_path):
    config = ConsumersConfig.model_validate(yaml.safe_load(CONSUMERS.read_text(encoding="utf-8")))
    (consumer,) = config.consumers
    registered = sorted(path.stem for path in (ROOT / "sources").glob("*.yaml"))
    assert list(consumer.allowed_sources) == registered == list(consumer.models.authorized_sources)
    # Noise sources stay authorized; matching alone skips them. Allowed plus excluded is still exactly the registry.
    assert consumer.match_excluded_sources == ("eu-data-europa", "fr-data-gouv")
    assert sorted({*consumer.allowed_sources, *consumer.match_excluded_sources}) == registered
    assert [o.value for o in consumer.accept_outflow] == ["raw_ok", "derived_only"]
    registry = load_registry(ROOT / "sources")
    demand = (ROOT / f"eval/eltiro/demands/{GDP}.yaml").read_bytes()

    def intake(name, text):
        root = tmp_path / name
        (root / "eltiro").mkdir(parents=True)
        (root / "eltiro/consumers.yaml").write_text(text, encoding="utf-8")
        (root / "consumer/inbox").mkdir(parents=True)
        (root / f"consumer/inbox/{GDP}.yaml").write_bytes(demand)
        with SQLiteDemandRegistry(root / "eltiro/demands.sqlite3") as demands:
            IntakeService(root, demands, registry).scan()
        (receipt,) = (json.loads(p.read_text()) for p in (root / "consumer/outbox").glob("*.json"))
        return receipt["reason_code"]

    # The demand text asks for max_tier medium, allow_cloud and 200 calls: the configuration is the ceiling, never a call.
    assert intake("real", CONSUMERS.read_text(encoding="utf-8")) == "accepted"
    data = yaml.safe_load(CONSUMERS.read_text(encoding="utf-8"))
    data["consumers"][0]["models"].update(max_tier="none", allow_cloud=False, allowed_providers=["none"])
    assert intake("none-only", yaml.safe_dump(data)) == "model_forbidden"


def test_real_restore_is_read_only_and_the_restored_replica_opens(published_qa, remote, cloud, tmp_path, monkeypatch):
    # The published synthetic generation has documents of the synthetic source jp-qa (no observations). Profiles refuse a
    # source the registry does not know, so the registry gets that one extra synthetic entry; everything else is real.
    from datumoj.rikolto.testing.fakes import FakeRegistry
    from datumoj.rikolto.testing.samples import make_spec

    real = load_registry(ROOT / "sources")
    monkeypatch.setattr("datumoj.rikolto.core.registry.load_registry",
                        lambda directory: FakeRegistry([*real.all(), make_spec("jp-qa")]))
    monkeypatch.setattr(cloud, "restore_latest", importlib.import_module("cloud_qa").restore_latest)
    before = {key: remote.get(key) for key in remote.list()}
    operations = []

    def observe(model, **kwargs):
        operations.append(model.name)

    events = boto3.DEFAULT_SESSION.events
    events.register("before-call.s3", observe)
    try:
        result = go(cloud, tmp_path / "replica", tmp_path)
    finally:
        events.unregister("before-call.s3", observe)
    assert (result["exit_status"], result["error_code"], result["phase"]) == (0, None, "complete")
    assert result["generation"] == published_qa.generation and result["accepted"] == 1 and result["runs"] == 1
    assert operations and set(operations) <= {"GetObject", "HeadObject", "ListObjects", "ListObjectsV2"}
    assert {key: remote.get(key) for key in remote.list()} == before
    summary = load(tmp_path)
    assert GenerationToken.parse(summary["generation_token"]).generation == published_qa.generation == summary["generation"]


def test_a_write_during_the_run_fails_it_and_leaves_the_remote_unchanged(published_qa, remote, cloud, tmp_path, monkeypatch):
    def write(root):
        manager = wiring.build_state(tmp_path / "unused")
        try:
            manager.store.put("forbidden", b"x")
        finally:
            manager.store._client.close()

    monkeypatch.setattr(cloud, "restore_latest", write)
    before = remote.list()
    result = go(cloud, tmp_path / "replica", tmp_path)
    assert (result["exit_status"], result["error_code"]) == (1, "restore_failed")
    assert remote.list() == before and remote.get("forbidden") is None and not (tmp_path / "out").exists()


def test_script_never_writes_the_remote_store():
    text = (SCRIPTS / "eltiro_cloud.py").read_text(encoding="utf-8")
    assert "restore_latest" in text and "wiring.build" not in text
    assert not [word for word in ("StateManager", ".push(", ".put(", "lease", "delete_object", "publish(")
                if word in text]


def _publish_two_generations(remote, tmp_path, monkeypatch):
    """Two published generations of the recorded samples: the second one additionally has the IMF WEO series."""
    from datumoj.rikolto.core.models import StateWriter
    from datumoj.rikolto.core.state import StateManager
    from datumoj.rikolto.testing.fakes import FakeRegistry

    real_snapshot, bodies = m1.make_snapshot, {}

    def keeping(source_id, url, body, **kwargs):
        snapshot = real_snapshot(source_id, url, body, **kwargs)
        bodies[snapshot.snapshot_id] = body
        return snapshot

    registry = load_registry(ROOT / "sources")
    specs = {sid: registry.get(sid) for sid in REGISTERED}
    source = tmp_path / "source"
    monkeypatch.setenv("DATUMOJ_RAW_BACKEND", "local")
    monkeypatch.setenv("DATUMOJ_VECTORS", "off")
    with monkeypatch.context() as patch:
        patch.setattr(m1, "make_snapshot", keeping)
        parsed, _ = _parsed(specs, codelists=True)
    generations = []
    for part in ([item for item in parsed if item[0] != IMF], [item for item in parsed if item[0] == IMF]):
        assert part
        deps = wiring.build(source, {"registry": FakeRegistry(list(specs.values()))})
        try:
            for _, snapshot, _ in part:
                deps.raw.put(bodies[snapshot.snapshot_id])
                deps.manifest.record_snapshot(snapshot)
        finally:
            qa_tests.close(deps)
        _write(source, part)
        manager = StateManager(remote, source, writer=StateWriter(kind="actions", run_id="synthetic-eltiro"))
        generations.append(manager.push().generation)
    monkeypatch.setenv("DATUMOJ_RAW_BACKEND", "s3")
    return generations


@pytest.fixture
def two_generations(remote, tmp_path, monkeypatch):
    return _publish_two_generations(remote, tmp_path, monkeypatch)


# Confirmed in the previous generation: the WDI series only, so the IMF series of the latest one are new candidates.
WDI_ONLY = [{"demand": GDP, "indicator": "gdp_usd", "source_id": "intl-wdi", "indicator_code": "NY.GDP.MKTP.CD",
             "dimensions": {}},
            {"demand": GDP, "indicator": "gdp_lcu", "source_id": "intl-wdi", "indicator_code": "NY.GDP.MKTP.CN",
             "dimensions": {}}]
REFRESH_PHASES = ["history", "restore_previous", "intake", "match_previous", "confirm", "gaps_before", "restore_latest",
                  "profiles_latest", "refresh", "gaps_after", "retry", "artifacts"]


def refresh_go(cloud, tmp_path, entries=WDI_ONLY, **kwargs):
    folder = tmp_path / "bindings"
    folder.mkdir(exist_ok=True)
    path = None
    if entries is not None:
        path = folder / "list.yaml"
        path.write_text(yaml.safe_dump({"bindings": entries}), encoding="utf-8")
        path = str(path)
    return cloud.run(tmp_path / "replica", GDP, path, tmp_path / "out", mode="refresh", bindings_dir=folder, **kwargs)


def observation_texts(root):
    """Every long observation value of the restored latest generation, as the plain strings a summary would leak."""
    with wiring.open_generation_views(root) as views:
        result = views.observations.query_readonly("SELECT value FROM observations WHERE value IS NOT NULL",
                                                   max_rows=100000)
    return {plain(value) for (value,) in result.rows if len(plain(value).lstrip("-")) >= 7}


def test_refresh_rematches_the_latest_generation_against_the_previous_one(
        two_generations, remote, cloud, tmp_path, monkeypatch, capfd):
    previous, latest = two_generations
    real, restored = cloud.restore_generation, []

    def spy(root, generation):
        restored.append(generation)
        return real(root, generation)

    monkeypatch.setattr(cloud, "restore_generation", spy)
    before = {key: remote.get(key) for key in remote.list()}
    operations = []

    def observe(model, **kwargs):
        operations.append(model.name)

    events = boto3.DEFAULT_SESSION.events
    events.register("before-call.s3", observe)
    try:
        result = refresh_go(cloud, tmp_path)
    finally:
        events.unregister("before-call.s3", observe)
    captured = capfd.readouterr()
    assert (result["exit_status"], result["error_code"], result["phase"]) == (0, None, "complete"), result
    assert (result["previous_generation"], result["generation"]) == (previous, latest)
    assert restored == [previous, latest]
    assert operations and set(operations) <= {"GetObject", "HeadObject", "ListObjects", "ListObjectsV2"}
    assert {key: remote.get(key) for key in remote.list()} == before
    # Only the replica was replaced: nothing is left beside it, and Eltiro's state holds both generations.
    assert not list(tmp_path.glob(".eltiro-keep-*"))
    with wiring.open_generation_views(tmp_path / "replica") as views:
        assert GenerationToken.parse(views.generation_token).generation == latest
    with SQLiteMatchStore(tmp_path / "replica") as matches:
        old = matches.for_demand(GDP, 1, previous)
        new = matches.for_demand(GDP, 1, latest)
    assert old and IMF not in {r.series.source_id for r in old}
    assert IMF in {r.series.source_id for r in new}

    summary = load(tmp_path)
    assert set(summary) == {"schema", "commit_sha", "run_mode", "mode", "models", "generations", "profiles",
                            "skipped_units", "refresh", "retry_alerts", "timings_s", "demands",
                            "no_observation_values"}
    assert summary["run_mode"] == "refresh" and summary["mode"] == "bindings" and summary["models"]["calls"] == 0
    assert summary["generations"] == {"previous": previous, "latest": latest}
    assert set(summary["refresh"]) == {"rematched", "reused", "alerts"}
    assert (summary["refresh"]["rematched"], summary["refresh"]["reused"]) == (1, 0)
    alerts = summary["refresh"]["alerts"]
    assert alerts and all(set(a) == {"kind", "demand", "indicator", "count"} and a["count"] > 0 for a in alerts)
    assert ("new_candidate", GDP, "gdp_usd") in {(a["kind"], a["demand"], a["indicator"]) for a in alerts}
    assert result["alerts"] == sum(a["count"] for a in alerts)
    assert summary["retry_alerts"] == 0 == result["retry_alerts"]
    (demand,) = summary["demands"]
    assert set(demand) == {"demand_id", "intake", "version", "indicators"}
    assert [set(i) for i in demand["indicators"]] == [{"key", "gaps_before", "gaps_after"}] * 2
    assert all(isinstance(kind, str) for i in demand["indicators"] for kind in i["gaps_before"] + i["gaps_after"])
    usd = {i["key"]: i for i in demand["indicators"]}["gdp_usd"]
    assert usd["gaps_before"] == ["below_min_sources"]
    assert set(summary["timings_s"]) == set(REFRESH_PHASES[:-1])
    assert set(summary["skipped_units"]) == set(summary["profiles"]) == {"previous", "latest"}
    assert summary["profiles"]["latest"] > summary["profiles"]["previous"] > 0
    # Matching only: nothing is executed or packaged.
    assert (result["runs"], result["packages"]) == (0, 0) and result["confirmed"] > 0
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == ["summary.json", "summary.md"]

    report = (tmp_path / "out/summary.md").read_text(encoding="utf-8")
    assert all(word in report for word in ("generations", "retry_alerts", "gaps_before", "gaps_after", "new_candidate"))
    text = json.dumps(summary, ensure_ascii=False) + report + captured.out
    values = observation_texts(tmp_path / "replica")
    assert "5189196607000" in values and not [value for value in values if value in text]
    assert str(tmp_path) not in text and str(ROOT) not in text and captured.err == ""
    assert not [value for value in qa_tests.ENV.values() if value != "s3" and value in text]


def test_refresh_restores_the_previous_generation_after_raw_cleanup(two_generations, remote, cloud, tmp_path):
    from datetime import UTC, datetime, timedelta

    from datumoj.rikolto.core.manifest import SqliteManifest
    from datumoj.rikolto.core.models import PublishState
    from datumoj.rikolto.core.state import StateManager
    from datumoj.rikolto.testing.samples import make_snapshot

    source = tmp_path / "source"
    registry = load_registry(ROOT / "sources")
    specs = [registry.get(sid) for sid in REGISTERED]
    previous = two_generations[-1]
    manager = StateManager(remote, source, specs=specs)
    manager.mark_raw(specs, datetime.now(UTC) - timedelta(hours=25))
    # The next publication replaces one source's snapshot.
    with contextlib.closing(SqliteManifest(source / "manifest.sqlite")) as manifest:
        old = next(snap for snap in manifest.snapshots_for(IMF) if snap.sha256)
        body = b"synthetic replacement of a published resource"
        new = make_snapshot(IMF, url=old.resource_url, data=body, fetched_at=datetime.now(UTC),
                            snapshot_id="synthetic-replacement")
        path = source / "raw" / new.sha256[:2] / new.sha256
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        manifest.record_snapshot(new)
        # Only the previous generation still needs the replaced raw: the current one treats it as published history.
        for snapshot in (old, new):
            manifest.record_publish_state(snapshot.snapshot_id, PublishState.published)
    latest = manager.push().generation
    assert manager.retained_raw_estimate(specs, now=datetime.now(UTC)) == {
        "objects": 1, "bytes": old.size, "unreadable": False}
    report = manager.cleanup(specs, now=datetime.now(UTC), check=lambda: None, raw_enabled=True)
    assert report["failures"] == 0
    assert remote.get(f"raw/{old.sha256[:2]}/{old.sha256}") is not None
    result = refresh_go(cloud, tmp_path, entries=None)
    assert (result["exit_status"], result["error_code"]) == (0, None), result
    assert (result["previous_generation"], result["generation"]) == (previous, latest)


def test_refresh_without_a_list_still_reports_and_retries_without_alerts(two_generations, cloud, tmp_path):
    result = refresh_go(cloud, tmp_path, entries=None)
    assert (result["exit_status"], result["error_code"]) == (0, None), result
    summary = load(tmp_path)
    assert summary["mode"] == "candidates_only" and summary["retry_alerts"] == 0 and result["confirmed"] == 0
    assert "confirm" not in summary["timings_s"]


def test_refresh_fails_when_a_retry_would_alert_again(two_generations, cloud, tmp_path, monkeypatch):
    from dataclasses import replace

    from datumoj.eltiro import rematch

    real, calls = rematch.refresh, []

    def noisy(*args, **kwargs):
        calls.append(args)
        counts = real(*args, **kwargs)
        return replace(counts, alerts=counts.alerts + 1) if len(calls) == 2 else counts

    monkeypatch.setattr(rematch, "refresh", noisy)
    result = refresh_go(cloud, tmp_path)
    assert (result["exit_status"], result["error_code"]) == (1, "retry_alerts_not_zero"), result
    assert result["retry_alerts"] == 1 == load(tmp_path)["retry_alerts"] and len(calls) == 2


def test_refresh_without_a_previous_generation_fails_before_any_restore(published_qa, cloud, tmp_path, monkeypatch):
    def forbidden(root, generation):
        pytest.fail("without a previous generation nothing is restored (no fallback to the latest one only)")

    monkeypatch.setattr(cloud, "restore_generation", forbidden)
    result = refresh_go(cloud, tmp_path, entries=None)
    assert (result["exit_status"], result["error_code"], result["phase"]) == (1, "previous_generation_missing", "history")
    assert result["previous_generation"] is None and result["retry_alerts"] is None
    assert not (tmp_path / "out").exists() and not (tmp_path / "replica").exists()


def test_refresh_reports_a_previous_generation_cleaned_after_it_was_listed(two_generations, cloud, tmp_path, monkeypatch):
    latest = two_generations[-1]
    # The history named a generation that is gone when the restore looks for it.
    monkeypatch.setattr(cloud, "generation_history", lambda root: [latest, latest + 100])
    result = refresh_go(cloud, tmp_path, entries=None)
    assert (result["exit_status"], result["error_code"]) == (1, "previous_generation_missing"), result
    assert result["phase"] == "restore_previous" and not (tmp_path / "out").exists()


@pytest.mark.parametrize("failing,phase", [(0, "restore_previous"), (1, "restore_latest")])
def test_refresh_restore_errors_are_fixed_codes_without_a_fallback(
        two_generations, cloud, tmp_path, monkeypatch, capfd, failing, phase):
    real, calls = cloud.restore_generation, []

    def broken(root, generation):
        calls.append(generation)
        if len(calls) == failing + 1:
            raise RuntimeError(f"secret-endpoint {root}")
        return real(root, generation)

    monkeypatch.setattr(cloud, "restore_generation", broken)
    result = refresh_go(cloud, tmp_path, entries=None)
    captured = capfd.readouterr()
    assert (result["exit_status"], result["error_code"], result["phase"]) == (1, f"{phase}_failed", phase), result
    assert calls == two_generations[:failing + 1] and not (tmp_path / "out").exists()
    assert "secret-endpoint" not in captured.out + captured.err + json.dumps(result)
    if failing:
        # Eltiro's state is not thrown away with the old replica when the second restore fails.
        (kept,) = tmp_path.glob(".eltiro-keep-*")
        assert (kept / "eltiro/matches.sqlite").is_file()


def test_refresh_checks_the_list_against_the_previous_generation(two_generations, cloud, tmp_path):
    # An IMF series exists only in the latest generation, so a list naming it fails like in a run.
    entry = {"demand": GDP, "indicator": "gdp_usd", "source_id": IMF, "indicator_code": "NGDPD", "dimensions": {}}
    result = refresh_go(cloud, tmp_path, entries=[*WDI_ONLY, entry])
    assert (result["exit_status"], result["error_code"]) == (1, "bindings_unmatched"), result
    assert result["confirmed"] == 0 and result["phase"] == "match_previous"


def test_refresh_command_line_and_unknown_mode(two_generations, cloud, tmp_path, capfd):
    status = cloud.main([str(tmp_path / "replica"), str(tmp_path / "out"), f"--demands={GDP}", "--mode=refresh"])
    captured = capfd.readouterr()
    assert status == 0 and captured.err == ""
    *phase_lines, last = captured.out.splitlines()
    assert [json.loads(line)["phase"] for line in phase_lines] == [p for p in REFRESH_PHASES if p != "confirm"]
    for line in phase_lines:
        assert all(type(v) in {int, float, str} for v in json.loads(line).values())
    assert set(json.loads(last)) == {
        "phase", "generation", "previous_generation", "error_code", "exit_status", "demands", "accepted", "profiles",
        "candidates", "confirmed", "runs", "refused", "packages", "skipped_units", "rematched", "reused", "alerts",
        "retry_alerts"}
    assert str(tmp_path) not in captured.out
    result = cloud.run(tmp_path / "unused", GDP, None, tmp_path / "other", mode="other")
    assert (result["exit_status"], result["error_code"], result["phase"]) == (1, "invalid_mode", "arguments")
    assert not (tmp_path / "unused").exists()


def test_a_unit_that_cannot_be_profiled_is_skipped_and_reported_without_its_text(cloud, data, tmp_path, monkeypatch, capfd):
    from datumoj.eltiro import profiles as module

    real, calls = module._observation_profiles, []

    def flaky(generation, rows, datasets):
        calls.append(rows[0].table_key)
        if len(calls) == 1:
            raise ValueError("secret-value-123")
        return real(generation, rows, datasets)

    monkeypatch.setattr(module, "_observation_profiles", flaky)
    assert cloud.main([str(data), str(tmp_path / "out"), f"--demands={GDP}"]) == 0
    captured = capfd.readouterr()
    result = json.loads(captured.out.splitlines()[-1])
    assert result["exit_status"] == 0 and result["skipped_units"] == 1 and result["profiles"] > 0
    summary = load(tmp_path)
    (item,) = summary["skipped_units"]["units"]
    assert summary["skipped_units"]["total"] == 1
    assert set(item) == {"unit", "error", "fields"} and item["error"] == "ValueError" and item["fields"] == []
    kind, _source, table_key = json.loads(item["unit"])
    assert kind == "observations" and table_key == calls[0]
    text = json.dumps(summary, ensure_ascii=False) + (tmp_path / "out/summary.md").read_text(encoding="utf-8")
    assert "skipped_units" in text and "secret-value-123" not in text + captured.out + captured.err
    assert_public(text + captured.out, data, tmp_path, runs_with_values=False)


def test_without_skips_the_summary_lists_none(cloud, data, tmp_path):
    result = go(cloud, data, tmp_path)
    assert result["skipped_units"] == 0 and load(tmp_path)["skipped_units"] == {"total": 0, "units": []}


def test_recorded_candidates_keep_every_identifier_dimension_and_the_rest_is_counted(cloud, data, tmp_path, monkeypatch):
    # The whitelist hides nothing of what a confirmation list needs for the recorded sources ...
    assert go(cloud, data, tmp_path, bindings=SAMPLE)["exit_status"] == 0
    first = load(tmp_path)
    candidates = [c for i in first["demands"][0]["indicators"] for c in i["candidates"]]
    assert candidates and {c["omitted_dimensions"] for c in candidates} == {0}
    assert any(c["fixed_dimensions"] for c in candidates)
    assert [set(b) for b in first["demands"][0]["bindings"]] == [
        {"demand", "indicator", "source_id", "indicator_code", "dimensions", "omitted_dimensions", "candidates_hit"}
    ] * 5
    # ... and with a narrower whitelist the same dimensions are only counted, in candidates and in the echoed list.
    shutil.rmtree(tmp_path / "out")
    monkeypatch.setattr(cloud, "SUMMARY_DIMENSIONS", frozenset({"ref_area"}))
    assert go(cloud, data, tmp_path, bindings=SAMPLE)["exit_status"] == 0
    second = load(tmp_path)
    again = [c for i in second["demands"][0]["indicators"] for c in i["candidates"]]
    assert [len(c["fixed_dimensions"]) + c["omitted_dimensions"] for c in again] == [
        len(c["fixed_dimensions"]) for c in candidates]
    assert all(set(c["fixed_dimensions"]) <= {"REF_AREA"} for c in again)
    assert any(c["omitted_dimensions"] for c in again)
    assert {b["omitted_dimensions"] for b in second["demands"][0]["bindings"]} == {0, 1}
    assert all(b["dimensions"] == {} for b in second["demands"][0]["bindings"])


def source_needles(cloud, root, source_id):
    """The values the check collects for the candidate series of this source, from the stored data."""
    from datumoj.rikolto.wiring import open_generation_views

    with SQLiteMatchStore(root) as matches, open_generation_views(root) as views:
        records = [r for r in matches.for_demand(GDP, 1, GENERATION) if r.series.source_id == source_id]
        return cloud.summary_needles(views.observations, records)


@pytest.mark.parametrize("source_id,code", [(IMF, "NGDPD"), ("intl-wdi", None)])
def test_a_whitelisted_key_holding_a_candidate_value_fails_the_run_and_writes_nothing(
        cloud, data, tmp_path, monkeypatch, capfd, source_id, code):
    # Candidates are only listed here (nothing confirmed, nothing packaged, the run holds no value): the values can only
    # come from the observation store. intl-wdi is a no_outflow source whose values never reach a package.
    assert go(cloud, data, tmp_path)["exit_status"] == 0
    shutil.rmtree(tmp_path / "out")
    needles = source_needles(cloud, data, source_id)
    if source_id == IMF:
        # Independent of how the needles are chosen: the recorded IMF value of Japan 2020 (the other tests read it from the
        # same generation) must be among those collected for the unconfirmed candidates.
        assert "5189196607000" in needles and "5189196607000" in observation_texts(data)
    value = "5189196607000" if source_id == IMF else max(needles, key=len)
    assert len(value) >= 7
    real, injected = cloud.candidate_view, []

    def leaking(record, profile):
        view = real(record, profile)
        if record.series.source_id == source_id and (code is None or record.series.indicator_code == code):
            view["fixed_dimensions"]["reporter"] = value  # a whitelisted key
            injected.append(record.series.indicator_code)
        return view

    monkeypatch.setattr(cloud, "candidate_view", leaking)
    result = go(cloud, data, tmp_path)
    captured = capfd.readouterr()
    assert injected
    assert (result["exit_status"], result["error_code"], result["phase"]) == (1, "summary_has_observation_value", "artifacts")
    assert not (tmp_path / "out").exists()
    assert value not in json.dumps(result) + captured.out + captured.err
    assert cloud.main([str(data), str(tmp_path / "other"), f"--demands={GDP}"]) == 1
    assert not (tmp_path / "other").exists()


def test_refresh_runs_the_same_check_before_writing(two_generations, cloud, tmp_path, monkeypatch):
    def refuse(text, needles):
        assert needles  # the candidates of the latest generation were scanned for
        raise cloud.Failure("summary_has_observation_value")

    monkeypatch.setattr(cloud, "check_summary", refuse)
    result = refresh_go(cloud, tmp_path)
    assert (result["exit_status"], result["error_code"]) == (1, "summary_has_observation_value"), result
    assert not (tmp_path / "out").exists()


def test_validation_failure_reports_fields_and_unit_without_input(cloud, data, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from pydantic import BaseModel

    class Strict(BaseModel):
        unit: int

    def invalid(root):
        row = SimpleNamespace(source_id="intl-oecd", table_key="gdp", value="secret-value-123")  # noqa: F841
        Strict(unit="secret-value-123")

    monkeypatch.setattr(cloud, "restore_latest", invalid)
    result = go(cloud, data, tmp_path)
    assert (result["error_code"], result["error_type"]) == ("restore_failed", "ValidationError")
    assert result["error_fields"] == ["unit:int_parsing"] and result["error_unit"] == "intl-oecd/gdp"
    assert "secret-value-123" not in json.dumps(result)


@pytest.mark.parametrize("written", ["6e9", "6.0E+9", "6E9"])
def test_summary_check_reads_exponent_numbers(cloud, written):
    with pytest.raises(cloud.Failure, match=cloud.SUMMARY_LEAK):
        cloud.check_summary(f'{{"reporter": "{written}"}}', {"6000000000"})
    cloud.check_summary(f'{{"reporter": "x{written}"}}', {"6000000000"})  # identifier boundaries still hold
