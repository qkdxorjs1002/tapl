"""Keep every test and inherited subprocess away from real user state."""

import pytest


@pytest.fixture(autouse=True)
def isolated_user_and_working_directory(tmp_path_factory, monkeypatch):
    home = tmp_path_factory.mktemp("isolated-home")
    workspace = tmp_path_factory.mktemp("isolated-workspace")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("CODEX_HOME", str(home / ".codex"))
    monkeypatch.chdir(workspace)


@pytest.fixture
def dispatch_options():
    """Explicit runtime selection for tests of the storage layer."""
    def options(*keys):
        return {
            "allowed_models": {"worker": ["high"]},
            "execution_metadata": {key: {"model": "worker", "reasoning_effort": "high"} for key in keys},
        }
    return options
