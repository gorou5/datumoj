"""SQLite 文档与检索块存储（ChunkStore）。同一 doc_key 的新快照成为当前版本，旧快照保留。"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

from datumoj.rikolto.core.contracts import NotFoundError
from datumoj.rikolto.core.models import Chunk, Document, SnapshotOrder

SCHEMA_VERSION = 2

_SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS documents (
    doc_key TEXT NOT NULL,
    snapshot_sha256 TEXT NOT NULL,
    document_json TEXT NOT NULL,
    PRIMARY KEY (doc_key, snapshot_sha256)
);
CREATE TABLE IF NOT EXISTS current_versions (
    doc_key TEXT PRIMARY KEY,
    snapshot_sha256 TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS published_orders (
    doc_key TEXT PRIMARY KEY,
    order_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS chunks (
    doc_key TEXT NOT NULL,
    snapshot_sha256 TEXT NOT NULL,
    chunk_id TEXT NOT NULL,
    ord INTEGER NOT NULL,
    source_id TEXT NOT NULL,
    chunk_json TEXT NOT NULL,
    PRIMARY KEY (doc_key, snapshot_sha256, chunk_id)
);
CREATE INDEX IF NOT EXISTS chunks_chunk_id ON chunks(chunk_id);
"""

# Not part of _SCHEMA: created by the first delete_versions, so stores that never run retention never have it.
_PENDING = ("CREATE TABLE IF NOT EXISTS retention_pending ("
            "kind TEXT NOT NULL, key TEXT NOT NULL, PRIMARY KEY (kind, key))")


