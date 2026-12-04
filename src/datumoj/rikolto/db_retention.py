"""Bound the local databases: superseded versions, expired bulletins, manifest rows, free pages.

Input is a local data directory and a clock; output is a plan that can be executed. Public
results hold only counts, bytes and source IDs. Execute only while holding the write
lease and ``local_write``; the planner itself never writes.

Version age uses db_usage's rule: a version is superseded when the first later stored
version of the same document was fetched. Unknown times are never deleted. Bulletin
expiry uses the same fetch time of the current version.
"""

from __future__ import annotations

import json
import os
import sqlite3
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import closing
from datetime import datetime, timedelta
from itertools import groupby
from pathlib import Path

from datumoj.rikolto.core.contracts import SourceSpec
from datumoj.rikolto.core.state import _raw_policy
from datumoj.rikolto.crawlers.jma_feed import _updated_at
from datumoj.rikolto.db_usage import _SOURCE, _bucket, _time, _versions
from datumoj.rikolto.index.vector import delete_vectors, maintain_vectors
from datumoj.rikolto.store.chunks import SqliteChunkStore

RECENT = timedelta(hours=48)
DEFAULT_INCREMENTAL_PAGES = 5000
MAX_INCREMENTAL_PAGES = 50000
_BATCH = 500


def settings(env: Mapping[str, str] = os.environ) -> dict:
    """``db_retention.enabled`` (default off) and the incremental-vacuum page cap."""
    try:
        pages = int(env.get("R2_DB_INCREMENTAL_PAGES", ""))
    except ValueError:
        pages = DEFAULT_INCREMENTAL_PAGES
    return {"enabled": env.get("R2_DB_RETENTION", "off").lower() == "on",
            "incremental_pages": min(max(pages, 1), MAX_INCREMENTAL_PAGES)}


def _open(path: Path, *, write: bool) -> sqlite3.Connection:
    if not path.is_file():
        raise FileNotFoundError("database_missing")
    db = sqlite3.connect(path, timeout=30, isolation_level=None)
    if not write:
        db.execute("PRAGMA query_only=ON")
    return db


def _batches(items: Sequence, size: int = _BATCH) -> Iterable[Sequence]:
    for offset in range(0, len(items), size):
        yield items[offset:offset + size]


def _fetch_times(manifest: sqlite3.Connection) -> tuple[dict, dict]:
    """Fetch time of each (source, sha) as db_usage dates it; shared or unparsable hashes are absent."""
    runs = defaultdict(list)
    for source, sha, url, stamp in manifest.execute(
        "WITH successful AS (SELECT source_id,resource_url,sha256,fetched_at, "
        "lag(sha256) OVER (PARTITION BY source_id,resource_url ORDER BY fetched_at,seq) AS previous "
        "FROM snapshots WHERE outcome='ok' AND sha256 IS NOT NULL) "
        "SELECT source_id,sha256,resource_url,fetched_at FROM successful "
        "WHERE previous IS NULL OR previous<>sha256"
    ):
        runs[source, sha].append((url, _time(stamp)))
    times = {key: [stamp for _, stamp in rows]
             if len({url for url, _ in rows}) == 1 and all(stamp is not None for _, stamp in rows) else []
             for key, rows in runs.items()}
    return {key: max(values) for key, values in times.items() if values}, times


def observation_shas(root: Path) -> set[str]:
    """Snapshot hashes cited by observation Parquet files; their manifest rows keep provenance."""
    import pyarrow.parquet as pq

    shas: set[str] = set()
    for path in (*root.glob("parquet/*/*.parquet"), *root.glob("parquet-history/*/*/*.parquet")):
        if "snapshot_sha256" in pq.ParquetFile(path).schema_arrow.names:
            shas.update(v for v in pq.read_table(path, columns=["snapshot_sha256"]).column(0).to_pylist() if v)
    return shas


