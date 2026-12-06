"""Run Eltiro demands on the latest verified R2 generation (read-only); upload only a value-free summary.

Flow (``--mode run``, the default): validate arguments -> read-only restore (as cloud_qa) -> inject the named demands
from the repository -> profiles -> deterministic matching (no vector, no model) -> unconfirmed run -> [confirmation
list: confirm/reject, run, package behind the license gate] -> gap report. The summary never contains observation
values: dimensions are shown only for whitelisted keys, and before anything is written the rendered summary is scanned
for the values of every candidate (a hit fails the run with ``summary_has_observation_value`` and creates no output).
The output package is copied to the output directory only when the license gate passes and every source in its
lineage is ``raw_ok``.

``--mode refresh``: choose the latest generation N and the one before it, P, from the history -> restore P -> inject,
profiles, matching, [confirmation list], gap kinds -> replace the replica by N (Eltiro's state stays) -> profiles ->
incremental rematch with alerts -> gap kinds -> the same rematch again, which must raise no alert. Nothing is run or
packaged; the summary has phase timings, counts, alert kinds and gap kinds only.

Only phases, fixed failure codes and counts go to standard output.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import tempfile
import traceback
from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from time import monotonic

import yaml
from cloud_qa import Failure, generation_history, quiet, restore_generation, restore_latest

ROOT = Path(__file__).resolve().parents[1]
DEMANDS_DIR = ROOT / "eval/eltiro/demands"
BINDINGS_DIR = ROOT / "eval/eltiro/bindings"
CONSUMERS = ROOT / "eval/eltiro/consumers-cloud.yaml"
SOURCES_DIR = ROOT / "sources"
DEMAND_ID = re.compile(r"[a-z0-9][a-z0-9-]*")
BINDINGS_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*\.yaml")
BINDING_KEYS = {"demand", "indicator", "source_id", "indicator_code", "dimensions"}
MAX_DEMANDS = 10
MAX_BINDINGS = 256
MAX_BYTES = 256 * 1024
TEXT_CAP = 400
# Only these keys of a run gap leave the machine (symbol, reason code, country code).
GAP_KEYS = ("symbol", "reason", "entity")
MODES = ("run", "refresh")
# Eltiro's own directories under the data root; everything else there belongs to the restored Rikolto replica.
ELTIRO_STATE = ("eltiro", "consumer")
# The only dimension keys whose values the summary shows (compared in lower case): identifiers of an entity, flow,
# classification, period or unit. Every other key is only counted, because a parser may put an amount or a dataset
# checksum into ``dims`` (Comtrade: fobvalue, cifvalue, datasetChecksum). Extend this set deliberately, never by pattern.
SUMMARY_DIMENSIONS = frozenset({
    "reporter", "partner", "partner2", "flow", "cmd", "classification", "customs", "mot", "year", "freq", "unit",
    "unit_measure", "ref_area", "country", "geo", "sector", "indicator", "table_identifier", "price_base",
    "transformation", "valuation", "frequency", "currency", "na_item", "activity", "counterpart_sector", "expenditure",
    "instr_asset", "transaction"})
# The summary check only looks for numbers of at least this many digits: shorter ones (years, ISO numeric and
# classification codes, counts, confidence) cannot be told from identifiers. The whitelist is the main defence; the
# scan is a tripwire for what the whitelist lets through and cannot see small values such as a percentage.
MIN_VALUE_DIGITS = 7
# ASCII boundaries on purpose: ``\w`` also takes kanji and kana, which would hide a number written next to them.
NUMBER_TOKEN = re.compile(r"(?<![0-9A-Za-z_.])\d+(?:\.\d+)?(?![0-9A-Za-z_])")
SUMMARY_LEAK = "summary_has_observation_value"
MAX_NEEDLE_ROWS = 10**7


def parse_demands(text):
    ids = text.split(",") if isinstance(text, str) else []
    if not 1 <= len(ids) <= MAX_DEMANDS or len(set(ids)) != len(ids) or not all(DEMAND_ID.fullmatch(i) for i in ids):
        raise Failure("invalid_demands")
    return ids


def read_demand(demand_id, demands_dir):
    """The demand file as written in the repository directory; no other path is ever read."""
    path = demands_dir / f"{demand_id}.yaml"
    if (path.is_symlink() or not path.is_file() or path.resolve().parent != demands_dir.resolve()
            or path.stat().st_size > MAX_BYTES):
        raise Failure("demand_not_found")
    return path.read_bytes()


def load_bindings(value, bindings_dir, demand_ids):
    """Confirmation list: a YAML file directly inside the repository bindings directory, checked entry by entry."""
    path = Path(value)
    if (not BINDINGS_NAME.fullmatch(path.name) or ".." in path.name or path.is_symlink() or not path.is_file()
            or path.resolve().parent != bindings_dir.resolve() or path.stat().st_size > MAX_BYTES):
        raise Failure("invalid_bindings_path")
    try:
        content = path.read_bytes()
        if any(isinstance(token, yaml.tokens.AliasToken) for token in yaml.scan(content)):
            raise ValueError("aliases")
        data = yaml.safe_load(content)
    except (OSError, ValueError, UnicodeError, yaml.YAMLError, RecursionError):
        raise Failure("invalid_bindings") from None

    def text(item):
        return isinstance(item, str) and 0 < len(item) <= 200

    entries = data.get("bindings") if isinstance(data, dict) and set(data) == {"bindings"} else None
    if not isinstance(entries, list) or not 0 < len(entries) <= MAX_BINDINGS:
        raise Failure("invalid_bindings")
    seen = set()
    for entry in entries:
        dimensions = entry.get("dimensions") if isinstance(entry, dict) else None
        if (not isinstance(entry, dict) or set(entry) != BINDING_KEYS
                or not all(text(entry[key]) for key in BINDING_KEYS - {"dimensions"})
                or not isinstance(dimensions, dict) or len(dimensions) > 16
                or not all(text(k) and text(v) for k, v in dimensions.items())
                or entry["demand"] not in demand_ids):
            raise Failure("invalid_bindings")
        key = json.dumps(entry, sort_keys=True)
        if key in seen:
            raise Failure("invalid_bindings")
        seen.add(key)
    return entries


def hit(record, entry):
    """A candidate is the listed one when key, source and code are equal and every listed dimension is equal."""
    series = record.series
    return ((record.indicator_key, series.source_id, series.indicator_code)
            == (entry["indicator"], entry["source_id"], entry["indicator_code"])
            and all(series.fixed_dimensions.get(name) == value for name, value in entry["dimensions"].items()))


def cap(value):
    return None if value is None else value[:TEXT_CAP]


def public_dimensions(dimensions):
    """(whitelisted dimensions, number of the others): the values of other keys never reach the summary."""
    kept = {key: value for key, value in sorted(dimensions.items()) if key.lower() in SUMMARY_DIMENSIONS}
    return kept, len(dimensions) - len(kept)


def candidate_view(record, profile):
    series = record.series
    scale = profile.scale if profile is not None else None
    dimensions, omitted = public_dimensions(series.fixed_dimensions)
    return {
        "indicator": record.indicator_key, "source_id": series.source_id, "table_key": series.table_key,
        "indicator_code": series.indicator_code, "fixed_dimensions": dimensions, "omitted_dimensions": omitted,
        "availability": profile.availability if profile is not None else None,
        "unit": profile.unit if profile is not None else None,
        "scale": {"multiplier": scale.multiplier if scale else None, "evidence": cap(scale.evidence) if scale else None},
        "tier": record.tier, "confidence": record.confidence, "reason": cap(record.reason),
        "confirmation": record.confirmation, "auto_bind": record.auto_bind,
    }


def preferred_view(demand, profiles, missing):
    """Per preferred source: profile counts by availability and series left out for lack of evidence (metadata only)."""
    wanted = sorted({source for indicator in demand.indicators for source in indicator.preferred_sources})
    view = {}
    for source in wanted:
        kinds = {}
        for profile in profiles:
            if profile.series.source_id == source:
                kinds[profile.availability] = kinds.get(profile.availability, 0) + 1
        dropped = sorted({cap(s.table_key) for s in missing if s.source_id == source})
        view[source] = {"profiles": kinds, "missing_evidence": sum(s.source_id == source for s in missing),
                        "missing_evidence_tables": dropped[:20]}
    return view


def run_view(root, record, demand):
    """Row counts per (symbol, source) and gap codes of one run; the values themselves are never read out."""
    import pyarrow.parquet as pq

    run = root / "eltiro/runs" / record["run_id"]
    table = pq.read_table(run / "data.parquet", columns=["symbol", "source", "value"])
    keys = {indicator.key for indicator in demand.indicators}
    counts = {}
    for symbol, source, value in zip(*(table[name].to_pylist() for name in ("symbol", "source", "value")), strict=True):
        item = counts.setdefault((symbol, source), {"symbol": symbol, "kind": "indicator" if symbol in keys else "operation",
                                                    "source": source, "rows": 0, "non_null": 0})
        item["rows"] += 1
        item["non_null"] += value is not None
    gaps = json.loads((run / "gaps.json").read_bytes())
    return {"run_id": record["run_id"], "row_count": record["row_count"],
            "series": [counts[key] for key in sorted(counts, key=lambda k: (k[0], k[1] or ""))],
            "gaps": [{key: gap[key] for key in GAP_KEYS if key in gap} for gap in gaps]}


def lineage(root, run_id, registry):
    from datumoj.eltiro.license_gate import source_level

    citations = json.loads((root / "eltiro/runs" / run_id / "citations.json").read_bytes())
    sources = {i["source_id"] for c in citations for i in c["citation"]["inputs"]}
    return {source: source_level(registry, source).value for source in sorted(sources)}


def upload_decision(levels, row_count):
    """(uploadable, reason, sources): the package leaves only when it has rows and every source is raw_ok."""
    others = sorted(source for source, level in levels.items() if level != "raw_ok")
    if row_count == 0:
        return False, "no_rows", []
    if others:
        return False, "non_raw_ok_source", others
    return True, None, []


def json_text(value):
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True)


def markdown(summary):
    # Indented code blocks keep arbitrary source text inert in the report.
    def block(value):
        return "\n".join("    " + line for line in json_text(value).splitlines())

    meta = {key: value for key, value in summary.items() if key != "demands"}
    lines = ["# Eltiro cloud run (no observation values)", "", block(meta), ""]
    for demand in summary["demands"]:
        lines.extend([f"## {demand['demand_id']}", "",
                      block({key: value for key, value in demand.items() if key != "indicators"}), ""])
        for indicator in demand.get("indicators", []):
            lines.extend([f"### {indicator['key']}", "", block(indicator), ""])
    return "\n".join(lines) + "\n"


def inject(root, ids, sources, bindings, demands, registry, counts):
    """Put the named demand files through intake; returns the per-demand summary items, the accepted ones and demands."""
    from datumoj.eltiro.intake import IntakeService

    shutil.copyfile(CONSUMERS, root / "eltiro/consumers.yaml")
    inbox = root / "consumer/inbox"
    inbox.mkdir(parents=True, exist_ok=True)
    for demand_id in ids:
        (inbox / f"{demand_id}.yaml").write_bytes(sources[demand_id])
    IntakeService(root, demands, registry).scan()
    receipts = {}
    for path in sorted((root / "consumer/outbox").glob("*.json")):
        receipt = json.loads(path.read_text(encoding="utf-8"))
        receipts[receipt["file_sha256"]] = receipt
    items, accepted = [], {}
    for demand_id in ids:
        receipt = receipts.get(hashlib.sha256(sources[demand_id]).hexdigest())
        if receipt is None:
            raise Failure("intake_failed")
        item = {"demand_id": demand_id, "intake": {"conclusion": receipt["conclusion"],
                                                   "reason_code": receipt["reason_code"]}}
        items.append(item)
        if receipt["conclusion"] == "accepted":
            if receipt["demand_id"] != demand_id:
                raise Failure("demand_mismatch")
            accepted[demand_id] = item
    counts["accepted"] = len(accepted)
    active = {d.id: d for d in demands.list_active() if d.id in accepted}
    if set(active) != set(accepted) or any(entry["demand"] not in accepted for entry in bindings or []):
        raise Failure("bindings_unmatched" if bindings else "intake_failed")
    return items, accepted, active


def pinned_token(views, generation):
    """The token of views frozen on exactly this generation."""
    from datumoj.rikolto.core.models import GenerationToken

    token = views.generation_token
    if GenerationToken.parse(token).generation != generation:
        raise Failure("generation_mismatch")
    return token


def build_profiles(generation, views, profiles, registry):
    """Returns the number of profiles and the skipped input units."""
    from datumoj.eltiro.profiles import generate_profiles

    skipped = []
    made = generate_profiles(generation, observations=views.observations, catalog=views.catalog, chunks=views.chunks,
                             registry=registry, store=profiles, skipped=skipped)
    return len(made), skipped


def match_all(generation, views, profiles, matches, active, consumers):
    """Full deterministic matching of every demand: no vector recall, no model."""
    from datumoj.eltiro.matching import match_demand

    return {demand_id: match_demand(demand, generation, profiles=profiles, consumer=consumers[demand.consumer],
                                    observations=views.observations, catalog=views.catalog, chunks=views.chunks,
                                    store=matches, vector=False, model=False)
            for demand_id, demand in active.items()}


def listed_entries(generation, matches, active, bindings):
    """The list entries per demand; every one must name an existing candidate before anything runs or is decided."""
    entries = {demand_id: [e for e in bindings or [] if e["demand"] == demand_id] for demand_id in active}
    for demand_id, demand in active.items():
        records = matches.for_demand(demand.id, demand.version, generation)
        for entry in entries[demand_id]:
            entry["hits"] = sum(hit(record, entry) for record in records)
            if entry["hits"] == 0:
                raise Failure("bindings_unmatched")
    return entries


def confirm(generation, matches, active, entries, counts):
    """For a demand with entries: confirm the listed candidates and reject all its others."""
    for demand_id, demand in active.items():
        if entries[demand_id]:
            for record in matches.for_demand(demand.id, demand.version, generation):
                decision = "confirmed" if any(hit(record, e) for e in entries[demand_id]) else "rejected"
                matches.set_confirmation(demand.id, demand.version, record.indicator_key, record.series,
                                         generation, decision)
                counts["confirmed"] += decision == "confirmed"


def skipped_view(skipped):
    # Unit keys and error kinds only: no input values, no source text.
    return {"total": len(skipped), "units": [
        {"unit": cap(item["unit"]), "error": item["error"], "fields": [cap(f) for f in item["fields"]]}
        for item in skipped[:100]]}


def plain_number(text):
    """The digits of a finite number without sign, exponent or zeros after the point ('6000000000.0' -> '6000000000')."""
    try:
        number = Decimal(text)
    except (InvalidOperation, ValueError, TypeError):
        return None
    if not number.is_finite() or abs(number.adjusted()) > 40:
        return None
    return format(abs(number).normalize(), "f")


def value_like(text):
    """The plain form of ``text`` when it is long enough to be taken for an observation value, else None."""
    plain = plain_number(text) if isinstance(text, (str, Decimal)) and len(str(text)) <= 64 else None
    return plain if plain is not None and len(plain.replace(".", "")) >= MIN_VALUE_DIGITS else None


def summary_needles(observations, records):
    """What the summary must not contain, from every candidate of the round (also those that are rejected or never run).

    The observation values of each candidate series come from the observation store, not from a run: only a run's
    values end up in the package, and a candidate that is never confirmed has none. Also the numeric values of the
    dimensions the whitelist leaves out. Any failing or truncated query fails the run: a check that cannot see stays shut.
    """
    from datumoj.eltiro.contracts import BATCH_QUERY_TIMEOUT_S
    from datumoj.eltiro.models import series_dimension_count_sql

    def quote(text):
        return "'" + text.replace("'", "''") + "'"

    needles, done = set(), set()
    for record in records:
        series = record.series
        needles.update(plain for key, value in series.fixed_dimensions.items()
                       if key.lower() not in SUMMARY_DIMENSIONS and (plain := value_like(value)))
        identity = (series.source_id, series.table_key, series.indicator, series.indicator_code,
                    tuple(sorted(series.fixed_dimensions.items())))
        if identity in done:
            continue
        done.add(identity)
        where = [f"source_id = {quote(series.source_id)}", f"table_key = {quote(series.table_key)}",
                 f"indicator = {quote(series.indicator)}",
                 "indicator_code IS NULL" if series.indicator_code is None else
                 f"indicator_code = {quote(series.indicator_code)}",
                 f"{series_dimension_count_sql(quote)} = {len(series.fixed_dimensions)}", "value IS NOT NULL"]
        for key, value in sorted(series.fixed_dimensions.items()):
            pointer = "/" + key.replace("~", "~0").replace("/", "~1")
            where.append(f"json_extract_string(dims, {quote(pointer)}) = {quote(value)}")
        result = observations.query_readonly("SELECT DISTINCT value FROM observations WHERE " + " AND ".join(where),
                                             max_rows=MAX_NEEDLE_ROWS, timeout_s=BATCH_QUERY_TIMEOUT_S)
        needles.update(plain for (value,) in result.rows if (plain := value_like(value)))
    return needles


def check_summary(text, needles):
    """Fixed failure when any number of ``text`` equals a needle; the number itself is never reported."""
    found = {plain for token in NUMBER_TOKEN.findall(text) if (plain := plain_number(token))}
    if found & needles:
        raise Failure(SUMMARY_LEAK)


def write_outputs(output, summary, needles, packages=()):
    """The only way out of this script: render, check, and only then create the output directory.

    Nothing is created when the check fails, so there is nothing for the upload step to find either.
    """
    summary["no_observation_values"] = True
    text, report = json_text(summary) + "\n", markdown(summary)
    check_summary(text + report, needles)
    output.mkdir(parents=True, exist_ok=True)
    for demand_id, path in packages:
        shutil.copytree(path, output / "packages" / demand_id)
    (output / "summary.json").write_text(text, encoding="utf-8")
    (output / "summary.md").write_text(report, encoding="utf-8")


def new_summary(schema, bindings, models_note):
    return {"schema": schema, "commit_sha": os.environ.get("GITHUB_SHA", "unknown"),
            "mode": "bindings" if bindings else "candidates_only", "models": models_note}


def execute(root, ids, sources, bindings, output, generation, mark, counts, models_note):
    """Everything after the restore. ``counts`` is the public counter dict; ``mark`` writes a phase line."""
    from datumoj.eltiro.executor import run_registered
    from datumoj.eltiro.gaps import gap_report
    from datumoj.eltiro.intake import load_consumers
    from datumoj.eltiro.license_gate import LicenseGateError
    from datumoj.eltiro.match_store import SQLiteMatchStore
    from datumoj.eltiro.package import package_run
    from datumoj.eltiro.profile_store import SQLiteProfileStore
    from datumoj.eltiro.registry_store import SQLiteDemandRegistry
    from datumoj.rikolto.core.registry import load_registry
    from datumoj.rikolto.wiring import open_generation_views

    registry = load_registry(SOURCES_DIR)
    mark("intake", demands=len(ids))
    summary = {**new_summary("eltiro-cloud-summary/v1", bindings, models_note),
               "generation": generation, "generation_token": None}
    packages = []
    (root / "eltiro").mkdir(exist_ok=True)
    with SQLiteDemandRegistry(root / "eltiro/demands.sqlite3") as demands:
        summary["demands"], accepted, active = inject(root, ids, sources, bindings, demands, registry, counts)

        mark("matching", accepted=len(accepted))
        consumers = {c.id: c for c in load_consumers(root).consumers}
        with (open_generation_views(root) as views, SQLiteProfileStore(root) as profiles,
              SQLiteMatchStore(root) as matches):
            token = summary["generation_token"] = pinned_token(views, generation)
            counts["profiles"], skipped = build_profiles(generation, views, profiles, registry)
            counts["skipped_units"] = len(skipped)
            summary["skipped_units"] = skipped_view(skipped)
            for demand_id, result in match_all(generation, views, profiles, matches, active, consumers).items():
                accepted[demand_id]["preferred_sources"] = preferred_view(
                    active[demand_id], profiles.list(generation), result.missing_evidence)
            entries = listed_entries(generation, matches, active, bindings)

        mark("run", demands=len(active))

        def execute_run(demand):
            counts["runs"] += 1
            return run_registered(demand.id, generation_token=token, data_root=root, registry=registry, demands=demands)

        for demand_id, demand in active.items():
            accepted[demand_id]["unconfirmed_run"] = run_view(root, execute_run(demand), demand)
        if bindings:
            mark("confirm", demands=sum(bool(e) for e in entries.values()))
            with SQLiteMatchStore(root) as matches:
                confirm(generation, matches, active, entries, counts)
            for demand_id, demand in active.items():
                if not entries[demand_id]:
                    continue
                accepted[demand_id]["bindings"] = [
                    {**{k: e[k] for k in sorted(BINDING_KEYS - {"dimensions"})},
                     **dict(zip(("dimensions", "omitted_dimensions"), public_dimensions(e["dimensions"]), strict=True)),
                     "candidates_hit": e["hits"]} for e in entries[demand_id]]
                record = execute_run(demand)
                accepted[demand_id]["confirmed_run"] = run_view(root, record, demand)
                mark("package", demands=len(active))
                levels = lineage(root, record["run_id"], registry)
                gate = {"lineage": levels}
                try:
                    delivery = package_run(record["run_id"], data_root=root, registry=registry,
                                           consumers=consumers, demands=demands)
                except LicenseGateError as exc:
                    counts["refused"] += 1
                    gate.update(status="refused", code=exc.code, sources=list(exc.sources))
                else:
                    ok, reason, others = upload_decision(levels, delivery["row_count"])
                    gate.update(status="passed", row_count=delivery["row_count"], file_count=delivery["file_count"],
                                uploaded=ok, not_uploaded_reason=reason, not_uploaded_sources=others)
                    if ok:
                        packages.append((demand_id, Path(delivery["path"])))
                        gate["package"] = f"packages/{demand_id}"
                accepted[demand_id]["license_gate"] = gate
        mark("gaps", demands=len(active))
        every = []  # all candidates of the round, whatever their confirmation: the check scans for their values
        with SQLiteProfileStore(root) as profiles, SQLiteMatchStore(root) as matches:
            for demand_id, demand in active.items():
                item = accepted[demand_id]
                item["version"] = demand.version
                records = matches.for_demand(demand.id, demand.version, generation)
                every.extend(records)
                report = gap_report(demand, generation, consumer=consumers[demand.consumer], matches=matches,
                                    profiles=profiles, registry=registry, data_dir=root)
                gaps = {i["key"]: i for i in report["indicators"]}
                item["indicators"] = []
                for indicator in demand.indicators:
                    found = gaps[indicator.key]
                    candidates = [candidate_view(r, profiles.get(generation, r.series)) for r in records
                                  if r.indicator_key == indicator.key]
                    counts["candidates"] += len(candidates)
                    item["indicators"].append({
                        "key": indicator.key, "min_sources": indicator.min_sources,
                        "preferred_sources": list(indicator.preferred_sources), "candidates": candidates,
                        "gap_report": {"bound_sources": found["bound_sources"],
                                       "gaps": [g["kind"] for g in found["gaps"]],
                                       "possible_sources": found["possible_sources"]}})
        with open_generation_views(root) as views:
            needles = summary_needles(views.observations, every)
    mark("artifacts", packages=len(packages))
    counts["packages"] = len(packages)
    write_outputs(output, summary, needles, packages)


def refresh_generations(data_dir):
    """(previous, latest) from the published history, chosen once, before the first restore."""
    history = generation_history(data_dir)
    if len(history) < 2:
        raise Failure("previous_generation_missing")  # never fall back to the latest generation alone
    return history[1], history[0]


def restore_previous(data_dir, generation):
    try:
        restore_generation(data_dir, generation)
    except Failure as exc:
        if str(exc) == "generation_not_found":  # cleaned up after the history was read
            raise Failure("previous_generation_missing") from None
        raise


def replace_replica(root, generation):
    """Swap the Rikolto replica in ``root`` for another generation; Eltiro's own directories survive.

    Only for a ``root`` this run restored: that restore accepted only an empty or new directory, so everything in it
    besides ``ELTIRO_STATE`` is replica data. The state moves beside ``root`` and stays there if the restore fails.
    """
    keep = Path(tempfile.mkdtemp(prefix=".eltiro-keep-", dir=root.parent))
    for name in ELTIRO_STATE:
        (root / name).rename(keep / name)
    shutil.rmtree(root)  # the old replica goes first: the runner need not hold two generations
    restore_generation(root, generation)
    for name in ELTIRO_STATE:
        (keep / name).rename(root / name)
    keep.rmdir()


def gap_kinds(root, generation, active, consumers, registry):
    """Gap kinds only, per demand and indicator."""
    from datumoj.eltiro.gaps import gap_report
    from datumoj.eltiro.match_store import SQLiteMatchStore
    from datumoj.eltiro.profile_store import SQLiteProfileStore

    with SQLiteProfileStore(root) as profiles, SQLiteMatchStore(root) as matches:
        return {demand_id: {item["key"]: [gap["kind"] for gap in item["gaps"]] for item in gap_report(
            demand, generation, consumer=consumers[demand.consumer], matches=matches, profiles=profiles,
            registry=registry, data_dir=root)["indicators"]} for demand_id, demand in active.items()}


def alert_view(store, generation):
    """Alert counts per kind, demand and indicator; no series identity, no details."""
    found = Counter((alert.kind, alert.demand, alert.indicator_key)
                    for alert in store.list_alerts(include_acked=True) if alert.generation == generation)
    return [{"kind": kind, "demand": demand, "indicator": indicator, "count": count}
            for (kind, demand, indicator), count in sorted(found.items())]


def execute_refresh(data_dir, ids, sources, bindings, output, result, mark, marks, counts, models_note):
    """Match the previous generation, then refresh incrementally on the latest one; the summary holds counts only.

    Nothing is run or packaged. ``result`` receives the two generation numbers; ``marks`` holds the phase start times.
    """
    from datumoj.eltiro import rematch
    from datumoj.eltiro.alerts import SQLiteAlertStore
    from datumoj.eltiro.intake import load_consumers
    from datumoj.eltiro.match_store import SQLiteMatchStore
    from datumoj.eltiro.profile_store import SQLiteProfileStore
    from datumoj.eltiro.registry_store import SQLiteDemandRegistry
    from datumoj.rikolto.core.registry import load_registry
    from datumoj.rikolto.wiring import open_generation_views

    previous, latest = refresh_generations(data_dir)
    result.update(generation=latest, previous_generation=previous)
    mark("restore_previous", generation=previous)
    restore_previous(data_dir, previous)
    root = Path(data_dir).resolve()
    registry = load_registry(SOURCES_DIR)
    profile_counts, skipped_counts = {}, {}

    def profile(generation, label, views, profiles):
        profile_counts[label], skipped = build_profiles(generation, views, profiles, registry)
        skipped_counts[label] = len(skipped)
        counts["profiles"] += profile_counts[label]
        counts["skipped_units"] += skipped_counts[label]

    mark("intake", demands=len(ids))
    (root / "eltiro").mkdir(exist_ok=True)
    with SQLiteDemandRegistry(root / "eltiro/demands.sqlite3") as demands:
        items, accepted, active = inject(root, ids, sources, bindings, demands, registry, counts)
        consumers = {c.id: c for c in load_consumers(root).consumers}
    mark("match_previous", accepted=len(accepted))
    with (open_generation_views(root) as views, SQLiteProfileStore(root) as profiles,
          SQLiteMatchStore(root) as matches):
        pinned_token(views, previous)
        profile(previous, "previous", views, profiles)
        match_all(previous, views, profiles, matches, active, consumers)
        entries = listed_entries(previous, matches, active, bindings)
        if bindings:
            mark("confirm", demands=sum(bool(e) for e in entries.values()))
            confirm(previous, matches, active, entries, counts)
    mark("gaps_before", demands=len(active))
    before = gap_kinds(root, previous, active, consumers, registry)

    # Every store under ``root`` is closed here: the replica is replaced around Eltiro's state.
    mark("restore_latest", generation=latest)
    replace_replica(root, latest)
    mark("profiles_latest")
    with (open_generation_views(root) as views, SQLiteDemandRegistry(root / "eltiro/demands.sqlite3") as demands,
          SQLiteProfileStore(root) as profiles, SQLiteMatchStore(root) as matches,
          SQLiteAlertStore(root) as alerts):
        pinned_token(views, latest)
        profile(latest, "latest", views, profiles)
        as_of = datetime.now(UTC).date()  # one date for both calls: a retry across midnight must see the same one

        def refresh():
            return rematch.refresh(
                latest, previous, registry=demands, profiles=profiles, consumers=consumers, store=matches,
                alerts=alerts, observations=views.observations, catalog=views.catalog, chunks=views.chunks,
                as_of=as_of, vector=False, model=False)

        mark("refresh", demands=len(active))
        first = refresh()
        counts.update(rematched=first.rematched, reused=first.carried, alerts=first.alerts)
        every = [r for d in active.values() for r in matches.for_demand(d.id, d.version, latest)]
        counts["candidates"] = len(every)
        needles = summary_needles(views.observations, every)
        raised = alert_view(alerts, latest)
        mark("gaps_after", demands=len(active))
        after = gap_kinds(root, latest, active, consumers, registry)
        mark("retry", demands=len(active))
        counts["retry_alerts"] = refresh().alerts

    mark("artifacts")
    for demand_id, demand in active.items():
        accepted[demand_id]["version"] = demand.version
        accepted[demand_id]["indicators"] = [
            {"key": i.key, "gaps_before": before[demand_id][i.key], "gaps_after": after[demand_id][i.key]}
            for i in demand.indicators]
    summary = {
        **new_summary("eltiro-cloud-refresh-summary/v1", bindings, models_note), "run_mode": "refresh",
        "generations": {"previous": previous, "latest": latest},
        "profiles": profile_counts, "skipped_units": skipped_counts,
        "refresh": {"rematched": first.rematched, "reused": first.carried, "alerts": raised},
        "retry_alerts": counts["retry_alerts"],
        # Every phase before this one, from its start to the start of the next.
        "timings_s": {phase: round(end - start, 1) for (phase, start), (_, end) in zip(marks, marks[1:], strict=False)},
        "demands": items,
    }
    write_outputs(output, summary, needles)
    if counts["retry_alerts"]:
        raise Failure("retry_alerts_not_zero")


def where(exc):
    """Exception class chain and the innermost repository frame: no message, no values, no absolute paths."""
    chain, seen = [], exc
    while seen is not None and len(chain) < 4:
        chain.append(type(seen).__name__)
        seen = seen.__cause__ or seen.__context__
    frames = []
    for frame in traceback.extract_tb(exc.__traceback__):
        path = Path(frame.filename).resolve()
        if any(path.is_relative_to(ROOT / part) for part in ("src", "scripts")):
            frames.append(f"{path.relative_to(ROOT)}:{frame.lineno}")
    at = frames[-1] if frames else None
    found = {"error_type": "<-".join(chain), "error_at": at}
    if callable(getattr(exc, "errors", None)):
        # pydantic: field locations and error kinds only; the offending input is left out.
        try:
            found["error_fields"] = [cap(".".join(map(str, e["loc"])) + ":" + e["type"])
                                     for e in exc.errors(include_input=False, include_url=False)][:10]
        except Exception:  # noqa: BLE001 -- diagnostics must never replace the real failure.
            pass
    tb, unit = exc.__traceback__, None
    while tb is not None:
        row = tb.tb_frame.f_locals.get("row")
        if isinstance(getattr(row, "source_id", None), str) and isinstance(getattr(row, "table_key", None), str):
            unit = cap(f"{row.source_id}/{row.table_key}")  # registry id and table key: metadata, not values
        tb = tb.tb_next
    if unit is not None:
        found["error_unit"] = unit
    return found


def run(data_dir, demand_ids, bindings_path, output, *, mode="run", demands_dir=DEMANDS_DIR,
        bindings_dir=BINDINGS_DIR):
    started = monotonic()
    counts = {"demands": 0, "accepted": 0, "profiles": 0, "candidates": 0, "confirmed": 0, "runs": 0,
              "refused": 0, "packages": 0, "skipped_units": 0}
    result = {"phase": "arguments", "generation": None, "error_code": None, "exit_status": 1}
    if mode == "refresh":
        result["previous_generation"] = None
        counts.update(rematched=0, reused=0, alerts=0, retry_alerts=None)  # None until the retry has run
    marks = []
    with quiet() as out:
        def mark(phase, **numbers):
            # Phase name and numbers only, written when the phase starts.
            result["phase"] = phase
            now = monotonic()
            marks.append((phase, now))
            out(json.dumps({"phase": phase, "elapsed_s": round(now - started, 1), **numbers}, sort_keys=True))

        try:
            from pull_check import _read_meter

            if mode not in MODES:
                raise Failure("invalid_mode")
            ids = parse_demands(demand_ids)
            counts["demands"] = len(ids)
            sources = {demand_id: read_demand(demand_id, demands_dir) for demand_id in ids}
            bindings = load_bindings(bindings_path, bindings_dir, ids) if bindings_path else None
            if Path(output).exists() and any(Path(output).iterdir()):
                raise Failure("output_not_empty")  # an old packages/ would ride along in this artifact
            note = {"calls": 0, "note": "no model client is created; matching runs with vector=False, model=False"}
            mark("restore" if mode == "run" else "history")
            with _read_meter():
                if mode == "run":
                    result["generation"] = generation = restore_latest(data_dir)
                    root = Path(data_dir).resolve()
                    execute(root, ids, sources, bindings, Path(output), generation, mark, counts, note)
                else:
                    execute_refresh(data_dir, ids, sources, bindings, Path(output), result, mark, marks, counts, note)
            result.update(phase="complete", exit_status=0)
        except Exception as exc:  # noqa: BLE001 -- Only fixed phases, fixed codes and counts cross the public boundary.
            result["exit_status"] = 1
            result["error_code"] = str(exc) if isinstance(exc, Failure) else f"{result['phase']}_failed"
            if not isinstance(exc, Failure):
                result.update(where(exc))
    return {**result, **counts}


def main(argv=None):
    with quiet():
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument("data_dir", type=Path)
        parser.add_argument("output_dir", type=Path)
        parser.add_argument("--demands", required=True)
        parser.add_argument("--bindings")
        parser.add_argument("--mode", choices=MODES, default="run")
        args = parser.parse_args(argv)
    summary = run(args.data_dir, args.demands, args.bindings, args.output_dir, mode=args.mode)
    print(json.dumps(summary, sort_keys=True), flush=True)
    return summary["exit_status"]


if __name__ == "__main__":
    raise SystemExit(main())
