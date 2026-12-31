# Troubleshooting

[Documentation](../README.md) · [한국어](troubleshooting.ko.md)

Start in the working folder where your agent uses TAPL. Workspaces use that folder's `.tapl/tapl-{UUID}.db`; TAPL does not discover a parent database. Installation scope, configuration scope, and active session identity can therefore explain apparently missing records.

For Claude-specific MCP source selection, missing namespaced owners, hook reloads and Agent model/effort behavior, see [Claude Code troubleshooting](../getting-started/claude-code.md#verification-and-troubleshooting). Install/uninstall commands default to Codex; add `--client claude-code` when managing Claude Code integration.

## Check runtime and configuration

```sh
taplctl --version
taplctl doctor --json
taplctl config get
```

`doctor` reports the database path, SQLite/runtime information, and effective settings. Run it in the intended workspace: database-opening commands can initialize a missing database. Avoid pointing diagnostic commands at a different folder and assuming it represents the original workspace.

| Symptom | Check and remedy |
| --- | --- |
| Several `tapl-mcp` processes appear | Each Agent stdio connection has a lightweight proxy. Check for different installations, model cache paths or search sockets before counting [shared daemons](../reference/mcp.md#shared-daemon). Reconnect old clients after an upgrade. |
| The shared daemon cannot start or the connection drops | Check that the runtime directory is private and writable by the current user. For standalone operation, set `TAPL_DAEMON=0` in the launching host's environment and restart it. Remove the variable and reconnect to restore sharing. Verify the RUN or settings before repeating a write whose response was lost. |
| The host cannot see TAPL tools | Run `taplctl doctor`, repeat the connect command for your installation method, client and scope in [Agent integration](../getting-started/integrations.md) or [Claude Code](../getting-started/claude-code.md#connect-and-remove), then restart that host. |
| `taplctl` is missing after standalone installation | Apply the installer's printed `PATH` export and persist it in your shell profile; reopen the terminal. On Windows, reopen the shell after PATH updates. |
| Installed version or channel seems wrong | Compare `current_version`, `latest_version` and `manifest_url` in `taplctl update --check --json`. Use `taplctl upgrade` to install a newer release. If your CLI lacks `upgrade`, rerun the [standalone installer](../getting-started/installation.md) for your platform. Use Homebrew for Homebrew installs. |
| Homebrew formula conflicts | Uninstall the installed formula before switching channels. Use the [migration commands](../getting-started/installation.md#macos-with-homebrew) to move from `taplctl-semantic` to `taplctl`. |
| Configuration changes have no effect | Inspect `taplctl config get` and the reported path. An explicit config or repository configuration can select a different file from the user configuration. See [Configuration](configuration.md). |

### MCP connection fails after a restart

Reconnect the client and leave `.tapl/run` intact. The [shared daemon](../reference/mcp.md#shared-daemon) can recover stale connection files. If a process still holds the server lock, TAPL keeps its files in place. A timeout or failed server verification alone cannot start another daemon.

If the error persists, record the first `tapl-mcp` error before `transport closed`. Include the operating system and client. Keep the contents of `endpoint.json` private. A timeout waiting for the endpoint means the proxy could not obtain valid connection details. A connection timeout means the handshake did not complete in time.

<a id="windows-start-lock"></a>

### Windows access denied opening `start.lock`

When `Permission denied` names `start.lock` before `transport closed`, the launcher could not open its startup lock file. `TAPL lock busy` means the file opened but the lock was unavailable. On [automatic recovery](../reference/mcp.md#shared-daemon), `tapl-mcp` writes `Using standalone stdio` to stderr. This connection runs independently and may use additional memory.

At the PowerShell prompt, paste the full lock path from the error without quotes. These commands inspect the shell identity, directory and file access control lists (ACLs), and the read-only attribute.

```powershell
$lock = Read-Host 'Full path to start.lock'
$dir = Split-Path -LiteralPath $lock
[System.Security.Principal.WindowsIdentity]::GetCurrent().Name
Get-Acl -LiteralPath $dir | Format-List Owner, AccessToString
if (Test-Path -LiteralPath $lock) {
    Get-Item -Force -LiteralPath $lock | Select-Object Attributes
    Get-Acl -LiteralPath $lock | Format-List Owner, AccessToString
}
```

Check whether VS Code and `tapl-mcp` actually run as the same account as the shell. Each account needs permission to create its own directory under `.tapl\run`. If stderr mentions `Windows account SID`, TAPL could not identify the process account and skipped the shared directory. After updating, reconnect and check the path from the current error. TAPL leaves older runtime directories untouched.

[Python on Windows](https://docs.python.org/3/library/os.html#os.mkdir) can restrict a new `0o700` runtime directory to the creating user and administrators. The directory holds daemon credentials. Avoid broad permission changes, leave the lock file in place and keep the contents of `endpoint.json` private.

To force standalone operation, save your work and close all VS Code windows. In an external PowerShell session in the project folder, set `$env:TAPL_DAEMON = '0'` and run `code .`. If Codex does not pass the variable through, add `TAPL_DAEMON = "0"` under `[mcp_servers.tapl.env]` in the active Codex configuration and reconnect. Remove the added setting and reopen VS Code from a fresh shell to return to sharing.

## Viewer and VS Code

| Symptom | Check and remedy |
| --- | --- |
| Viewer asks for a workspace | Choose a folder that already contains `.tapl/tapl-{UUID}.db`, or initialize the intended folder with `taplctl init --workspace-root /path/to/workspace`. A login service may start outside your repository. |
| Port 8000 is in use | Run `taplctl viewer status` to find an existing Viewer. If another application is using port 8000, start the Viewer with `taplctl viewer --port 9000`. |
| The agent notice omits the Viewer link | Links are optional. Check `taplctl viewer status` and try running `taplctl viewer` to see any startup error. The Viewer uses loopback UDP port 18080 to coordinate startup. If another application owns it, make that port available. |
| Viewer page opens but data reads fail | Check workspace read/traversal access and SQLite WAL/SHM sidecars. A protected WAL directory may need permission to create missing sidecars. See [Database access](viewer.md#database-access-and-protected-services). |
| Viewer reports a schema mismatch | Migrate an older DB with write access outside the Viewer service, or upgrade TAPL for a newer DB. See [Database access](viewer.md#database-access-and-protected-services). |
| Proxy or tunnel shows `Origin is not allowed.` | Allow the exact public HTTP(S) origin with `--allowed-origin` or `viewer.allowed_origins`, then restart the service. An origin has no path. See [Viewer](viewer.md#reverse-proxies-and-tunnels). |
| RUN discard confirmation stays disabled | Enter or paste the full displayed RUN ID with exact case and whitespace. Cancelling leaves all records unchanged. |
| VS Code cannot start MCP | Check the [extension host's executable search locations](vscode.md#install-and-open). For a custom installation outside those locations, set `viewer.mcp_path` in `config.toml` to the absolute MCP executable path. |
| VS Code shows another folder or RUN | Open the intended workspace folder in VS Code, then select the RUN tab in the dashboard. Each workspace remembers the selected source database and RUN ID. |
| Memory or RUN discard UI is absent | Check the version of the `tapl-mcp` executable used by the extension. Memory requires server support. RUN discard requires an eligible local RUN and the advertised Viewer discard tool. [VS Code capabilities](vscode.md#shared-viewer-and-capabilities) |
| VS Code views do not refresh | Run **Developer: Show Running Extensions**, confirm activation, then **TAPL Workflow: Refresh Workflow Views**. Restart VS Code after correcting executable availability. |

## Search and lifecycle checks

| Symptom | Check and remedy |
| --- | --- |
| Semantic search falls back to BM25 | Run `taplctl doctor` and `taplctl reindex --dry-run --json`. If dependencies are missing, rerun the [installer](../getting-started/installation.md). Check the model download connection and cache permissions, then run `taplctl reindex` to process pending records. See [Search](search.md). |
| `searchd` is unavailable on Windows | Use the local semantic provider with optional dependencies, or BM25. The daemon requires Unix sockets. |
| The CLI shows 10.x but the agent runs 3.x or cannot find `tapl-mcp` | Run `taplctl doctor` in the connected workspace. Restart the host and review hook trust. For explicit paths, check the [active installation](../getting-started/integrations.md#standalone-executable-paths). |
| Current work seems missing through MCP | Pass the same hook `session_id` on every call. Codex omission selects the isolated legacy namespace; Claude Code requires the exact `claude-code:` hook owner and rejects omission even for reads. An MCP transport connection is not the conversation identity. |
| A simple answer has no RUN in the Viewer | A [tool-free reply](../concepts/workflow.md#direct-answers) may leave just a handled event. If an empty RUN persists, check whether the host supplied both prompt and Stop hooks with matching turn IDs. |
| A task profile has no model candidates | The [allowlist fallback](subagents.md#profiles-and-model-selection) still works. Check setup, the enabled switch, live model support and whether Codex loaded `tapl-subagents`. |
| A task cannot start or dispatch | Inspect `tapl_get_next` recommendations and `tapl_validate_state` errors. Confirm the plan, execution approval, completed dependencies, and non-overlapping ownership for parallel tasks. |
| Parallel completion rejects an execution | Use the exact `execution_id` returned by the active dispatch manifest. After interruption, recover or cancel the original batch before retrying. |
| Finishing returns `review_required` | Check for a pending capture or interrupted review. Retry with the original `expected_run_id`. A normal finish with no candidate skips automatically. See [associative memory](memory.md). |
| Finish or archive returns `stale_run` | Look up the original RUN with `tapl_get_run`. Keep its ID when retrying. Reconnect older MCP clients after adding the required `expected_run_id` to both calls. See the [MCP reference](../reference/mcp.md). |
| A memory edit reports a revision conflict | Read the current memory, review the changed content, then use its current `expected_revision` only under the explicit user request. |

Do not fix lifecycle errors by deleting the database or changing another session's identity. Preserve the concrete blocker and next action in the task. [Workflow](../concepts/workflow.md) and the [MCP reference](../reference/mcp.md) explain valid transitions.

If a completed TASK still shows `requirement_coverage`, inspect `tapl_get_status(full=true)` or the archived PLAN. Compare the ID, version, role, required method and recorded check. A changed criterion needs fresh evidence. Use a linked follow-up task for missing verification. Record actual scope changes. Questions about unchanged scope need no plan update. If a verification task is Blocked, check which criteria already have valid results. Resolve the dependency and resume the task before finishing. Skipping a blocker just to advance can conceal unfinished work. See the [MCP reference](../reference/mcp.md).

## Report an unresolved issue

Use [GitHub Issues](https://github.com/qkdxorjs1002/tapl/issues). Include OS, TAPL, host client/version and VS Code/extension versions when relevant, installation method, executable path, exact reproduction steps, and scoped `doctor` or error output with secrets and private workspace content removed. Report security vulnerabilities through [private vulnerability reporting](https://github.com/qkdxorjs1002/tapl/security/advisories/new).

These remedies follow the CLI, Viewer, extension support contract, and session/runtime regression tests. [Contributing](../development/contributing.md) lists local validation commands; [Releases](../development/releases.md) covers signing and publishing failures.
