# Contributing and verification

[Documentation](../README.md) · [한국어](contributing.ko.md)

Use this guide to prepare a source checkout, choose checks for the changed boundary, and maintain public documentation. [Architecture](architecture.md) maps the implementation; [Releases](releases.md) describes publishing rather than local development.

## Development environment

The Python package requires **Python 3.11+**. Its runtime dependency is pinned to `mcp==2.0.0`. The `test` extra declares pytest, PyYAML, and wheel; the `semantic` extra declares ONNX Runtime, Tokenizers, NumPy, and sqlite-vec. Use `uv.lock` for the package's resolved environment.

From the repository root:

```sh
uv --directory tapl sync --extra test
uv --directory tapl run --extra test python -m pytest -q tests
uv --directory tapl build
```

The pytest command runs both unittest and pytest-style tests and applies the temporary home/working-folder isolation fixtures. For semantic work, include the optional environment:

```sh
uv --directory tapl sync --frozen --extra test --extra semantic
uv --directory tapl run --no-sync python -m pytest -q tests
```

The [pull request workflow](../../.github/workflows/quality.yml) runs the full suite on Linux with Python 3.13, then installs the wheel and source distribution in separate clean environments. The only test module in the source distribution is `tests/test_package_smoke.py`, which checks the CLI, MCP server, bundled resources and settings. Run the full suite from a checkout.

The extension uses TypeScript, React, Vite, and the MCP TypeScript SDK. Use **Node.js 22 and pnpm 10** to match the pull request checks. Prepare and verify from the repository root:

```sh
pnpm --dir vscode-extension install --frozen-lockfile
pnpm --dir vscode-extension run test:host
pnpm --dir vscode-extension exec tsc -p tsconfig.webview.json
pnpm --dir vscode-extension run compile
pnpm --dir vscode-extension exec vsce package --no-dependencies --out tapl-workflow-viewer-local.vsix
python .github/scripts/verify_viewer_package.py vscode-extension/tapl-workflow-viewer-local.vsix
```

`test:host` compiles TypeScript then runs `tests/*.cjs` with Node's test runner. `compile` builds the extension bundle, webview, and synchronized Python browser assets. Run it after shared Viewer changes; do not hand-edit compiled `_viewer/assets` as the source of a fix. Packaging commands are `npm run package` and `npm run package:pre-release` from `vscode-extension`; they are local package builds, not publication commands.

The shared Viewer uses DaisyUI 5.7.50 and Tailwind CSS 4.3.5. CSS-first configuration in `styles.css` and `@tailwindcss/vite` generate the assets. Maintain `pnpm-lock.yaml` with dependency changes. Release CI's npm path remains documented in [Releases](releases.md).

Add user-visible release steps in [`tour/content.ts`](../../vscode-extension/src/webview/tour/content.ts). Give each feature a stable ID, its first shipped version, matching Korean and English copy, and any host or capability limits. Anchor steps to a visible control and supply fallback copy when a workspace may lack the target. Pick changes users can try in the Viewer and keep each release to two or three steps.

To check browser behavior with real Chrome and an isolated database, prepare the Python test environment and Chrome, then run from the repository root. Python defaults to `tapl/.venv/bin/python`; override with `TAPL_PYTHON`, or set `CHROME_PATH` for a different Chrome executable. The test starts and stops a local current-code server without modifying existing workspaces.

```sh
node --test --test-concurrency=1 vscode-extension/tests/browser/*.cjs
```

Pull requests verify the VSIX host, webview and five Ajv runtime files, then run the workbench, tour, RUN references and version suites serially in headless Chrome. These checks publish no artifacts.

`test_workbench_reads.py` covers exact RUNs, the federated library, pagination totals, provenance and read-only boundaries. Browser checks cover RUN switching, all record kinds, semantic fields, memory/source pages, Back, temporary tabs, language/theme, responsive Explore, workspace validation/cancellation, icon tooltips, distinct status colors, continuous event connectors and compatibility/error/loading screens. Record-detail and secondary-view SSR suites preserve arbitrary nested field values and source-qualified links. These do not replace actual VS Code GUI, high-contrast or screen-reader checks.

## Choose meaningful checks

