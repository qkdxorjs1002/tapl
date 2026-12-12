"""Offline installer checks with tiny pinned model files."""

from dataclasses import replace
import hashlib
import io
from pathlib import Path

import pytest

from taplctl import embedding_model as model, semantic_setup


@pytest.fixture
def selected(tmp_path, monkeypatch):
    name = "multilingual-e5-small-int8"
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".tapl").mkdir()
    (tmp_path / ".tapl/config.toml").write_text(f'[search]\nmodel = "{name}"\n', encoding="utf-8")
    spec = replace(model.MODELS[name], tokenizer_sha256=hashlib.sha256(b"tokens").hexdigest(),
                   onnx_sha256=hashlib.sha256(b"graph").hexdigest())
    monkeypatch.setitem(model.MODELS, name, spec)
    monkeypatch.setenv("TAPL_MODEL_CACHE", str(tmp_path / "models"))
    monkeypatch.setattr(semantic_setup, "check_dependencies", lambda: None)
    return model.cache_root() / name / spec.revision


def test_setup_downloads_only_missing_or_invalid_files(selected, monkeypatch):
    calls = []

    def fetch(url, *, timeout):
        calls.append(url)
        return io.BytesIO(b"tokens" if "tokenizer" in url else b"graph")

    monkeypatch.setattr("urllib.request.urlopen", fetch)
    assert semantic_setup.main(["--check-deps"]) == 0
    assert not calls
    assert semantic_setup.main([]) == 0
    assert len(calls) == 2
    assert (selected / "model.onnx").read_bytes() == b"graph"
    assert semantic_setup.main([]) == 0 and len(calls) == 2
    (selected / "tokenizer.json").write_bytes(b"invalid")
    assert semantic_setup.main([]) == 0 and len(calls) == 3
    assert (selected / "tokenizer.json").read_bytes() == b"tokens"


def test_setup_errors_are_distinct_and_no_unverified_download_is_published(selected, monkeypatch):
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **kw: io.BytesIO(b"invalid"))
    assert semantic_setup.main([]) == 3
    assert not list(selected.iterdir())

    def missing():
        raise ImportError("not supported")

    monkeypatch.setattr(semantic_setup, "check_dependencies", missing)
    assert semantic_setup.main(["--check-deps"]) == semantic_setup.main([]) == 2


def test_formula_cache_and_explicit_override(tmp_path, monkeypatch):
    monkeypatch.setattr("sys.prefix", str(tmp_path))
    monkeypatch.delenv("TAPL_MODEL_CACHE", raising=False)
    target = tmp_path / "var" / "models"
    target.mkdir(parents=True)
    try:
        (tmp_path / "tapl-models").symlink_to(target, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks unavailable")
    assert model.cache_root().resolve() == target
    monkeypatch.setenv("TAPL_MODEL_CACHE", str(tmp_path / "explicit"))
    assert model.cache_root() == tmp_path / "explicit"


def test_formula_client_install_rechecks_actual_config_and_respects_preview(selected, monkeypatch):
    from taplctl import cli

    prefix = Path.cwd() / "Cellar/taplctl/1/libexec"
    prefix.mkdir(parents=True)
    monkeypatch.setattr("sys.prefix", str(prefix))
    try:
        (prefix / "tapl-models").symlink_to(Path.cwd(), target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks unavailable")
    seen = []
    monkeypatch.setattr(model, "model_files", lambda name, root: seen.append(name))
    payload = {"ok": True, "install": "repo", "repo": str(Path.cwd()), "dry_run": True}
    cli._prepare_formula_model(payload)
    assert not seen
    payload["dry_run"] = False
    cli._prepare_formula_model(payload)
    assert seen == ["multilingual-e5-small-int8"]

    def unavailable():
        raise ImportError("native library is unavailable")

    monkeypatch.setattr(semantic_setup, "check_dependencies", unavailable)
    cli._prepare_formula_model(payload)
    assert payload["ok"] and "Text search" in payload["warning"]
