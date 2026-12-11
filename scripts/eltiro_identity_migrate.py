#!/usr/bin/env python3
"""Rewrite the ``eval/eltiro`` files from series-identity/2 to series-identity/3 and say what did not map.

/3 keeps only identifiers in a series identity: time coordinates (``year``, ``TIME_PERIOD``) and non-identity fields
(``cifvalue``, ``fobvalue``, ``datasetChecksum``) are no longer dimensions (``datumoj.eltiro.models``). ``year`` is
dropped only when it is known to be the observation's time (as ``series_dimensions`` does): it equals the entry's
``period``, or, where the entry has none (gold, bindings), the source's parser only ever wrote the observation's year
there (Comtrade, WTO). So the rewrite drops those keys from

* ``gold/*.yaml``      ``series: {... "fixed_dimensions": {...}}`` lines,
* ``bindings/*.yaml``  ``dimensions: {...}`` of every binding,
* ``values/*.yaml``    ``selector: {...}`` lines.

Only the lines that change are touched; comments, order and the rest of every file stay byte for byte. Nothing is dropped
silently: every entry goes into the correspondence table (old identity, new identity, removed keys), and an entry that
has no real /3 counterpart is listed in the unmatched file with the reason, still present in the rewritten output:

* ``placeholder``  the table key says "unresolved": the entry never named a real ingested series (README: H2 must replace it);
* ``year_unconfirmed`` ``year`` was kept: there is no observation time to compare it with, or it differs from it;
* ``unknown_keys`` a Comtrade entry with dimension keys the parser does not write (reporter, partner, partner2, flow, cmd,
  customs, mot, classification);
* ``collision``    two gold entries of one file and indicator key, or two bindings of one file, demand and indicator, that
  differed under /2 end up with the same /3 identity (the loaders reject such a file; both stay for a person). It
  replaces any other reason of those entries;
* ``empty``        a binding that had dimensions has none left, so it would match every series of its indicator code.

Usage: eltiro_identity_migrate.py --root eval/eltiro --out OUT_DIR [--table-dir DIR]
(``--out`` may equal ``--root``; the tables ``identity-map.json`` and ``unmatched.json`` go to ``--table-dir``.)
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from bisect import bisect_right
from collections import defaultdict
from pathlib import Path

import yaml

from datumoj.eltiro.models import NON_IDENTITY_DIMENSIONS, SERIES_IDENTITY_RULE, TIME_DIMENSIONS

REMOVED = frozenset(TIME_DIMENSIONS) | frozenset(NON_IDENTITY_DIMENSIONS)
COMTRADE_SOURCES = frozenset({"intl-comtrade", "intl-un-comtrade"})
COMTRADE_KEYS = frozenset({"reporter", "partner", "partner2", "flow", "cmd", "customs", "mot", "classification"})
# Sources whose parser wrote ``year`` as the row's own time_label and nothing else.
YEAR_IS_PERIOD_SOURCES = COMTRADE_SOURCES | {"intl-wto"}

_ID = re.compile(r'^\s*- id: "(?P<id>[^"]*)"')
_SERIES = re.compile(r"^(?P<head>\s*series: )(?P<body>\{.*\})(?P<tail>\s*)$")
_SELECTOR = re.compile(r"^(?P<head>\s*selector: )(?P<body>\{.*\})(?P<tail>\s*)$")
_BINDING_DIMS = re.compile(r"(?P<head>dimensions: )\{(?P<body>[^{}]*)\}")


def _flow_pairs(body: str) -> dict[str, str]:
    data = yaml.safe_load("{" + body + "}")
    return {str(k): str(v) for k, v in (data or {}).items()}


def _flow_without(body: str, dims: dict[str, str], removed: list[str]) -> str:
    """``body`` of a flat flow mapping minus the removed keys, with the other items kept as written (quoting included)."""
    items = [item.strip() for item in body.split(",") if item.strip()]
    if len(items) != len(dims):
        raise ValueError(f"cannot split the flow mapping safely: {{{body}}}")
    return ", ".join(item for item in items if item.split(":", 1)[0].strip().strip("\"'") not in removed)


def _strip(dims: dict[str, str], source_id: str | None, period: str | None = None) -> tuple[dict[str, str], list[str]]:
    removed = set(dims) & REMOVED
    if "year" in removed and not (str(dims["year"]) == str(period) if period is not None
                                  else source_id in YEAR_IS_PERIOD_SOURCES):
        removed.remove("year")
    return {k: v for k, v in dims.items() if k not in removed}, sorted(removed)


def _reason(source_id: str | None, table_key: str | None, dims: dict[str, str], emptied: bool) -> str | None:
    if table_key is not None and "unresolved" in table_key:
        return "placeholder"
    if "year" in dims:
        return "year_unconfirmed"
    if source_id in COMTRADE_SOURCES and not set(dims) <= COMTRADE_KEYS:
        return "unknown_keys"
    if emptied:
        return "empty"
    return None


def _entry(file: str, line: int, ident: str | None, old: dict, new: dict, removed: list[str], reason: str | None) -> dict:
    return {"file": file, "line": line, "id": ident, "old": old, "new": new, "removed_keys": removed,
            "status": "rewritten" if removed else "unchanged", "unmatched": reason}


def _entry_lines(text: str) -> list[int]:
    """The first line (from 1) of every item of the document's ``entries``, in order."""
    root = yaml.compose(text, Loader=yaml.SafeLoader)
    items = {key.value: value for key, value in root.value}["entries"].value
    return [item.start_mark.line + 1 for item in items]


