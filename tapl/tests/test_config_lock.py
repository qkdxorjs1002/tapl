from __future__ import annotations

import multiprocessing
from pathlib import Path
from unittest import mock

import pytest

from taplctl import config_editor, settings
from taplctl.config_lock import config_write_lock


def _save_before_replace(path: Path, revision: str, ready, competing) -> None:
    """Pause after the last revision check until the other writer arrives."""
    write = config_editor._atomic_write

    def delayed_write(target: Path, text: str) -> None:
        ready.set()
        assert competing.wait(20)
        write(target, text)

    service = settings.SettingsService(path.parent, config_path=path)
    with mock.patch.object(config_editor, "_atomic_write", delayed_write), \
         mock.patch.object(settings.auto_reindex, "schedule", return_value=None):
        assert service.save({"search.max_results": 31}, revision)["changed"]


@pytest.mark.parametrize("operation", ["save", "set", "unset", "configure"])
def test_cross_process_writers_serialize_with_settings_save(tmp_path: Path, operation: str) -> None:
    path = tmp_path / "config.toml"
    if operation != "save":
        path.write_text('[viewer]\nlanguage = "ko"\n', encoding="utf-8")
    service = settings.SettingsService(tmp_path, config_path=path)
    revision = service.get()["revision"]
    ctx = multiprocessing.get_context("spawn")
    ready, competing = ctx.Event(), ctx.Event()
    first = ctx.Process(target=_save_before_replace, args=(path, revision, ready, competing))

    def signal_before_lock(target: Path):
        competing.set()
        return config_write_lock(target)

    first.start()
    try:
        assert ready.wait(20)
        # Both writers now have the same original revision. Signal immediately
        # before blocking on the real OS lock, without timing-based sleeps.
        writer = settings if operation == "save" else config_editor
        with mock.patch.object(writer, "config_write_lock", signal_before_lock):
            if operation == "save":
                with pytest.raises(settings.SettingsConflict):
                    service.save({"viewer.language": "en"}, revision)
            elif operation == "set":
                config_editor.set_value(path, "viewer.language", "en")
            elif operation == "unset":
                config_editor.unset_value(path, "viewer.language")
            else:
                config_editor.configure_subagents(path, enabled=False, strategy="balanced", models={})
    finally:
        competing.set()
        first.join(20)
        if first.is_alive():
            first.terminate()
            first.join()
    assert first.exitcode == 0
    values = service.get()["values"]
    assert values["search.max_results"] == 31
    if operation == "configure":
        assert values["subagents.enabled"] is False
        assert values["viewer.language"] == "ko"
    else:
        assert values["viewer.language"] == ("en" if operation == "set" else "auto")
    assert list(tmp_path.iterdir()) == [path]


def test_noop_edits_do_not_create_parent_directory(tmp_path: Path) -> None:
    path = tmp_path / "missing" / "config.toml"
    service = settings.SettingsService(tmp_path, config_path=path)
    document = service.get()
    assert not service.save(document["values"], document["revision"])["changed"]
    assert not config_editor.unset_value(path, "viewer.language").changed
    assert not path.parent.exists()
