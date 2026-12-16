"""Optional semantic search support for TAPL."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import lru_cache
import importlib.util
from itertools import zip_longest
from pathlib import Path
import sqlite3
from threading import Lock
from time import monotonic
from typing import Any

from . import config as tapl_config, db, embedding_model, searchd


# Pre-ONNX clients issue unguarded KNN queries against item_embeddings.
# Keep their vectors and metadata isolated, including when both clients run.
_INDEX_TABLE = "item_embeddings_onnx"
_ITEMS_SQL = """
    SELECT id, stable_id, kind, title, body, raw_text, custom_fields_json, run_id
    FROM items ORDER BY id
"""
_BATCH_SIZE = 32


def dependency_status() -> dict[str, bool]:
    return {name: importlib.util.find_spec(name) is not None
            for name in ("sqlite_vec", "numpy", "onnxruntime", "tokenizers")}


MODEL_IDLE = 300
_model_lock = Lock()
_last_query: float | None = None


@lru_cache(maxsize=1)
def _local_model(model: str, cache_root: Path) -> embedding_model.Encoder:
    return embedding_model.Encoder(model, cache_root)


def _load_vec(conn: sqlite3.Connection) -> None:
    import sqlite_vec

    conn.enable_load_extension(True)
    try:
        sqlite_vec.load(conn)
    finally:
        conn.enable_load_extension(False)


@contextmanager
def _index_transaction(conn: sqlite3.Connection) -> Iterator[None]:
    # A savepoint also works inside the reader's existing read-only snapshot.
    conn.execute("SAVEPOINT tapl_semantic_index")
    try:
        yield
        conn.execute("RELEASE tapl_semantic_index")
    except BaseException:
        conn.execute("ROLLBACK TO tapl_semantic_index")
        conn.execute("RELEASE tapl_semantic_index")
        raise


def _index_identity(conn: sqlite3.Connection) -> tuple[str | None, str | None]:
    tables = {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN (?, 'item_embeddings')",
        (_INDEX_TABLE,),
    )}
    meta = db.get_meta(conn)
    if _INDEX_TABLE in tables:
        return meta.get("onnx_embedding_model"), meta.get("onnx_embedding_fingerprint")
    if "item_embeddings" in tables:
        return meta.get("embedding_model") or "legacy", None
    return None, None


def index_model_mismatch(conn: sqlite3.Connection, model: str) -> bool:
    """Check an existing index's identity without reading records or loading a model."""
    indexed_model, fingerprint = _index_identity(conn)
    return indexed_model is not None and (indexed_model, fingerprint) != (
        model, embedding_model.MODELS[model].fingerprint,
    )


class _ReindexRetry(ValueError):
    """The snapshot or its effective model changed before publication."""


def _job_hash(item: sqlite3.Row) -> str:
    # Keep the input contract of existing embedding_jobs to reuse old indexes.
    # kind/run_id are checked separately against the vector's auxiliary columns.
    return db.content_hash([item["stable_id"], item["title"], item["body"], item["raw_text"],
                            db.custom_fields_search_text(item["custom_fields_json"])])