def _plan_versions(cdb, mdb, now: datetime, index_hours: Mapping[str, int], held: set[str]) -> dict:
    """Which (doc_key, sha) pairs go. Same supersession rule as db_usage's estimate A."""
    starts, times = _fetch_times(mdb)
    delete: list[tuple[str, str]] = []
    expired_keys: list[str] = []
    superseded = defaultdict(lambda: {"versions": 0, "chunks": 0, "bytes": 0})
    expired = defaultdict(lambda: {"documents": 0, "chunks": 0, "bytes": 0})
    counts = {"waiting_superseded": 0, "unknown_superseded": 0, "unknown_index_age": 0, "held": 0}
    kept_shas: set[str] = set()
    for doc_key, group in groupby(_versions(cdb), key=lambda row: row[0]):
        versions = list(group)
        source = next((row[2] for row in versions if row[2]), None)
        hours = index_hours.get(source)
        current = versions[0][3]
        current_stamp = starts.get((source, current))
        if hours is not None and current is not None:
            if current_stamp is None or current_stamp > now:
                counts["unknown_index_age"] += 1
            elif (now - current_stamp) // timedelta(hours=1) >= hours:  # whole hours: no timedelta from config
                if any(row[1] in held for row in versions):
                    counts["held"] += 1
                else:
                    _SOURCE.validate_python(source)
                    expired_keys.append(doc_key)
                    for _, sha, _, _, documents, chunks, size in versions:
                        delete.append((doc_key, sha))
                        _add(expired[source], documents=documents, chunks=chunks, bytes=size)
                    continue
        for _, sha, _, _, documents, chunks, size in versions:
            if sha != current:
                stamp = starts.get((source, sha))
                later = [value for _, next_sha, next_source, *_ in versions
                         for value in times.get((next_source, next_sha), [])
                         if stamp is not None and value > stamp]
                replacement = min(later) if later and current_stamp is not None and stamp < current_stamp else None
                age = _bucket(replacement.isoformat() if replacement else None, now, old=True)
                if age == "lt_48h":
                    counts["waiting_superseded"] += 1
                elif age == "unknown":
                    counts["unknown_superseded"] += 1
                elif sha in held:
                    counts["held"] += 1
                else:
                    _SOURCE.validate_python(source)
                    delete.append((doc_key, sha))
                    _add(superseded[source], versions=1, chunks=chunks, bytes=size)
                    continue
            kept_shas.add(sha)
    return {"delete": delete, "expired_keys": expired_keys, "superseded": superseded, "expired": expired,
            "counts": counts, "document_shas": kept_shas}


def _add(target: dict, **values: int) -> None:
    for field, value in values.items():
        target[field] += value


def _lookback(spec: SourceSpec) -> timedelta | None:
    """The JMA crawler's lookback window; None = keep every entry record.

    That is when the crawler sets no cutoff (anything else than a positive int), or when the source has
    several feeds: each feed has its own cutoff, and an entry snapshot does not record which feed listed it.
    """
    days = spec.scope.get("feed_lookback_days", 7)
    feeds = spec.scope.get("feeds")
    one_feed = isinstance(feeds, list) and len({str(feed) for feed in feeds}) == 1
    return timedelta(days=days) if one_feed and type(days) is int and days > 0 else None


def _entry_id(meta: str | None) -> str | None:
    """``entry_id`` of a JMA entry snapshot, read as the crawler reads it for its ``saved_ids``."""
    try:
        data = json.loads(meta or "{}")
    except ValueError:
        return None
    entry = data.get("entry_id") if isinstance(data, dict) and data.get("resource_type") == "entry" else None
    return entry if isinstance(entry, str) else None


def _feed_time(meta: str | None) -> datetime | None:
    """The feed's ``<updated>`` recorded on a JMA entry snapshot when it was fetched."""
    try:
        data = json.loads(meta or "{}")
    except ValueError:
        return None
    value = data.get("feed_updated") if isinstance(data, dict) else None
    return _updated_at(value) if isinstance(value, str) else None


def _keep_run_boundaries(rows: Sequence, keeps: list[bool]) -> None:
    """Revive the row that separates two runs of the same hash, so dropping rows never merges them.

    ``_fetch_times`` dates a hash by where its runs start (a successful row whose predecessor on the same
    URL has another hash). Dropping the middle of A, B, A would leave A, A: the later run disappears and
    the newest A would be dated by the oldest one. ``keeps`` is changed in place.
    """
    state: dict = {}  # (source, url) -> [hash of the last kept row, dropped rows since then]
    for index, (_, _, source, url, _, outcome, sha, _) in enumerate(rows):
        if outcome != "ok" or sha is None:
            continue
        last, dropped = state.setdefault((source, url), [None, []])
        if not keeps[index]:
            dropped.append(index)
            continue
        if sha == last:
            separator = next((i for i in dropped if rows[i][6] != sha), None)
            if separator is not None:
                keeps[separator] = True
        state[source, url] = [sha, []]


