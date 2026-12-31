# Local identity and shared history

[Documentation](../README.md) · [한국어](storage.ko.md)

TAPL writes each local environment's records to `.tapl/tapl-{UUID}.db` in the selected workspace. History search, archives, memory recall, and the Viewer also read the other `tapl-*.db` files in that folder. Workflow changes stay in the local database.

Client integration does not create a second workflow database: Codex and Claude Code share the folder’s installation UUID/database and history reader. Claude owner IDs occupy a separate namespace; [client removal safeguards](../getting-started/claude-code.md#connect-and-remove) protect shared settings and history.

For Codex hooks, the workspace is the folder selected in Codex, even when a tool runs elsewhere. Hook events still require an existing absolute `cwd`. TAPL reads only the first JSONL record, limited to 1 MiB, from an absolute `transcript_path` pointing to a regular file; a symlink at that path is rejected. The record must be `session_meta` with an existing absolute directory in `payload.cwd`, and satisfy one of these identity checks:

- Main session: the metadata ID exactly matches the hook's `session_id`.
- Subagent: a nonempty, distinct hook `agent_id` matches the metadata ID, and `source.subagent.thread_spawn.parent_thread_id` matches the hook's `session_id`. If the metadata also has a top-level `parent_thread_id`, it must agree.

The Subagent's hook still records events under the parent session owner; resolving a workspace does not grant execution approval. TAPL does not scan later conversation records or infer ancestor relationships. Codex documents the parent hook identity and warns that transcript format is not a stable hook interface; unrecognized metadata keeps the fallback below. See [Codex hook inputs](https://learn.chatgpt.com/docs/hooks#common-input-fields).

The resolved folder selects the hook's database, configuration, and automatic installation refresh. A hook `--db` override must point to that folder's database. If the metadata is missing, unreadable, oversized, malformed, or fails validation, the hook falls back to the event's existing absolute `cwd`. Hosts without usable metadata therefore retain per-event folder selection. Claude Code hooks continue to use their event `cwd`; administrative CLI commands use their selected/current folder, and MCP servers remain bound to their startup folder.

Selecting `repo/packages/app` as a workspace gives it independent history. Running a tool there from a Codex session whose selected workspace is `repo` keeps that hook in `repo`. Workspace resolution does not search Git parents or move, delete, or merge existing databases.

## Persistent installation identity

The first operation needing a default writable database creates a random UUID v4 in `~/.tapl/installation_id`. Concurrent starts reuse one complete value. Every workspace used by that local user environment uses the same UUID suffix; the records themselves stay in each workspace. This identifier is independent of host accounts, conversation sessions, and client installation IDs.

The identity file is separate from `config.toml`. TAPL removal, including `--purge-config` and `--purge-db`, preserves it. Reinstalling TAPL therefore selects the same database name. Removing executables also leaves this file in place.

The UUID follows the local user's home directory. Copying that directory to another environment copies the identity too. An invalid identity is reported instead of silently generating a replacement: restore the original canonical UUID v4 from a backup or the filename of your local database. Read-only Viewer discovery does not create an identity.

## Existing database migration

Stop existing TAPL MCP servers, hooks, and other database users before upgrading. The next default writable initialization adopts `.tapl/tapl.db` as `.tapl/tapl-{UUID}.db`. For example:

```sh
taplctl init --workspace-root /path/to/workspace
```

TAPL checks the existing database, checkpoints committed WAL data, requires exclusive access, closes the SQLite connection, and moves the file without replacing an existing destination. Successful filename migration removes the old `tapl.db` name. It does not merge databases or create a separate filename-migration backup. Existing schema upgrades retain their versioned backup behavior.

A busy database, unsupported/invalid source, existing destination, or destination sidecar stops migration and preserves the source. Resolve the reported condition before retrying. After an interrupted migration, inspect both names before removing `.tapl/.legacy-migration.lock`; do not remove a live process's lock. To roll back a filename migration, stop all TAPL processes first and move the complete database back to the old name; preserve any later records separately before restoring a schema backup.

Readonly viewers can inspect an existing legacy database before migration. They do not migrate it. Refresh the Viewer after migration because its source filename changes. An explicit administrative `--db PATH` continues to select that exact file.

Read-only access accepts schemas 14, 15 and 16 without migration. Schema 15 adds the reusable memory cue catalog, aliases, and memory links; writable upgrades back up to `.pre-v15.bak` and preserve existing memory content and indexes. Schema 14 catalogs are derived during reads. Catalog merges write only to the local database; peer catalogs remain read-only, and merging preserves existing memory content and search indexes. See [Memory configuration and upgrades](memory.md#configuration-and-upgrades).

Schema 16 stores PLAN criteria and revisions, TASK links, original verification and checks in `item_requirements`. Upgrading a writable schema 15 database creates a one-time `.pre-v16.bak` backup. Earlier schemas retain their existing versioned backups. Existing records do not gain inferred test results. To roll back, stop writers, preserve later work separately and restore the pre-upgrade backup with a compatible runtime. Restart MCP and Viewer processes after updating.

## Querying multiple databases

Only the selected working folder is scanned; parent folders and Git roots are not searched. Place peer `tapl-*.db` files in that folder's `.tapl` directory to make their history available. Symlink databases and directories are not followed.

Search, archive lists, and memory recall combine readable sources. Results include `source_db`, the exact database filename. Forward it with an item, archive, memory, or RUN detail request. Item numbers and archive slugs can repeat across databases, so an ID alone does not identify a peer record. Omitting `source_db` selects local history.

```json
{"session_id":"<current-hook-session-id>","item_id":42,"source_db":"tapl-123e4567-e89b-42d3-a456-426614174000.db","compact":true}
```

The example arguments are for `tapl_get_item`; use the filename returned by your actual search. The Viewer preserves this source selection when opening details and refreshing. It can display peer RUNs, but only local RUNs support confirmed discard.

Search merges per-database ranks rather than comparing raw scores from different indexes, then applies the global result limit. Archive and manual memory pagination also apply across the combined results. Unreadable, corrupt, or incompatible sources appear in `source_errors` while healthy sources remain available. TAPL never migrates a peer database during a read; its owner must update it. Automatic recall keeps its existing byte budget and may summarize omitted source errors with `source_errors_omitted`.

Peer memory updates and deletion are rejected. Include `source_db` in finish-time `memory_uses`; peer uses are reported as read-only skips and do not reinforce another database. If an omitted source would be ambiguous because the same memory ID exists in a peer, the use is rejected until the source is supplied. See [Memory](memory.md) and the [MCP reference](../reference/mcp.md).

## Compacting hook events

The workflow DB retains approval, compaction, root prompt and archive evidence. `UserPromptSubmit` can contain a SHA-256 digest of the turn ID and a temporary `direct_reply` flag. Any observed tool use for that turn withdraws eligibility. A [confirmed direct reply](../concepts/workflow.md#direct-answers) replaces the prompt with `direct_answer_handled`, detached from the temporary RUN. The event retains its completion time, session and mode, with empty message and JSON payload `{}`. TAPL saves neither message text nor the turn digest in that event. `SessionStart` retains only the supplied `source`. `PostCompact` and ordinary `Stop` use empty JSON objects. Diagnostic messages and ordinary archive summaries are separate.

`PreToolUse`, `PostToolUse`, `PermissionRequest` and unassigned Stop events go to `~/.tapl/observations.sqlite3`. This private log keeps the latest 2,048 events overall and excludes tool inputs and outputs. Viewer and MCP recent events merge records for the same DB path, session and selected RUN. An unavailable log does not affect approval decisions. Existing events stay in their original databases.

From the workspace containing the local installation's database, preview and then apply cleanup to older archived hook payloads:

```sh
taplctl compact-events --dry-run --json
taplctl compact-events --apply --backup /path/to/private-backups/tapl-events.bak --json
```

The command selects the current installation's local UUID DB. It compacts the seven hook types above in `observe` and `enforce` mode when the event and its archived RUN have the same session owner. It preserves other event types, active and queued RUNs, event rows and metadata, approvals, memory, and reference evidence. Invalid and non-object payloads are reported as skipped. Preview reads the DB without changing its contents. SQLite may create [WAL sidecars](viewer.md#database-access-and-protected-services) during a read.

Apply requires an existing backup directory and a new backup filename when payloads will change. Keep the backup private because it contains data from before cleanup. TAPL writes a consistent SQLite backup before editing and then uses `VACUUM` to reclaim space. Keep enough free space for the backup and SQLite's temporary files. If payload changes succeed but space reclamation is pending, close connections that are using the DB and retry. Reuse the backup path when preview shows zero remaining candidates, or choose a new path if more events need to be changed. Before restoring the backup, stop database users and save any history written after the backup.

See the [compact-events CLI reference](../reference/cli.md#compact-events).

## Removal and sharing boundaries

`--purge-db` removes the selected scope's local UUID database, any legacy database, and their SQLite sidecars. It preserves peer databases, backups, and `~/.tapl/installation_id`. `--purge-config` removes configuration only. See [CLI removal options](../reference/cli.md#uninstall).

Discovery reads local files. Git tracking depends on the repository. To transfer history, stop its writers or create a consistent SQLite backup that includes any committed records in the WAL. Using the same installation identity in multiple clones can produce changes to the same database filename and cause binary merge conflicts.

Keep the DB and exported files out of product commits. After archival, [`taplctl export-archive`](../reference/cli.md#export-archive) exports the entire local database containing the specified RUN's archive. The private diagnostic log is excluded. Review other RUNs, memories and any sensitive content before sharing. Users stage and commit workflow data manually. Ordinary Git writes retain their existing approval requirements.

## Related pages

[Configuration](configuration.md) · [Installation](../getting-started/installation.md) · [Search](search.md) · [Viewer](viewer.md) · [Troubleshooting](troubleshooting.md)
