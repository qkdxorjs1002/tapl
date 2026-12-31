# CLI reference

[Documentation](../README.md) · [한국어](cli.ko.md)

`taplctl` manages installation, configuration, runtime inspection, indexing, and local services. Agents create, execute, search, and inspect workflow records through [MCP tools](mcp.md). Workflow commands are not part of the public management CLI.

`install` and `uninstall` support `--client {codex,claude-code}` (default `codex`). The `user` forms accept `--claude-home PATH` for Claude settings (default `~/.claude`); `--codex-home` remains Codex-only. Example: `taplctl install repo --client claude-code --mode enforce`. Shared purge safeguards and independent client settings are described in the [Claude guide](../getting-started/claude-code.md#connect-and-remove).

## Invocation and output

```text
taplctl [--session-id ID] [--db PATH] [--config PATH] COMMAND ...
```

Put global options before the command. Use `taplctl --help`, `taplctl COMMAND --help`, and nested help such as `taplctl install repo --help` for the installed version's exact interface.

| Global option | Meaning |
| --- | --- |
| `--session-id ID` | Codex session identity; defaults to `TAPL_SESSION_ID`, otherwise the isolated legacy scope |
| `--db PATH` | Explicit SQLite database for database-using commands |
| `--config PATH` | Explicit TOML configuration file |
| `--version` | Print the installed version and exit |
| `-h`, `--help` | Show help and exit |

Without an explicit database, database-using commands select the working folder's `.tapl/tapl-{UUID}.db`, never a parent database. Config selection prefers the exact working folder's `.tapl/config.toml`, then `~/.tapl/config.toml`. See [configuration](../guides/configuration.md). Codex hooks separately resolve the workspace selected in Codex from validated session metadata; this leaves management command folder selection unchanged. Hook `--db` must identify the resolved workspace's database. See [workspace resolution and storage](../guides/storage.md).

`init`, `doctor`, `compact-events`, `export-archive`, `update`, `upgrade`, both `install`/`uninstall` scopes, all `config` subcommands, `reindex`, and public `searchd` subcommands accept **one** of `--json` (structured JSON) or `--agent` (compact XML-like agent output). `viewer` has neither output flag. `--dry-run` previews the changes managed by `compact-events`, `install`, `uninstall`, or `reindex`.

Some database/service commands can refresh existing installations before running unless an explicit `--db` or `--config` is supplied. Help and version exit before handler execution. `doctor` can initialize database state; `config get` does not write files.

## Command index

| Command | Purpose |
| --- | --- |
| `init` | Initialize a workspace database |
| `doctor` | Report runtime, configuration, database, and dependency information |
| `install user` / `install repo` | Connect or refresh the selected client integration |
| `uninstall user` / `uninstall repo` | Disconnect; preserve config and data by default |
| `behavior review` / `approve` / `revoke` | Review, personally approve or revoke working-folder instructions |
| `config get` / `set` / `unset` / `upgrade` | Read or edit supported configuration |
| `viewer` | Serve the browser Viewer on loopback |
| `update` | Check for a newer standalone release |
| `upgrade` | Install a newer standalone release |
| `reindex` | Build the optional semantic index |
| `export-archive` | Copy the full local database containing a specific archive to a new file |
| `compact-events` | Compact archived hook payloads in the local database |
| `searchd start` / `status` / `stop` | Manage the optional Unix-socket semantic daemon |

## init

```sh
taplctl init
taplctl init --workspace-root /path/to/workspace --json
taplctl --db /path/to/history.db init
```

`--workspace-root PATH` initializes that folder's workspace explicitly. It cannot be combined with global `--db`. Without it, TAPL opens/initializes the selected database. Initialization does not install client integration.

## doctor

```sh
taplctl doctor
taplctl --db /path/to/history.db doctor --json
```

Reports TAPL and SQLite versions, configuration, selected database, extension-loading capability, schema, and optional dependency availability. The report is diagnostic data; a missing optional semantic dependency does not make full-text search unavailable. Run in the intended workspace or specify its database. With no explicit `--db` or `--config`, `doctor` can refresh existing Codex and Claude Code MCP and hook launchers owned by the active standalone installation in your user scope and current workspace.

## install

```sh
taplctl install user --dry-run
taplctl install user
taplctl install repo --repo /path/to/repository --mode enforce
```

| Scope option | Default |
| --- | --- |
| `user --codex-home PATH` | `~/.codex` |
| `user --claude-home PATH` | `~/.claude` (with `--client claude-code`) |
| `repo --repo PATH` | Current working directory |

Both scopes accept:

| Option | Meaning |
| --- | --- |
| `--client {codex,claude-code}` | Integration target; default `codex` |
| `--taplctl-command COMMAND` | Executable used to locate sibling `tapl-mcp` and `tapl-hook` commands |
| `--mode {observe,enforce}` | Hook behavior; default `observe` |
| `--tapl-config-policy {prompt,overwrite,merge}` | Existing runtime-config policy; default `prompt` |
| `--force` | Let managed template/config values overwrite existing managed values |
| `--dry-run` | Preview managed writes |
| `--json` / `--agent` | Select output format |

`prompt` asks about existing runtime config when the version changes and preserves same-version config. Explicit `merge` keeps overrides and inherits defaults for absent keys; `overwrite` replaces with defaults. Both explicit policies apply even at the same version. `--force` also affects managed templates; use the explicit config policy to choose runtime-config handling.

Choose a client and user or repository connection scope, restart that host, and complete its hook/MCP trust steps. Package installation is separate. Actual standalone executable paths, automatic refresh, and preservation rules are in [Agent integration](../getting-started/integrations.md).

## uninstall

```sh
taplctl uninstall user --dry-run
taplctl uninstall repo --repo /path/to/repository
taplctl uninstall user --purge-config --purge-db --dry-run
```

`user` accepts `--codex-home PATH` for Codex or `--claude-home PATH` for Claude Code; `repo` accepts `--repo PATH`, with the same defaults as installation. Both scopes accept `--client {codex,claude-code}` (default `codex`). Both accept `--dry-run`, `--json`, `--agent`, and:

| Option | Deleted in addition to the integration |
| --- | --- |
| `--purge-config` | Selected scope's `.tapl/config.toml` |
| `--purge-db` | Selected scope's current local `.tapl/tapl-{UUID}.db`, legacy `tapl.db`, and their `-wal`, `-shm`, and `-journal` sidecars |

Default uninstall removes TAPL's MCP entry, recognized hooks, and installation version marker. For Codex it also removes the [TAPL delegation skill](../getting-started/integrations.md#choose-a-connection-scope) if unchanged since installation. It preserves unrelated client settings/hooks, TAPL config, databases, backups, and other workspaces. Combine purge options only when both categories should be deleted. Close sessions using the target database before purging it.

For `user`, the target is the home directory containing the selected client settings (`--codex-home`, default `~/.codex`, or `--claude-home`, default `~/.claude`); it does not purge every project database. These commands leave executables and services installed. Use the [installation method](../getting-started/installation.md) to remove those. Preserved config does not re-enable an uninstalled integration.

Every removal option preserves `~/.tapl/installation_id` and peer databases. Purge also preserves shared config/data when another client has installation markers, configured delegation preferences, or session ownership; JSON output reports `preserved_shared`. See [Local identity and shared history](../guides/storage.md) for identity persistence and migration.

## config

```text
taplctl [--config PATH] config get [KEY]
taplctl [--config PATH] config set KEY VALUE
taplctl [--config PATH] config unset KEY
taplctl [--config PATH] config upgrade [follow|add|keep]
```

`get` reads effective values, including defaults; omit `KEY` for all settings or use a section such as `search`. `set` writes a supported key using TOML value syntax; enum strings such as `hybrid` may be unquoted. `unset` removes the explicit value so the built-in default applies. Edits preserve comments and unrelated settings, and the resulting complete config must remain valid.

`config upgrade` previews an outstanding [profile upgrade](../guides/configuration.md#behavior-instruction-profiles). A choice is accepted only when an upgrade is pending.

Changes from `set` or `unset` can trigger a background semantic index rebuild for the current workspace. See [Search indexing](../guides/search.md#semantic-dependencies-and-index).

```sh
taplctl config get
taplctl config get search.mode --json
taplctl config set search.mode hybrid
taplctl config set workflow.authoring_detail normal
taplctl config set viewer.allowed_origins '["https://tapl.example.com"]'
taplctl config unset workflow.authoring_detail
```

`workflow.authoring_detail` defaults to `auto`; `get` returns that configured value. Runtime effective detail is separate, and explicit levels stay fixed across modes. `unset` restores `auto`. See [Authoring detail](../guides/authoring-detail.md) for no-RUN fallback and policy refresh.

Supported keys follow. The delegation rows show Codex's `subagents.*` keys; use `clients.claude-code.subagents.*` for Claude Code.

| Key | Value |
| --- | --- |
| `workflow.authoring_detail` | `auto` (Fast → `minimal`, Standard → `normal`, Strict → `precise`), `precise`, `normal`, `minimal` |
| `behavior.delivery` | `adaptive` (default) or `full` |
| `behavior.profiles` | Unique feature IDs. [Six default profiles](../guides/configuration.md#behavior-instruction-profiles). `[]` disables additions. |
| `behavior.exclude` | Exclude IDs from inherited defaults. The default is `[]`. |
| `recall.enabled` | Boolean |
| `search.mode` | `semantic`, `bm25`, `word`, `hybrid` |
| `search.max_results` | Integer ≥ 1 |
| `search.hybrid_semantic_ratio` | Number from 0 to 1 |
| `search.semantic_provider` | `local`, `daemon`, `auto` |
| `search.searchd_model_idle_timeout_seconds` | Integer ≥ 0 |
| `viewer.allowed_origins` | Unique HTTP(S) origin strings in a TOML array |
| `subagents.enabled`, `subagents.setup_complete` | Boolean |
| `subagents.strategy` | `conservative`, `balanced`, `aggressive` |
| `subagents.preference` | String |
| `subagents.models.<model-id>` | Unique TOML array of reasoning-effort strings; Codex requires at least one, Claude Code also accepts `[]` |
| `subagents.profiles` | TOML array of profile inline tables; candidate model/effort pairs must be allowlisted |

Do not copy guessed model IDs into configuration. Use the host's actual delegation-tool catalog and [SubAgent setup](../guides/subagents.md). See [configuration](../guides/configuration.md) for file scope, defaults, and examples.

## behavior

Manage `.tapl/behavior.toml` in the current working folder. `review` displays escaped file contents and a digest. `approve` requires direct confirmation in an interactive terminal. `revoke` removes the folder's approval even after the file is gone. These commands skip automatic installation and reject `--config`, `--db`, `--agent` and `--json`. See [file format and approval](../guides/configuration.md#personal-and-workspace-instructions).

## viewer

```sh
taplctl viewer
taplctl viewer --port 9000
taplctl viewer --allowed-origin https://tapl.example.com
taplctl --db /path/to/history.db viewer
taplctl viewer status
taplctl viewer stop
```

`--port PORT` defaults to `8000` for a new Viewer. Repeat `--allowed-origin ORIGIN` to allow additional HTTP(S) browser origins. CLI origins combine with `viewer.allowed_origins`. Use an origin's scheme, host, and optional port without a path.

`taplctl viewer` starts a foreground Viewer on `127.0.0.1` or prints the address of the existing one. `status` shows its address and startup source. `stop` applies only to a Viewer started through the CLI by the same user. See [Viewer and services](../guides/viewer.md) for workspace selection, service startup, proxy access, and RUN discard.

## update

```sh
taplctl update
taplctl update --json
```

`update` only checks for a newer version. `update --check` remains available for compatibility. With `--json`, inspect `current_version`, `latest_version`, `update_available` and `manifest_url`.

## upgrade

```sh
taplctl upgrade
taplctl upgrade --json
```

`upgrade` checks again and installs a newer release after verification. The `updated` field tells scripts whether the version changed. Both commands require an official standalone installation. See [Installation](../getting-started/installation.md#update) for channels and version pins. The 10.x updater refreshes connected launchers after activation. After upgrading from 3.7.0 run `taplctl doctor` in the connected workspace, then restart your client.

Activating a new release can trigger a background semantic index rebuild. For `upgrade`, `config set`, and `config unset`, the optional structured `reindex` field reports `status="scheduled"` when the background check is scheduled or `status="failed"` with an `error` if scheduling fails. Check the index itself with `taplctl reindex --dry-run --json`. See [Search indexing](../guides/search.md#semantic-dependencies-and-index).

## reindex

```sh
taplctl reindex --dry-run --json
taplctl reindex --json
```

Updates the workspace's semantic index or the database selected by `--db`. `--dry-run` reports `needs_reindex`, `reusable`, `pending` and `stale` without downloading a model. A real run reports `encoded` and `removed`. See [Search indexing](../guides/search.md#semantic-dependencies-and-index) for automatic first indexing, incremental updates and BM25 fallback.

## export-archive

```sh
taplctl export-archive --run-id "RUN_ID" --output /path/to/private-backups/history.bak --json
```

The command verifies the archive for `--run-id` in this installation's database and copies the **entire DB**, including committed WAL changes. Other sessions and memories are included, so use a private location. An explicit `--db` must identify the same local DB. Choose a new `--output` file in an existing directory that supports hard links. Existing files, paths conflicting with SQLite sidecars and `.tapl/*.db` are rejected. The command skips installation refresh and runs no Git commands. See [storage scope](../guides/storage.md).

## compact-events

```sh
taplctl compact-events --dry-run --json
taplctl compact-events --apply --backup /path/to/private-backups/tapl-events.bak --json
```

Preview is the default. `--apply` requires `--backup PATH`. A global `--db PATH` is accepted only when it resolves to the current workspace's installation-local UUID DB. JSON output distinguishes logical payload bytes from database and WAL file sizes in `files_before` and `files_after`. If payload changes commit but maintenance cannot finish, the command exits with status 1 and JSON reports `status: committed-maintenance-pending` with a `maintenance_error`. See [scope, backups, and retrying](../guides/storage.md#compacting-hook-events).

## searchd

```sh
taplctl searchd start
taplctl searchd status --json
taplctl searchd stop
```

| Subcommand | Options beyond output format |
| --- | --- |
| `start` | `--socket PATH`, `--idle-timeout SECONDS`, `--timeout-ms MS`, `--no-wait` |
| `status` | `--socket PATH`, `--timeout-ms MS` |
| `stop` | `--socket PATH`, `--timeout-ms MS` |

`--socket` overrides `TAPL_SEARCHD_SOCKET`, otherwise `~/.tapl/searchd.sock` is used. `--idle-timeout` is nonnegative and defaults to `search.searchd_model_idle_timeout_seconds` (1800 seconds). It unloads an idle model, not the daemon; `0` disables idle unloading. `--timeout-ms` must be positive; defaults are 15000 ms for startup readiness and 250 ms for status/stop requests. `--no-wait` returns without waiting for readiness.

The daemon requires Unix domain sockets and is unavailable on Windows. Windows can still use local semantic search or full-text fallback. Starting/stopping `searchd` does not start/stop the Viewer or host MCP process. See [search](../guides/search.md).
