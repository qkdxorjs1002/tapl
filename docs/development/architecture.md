# Architecture

[Documentation](../README.md) · [한국어](architecture.ko.md)

TAPL keeps workflow state in the selected workspace's `.tapl/tapl-{UUID}.db`. CLI management, MCP workflow tools, host lifecycle hooks, and Viewers use that local state through Python application/database boundaries. The agent performs repository work; TAPL records and validates the workflow around it.

`clients.py` provides context-local host identity and owner validation. `claude_install.py` manages Claude JSON integration and independent refresh markers; existing Codex management retains its TOML/hooks paths. Hook/MCP entry scopes configuration and policy per client. The shared database schema is unchanged; new Claude owners use a reserved prefix. See [Claude integration boundaries](../getting-started/claude-code.md).

Environment identity persists independently in the user-global `~/.tapl/installation_id`. The database layer resolves local writes and legacy migration; `history.py` combines read-only sources and preserves `source_db`. See [Local identity and shared history](../guides/storage.md).

## Repository map

| Location | Responsibility |
| --- | --- |
| `tapl/taplctl/cli.py` | Installation, configuration, health, indexing, updates, and local service commands. |
| `application.py` | In-process workflow use cases, per-call connections, typed record merge, write validation, and receipts. |
| `mcp_proxy.py`, `mcp_catalog.py` | Lightweight stdio proxy and tool catalog generator. |
| `daemon_ipc.py`, `daemon.py`, `viewer_runtime.py` | Local connection authentication, startup locks, SDK sessions and automatic Viewer lifetime. |
| `mcp_server.py`, `mcp_tools.py` | MCP schemas/annotations, session routing, async facade, compact responses. |
| `db.py`, `storage_core.py` | SQLite connections, ownership, records, dependencies, batches, timing, archives, FTS and shared queries. |
| `schema.py`, `record_fields.py` | Initialization, migration and canonical fields shared by storage and rendering. |
| `workflow_rules.py`, `execution_evidence.py`, `batch_selection.py` | Readiness, approval and start evidence, and per-batch model selection. |
| `validation.py`, `recommendations.py` | Workflow contract checks and next-action selection. |
| `clients.py` | Context-local client selection and cross-client owner validation. |
| `behavior.py`, `behavior_runtime.py`, `custom_behavior.py` | Compose versioned modules, apply the owner's run context and resolve personal preferences and path/content approvals. [Delivery rules](behavior-instructions.md#delivery-rules) |
| `prompt.py`, `context.py`, `.codex/`, `.claude/` | Client-specific policy/bootstrap text, event guidance, and installable hook templates. |
| `hook_cli.py`, `hooks.py`, `sessions.py`, `session_workspace.py` | Client lifecycle adapters, event checks, scoped conversation identity, and Codex workspace metadata resolution. |
| `config.py`, `config_editor.py` | Effective settings and validated configuration edits. |
| `embeddings.py`, `searchd.py` | Optional semantic retrieval and Unix-socket embedding daemon. |
| `recall.py`, `memory_search.py` | Associative memories, source links, revisions, review/capture, and retrieval. |
| `viewer.py`, `_viewer/` | Browser HTTP adapter and compiled shared UI. |
| `install.py`, `claude_install.py`, `updater.py`, `uninstall.py`, `command_runtime.py` | Client integration lifecycle and platform command/stdio handling. |
| `vscode-extension/src/` | VS Code workspace/MCP adapters and shared React webview. |
| `tapl/tests/`, `vscode-extension/tests/`, `.github/` | Regression checks and build/release automation. |

Python filenames without a prefix above are under `tapl/taplctl/`. The Python package declares `taplctl`, `tapl-mcp`, and `tapl-hook` entry points. See [CLI](../reference/cli.md) and [MCP](../reference/mcp.md) for public interfaces.

## Application and storage flow

```mermaid
flowchart LR
  Agent[Codex / Claude Code] --> Proxy[tapl-mcp stdio]
  Proxy --> MCP[Shared daemon]
  Agent --> Hook[Lifecycle hooks]
  MCP --> App[WorkflowApplication]
  Browser --> HTTP[Automatic Viewer] --> MCP
  Browser --> Manual[CLI or Homebrew Viewer] --> App
  Editor[VS Code] -->|Viewer connection| MCP
  App --> DB[(SQLite workspace)]
  Hook --> DB
  CLI[Management CLI] --> DB
```

