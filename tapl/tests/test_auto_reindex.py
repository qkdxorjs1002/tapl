from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from shutil import copyfile
import struct
from threading import Event
from types import SimpleNamespace

import pytest

from taplctl import auto_reindex, db, embedding_model, embeddings


KOEN, MULTILINGUAL = embedding_model.MODELS
VECTOR = struct.pack("<384f", 1.0, *([0.0] * 383))


def write_config(path, *, model=KOEN, mode="hybrid"):
    path.write_text(f'[search]\nmode = "{mode}"\nmodel = "{model}"\n', encoding="utf-8")


@pytest.fixture
def legacy_index(tmp_path, monkeypatch):
    path = tmp_path / db.DEFAULT_DB_RELATIVE
    config_path = path.with_name("config.toml")
    with closing(db.connect(path)) as conn:
        db.ensure_active_run(conn)
        db.upsert_item(conn, kind="finding", stable_id="FINDING-001", title="A useful record", body="Evidence")
        conn.execute("CREATE TABLE item_embeddings(embedding BLOB)")
        conn.execute("INSERT INTO item_embeddings VALUES(?)", (VECTOR,))
        db.set_meta(conn, "embedding_model", "legacy-model")
        conn.commit()
    write_config(config_path)
    monkeypatch.setattr(db, "local_db_path", lambda workspace: None)
    monkeypatch.setattr(embeddings, "dependency_status", lambda: {"sqlite_vec": True})
    return path, config_path


def test_schedule_only_addresses_existing_local_mismatches(tmp_path, legacy_index, monkeypatch):
    path, config_path = legacy_index
    spawned = []

    def start(command, **options):
        spawned.append((command, options))
        return SimpleNamespace(wait=lambda: 0)

    monkeypatch.setattr(auto_reindex.subprocess, "Popen", start)
    assert auto_reindex.schedule(tmp_path) == {"status": "scheduled"}
    assert spawned[0][0][1:] == ["-m", "taplctl.auto_reindex", str(path)]
    assert spawned[0][1]["cwd"] == tmp_path
    peer = path.with_name("tapl-peer.db")
    copyfile(path, peer)
    assert auto_reindex.schedule(tmp_path, database=peer) is None
    write_config(config_path, mode="bm25")
    assert auto_reindex.schedule(tmp_path) is None
    write_config(config_path)
    path.unlink()
    assert auto_reindex.schedule(tmp_path) is None
    assert not path.exists()
    assert len(spawned) == 1


def test_worker_rechecks_a_model_selected_just_after_publication(tmp_path, legacy_index, monkeypatch):
    pytest.importorskip("sqlite_vec")
    path, config_path = legacy_index
    real_reindex = embeddings.reindex

    def reindex(conn, *, model, should_publish, cached_only):
        result = real_reindex(conn, model=model, should_publish=should_publish, cached_only=cached_only)
        assert result["ok"]
        if model == KOEN:
            write_config(config_path, model=MULTILINGUAL)
        return result

    monkeypatch.setattr(embeddings, "reindex", reindex)
    monkeypatch.setattr(embeddings, "_local_model", lambda *_: SimpleNamespace(encode=lambda texts, query: [VECTOR] * len(texts)))
    assert auto_reindex._rebuild(path, tmp_path, None)
    with closing(db.connect_readonly(path)) as conn:
        assert not embeddings.index_model_mismatch(conn, MULTILINGUAL)


def test_worker_rechecks_latest_model_and_preserves_legacy_index(tmp_path, legacy_index, monkeypatch):
    pytest.importorskip("sqlite_vec")
    path, config_path = legacy_index
    encoded = []

    def encoder(model, _cache):
        encoded.append(model)
        if model == KOEN:
            write_config(config_path, model=MULTILINGUAL)
        return SimpleNamespace(encode=lambda texts, query: [VECTOR] * len(texts))

    monkeypatch.setattr(embeddings, "_local_model", encoder)
    assert auto_reindex._rebuild(path, tmp_path, None)
    assert encoded == [KOEN, MULTILINGUAL]
    with closing(db.connect_readonly(path)) as conn:
        assert not embeddings.index_model_mismatch(conn, MULTILINGUAL)
        assert conn.execute("SELECT embedding FROM item_embeddings").fetchone()[0] == VECTOR
    assert auto_reindex.schedule(tmp_path) is None


def test_concurrent_workers_only_encode_once(tmp_path, legacy_index, monkeypatch):
    pytest.importorskip("sqlite_vec")
    path, _ = legacy_index
    started, finish = Event(), Event()
    attempts = Counter()

    def encoder(model, _cache):
        attempts[model] += 1
        started.set()
        assert finish.wait(timeout=5)
        return SimpleNamespace(encode=lambda texts, query: [VECTOR] * len(texts))

    monkeypatch.setattr(embeddings, "_local_model", encoder)
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(auto_reindex._rebuild, path, tmp_path, None)
        assert started.wait(timeout=5)
        second = pool.submit(auto_reindex._rebuild, path, tmp_path, None)
        finish.set()
        assert first.result(timeout=5) and second.result(timeout=5)
    assert attempts == {KOEN: 1}