def _plan_manifest(mdb, now: datetime, specs: Sequence[SourceSpec], keep_shas: set[str],
                   raw_present: Callable[[str], bool] | None, manifest_path: Path, deleted: set) -> dict:
    """Snapshot rows to drop; everything else in the manifest follows from which hashes lose all rows."""
    protected = _raw_policy(manifest_path, specs)[1]
    held_states = {r[0] for r in mdb.execute(
        "SELECT snapshot_id FROM publish_states WHERE state IN ('staged','failed')")}
    rows = mdb.execute("SELECT seq,snapshot_id,source_id,resource_url,fetched_at,outcome,sha256,meta "
                       "FROM snapshots ORDER BY fetched_at,seq").fetchall()
    windows = {spec.id: _lookback(spec) for spec in specs if spec.kind == "jma_feed"}
    feed_now: dict = {}  # source -> newest feed time seen; a lower bound of the feed the crawler reads next
    for _, _, source, _, _, outcome, _, meta in rows:
        if source in windows and outcome in ("ok", "not_modified") and (fed := _feed_time(meta)) is not None:
            feed_now[source] = max(fed, feed_now.get(source, fed))
    newest: dict = {}
    for seq, _, source, url, _, outcome, _, meta in rows:
        key = (source, url)
        newest[key, "any"] = seq
        if outcome in ("ok", "not_modified"):
            newest[key, "success"] = seq
            if source in windows and (entry := _entry_id(meta)) is not None:
                # The crawler keeps entries updated within the window before the current feed time. An entry is
                # no newer than its feed and feed times only grow, so only records it can no longer ask for go;
                # an unreadable feed time keeps the record.
                fed = _feed_time(meta)
                if windows[source] is None or fed is None or fed >= feed_now[source] - windows[source]:
                    newest[source, entry] = seq  # the crawler's "already saved" test reads this record
        if outcome == "ok":
            newest[key, "ok"] = seq
    latest = set(newest.values())
    keeps = [seq in latest or stamp is None or now - stamp < RECENT or snapshot_id in held_states
             or (sha is not None and (sha in protected or sha in keep_shas
                                      or raw_present is None or raw_present(sha)))
             for seq, snapshot_id, _, _, fetched_at, _, sha, _ in rows for stamp in [_time(fetched_at)]]
    _keep_run_boundaries(rows, keeps)
    drop, kept = [], set()
    for keep, (_, snapshot_id, _, _, _, _, sha, _) in zip(keeps, rows, strict=True):
        (kept.add(sha) if keep else drop.append((snapshot_id, sha)))
    kept.discard(None)
    gone = {sha for _, sha in drop if sha is not None} - kept
    by_sha = defaultdict(set)
    for doc_key, sha in deleted:
        by_sha[sha].add(doc_key)
    trims = []
    for sha, parser, version, context, doc_keys in mdb.execute(
        "SELECT sha256,parser,version,context_fingerprint,doc_keys FROM parsed WHERE doc_keys IS NOT NULL"
    ):
        if sha in by_sha and sha not in gone:
            names = json.loads(doc_keys)
            left = [name for name in names if name not in by_sha[sha]]
            if left != names:
                trims.append((json.dumps(left, ensure_ascii=False), sha, parser, version, context))
    return {"drop": [snapshot_id for snapshot_id, _ in drop], "gone": sorted(gone), "trims": trims,
            "kept": len(rows) - len(drop)}


def _trim_parse_records(path: Path, plan: dict) -> None:
    """Parse records stop naming documents that are about to go. Needs no snapshot rows, so it can run first."""
    if not plan["trims"]:
        return
    with closing(_open(path, write=True)) as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            db.executemany("UPDATE parsed SET doc_keys=? WHERE sha256=? AND parser=? AND version=? "
                           "AND context_fingerprint=?", plan["trims"])
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise


def _apply_manifest(path: Path, plan: dict) -> dict:
    """Drop snapshot rows and what hangs off them. Run only after the documents are deleted: the
    snapshot rows are the age basis that decides which versions go."""
    result = {"parsed_deleted": 0, "parse_writers_deleted": 0, "raw_markers_deleted": 0,
              "publish_states_deleted": 0}
    with closing(_open(path, write=True)) as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            for batch in _batches(plan["drop"]):
                marks = ",".join("?" * len(batch))
                result["publish_states_deleted"] += db.execute(
                    f"DELETE FROM publish_states WHERE snapshot_id IN ({marks})", batch).rowcount
                db.execute(f"DELETE FROM snapshots WHERE snapshot_id IN ({marks})", batch)
            for batch in _batches(plan["gone"]):
                marks = ",".join("?" * len(batch))
                for table, field in (("parsed", "parsed_deleted"), ("parse_writers", "parse_writers_deleted"),
                                     ("raw_allowed_missing", "raw_markers_deleted")):
                    result[field] += db.execute(f"DELETE FROM {table} WHERE sha256 IN ({marks})", batch).rowcount
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
    return result


def _drain_pending(root: Path) -> int:
    """Clean the keyword entries and vectors recorded by ``delete_versions``; returns vectors removed.

    A recorded document that is current again gets its keyword entries rewritten from the chunk store
    (publication commits the version first and replaces the keyword entries afterwards, which may have
    failed); any other recorded key just loses its entries. The record is cleared only after the keyword
    index, the vectors and the vector maintenance all succeeded; a failure leaves it for the next round.
    Nothing is opened for writing when no record exists.
    """
    path = root / "chunks.sqlite"
    if not path.is_file():
        return 0
    with closing(_open(path, write=False)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='retention_pending'").fetchone():
            return 0
    with closing(SqliteChunkStore(path)) as store:
        keys, ids = store.pending_cleanup()
        if keys and (root / "keyword.sqlite").is_file():
            from datumoj.rikolto.index.fts import SqliteKeywordIndex

            with closing(SqliteKeywordIndex(root / "keyword.sqlite")) as keyword:
                for doc_key in keys:
                    keyword.delete(doc_key)
                    if chunks := store.chunks_for(doc_key):  # empty unless the document is current
                        keyword.add(chunks)
        deleted = delete_vectors(root / "vectors", ids)
        if ids:  # also when nothing was left to delete: an earlier round may have failed right here
            maintain_vectors(root / "vectors", timedelta(hours=1))
        store.clear_pending(keys, ids)
    return deleted


def _page_stats(db) -> tuple[int, int, int]:
    return (db.execute("PRAGMA page_size").fetchone()[0], db.execute("PRAGMA page_count").fetchone()[0],
            db.execute("PRAGMA freelist_count").fetchone()[0])


def _maintain_files(root: Path, *, execute: bool, gate: Callable[[int], dict] | None, pages: int) -> dict:
    """One-off VACUUM (needs the capacity gate) converts a file to incremental auto-vacuum;
    afterwards only a capped ``incremental_vacuum``."""
    report = {"files": {}, "incremental": {}, "one_off": {"pending": [], "estimated_bytes": 0, "done": [],
                                                         "skipped_reason": None}}
    pending = []
    for name in ("manifest", "chunks"):
        path = root / f"{name}.sqlite"
        if not path.is_file():
            continue
        with closing(_open(path, write=False)) as db:
            size, count, free = _page_stats(db)
            mode = db.execute("PRAGMA auto_vacuum").fetchone()[0]
        report["files"][name] = {"before_bytes": path.stat().st_size, "free_bytes": free * size}
        if mode == 2:
            report["incremental"][name] = {"pages": 0}
        else:
            pending.append((name, path, (count - free) * size))
    one_off = report["one_off"]
    one_off.update(pending=[name for name, *_ in pending], estimated_bytes=sum(size for *_, size in pending))
    if pending:
        decision = gate(one_off["estimated_bytes"]) if gate is not None else {"allowed": True}
        if not decision["allowed"]:
            one_off["skipped_reason"] = decision["reason"]
        elif execute:
            for name, path, _ in pending:
                with closing(_open(path, write=True)) as db:
                    db.execute("PRAGMA auto_vacuum=INCREMENTAL")
                    db.execute("VACUUM")
                one_off["done"].append(name)
                report["incremental"][name] = {"pages": 0}
    if execute:
        for name in report["incremental"]:
            if name in one_off["done"]:
                continue
            with closing(_open(root / f"{name}.sqlite", write=True)) as db:
                free = db.execute("PRAGMA freelist_count").fetchone()[0]
                db.execute(f"PRAGMA incremental_vacuum({int(pages)})").fetchall()
                report["incremental"][name]["pages"] = free - db.execute("PRAGMA freelist_count").fetchone()[0]
        for name, row in report["files"].items():
            row["after_bytes"] = (root / f"{name}.sqlite").stat().st_size
    return report


def run(root: str | Path, now: datetime, specs: Sequence[SourceSpec], *, execute: bool = False,
        raw_present: Callable[[str], bool] | None = None, gate: Callable[[int], dict] | None = None,
        incremental_pages: int = DEFAULT_INCREMENTAL_PAGES, observations: set[str] | None = None) -> dict:
    """Plan (and with ``execute`` apply) the retention rules for the databases under ``root``.

    ``raw_present(sha)`` says whether a raw object still exists; a hash-bearing snapshot row
    is dropped only when its raw is known gone (None = unknown, keep). ``gate(bytes)`` is the
    capacity decision for the one-off VACUUM (None = local, always allowed).
    """
    root = Path(root)
    if now.tzinfo is None:
        raise ValueError("aware_now_required")
    pages = min(max(int(incremental_pages), 1), MAX_INCREMENTAL_PAGES)
    index_hours = {spec.id: spec.scope["index_retention_hours"]
                   for spec in specs if "index_retention_hours" in spec.scope}
    shas = observation_shas(root) if observations is None else observations
    report = {"mode": "applied" if execute else "dry_run"}
    with closing(_open(root / "manifest.sqlite", write=False)) as mdb:
        staged = {r[0] for r in mdb.execute(
            "SELECT s.sha256 FROM snapshots s JOIN publish_states p USING(snapshot_id) "
            "WHERE p.state IN ('staged','failed') AND s.sha256 IS NOT NULL")}
        if (root / "chunks.sqlite").is_file():
            with closing(_open(root / "chunks.sqlite", write=False)) as cdb:
                versions = _plan_versions(cdb, mdb, now, index_hours, staged)
        else:
            versions = {"delete": [], "expired_keys": [], "superseded": {}, "expired": {},
                        "counts": {}, "document_shas": set()}
        manifest = _plan_manifest(mdb, now, specs, versions["document_shas"] | shas, raw_present,
                                  root / "manifest.sqlite", set(versions["delete"]))
    report["superseded"] = {"sources": {k: dict(v) for k, v in sorted(versions["superseded"].items())},
                            **{key: versions["counts"].get(key, 0) for key in (
                                "waiting_superseded", "unknown_superseded", "held")}}
    report["index_expired"] = {"sources": {k: dict(v) for k, v in sorted(versions["expired"].items())},
                               "unknown_index_age": versions["counts"].get("unknown_index_age", 0)}
    report["manifest"] = {"snapshots_dropped": len(manifest["drop"]), "snapshots_kept": manifest["kept"],
                          "hashes_released": len(manifest["gone"]), "parse_records_trimmed": len(manifest["trims"])}
    report["vectors"] = {"deleted": 0}
    if execute:
        # Each step commits on its own, so each is ordered to be safe to repeat after a failure:
        # 1. keyword / vector leftovers of an earlier round (recorded by delete_versions): keyword entries
        #    removed or, for a document that is current again, rewritten from the chunk store;
        # 2. parse records stop naming the documents to go (never a record claiming documents that are
        #    gone); a failure after it leaves orphan documents, retried next round;
        # 3. documents and chunks, with the keyword keys and vector ids recorded in the same transaction;
        # 4. only then the snapshot rows, which are the age basis of step 3;
        # 5. keyword index, vectors and vector maintenance, clearing the record once all are done.
        report["vectors"]["deleted"] += _drain_pending(root)
        _trim_parse_records(root / "manifest.sqlite", manifest)
        if versions["delete"]:
            with closing(SqliteChunkStore(root / "chunks.sqlite")) as store:
                store.delete_versions(versions["delete"], versions["expired_keys"])
        report["manifest"].update(_apply_manifest(root / "manifest.sqlite", manifest))
        if versions["delete"]:
            report["vectors"]["deleted"] += _drain_pending(root)
    report["vacuum"] = _maintain_files(root, execute=execute, gate=gate, pages=pages)
    return report