The [shared daemon](../reference/mcp.md#shared-daemon) reuses an MCP application for each combination of canonical folder, host and role. Each connection has its own SDK session. `WorkflowApplication` opens and closes a SQLite connection per public call. The automatic HTTP Viewer runs in that same process.

Each installation stores its endpoint under the user's `.tapl/run/` directory. Long Unix socket paths use a private directory under `/tmp`. On Windows the proxy and daemon include the process token's user SID in the directory hash. This separates `start.lock`, `server.lock` and `endpoint.json` across accounts that inherit the same `USERPROFILE`. The client verifies the Windows server on an ephemeral loopback port. [VS Code](../guides/vscode.md) receives a single-use ticket valid for 15 seconds and bound to the workspace's Viewer role.

The proxy holds `start.lock` while checking the operating system lock on `server.lock` and waiting for publication. A new server holds `server.lock` for its lifetime and atomically publishes the launcher's instance ID in `endpoint.json`. This prevents a reused PID or port from satisfying the launcher's readiness check. On Unix the daemon only removes an abandoned socket at `mcp.sock` after checking its type, owner and listener. Both transports verify the server before sending credentials.

After changing tool schemas, descriptions, initialization metadata or the MCP SDK version, regenerate `mcp_catalog.json` with `python -m taplctl.mcp_catalog` from `tapl/`. The contract test in `tests/test_shared_daemon.py` compares the catalog with the installed SDK.

A normal write resolves the workspace and session, checks the active RUN and execution authorization where required, merges structured fields, performs an atomic database mutation, and returns current next actions. Plan/task Markdown is derived from canonical fields and custom metadata. Searchable text is refreshed with record changes. Model-generated or source-provided text remains data; records do not replace workflow policy.

SQLite enables foreign keys, WAL, and a busy timeout. Ownership-sensitive creation, dispatch, settlement, recovery, and discard use transaction boundaries; dispatch uses `BEGIN IMMEDIATE` to prevent partial batches. `status_payload` reads one consistent snapshot, and state validation/recommendations operate on that snapshot rather than collecting unrelated reads.

Opening a current WAL database skips migration writes. Task writes acquire the writer lock before checking transitions. MCP recommendations and hooks share task readiness rules. Configuration writers use the POSIX directory lock or Windows mutex in `config_lock.py`.

The schema stores RUNs, common items, plan/task/finding fields, approvals, archives, events, dependencies, execution batches, task executions, timing, embedding jobs, and memories. FTS5 indexes record text and memory cues/notes. Numeric item IDs identify stored records; stable PLAN/TASK IDs are scoped to a RUN. Archives retain workflow evidence for search and later inspection.

## Session and execution ownership

The database belongs to a selected workspace; `find_repo_root` resolves only the supplied/current folder without searching Git parents. For Codex hooks, `session_workspace.py` validates the transcript's first session metadata record to recover the selected workspace before resolving the database, configuration, and installation refresh. Invalid or unavailable metadata falls back to the event `cwd`. Claude hook, CLI, and MCP startup folder selection retain their existing contracts. Explicitly selected subdirectory workspaces keep independent history. See [workspace resolution and storage](../guides/storage.md) for validation and fallback boundaries.

`sessions.py` normalizes a hook `session_id` and provides context-local scope. `clients.py` validates the client boundary, and `WorkflowConnection` retains the owner on each connection. A unique index permits one active RUN per session. Codex retains its native owner and omitted-identity legacy `""` scope. Claude Code requires the exact `claude-code:<native-session-id>` hook owner on every agent MCP call, including reads. The Viewer selects a RUN by source database and RUN ID across all stored owners. Confirmed discard checks that identity and the RUN's recorded owner in the local database.

Execution ownership uses persisted batch/execution records and exact `execution_id` checks. These tokens protect settlement against stale agents after cancellation/recovery. They are not time-based leases: there is no separate lease daemon, heartbeat, or automatic TTL expiry. Root records the dispatch selection, spawns the agents, and alone settles TAPL state. `owned_paths` and completed dependencies define the batch contract, not an operating-system file lock.

Normal completion saves the result, resolves applicable memory review, then archives separately. Confirmed Viewer discard is a separate atomic path: preserve retained work, delete only truly empty RUNs, cancel database executions, and leave external processes running. See [Workflow](../concepts/workflow.md), [SubAgents](../guides/subagents.md), and [Viewer](../guides/viewer.md).

## Policy delivery and hook boundaries

MCP initialization sends a short bootstrap. `tapl_get_next` supplies authoritative policy, delegation guidance, execution settings, fresh `state_summary`, and recommendations on one ordinary entry call. Approved selections appear once in structured settings; saved catalogs and administrative search/Viewer settings remain in full settings interfaces. The single policy revision hashes the delivered policy bundle, so unrelated administrative changes do not force resending it when the delivered source and client identity stay the same. Matching `known_policy_revision` may omit policy only when the caller retains its full content. It never caches state or substitutes for approval. Catalog completeness is an explicit setup/settings operation. Compact item responses preserve unreconstructible content, and compact validation keeps all blocking errors. Exact arguments and retention rules live in [MCP entry contract](../reference/mcp.md#entry-inspection-and-setup).

Hooks handle `SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`, and `Stop`. UserPromptSubmit ensures a session-owned RUN. PreToolUse observes all tool calls, withdraws direct-reply eligibility and checks plans, tasks and approval for durable work. PostToolUse prompts for decision-relevant findings after external research. Stop checks unfinished work, batches, validation, and archive eligibility. `observe` provides guidance; `enforce` can block the relevant boundary. Hooks record events and render only referenced guidance, without caching settings. A Stop event does not require another entry read. A [matched direct reply](../concepts/workflow.md#direct-answers) retires the temporary RUN and replaces the prompt with a content-free event in one writer transaction.

[Codex interruption cleanup](../concepts/workflow.md#interrupt-cleanup) opens only the existing local database on `Interrupt`. A single writer transaction checks the latest main-session turn and empty RUN, then deletes the RUN and records the event. The hook timeout is three seconds.

A hook is a host lifecycle boundary, while MCP is the typed workflow interface. Neither can terminate arbitrary external agents or enforce an OS filesystem sandbox. Host permission controls remain separate.

Hook payloads and responses follow each client's contract. Claude uses event-specific `additionalContext`, write-denial and Stop responses; helper events retain the parent's TAPL owner without starting or stopping a root RUN. The shared workflow checks remain behind both adapters.

## Search and memory boundaries

BM25/full-text search works without optional semantic dependencies. `embeddings.py` supports configured BM25, semantic, and hybrid retrieval; semantic unavailability can return BM25 with a fallback reason. Semantic extras include ONNX Runtime, Tokenizers, NumPy, and sqlite-vec. `searchd` can hold the embedding model behind a Unix socket and is unavailable on Windows; local semantic search remains an option there.

Associative memory stores short verified lessons with concrete cues and links to original records. Automatic recall/capture/review is controlled separately from manual inspection. A memory edit checks `expected_revision`; finish-time memory processing checks the active `expected_run_id`. Original-source verification belongs to the agent. See [Search](../guides/search.md) and [Associative memory](../guides/memory.md).

Explicit reference use is separate from lookup observation and memory reinforcement. `tapl_use_references` validates the active owner and surviving original reads from the exact session, then writes only the local used-state event. Source-qualified keys deduplicate graph records. A session/event index supports historical proof lookup; it can scan retained observations, while current RUN projection reads at most three indexed state rows and remains capped at 200 identities. See [Agent lookup traces](../guides/memory.md#agent-lookup-traces) and the [MCP usage contract](../reference/mcp.md#history-and-memory).

## Viewer boundaries and validation

Browser and VS Code share React components, CSS, and protocol types. Browser HTTP checks the origin, content, and workspace. The VS Code host resolves the installed ctl's bundle through a workspace-scoped MCP client, limits webview resources to its asset folder, and rejects stale workspace or navigation results. The webview uses the native theme and passes Viewer commands over that MCP connection. It uses the VSIX's compatibility bundle if the installed ctl cannot provide a supported bundle. Advertised server capabilities control memory and confirmed discard. Memory screens are read-only.

The shared `src/webview/workbench/` modules own shell, source-qualified navigation, per-RUN preferences, Explore lists, RUN/TASK views and record browsing. `App.tsx` retains host state and confirmed discard; `RecordDetail.tsx`, `MemoryView.tsx` and `SecondaryViews.tsx` compose reading and supporting pages. `ValueTree.tsx` presents nested fields. Browser workspace validation commits identity only after success; the modal leaves the page mounted while cancellation and invalid paths preserve its state. `tapl_get_run` and `tapl_list_records` add read-only adapters in both hosts; the latter filters before pagination and reports source errors. Browser internal run/records routes are not new public CLI commands.

Map animation uses document visibility and `IntersectionObserver` viewport intersection; window focus does not gate rendering or following. Browser revision polling also follows document visibility. VS Code snapshot loading uses `WebviewPanel.visible`, with one coalesced catch-up when a hidden panel returns. These host-reported signals do not measure exact physical screen exposure. The [Page Visibility API](https://developer.mozilla.org/en-US/docs/Web/API/Page_Visibility_API#concepts_and_usage) distinguishes visibility from focus; the [VS Code API](https://code.visualstudio.com/api/references/vscode-api#WebviewPanel) distinguishes panel visibility from active focus. `WindowState.active` reports recent input activity, not visibility. Follow-target selection and interaction rules are documented in [Viewer navigation](../guides/viewer.md#navigate-the-viewer).

Changes across these boundaries should preserve session isolation, transactional state, typed schemas, exact execution settlement, and shared UI behavior. `test_session_mcp.py`, `test_application.py`, `test_context_optimization.py`, `test_search.py`, memory/discard tests, and extension host tests cover those contracts. [Contributing](contributing.md) gives commands; [Releases](releases.md) explains packaging boundaries.