def test_worker_failure_leaves_previous_index_and_can_retry(tmp_path, legacy_index, monkeypatch):
    pytest.importorskip("sqlite_vec")
    path, _ = legacy_index

    def unavailable(*_args):
        raise OSError("model is temporarily unavailable")

    monkeypatch.setattr(embeddings, "_local_model", unavailable)
    assert not auto_reindex._rebuild(path, tmp_path, None)
    with closing(db.connect_readonly(path)) as conn:
        assert embeddings.index_model_mismatch(conn, KOEN)
        assert db.get_meta(conn)["embedding_model"] == "legacy-model"
    monkeypatch.setattr(embeddings, "_local_model", lambda *_: SimpleNamespace(encode=lambda texts, query: [VECTOR] * len(texts)))
    assert auto_reindex._rebuild(path, tmp_path, None)


def test_cached_first_index_and_changed_records_do_not_download(tmp_path, monkeypatch):
    pytest.importorskip("sqlite_vec")
    path = db.default_db_path(tmp_path)
    with closing(db.connect(path)) as conn:
        db.upsert_item(conn, kind="finding", stable_id="FINDING-001", title="Old")
    monkeypatch.setattr(embeddings, "dependency_status", lambda: {"sqlite_vec": True})
    monkeypatch.setattr(embedding_model, "_download_file", lambda *a: pytest.fail("download"))
    monkeypatch.setenv("TAPL_MODEL_CACHE", str(tmp_path / "cache"))
    assert not auto_reindex._needs_update(path, KOEN)
    for file in embedding_model.model_paths(KOEN, embedding_model.cache_root()):
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(b"corrupt")
    assert not auto_reindex._rebuild(path, tmp_path, None)
    encoded = []

    def local(model, root, *, allow_download):
        assert not allow_download
        return SimpleNamespace(encode=lambda texts, query: encoded.extend(texts) or [VECTOR] * len(texts))

    monkeypatch.setattr(embedding_model, "Encoder", local)
    assert auto_reindex._rebuild(path, tmp_path, None)
    assert not auto_reindex._needs_update(path, KOEN)
    with closing(db.connect(path)) as conn:
        db.upsert_item(conn, kind="finding", stable_id="FINDING-001", title="Changed")
    assert auto_reindex._needs_update(path, KOEN)
    assert auto_reindex._rebuild(path, tmp_path, None, cached_only=True)
    assert auto_reindex._rebuild(path, tmp_path, None, cached_only=True)
    assert len(encoded) == 2 and "Changed" in encoded[-1]
    assert not auto_reindex._needs_update(path, KOEN)
    with closing(db.connect(path)) as conn:
        db.upsert_item(conn, kind="finding", stable_id="FINDING-002", title="Added")
    monkeypatch.setattr(embeddings, "dependency_status", lambda: {"sqlite_vec": False})
    assert auto_reindex.schedule(tmp_path, cached_only=True) is None


@pytest.mark.parametrize("use_stop", [True, False])
def test_after_archive_runs_only_after_commit_and_cannot_fail_archive(tmp_path, monkeypatch, use_stop):
    from taplctl import hook_cli
    from taplctl.application import WorkflowApplication, WorkflowApplicationError

    db.initialize_workspace(tmp_path)
    config_path = tmp_path / ".tapl/config.toml"
    config_path.write_text("[recall]\nenabled=false\n")
    owner = WorkflowApplication(tmp_path, "owner")
    run_id = owner.summarize_run("Done", work_type="answer", workflow_mode="fast")["active_run"]["id"]
    owner.finish_run("Finished", expected_run_id=run_id)
    scheduled = []

    def schedule(workspace, *, database, cached_only, **kwargs):
        with closing(db.connect_readonly(database)) as conn:
            status = conn.execute("SELECT status FROM workflow_runs WHERE id=?", (run_id,)).fetchone()[0]
            scheduled.append((workspace, status, cached_only))
        raise RuntimeError("worker unavailable")

    monkeypatch.setattr(auto_reindex, "schedule", schedule)
    if use_stop:
        monkeypatch.setattr(hook_cli, "_read_stdin_payload", lambda: {"session_id": "owner", "cwd": str(tmp_path),
                                                                     "last_assistant_message": "Finished"})
        args = hook_cli.build_parser().parse_args(["--event", "Stop", "--config", str(config_path), "--json"])
        assert hook_cli._handle_hook(args) == 0
    else:
        with pytest.raises(WorkflowApplicationError, match="stale_run"):
            owner.finish_archive("wrong", expected_run_id="wrong")
        assert not scheduled
        assert owner.finish_archive("done", expected_run_id=run_id)["ok"]
    assert scheduled == [(tmp_path.resolve(), "archived", True)]


def test_same_db_requests_share_a_worker_and_recheck_after_completion(tmp_path, legacy_index, monkeypatch):
    path, _ = legacy_index
    spawned, checks = [], []
    release, rechecked = Event(), Event()

    def needs_update(*args, **kwargs):
        checks.append(args[0])
        if release.is_set():
            rechecked.set()
            return False
        return True

    def start(command, **kwargs):
        spawned.append(command)
        return SimpleNamespace(wait=lambda: release.wait(5))

    monkeypatch.setattr(auto_reindex, "_needs_update", needs_update)
    monkeypatch.setattr(auto_reindex.subprocess, "Popen", start)
    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            assert all(pool.map(auto_reindex.schedule, [tmp_path] * 12))
        assert auto_reindex.busy()
        assert len(spawned) == 1
    finally:
        release.set()
    assert rechecked.wait(5)
    assert checks == [path] * 13
    assert len(spawned) == 1