def reindex(
    conn: sqlite3.Connection, *, model: str = embedding_model.DEFAULT_MODEL, dry_run: bool = False,
    should_publish: Callable[[], bool] | None = None, cached_only: bool = False,
) -> dict[str, Any]:
    spec = embedding_model.MODELS[model]
    status = dependency_status()
    missing = [name for name, available in status.items() if not available]
    with _index_transaction(conn):
        identity = _index_identity(conn)
        compatible = identity == (model, spec.fingerprint)
        items = conn.execute(_ITEMS_SQL).fetchall()
        source_hash = db.content_hash(
            db.content_hash((str(item["id"]), item["run_id"], item_text(item))) for item in items
        )
        stored_hash = db.get_meta(conn).get("onnx_embedding_source_hash")
        jobs = {row[0]: row[1] for row in conn.execute(
            "SELECT item_id,content_hash FROM embedding_jobs WHERE state='indexed'"
        )}
        vectors = {}
        has_table = bool(conn.execute("SELECT 1 FROM sqlite_master WHERE name=?", (_INDEX_TABLE,)).fetchone())
        if not missing:
            try:
                _load_vec(conn)
                if has_table:
                    vectors = {row[0]: (row[1], row[2]) for row in conn.execute(
                        f"SELECT rowid,kind,run_id FROM {_INDEX_TABLE}"
                    )}
            except Exception as exc:
                if not dry_run:
                    return {"ok": False, "error": f"semantic reindex failed: {exc}"}
                missing.append("SQLite vector extension")
    hashes = {row["id"]: _job_hash(row) for row in items}
    changed = [row for row in items if not compatible or jobs.get(row["id"]) != hashes[row["id"]]
               or vectors.get(row["id"]) != (row["kind"], row["run_id"])]
    stale = vectors.keys() - hashes.keys()
    measurable = not (missing and has_table)
    payload = {
        "dry_run": dry_run, "items": len(items), "dependencies": status,
        "embedding_model": model, "embedding_dimension": embedding_model.DIMENSION,
        "embedding_fingerprint": spec.fingerprint,
        "indexed_model": identity[0], "indexed_fingerprint": identity[1],
        "needs_reindex": (not compatible or stored_hash != source_hash
                          or (measurable and bool(changed or stale))),
        "pending": len(changed) if measurable else None,
        "stale": len(stale) if measurable else None,
        "reusable": len(items) - len(changed) if measurable else None,
    }
    if dry_run:
        return {**payload, "ok": True}
    if missing:
        return {**payload, "ok": False, "error": f"missing optional dependencies: {', '.join(missing)}"}

    try:
        encoded = []
        if changed:
            root = embedding_model.cache_root()
            encoder = (embedding_model.Encoder(model, root, allow_download=False) if cached_only
                       else _local_model(model, root))
            for offset in range(0, len(changed), _BATCH_SIZE):
                batch = changed[offset:offset + _BATCH_SIZE]
                encoded.extend(encoder.encode([item_text(item) for item in batch], query=False))

        if payload["needs_reindex"]:
            with _index_transaction(conn):
                # Acquire the writer only after inference. Fence competing model
                # switches and edits, including changes made by older clients.
                conn.execute("UPDATE meta SET value=value WHERE 0")
                if should_publish is not None and not should_publish():
                    raise _ReindexRetry("selected search model changed during the rebuild")
                if (_index_identity(conn) != identity or db.get_meta(conn).get("onnx_embedding_source_hash") != stored_hash
                        or any(before != after for before, after in zip_longest(items, conn.execute(_ITEMS_SQL)))):
                    raise _ReindexRetry("indexed items changed during the rebuild; retry taplctl reindex")
                conn.execute(f"""
                    CREATE VIRTUAL TABLE IF NOT EXISTS {_INDEX_TABLE}
                    USING vec0(embedding float[{embedding_model.DIMENSION}], kind text, run_id text)
                """)
                if compatible:
                    replaced = {row["id"] for row in changed} & vectors.keys()
                    conn.executemany(f"DELETE FROM {_INDEX_TABLE} WHERE rowid=?", ((key,) for key in stale | replaced))
                else:
                    conn.execute(f"DELETE FROM {_INDEX_TABLE}")
                conn.executemany(
                    f"INSERT INTO {_INDEX_TABLE}(rowid, embedding, kind, run_id) VALUES(?, ?, ?, ?)",
                    ((item["id"], vector, item["kind"], item["run_id"])
                     for item, vector in zip(changed, encoded, strict=True)),
                )
                now = db.utc_now()
                conn.execute("DELETE FROM embedding_jobs WHERE item_id NOT IN (SELECT id FROM items)")
                conn.executemany(
                    """INSERT INTO embedding_jobs(item_id, content_hash, state, updated_at)
                       VALUES(?, ?, 'indexed', ?)
                       ON CONFLICT(item_id) DO UPDATE SET content_hash=excluded.content_hash,
                           state=excluded.state, updated_at=excluded.updated_at""",
                    ((item["id"], hashes[item["id"]], now) for item in changed),
                )
                db.set_meta(conn, "onnx_embedding_model", model)
                db.set_meta(conn, "onnx_embedding_fingerprint", spec.fingerprint)
                db.set_meta(conn, "onnx_embedding_source_hash", source_hash)
    except _ReindexRetry as exc:
        return {**payload, "ok": False, "retryable": True, "error": f"semantic reindex failed: {exc}"}
    except Exception as exc:
        return {**payload, "ok": False, "error": f"semantic reindex failed: {exc}"}
    return {**payload, "ok": True, "indexed": len(items), "encoded": len(encoded), "removed": len(stale),
            "pending": 0, "stale": 0, "needs_reindex": False, "indexed_model": model,
            "indexed_fingerprint": spec.fingerprint}


def search(
    conn: sqlite3.Connection,
    query: str,
    *,
    limit: int = tapl_config.DEFAULT_SEARCH_MAX_RESULTS,
    search_config: tapl_config.SearchConfig | None = None,
) -> dict[str, Any]:
    settings = search_config or tapl_config.SearchConfig()
    payload = {"query": query, "limit": limit, "configured_mode": settings.mode,
               "search_config": settings.as_dict()}
    if settings.mode == "bm25":
        return {**payload, "mode": "bm25", "results": db.search_bm25(conn, query, limit=limit)}
    if settings.mode == "word":
        return {**payload, "mode": "word", "results": db.search_word(conn, query, limit=limit)}

    hybrid = settings.mode == "hybrid"
    pool_size = limit * 2 if hybrid else limit
    try:
        semantic = semantic_search(conn, query, limit=pool_size, search_config=settings)
    except Exception as exc:
        return {**payload, "mode": "hybrid" if hybrid else "bm25",
                "fallback_reason": f"Semantic search unavailable: {exc}. Used BM25.",
                "results": db.search_bm25(conn, query, limit=limit)}
    if hybrid:
        semantic = hybrid_results(semantic, db.search_bm25(conn, query, limit=pool_size),
                                  limit=limit, semantic_ratio=settings.hybrid_semantic_ratio)
    return {**payload, "mode": settings.mode, "results": semantic}


