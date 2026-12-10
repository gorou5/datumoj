"""Registry-authoritative, fail-closed row/column export policy (no I/O)."""

from __future__ import annotations

import unicodedata
from collections import defaultdict
from decimal import Decimal

from datumoj.eltiro.models import MAX_LABEL_LENGTH, CitationEntry, LicenseSummary
from datumoj.rikolto.core.contracts import SourceSpec
from datumoj.rikolto.core.models import Outflow

_RANK = {Outflow.raw_ok: 0, Outflow.derived_only: 1, Outflow.no_outflow: 2}
# An allowlist prevents future source-text columns from silently becoming exportable.
IDENTIFIERS = (
    "citation_id", "symbol", "country", "region_scheme", "region", "period", "source",
    "release_id", "released_at", "release_position",
    # Codes and a YYYY-MM month that the package step reads from the series identity and period.
    "reporter", "partner", "flow", "valuation", "month",
)
NUMBERS = ("value", "spread_range")
UNITS = ("unit",)
RAW_TEXT = ("series", "note")


class LicenseGateError(ValueError):
    """Public diagnostics contain only a fixed code and validated source ids."""

    def __init__(self, code: str, sources=(), violations=None):
        self.code = code
        self.sources = tuple(sorted(set(sources)))
        # Every violated code with its sources, so one run names them all; ``code``/``sources`` stay the first.
        self.violations = {c: tuple(sorted(set(s))) for c, s in (violations or {code: sources}).items()}
        super().__init__(code)

    def public(self) -> dict:
        """code and sources; ``violations`` only when more than one code was violated (older readers see no change)."""
        out = {"code": self.code, "sources": self.sources}
        if len(self.violations) > 1:
            out["violations"] = self.violations
        return out


def source_level(registry, source_id):
    spec = registry.get(source_id)
    if spec is None:
        return Outflow.no_outflow
    spec = SourceSpec.model_validate(spec.model_dump())
    return Outflow.no_outflow if spec.id != source_id else Outflow(spec.license.outflow)


def check_rows(rows, citations, *, registry, demand, consumer, audit=None):
    """Validate complete lineage and sanitize every selected cell before any write.

    Citations retain only the typed identity and operation chain, never executor
    steps, profiles, evidence snippets, cached licenses or source attachments.
    """
    indexed = {}
    for item in citations:
        key = item["citation_id"]
        if key in indexed:
            raise LicenseGateError("invalid_lineage")
        indexed[key] = item["citation"]
    clean, index, levels = [], {}, {}
    # (code, source) pairs of every violating row; the first code seen is reported with all its sources.
    violations = []
    for row in rows:
        key = row["citation_id"]
        try:
            if key in index or key not in indexed:
                raise LicenseGateError("invalid_lineage")
            try:
                citation = CitationEntry.model_validate(indexed[key])
            except ValueError:
                raise LicenseGateError("invalid_lineage") from None
        except LicenseGateError:
            # An earlier license violation keeps priority, as when the gate stopped at the first one.
            if violations:
                break
            raise
        row_levels = {obs.source_id: source_level(registry, obs.source_id) for obs in citation.inputs}
        levels.update(row_levels)
        forbidden = [s for s, level in row_levels.items() if level == Outflow.no_outflow]
        unauthorized = set(row_levels) - set(consumer.allowed_sources)
        level = max(row_levels.values(), key=_RANK.__getitem__)
        code = None
        if forbidden:
            code, bad = "no_outflow", forbidden
        elif unauthorized:
            code, bad = "source_forbidden", unauthorized
        elif level not in demand.accept_outflow:
            code, bad = "demand_outflow_forbidden", row_levels
        elif level not in consumer.accept_outflow:
            code, bad = "consumer_outflow_forbidden", row_levels
        elif any(row.get(column) is not None and (
                not isinstance(row[column], Decimal) or not row[column].is_finite()) for column in NUMBERS):
            code, bad = "invalid_numeric_type", row_levels
        if code:
            violations.extend((code, s) for s in bad)
            index[key] = citation
            continue
        columns = IDENTIFIERS + NUMBERS + UNITS + (RAW_TEXT if level == Outflow.raw_ok else ())
        selected = {column: row.get(column) for column in columns if column in row}
        unit = selected.get("unit")
        if unit is not None and (
                not isinstance(unit, str) or not unit.strip() or len(unit) > MAX_LABEL_LENGTH
                or any(unicodedata.category(c) in {"Cc", "Cf", "Cs", "Zl", "Zp"} for c in unit)):
            selected["unit"] = None
            if audit is not None:
                audit.append({"citation_id": key, "column": "unit", "code": "invalid_unit"})
        clean.append(selected)
        index[key] = citation
    if violations:
        first = violations[0][0]
        grouped = defaultdict(set)
        for c, s in violations:
            grouped[c].add(s)
        raise LicenseGateError(first, grouped[first], dict(grouped))
    summary = LicenseSummary(outflow=max(levels.values(), key=_RANK.__getitem__) if levels else Outflow.no_outflow,
                             by_source=dict(sorted(levels.items())))
    return clean, index, summary
