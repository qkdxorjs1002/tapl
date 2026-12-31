# Quick start

[Documentation](../README.md) · [한국어](quickstart.ko.md)

Install TAPL, connect Codex or Claude Code, and keep asking for work in your own words. Your coding agent manages the workflow records; you do not need to write PLAN or TASK records by hand.

## 1. Install TAPL

We recommend the [10.x stable release](installation.md#release-lines) for both clients. On macOS, install it with Homebrew.

```sh
brew tap qkdxorjs1002/tap
brew trust --formula qkdxorjs1002/tap/taplctl
brew install taplctl
```

For Linux, Windows, semantic search, and channel selection, use [installation](installation.md). To delegate setup, copy the [agent installation prompt](integrations.md#ask-your-agent-to-install-tapl).

## 2. Choose one connection scope

| Client | Scope | Command |
| --- | --- | --- |
| Codex | User: all your projects | `taplctl install user` |
| Codex | Repository: target repository only | `taplctl install repo` |
| Claude Code | User: all your projects | `taplctl install user --client claude-code` |
| Claude Code | Repository: target repository only | `taplctl install repo --client claude-code` |

Choose one row. The CLI defaults to Codex when `--client` is omitted. Run `repo` in the target repository, or add `--repo /path/to/repository`. Standalone installations may need their [actual executable path](integrations.md#standalone-executable-paths).

Restart the selected client and complete its trust steps: Codex hook trust, or Claude Code MCP/workspace trust and `/mcp` verification. See [connection settings](integrations.md#choose-a-connection-scope). Open your intended working folder. TAPL uses that exact folder's `.tapl/tapl-{UUID}.db`; a nested folder gets separate history.

## 3. Verify setup

From the intended working folder:

```sh
taplctl --version
taplctl doctor
```

Check the reported version, database path, SQLite capabilities, and dependencies. Semantic dependencies are optional. `doctor` may initialize workspace state and refresh an existing integration.

## 4. Ask for an outcome

For example:

> Investigate why the test command fails, fix the cause, and run the relevant checks.

Your coding agent reads the current TAPL policy and session state, classifies the request, checks relevant history, and plans work where required. An explicit request to fix or test authorizes that scope. Material unresolved scope or tradeoffs can still require clarification.

The agent reports meaningful progress and decisions. See the Viewer for the classification and records. Fast and Standard read-only answers, investigations and analyses can finish without plans or tasks. Security and permission changes require Strict. A [new tool-free answer](../concepts/workflow.md#direct-answers) can finish without a RUN in the Viewer.

For planned work, the agent records the plan and tasks, executes approved work, verifies the result, records findings that affect decisions, and settles the run. At completion it reviews useful memory lessons, records the result, and archives once remaining work and memory errors are resolved. A planning-only request stays active until you choose execution or closure.

## 5. Inspect the result

Start the Viewer from that same folder:

```sh
taplctl viewer
# tapl viewer: http://127.0.0.1:8000
```

Open the printed address to inspect the selected RUN, plans, tasks, findings, archives, and memories. If this command started the Viewer, press `Ctrl+C` to stop it. Agent RUN notices can also link to the local Viewer. See [Viewer and services](../guides/viewer.md) for ownership and port options.

For later work, ask your coding agent to find the relevant previous task or continue the current session's work. Session-owned RUNs remain isolated even in the same folder; working files remain shared. See [workflow boundaries](../concepts/workflow.md#workspace-and-session-boundaries).

## Next steps and limits

- [Workflow](../concepts/workflow.md): modes, approval, validation, and closure.
- [Records and metadata](../concepts/records.md): what is stored and how to read it.
- [Agent integration](integrations.md) and [Claude Code](claude-code.md): connection settings, hooks, session owners, and Claude Agent preferences.
- [Configuration](../guides/configuration.md): user/workspace settings and defaults.
- [Viewer](../guides/viewer.md) and [VS Code](../guides/vscode.md): inspect work in either interface.
- [Troubleshooting](../guides/troubleshooting.md): missing tools, hook trust, paths, and runtime problems.

Existing connected scopes refresh after TAPL updates; reconnecting is normally unnecessary. Restart your coding client when host settings need reloading. TAPL's workflow records do not isolate concurrent file edits or replace your version-control workflow.
