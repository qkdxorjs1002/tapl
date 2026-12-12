"""Guard pull-request coverage and the final Viewer package contents."""

from pathlib import Path
import runpy
import zipfile

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github/workflows/quality.yml"
VERIFIER = ROOT / ".github/scripts/verify_viewer_package.py"


def test_pull_requests_check_distributions_and_viewer_with_read_only_permissions() -> None:
    workflow = yaml.load(WORKFLOW.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)
    assert "pull_request" in workflow["on"]
    assert workflow["permissions"] == {"contents": "read"}
    jobs = workflow["jobs"]
    for job in jobs.values():
        assert "permissions" not in job
        assert all("continue-on-error" not in step for step in job["steps"])
    python = "\n".join(step.get("run", "") for step in jobs["python"]["steps"])
    assert "uv sync --frozen --extra test --extra semantic" in python
    assert "python -m pytest -q tests" in python
    assert "uv build" in python
    assert "taplctl-*.whl" in python and "taplctl-*.tar.gz" in python
    assert "uv pip install" in python and "-I -m pytest --import-mode=importlib" in python
    steps = jobs["viewer"]["steps"]
    commands = "\n".join(step.get("run", "") for step in steps)
    for check in ("pnpm install --frozen-lockfile", "pnpm run test:host", "tsconfig.webview.json",
                  "pnpm run compile", "vsce package --no-dependencies", "verify_viewer_package.py"):
        assert check in commands
    browser = next(step for step in steps if "tests/browser/*.cjs" in step.get("run", ""))
    assert "--test-concurrency=1" in browser["run"]
    assert "CHROME_PATH" in browser["run"]
    assert {"TAPL_PYTHON", "HOME", "CODEX_HOME", "TMPDIR"} <= browser["env"].keys()


def test_vsix_verifier_rejects_each_missing_or_empty_runtime_shim(tmp_path: Path) -> None:
    verify = runpy.run_path(str(VERIFIER))["verify"]
    bundle = (ROOT / "vscode-extension/scripts/bundle-extension.mjs").read_text(encoding="utf-8")
    shims = ["extension/out/" + line.strip().strip("',") for line in bundle.splitlines()
             if line.strip().startswith("'node_modules/ajv")]
    assert len(shims) == 5
    assets = ["extension/out/extension.js", "extension/webview-dist/assets/index.js",
              "extension/webview-dist/assets/index.css"]
    path = tmp_path / "viewer.vsix"
    for missing in [None, *shims]:
        with zipfile.ZipFile(path, "w") as package:
            for name in [*assets, *shims]:
                if name != missing:
                    package.writestr(name, "runtime")
        if missing is None:
            verify(path)
            continue
        with pytest.raises(SystemExit) as failure:
            verify(path)
        assert missing in str(failure.value)
        with zipfile.ZipFile(path, "a") as package:
            package.writestr(missing, b"")
        with pytest.raises(SystemExit):
            verify(path)