| Changed boundary | Relevant checks |
| --- | --- |
| Application, MCP, session routing | `test_application.py`, `test_mcp_native.py`, `test_session_mcp.py`, `test_cli_boundary.py` |
| Policy entry, compact responses, guidance | `test_context_optimization.py`, `test_compact_item.py`, authoring-detail and record-writing suites |
| Plans/tasks, dependencies, batch execution | `test_tapl.py`, application/session suites, `test_execution_timing.py` |
| Browser/shared Viewer and discard | `test_viewer.py`, `test_viewer_native.py`, `test_viewer_discard.py`, `test_run_discard.py`, extension `test:host` and `compile` |
| Memory and search | `test_recall*.py`, `test_memory_review.py`, `test_search.py`, memory extension tests |
| Installation and releases | Installer/update/uninstall suites, `test_release_version.py`, `test_release_packaging.py`, Homebrew and macOS signing suites |
| Windows runtime | `test_windows_runtime.py`, Windows installer/bootstrap tests, and the Windows lifecycle workflow |

For example, validate session changes with:

```sh
uv --directory tapl run --extra test python -m pytest -q tests/test_session_mcp.py tests/test_session_runs.py
```

Run targeted tests while changing behavior, then the relevant complete suite before reporting completion. Tests that exercise real Codex conversations in an isolated environment must use **morae-mcp**, as required by the project instructions. Local unit tests are not evidence that a real host conversation passed. Do not publish private experiment conversations or tooling as public validation artifacts.

The disposable fixture records project trust in its own user config before starting Codex so the [project hook layer](https://learn.chatgpt.com/docs/config-file/config-advanced#hooks) can load. The fresh-conversation recovery scenario requires policy entry before project work. It reads the prior session's plan and tasks without changing their RUN, then reconstructs approved work under the new session owner. This tests loss of conversation context, not actual host compaction.

For Claude Code integration changes, check installation, hooks, session ownership and native Agent execution. Keep automated contract checks separate from real conversations; the [Claude Code guide](../getting-started/claude-code.md#verification-and-troubleshooting) records verified conditions and their limits.

Platform checks have different scope. Windows CI parses installer scripts with PowerShell 5.1, tests Python 3.11/3.12, builds a real wheel, and exercises install/update/reinstall/uninstall plus CLI/MCP runtime. macOS signature preservation needs the dedicated Homebrew workflow; a Linux unit test cannot establish Developer ID signatures survived installation. See [Releases](releases.md).

## Maintain English and Korean documentation

Keep the root README files concise: project purpose, core capabilities, quick start, and links. Put detailed behavior, setup, examples, limits, and verification in topic pages under `docs/`. The public topic inventory is [the English home](../README.md) and [the Korean home](../README.ko.md).

When changing behavior, review affected user actions, CLI/MCP arguments, configuration/defaults, installation/update flows, Viewer behavior, limitations, and troubleshooting in the same change. Remove obsolete workarounds. If no documentation change is needed, explain briefly why in the change review.

Keep corresponding `.md` and `.ko.md` pages aligned in behavior, command examples, and values. Link other pages to the topic's authoritative explanation instead of copying it. Every topic page links to its documentation home and language counterpart. When adding/moving a topic, update both homes and related links. Preserve published paths/anchors with compatibility navigation or anchors when reorganizing.

Base claims on current implementation, tests, and command help. Static source package versions are not evidence of the latest release. Public validation may include approved aggregate values/excerpts, conditions, and interpretation limits; recalculate changes from the baseline when changing reported numbers. Private experiment sources, individual records/conversations, and dedicated tools belong outside public docs and commits.

Before completing documentation changes:

```sh
git diff --check
```

Also check relative links and anchors, actual command options, English/Korean parity, and rendered Markdown structure. Avoid making documentation checks execute mutating lifecycle examples. See [MCP reference](../reference/mcp.md) for illustrative calls and [Reference benchmark](../reference/benchmarks.md) for published measurement boundaries.

## Review and commit

Follow applicable project instructions, reuse a recent branch for similar work when suitable, and commit the authorized workspace changes. Preserve other contributors' edits and keep workflow database/private experiment material out of commits. Describe the concrete behavior change, validation evidence, and material remaining limitations in the review. Installation, release publication, and external service changes need their own explicit scope; local build success alone does not publish anything.