def semantic_search(
    conn: sqlite3.Connection,
    query: str,
    *,
    limit: int,
    search_config: tapl_config.SearchConfig | None = None,
) -> list[dict[str, Any]]:
    settings = search_config or tapl_config.SearchConfig()
    model = settings.model
    with _index_transaction(conn):
        indexed_model, fingerprint = _index_identity(conn)
        if indexed_model is None:
            raise ValueError(f"no semantic index for {model}; run taplctl reindex")
        if (indexed_model, fingerprint) != (model, embedding_model.MODELS[model].fingerprint):
            raise ValueError(f"index for {indexed_model} is incompatible with {model}; run taplctl reindex")
        _load_vec(conn)
        if not conn.execute(f"SELECT 1 FROM {_INDEX_TABLE} LIMIT 1").fetchone():
            raise ValueError("semantic index is empty; run taplctl reindex after adding items")

        blob = query_embedding_blob(query, settings)
        rows = conn.execute(
            f"""SELECT i.*, v.distance AS score FROM {_INDEX_TABLE} v
                JOIN items i ON i.id = v.rowid
                WHERE v.embedding MATCH ? AND k = ? ORDER BY v.distance""",
            (blob, limit),
        ).fetchall()
    return [db.search_row(row, "semantic") for row in rows]


def query_embedding_blob(query: str, settings: tapl_config.SearchConfig) -> bytes:
    if settings.semantic_provider != "local":
        try:
            return searchd.embed_query(query, settings)
        except searchd.SearchdUnavailable:
            pass
        except searchd.SearchdError:
            if settings.semantic_provider == "daemon":
                raise
    return local_query_embedding_blob(query, settings.model)


def local_query_embedding_blob(query: str, model: str) -> bytes:
    global _last_query
    # Keep cold concurrent queries from materializing duplicate ONNX sessions.
    with _model_lock:
        try:
            return _local_model(model, embedding_model.cache_root()).encode([query], query=True)[0]
        finally:
            _last_query = monotonic()


def release_idle_model(now: float) -> None:
    """The shared daemon owns this cache only. Never wait on inference in its event loop."""
    global _last_query
    if not _model_lock.acquire(blocking=False):
        return
    try:
        if _last_query is not None and now - _last_query >= MODEL_IDLE:
            _local_model.cache_clear()
            _last_query = None
    finally:
        _model_lock.release()


def hybrid_results(
    semantic: list[dict[str, Any]],
    bm25: list[dict[str, Any]],
    *,
    limit: int,
    semantic_ratio: float,
) -> list[dict[str, Any]]:
    bm25_ratio = 1.0 - semantic_ratio
    merged: dict[Any, dict[str, Any]] = {}

    add_ranked_results(merged, semantic, source="semantic", weight=semantic_ratio)
    add_ranked_results(merged, bm25, source="bm25", weight=bm25_ratio)

    ordered = sorted(
        merged.values(),
        key=lambda item: (not item.get("exact_identifier"), -float(item["score"]), str(item.get("stable_id") or "")),
    )
    return ordered[:limit]


def federated_results(
    sources: list[tuple[str, list[dict[str, Any]]]], *, limit: int,
    preserve_score: bool = False,
) -> list[dict[str, Any]]:
    """Fuse independent database rankings without comparing their raw scores.

    Equal reciprocal ranks tie by filename and record id. A database-local id
    never deduplicates a record from a different source.
    """
    ranked = []
    multiple = len(sources) > 1
    for source_db, records in sources:
        for rank, record in enumerate(records, 1):
            item = {**record, "source_db": source_db}
            score = 1.0 / (60 + rank)
            if multiple and not preserve_score:
                item.update({"source_score": item.get("score"), "score": score,
                             "rank_fusion": "reciprocal_rank"})
            ranked.append((score, source_db, str(item.get("id", "")), item))
    ranked.sort(key=lambda entry: (not entry[3].get("exact_identifier"), -entry[0], entry[1], entry[2]))
    return [entry[3] for entry in ranked[:limit]]


def add_ranked_results(
    merged: dict[Any, dict[str, Any]],
    results: list[dict[str, Any]],
    *,
    source: str,
    weight: float,
) -> None:
    if weight == 0.0 or not results:
        return

    for rank, result in enumerate(results, start=1):
        item_id = result.get("id")
        if item_id is None:
            item_id = (result.get("kind"), result.get("stable_id"), result.get("title"))

        item = merged.setdefault(
            item_id,
            {
                **result,
                "score": 0.0,
                "search_source": "hybrid",
                "hybrid_sources": [],
                "source_scores": {},
            },
        )
        item["score"] = float(item["score"]) + weight * (1.0 / rank)
        if result.get("exact_identifier"):
            item["exact_identifier"] = True
        if source not in item["hybrid_sources"]:
            item["hybrid_sources"].append(source)
        item["source_scores"][source] = result.get("score")


def item_text(row: sqlite3.Row) -> str:
    return "\n".join(
        part
        for part in [
            row["stable_id"],
            row["kind"],
            row["title"],
            row["body"],
            row["raw_text"],
            db.custom_fields_search_text(row["custom_fields_json"]),
        ]
        if part
    )