class SqliteChunkStore:
    """``path`` 是 SQLite 文件路径，或 ``:memory:``。"""

    def __init__(self, path: str | Path, timeout: float = 30.0) -> None:
        if timeout <= 0:
            raise ValueError("timeout 必须 > 0")
        self._readonly = False
        db_path = str(path)
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(db_path, timeout=timeout, isolation_level=None)
        try:
            self._init_schema()
        except BaseException:
            self._db.close()
            raise

    @classmethod
    def open_readonly(cls, path: str | Path, timeout: float = 30.0):
        """Open a standalone snapshot without initialization, migration or sidecars."""
        if timeout <= 0:
            raise ValueError("timeout 必须 > 0")
        path = Path(path).resolve(strict=True)
        store = cls.__new__(cls)
        store._readonly = True
        store._db = sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True,
                                    timeout=timeout, isolation_level=None)
        try:
            store._db.execute("PRAGMA query_only = ON")
            tables = {r[0] for r in store._db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            rows = store._db.execute("SELECT version FROM schema_version").fetchall() if "schema_version" in tables else []
            if rows != [(SCHEMA_VERSION,)]:
                raise ValueError("chunk store schema 版本不符")
        except BaseException:
            store.close()
            raise
        return store

    def _require_writable(self) -> None:
        if self._readonly:
            raise PermissionError("只读视图禁止写入")

    def close(self) -> None:
        self._db.close()

    def _init_schema(self) -> None:
        with self._tx() as db:
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            row = db.execute("SELECT version FROM schema_version").fetchone() if "schema_version" in tables else None
            if tables and (row is None or row[0] not in (1, SCHEMA_VERSION)):
                found = "没有版本记录" if row is None else f"版本 {row[0]}"
                raise ValueError(f"chunk store schema 版本不符：代码要求 {SCHEMA_VERSION}，库里{found}")
            for stmt in _SCHEMA.split(";\n"):
                if stmt.strip():
                    db.execute(stmt)
            if not tables:
                db.execute("INSERT INTO schema_version VALUES (?)", (SCHEMA_VERSION,))
            elif row[0] == 1:
                db.execute("UPDATE schema_version SET version=?", (SCHEMA_VERSION,))

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        self._require_writable()
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield self._db
        except BaseException:
            self._db.execute("ROLLBACK")
            raise
        else:
            self._db.execute("COMMIT")

    def put_document(self, document: Document, chunks: Sequence[Chunk], *, publish: bool = True) -> None:
        self._require_writable()
        ids: set[str] = set()
        for c in chunks:
            if c.doc_key != document.doc_key or c.snapshot_sha256 != document.snapshot_sha256:
                raise ValueError(f"块 {c.chunk_id} 不属于文档 {document.doc_key} 的这个快照")
            if c.chunk_id in ids:
                raise ValueError(f"chunk_id 重复：{c.chunk_id}")
            ids.add(c.chunk_id)
        key = (document.doc_key, document.snapshot_sha256)
        with self._tx() as db:
            existing = {row[0] for row in db.execute(
                'SELECT chunk_id FROM chunks WHERE doc_key=? AND snapshot_sha256=?', key)}
            db.executemany('DELETE FROM chunks WHERE doc_key=? AND snapshot_sha256=? AND chunk_id=?',
                           [(*key, chunk_id) for chunk_id in existing - ids])
            db.execute(
                "INSERT INTO documents(doc_key, snapshot_sha256, document_json) VALUES(?,?,?) "
                "ON CONFLICT(doc_key, snapshot_sha256) DO UPDATE SET document_json=excluded.document_json "
                "WHERE documents.document_json != excluded.document_json",
                (*key, document.model_dump_json()),
            )
            db.executemany(
                "INSERT INTO chunks(doc_key, snapshot_sha256, chunk_id, ord, source_id, chunk_json) VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(doc_key,snapshot_sha256,chunk_id) DO UPDATE SET "
                "ord=excluded.ord,source_id=excluded.source_id,chunk_json=excluded.chunk_json "
                "WHERE chunks.ord != excluded.ord OR chunks.source_id != excluded.source_id "
                "OR chunks.chunk_json != excluded.chunk_json",
                [(*key, c.chunk_id, i, c.source_id, c.model_dump_json()) for i, c in enumerate(chunks)],
            )
            if publish:
                db.execute(
                    "INSERT INTO current_versions(doc_key, snapshot_sha256) VALUES(?,?) "
                    "ON CONFLICT(doc_key) DO UPDATE SET snapshot_sha256=excluded.snapshot_sha256 "
                    "WHERE current_versions.snapshot_sha256 != excluded.snapshot_sha256",
                    key,
                )

    def delete_versions(self, versions: Sequence[tuple[str, str]], expired_keys: Sequence[str] = ()) -> list[str]:
        """Remove ``(doc_key, snapshot_sha256)`` documents and chunks in one transaction.

        ``expired_keys`` additionally lose their current_versions / published_orders rows
        (callers list every version of those keys). Returns the removed chunk_ids that
        no longer belong to any current chunk, so their vectors can go too.

        The keyword document keys and those chunk_ids are also written to ``retention_pending``
        in the same transaction, so a later failure in the indexes is resumed by
        ``pending_cleanup``. The table is created here, never by opening the store, and dropped
        again once it is empty.
        A current version that is not in ``expired_keys`` is refused before anything is deleted.
        """
        self._require_writable()
        with self._tx() as db:
            expiring = set(expired_keys)
            for doc_key, sha in versions:
                if doc_key not in expiring and db.execute(
                        "SELECT 1 FROM current_versions WHERE doc_key=? AND snapshot_sha256=?",
                        (doc_key, sha)).fetchone():
                    raise ValueError("current_version_not_expired")
            ids: set[str] = set()
            for key in versions:
                ids.update(r[0] for r in db.execute(
                    "SELECT chunk_id FROM chunks WHERE doc_key=? AND snapshot_sha256=?", key))
                db.execute("DELETE FROM chunks WHERE doc_key=? AND snapshot_sha256=?", key)
                db.execute("DELETE FROM documents WHERE doc_key=? AND snapshot_sha256=?", key)
            for doc_key in expired_keys:
                db.execute("DELETE FROM current_versions WHERE doc_key=?", (doc_key,))
                db.execute("DELETE FROM published_orders WHERE doc_key=?", (doc_key,))
            listed = sorted(ids)
            for offset in range(0, len(listed), 500):
                batch = listed[offset:offset + 500]
                ids.difference_update(r[0] for r in db.execute(
                    "SELECT c.chunk_id FROM chunks c JOIN current_versions v "
                    "ON v.doc_key=c.doc_key AND v.snapshot_sha256=c.snapshot_sha256 "
                    f"WHERE c.chunk_id IN ({','.join('?' * len(batch))})", batch))
            pending = [("keyword", key) for key in dict.fromkeys(expired_keys)] + [("vector", i) for i in ids]
            if pending:
                db.execute(_PENDING)
                db.executemany("INSERT OR IGNORE INTO retention_pending(kind, key) VALUES(?,?)", pending)
        return sorted(ids)

    def unpublish(self, doc_key: str) -> None:
        """Take ``doc_key`` out of the current view; its stored versions stay readable by snapshot."""
        with self._tx() as db:
            db.execute("DELETE FROM current_versions WHERE doc_key=?", (doc_key,))

    def retract_current(self, doc_key: str, snapshot_sha256: str, before_commit: Callable[[], None]) -> bool:
        """``unpublish`` only while the current version is still ``snapshot_sha256``.

        The write transaction keeps any publication of ``doc_key`` out until ``before_commit`` and the
        delete are done; if ``before_commit`` raises, the pointer stays and a rerun finds it again.
        """
        with self._tx() as db:
            if not db.execute("SELECT 1 FROM current_versions WHERE doc_key=? AND snapshot_sha256=?",
                              (doc_key, snapshot_sha256)).fetchone():
                return False
            before_commit()
            db.execute("DELETE FROM current_versions WHERE doc_key=?", (doc_key,))
        return True

    # The note sits on the watermark row and embeds its order, so a later publication voids it.
    # A column, not a table: db_usage refuses files with tables it does not know.
    _NOTE = "retracted=json_array(?, ?, order_json)"

    def _has_note_column(self) -> bool:
        return any(row[1] == "retracted" for row in self._db.execute("PRAGMA table_info(published_orders)"))

    def note_retraction(self, doc_key: str, snapshot_sha256: str, context_fingerprint: str) -> None:
        with self._tx() as db:
            # Added by the first retraction, so stores that never retract keep their old layout.
            if not self._has_note_column():
                db.execute("ALTER TABLE published_orders ADD COLUMN retracted TEXT")
            db.execute(f"UPDATE published_orders SET {self._NOTE} WHERE doc_key=?",
                       (snapshot_sha256, context_fingerprint, doc_key))

    def retracted(self, doc_key: str, snapshot_sha256: str, context_fingerprint: str) -> bool:
        return self._has_note_column() and self._db.execute(
            f"SELECT 1 FROM published_orders WHERE doc_key=? AND {self._NOTE}",
            (doc_key, snapshot_sha256, context_fingerprint)).fetchone() is not None

    def restore_retracted(self, doc_key: str, snapshot_sha256: str, context_fingerprint: str) -> bool:
        with self._tx() as db:
            if not self.retracted(doc_key, snapshot_sha256, context_fingerprint):
                return False
            return db.execute("INSERT OR IGNORE INTO current_versions(doc_key, snapshot_sha256) VALUES(?,?)",
                              (doc_key, snapshot_sha256)).rowcount == 1

    def forget_retraction(self, doc_key: str) -> None:
        with self._tx() as db:
            if self._has_note_column():
                db.execute("UPDATE published_orders SET retracted=NULL WHERE doc_key=?", (doc_key,))

    def _has_pending_table(self) -> bool:
        return self._db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='retention_pending'"
                                ).fetchone() is not None

    def pending_cleanup(self) -> tuple[list[str], list[str]]:
        """Leftover ``(keyword doc_keys, vector chunk_ids)`` from ``delete_versions``.

        Vector ids that a current version references again (re-published since) are dropped
        from the table instead of returned, so they are never deleted from the vectors.
        Keyword keys are always returned, also for a document that is current again: the
        publisher replaces its keyword entries only after committing the version, so only the
        caller can tell, after rewriting them, that the record is done (``clear_pending``).
        """
        self._require_writable()
        if not self._has_pending_table():
            return [], []
        with self._tx() as db:
            db.execute("DELETE FROM retention_pending WHERE kind='vector' AND key IN ("
                       "SELECT c.chunk_id FROM chunks c JOIN current_versions v "
                       "ON v.doc_key=c.doc_key AND v.snapshot_sha256=c.snapshot_sha256)")
            rows = db.execute("SELECT kind, key FROM retention_pending ORDER BY kind, key").fetchall()
            self._drop_pending_if_empty(db)
        return ([key for kind, key in rows if kind == "keyword"], [key for kind, key in rows if kind == "vector"])

    @staticmethod
    def _drop_pending_if_empty(db: sqlite3.Connection) -> None:
        # An empty table would make db_usage refuse the file (it accepts only its known tables).
        if not db.execute("SELECT 1 FROM retention_pending LIMIT 1").fetchone():
            db.execute("DROP TABLE retention_pending")

    def clear_pending(self, keyword_keys: Sequence[str] = (), chunk_ids: Sequence[str] = ()) -> None:
        """Forget entries once the keyword index, the vectors and the vector maintenance are all done."""
        self._require_writable()
        if not self._has_pending_table():
            return
        with self._tx() as db:
            db.executemany("DELETE FROM retention_pending WHERE kind=? AND key=?",
                           [("keyword", key) for key in keyword_keys] + [("vector", i) for i in chunk_ids])
            self._drop_pending_if_empty(db)

    def current_order(self, doc_key: str) -> SnapshotOrder | None:
        row = self._db.execute("SELECT order_json FROM published_orders WHERE doc_key=?", (doc_key,)).fetchone()
        return SnapshotOrder.model_validate_json(row[0]) if row else None

    def publish_current(self, doc_key: str, snapshot_sha256: str, order: SnapshotOrder) -> bool:
        with self._tx() as db:
            if self.get_document(doc_key, snapshot_sha256) is None:
                raise NotFoundError(f"没有文档版本 {doc_key} / {snapshot_sha256}")
            current = self.current_order(doc_key)
            if current is not None and order <= current:
                return False
            db.execute(
                "INSERT INTO current_versions(doc_key, snapshot_sha256) VALUES(?,?) "
                "ON CONFLICT(doc_key) DO UPDATE SET snapshot_sha256=excluded.snapshot_sha256 "
                    "WHERE current_versions.snapshot_sha256 != excluded.snapshot_sha256",
                (doc_key, snapshot_sha256),
            )
            db.execute(
                "INSERT INTO published_orders(doc_key, order_json) VALUES(?,?) "
                "ON CONFLICT(doc_key) DO UPDATE SET order_json=excluded.order_json",
                (doc_key, order.model_dump_json()),
            )
            return True

    def get_document(self, doc_key: str, snapshot_sha256: str | None = None) -> Document | None:
        if snapshot_sha256 is None:
            row = self._db.execute(
                "SELECT d.document_json FROM documents d JOIN current_versions v "
                "ON v.doc_key=d.doc_key AND v.snapshot_sha256=d.snapshot_sha256 WHERE d.doc_key=?",
                (doc_key,),
            ).fetchone()
        else:
            row = self._db.execute(
                "SELECT document_json FROM documents WHERE doc_key=? AND snapshot_sha256=?", (doc_key, snapshot_sha256)
            ).fetchone()
        return Document.model_validate_json(row[0]) if row else None

    def get_chunk(self, chunk_id: str, snapshot_sha256: str | None = None) -> Chunk | None:
        if snapshot_sha256 is None:
            row = self._db.execute(
                "SELECT c.chunk_json FROM chunks c JOIN current_versions v "
                "ON v.doc_key=c.doc_key AND v.snapshot_sha256=c.snapshot_sha256 WHERE c.chunk_id=?",
                (chunk_id,),
            ).fetchone()
        else:
            row = self._db.execute(
                "SELECT chunk_json FROM chunks WHERE chunk_id=? AND snapshot_sha256=?", (chunk_id, snapshot_sha256)
            ).fetchone()
        return Chunk.model_validate_json(row[0]) if row else None

    def chunks_for(self, doc_key: str, snapshot_sha256: str | None = None) -> list[Chunk]:
        if snapshot_sha256 is None:
            row = self._db.execute("SELECT snapshot_sha256 FROM current_versions WHERE doc_key=?", (doc_key,)).fetchone()
            if row is None:
                return []
            snapshot_sha256 = row[0]
        rows = self._db.execute(
            "SELECT chunk_json FROM chunks WHERE doc_key=? AND snapshot_sha256=? ORDER BY ord", (doc_key, snapshot_sha256)
        )
        return [Chunk.model_validate_json(r[0]) for r in rows]

    def iter_chunks(self, source_ids: Sequence[str] | None = None) -> Iterator[Chunk]:
        sql = (
            "SELECT c.chunk_json FROM chunks c JOIN current_versions v "
            "ON v.doc_key=c.doc_key AND v.snapshot_sha256=c.snapshot_sha256"
        )
        params: list[str] = []
        if source_ids is not None:
            sql += f" WHERE c.source_id IN ({','.join('?' * len(source_ids))})"
            params = list(source_ids)
        for (blob,) in self._db.execute(sql + " ORDER BY c.doc_key, c.ord", params).fetchall():
            yield Chunk.model_validate_json(blob)