def _gold(file: str, lines: list[str]) -> tuple[list[str], list[dict]]:
    out, entries = [], []
    # ``id`` and ``indicator_key`` may sit anywhere in their entry and be written any way YAML allows, so both come from
    # the parsed entry whose lines hold this ``series:``.
    text = "\n".join(lines)
    rows = (yaml.safe_load(text) or {}).get("entries") or []
    starts = _entry_lines(text) if rows else []
    for number, line in enumerate(lines, 1):
        if (m := _SERIES.match(line)):
            row = rows[bisect_right(starts, number) - 1]
            old = json.loads(m["body"])
            dims, removed = _strip(old.get("fixed_dimensions", {}), old["source_id"])
            new = {**old, "fixed_dimensions": dims}
            if removed:
                line = m["head"] + json.dumps(new, ensure_ascii=False) + m["tail"]
            reason = _reason(old["source_id"], old.get("table_key"), dims, False)
            entry = _entry(file, number, row.get("id"), old, new, removed, reason)
            entries.append({**entry, "indicator_key": row.get("indicator_key")})
        out.append(line)
    return out, entries


def _bindings(file: str, lines: list[str]) -> tuple[list[str], list[dict]]:
    out, entries = [], []
    for number, line in enumerate(lines, 1):
        m = None if line.lstrip().startswith("#") else _BINDING_DIMS.search(line)
        if m:
            row = yaml.safe_load(line.strip()[1:].strip())  # the line is "- {flow mapping}"
            old = {"demand": row["demand"], "indicator": row["indicator"], "source_id": row["source_id"],
                   "indicator_code": row.get("indicator_code"), "dimensions": _flow_pairs(m["body"])}
            dims, removed = _strip(old["dimensions"], old["source_id"])
            new = {**old, "dimensions": dims}
            if removed:
                kept = _flow_without(m["body"], old["dimensions"], removed)
                line = line[:m.start()] + m["head"] + "{" + kept + "}" + line[m.end():]
            reason = _reason(old["source_id"], None, dims, bool(removed) and not dims)
            entries.append(_entry(file, number, f"{old['demand']}/{old['indicator']}", old, new, removed, reason))
        out.append(line)
    return out, entries


def _values(file: str, lines: list[str]) -> tuple[list[str], list[dict]]:
    out, entries, ident = [], [], None
    for number, line in enumerate(lines, 1):
        if (m := _ID.match(line)):
            ident = m["id"]
        if (m := _SELECTOR.match(line)):
            old = json.loads(m["body"])
            new, removed = _strip(old, old.get("source_id"), old.get("period"))
            if removed:
                line = m["head"] + json.dumps(new, ensure_ascii=False) + m["tail"]
            reason = "year_unconfirmed" if "year" in new else None
            entries.append(_entry(file, number, ident, old, new, removed, reason))
        out.append(line)
    return out, entries


def _collisions(entries: list[dict]) -> None:
    """Entries that differed under /2 and are the same under /3: gold per indicator key (``GoldSet._unique``), bindings
    per demand and indicator (both are inside ``new``)."""
    seen = defaultdict(list)
    for entry in entries:
        if entry["file"].startswith(("gold/", "bindings/")):
            key = (entry["file"], entry.get("indicator_key"), json.dumps(entry["new"], sort_keys=True))
            seen[key].append(entry)
    for group in seen.values():
        if len({json.dumps(entry["old"], sort_keys=True) for entry in group}) > 1:
            for entry in group:
                entry["unmatched"] = "collision"  # the whole file no longer loads: outranks the entry's own reason


def migrate(root: Path, out: Path) -> list[dict]:
    """Rewrite every bindings/gold/values file of ``root`` into ``out``; return the correspondence table."""
    entries = []
    for sub, handler in (("bindings", _bindings), ("gold", _gold), ("values", _values)):
        for path in sorted((root / sub).glob("*.yaml")):
            lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
            rewritten, found = handler(f"{sub}/{path.name}", [ln.rstrip("\n") for ln in lines])
            ends = "\n" if lines and lines[-1].endswith("\n") else ""
            target = out / sub / path.name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("\n".join(rewritten) + ends, encoding="utf-8")
            entries += found
    _collisions(entries)
    return entries


def render(entries: list[dict]) -> tuple[str, str]:
    table = {"from": "series-identity/2", "to": SERIES_IDENTITY_RULE, "removed_keys": sorted(REMOVED), "entries": entries}
    unmatched = {"from": "series-identity/2", "to": SERIES_IDENTITY_RULE,
                 "entries": [e for e in entries if e["unmatched"]]}
    return _dump(table), _dump(unmatched)


def _dump(doc: dict) -> str:
    """JSON with one entry per line, so a reviewer can read the table and diff it."""
    head = json.dumps({k: v for k, v in doc.items() if k != "entries"}, ensure_ascii=False)[:-1]
    rows = ",\n".join("  " + json.dumps(entry, ensure_ascii=False) for entry in doc["entries"])
    return f'{head}, "entries": [\n{rows}\n]}}\n' if rows else f'{head}, "entries": []}}\n'


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--table-dir", type=Path)
    args = parser.parse_args(argv)
    entries = migrate(args.root, args.out)
    table, unmatched = render(entries)
    if args.table_dir:
        args.table_dir.mkdir(parents=True, exist_ok=True)
        (args.table_dir / "identity-map.json").write_text(table, encoding="utf-8")
        (args.table_dir / "unmatched.json").write_text(unmatched, encoding="utf-8")
    print(f"{len(entries)} entries, {sum(1 for e in entries if e['removed_keys'])} rewritten, "
          f"{sum(1 for e in entries if e['unmatched'])} unmatched", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
