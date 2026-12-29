# MCP tool reference

[Documentation](../README.md) · [한국어](mcp.ko.md)

`tapl-mcp` exposes the workflow application over MCP stdio. This page covers the **37 agent tools** and the separate [Viewer stdio tools](#viewer-stdio) registered by [`mcp_server.py`](../../tapl/taplctl/mcp_server.py). The connected server's JSON schema is the authority for exact validation. Management commands belong to [the CLI](cli.md).

Claude Code requires the exact `claude-code:<native-session-id>` hook owner on every call, even reads. Missing, raw, or foreign-client IDs are rejected. The legacy omission behavior below applies only to Codex. Approval source `request_user_input` is the TAPL provenance value for an answer confirmed through a host question tool. Host-specific policy and model setup are described in the [Claude guide](../getting-started/claude-code.md).

## Shared daemon

Each Agent stdio connection starts a lightweight `tapl-mcp` proxy. Initialization, pings and tool discovery use packaged metadata. The first tool call connects to the local daemon, starting it on demand. A second workspace under the same OS user and installation can reuse it. Different versions, Python environments or overrides for `TAPL_MODEL_CACHE` and `TAPL_SEARCHD_SOCKET` can select separate daemons.

The connection fixes the starting folder, host and Agent or Viewer role. Each call uses the selected workspace's database and its own session rules. Closing one connection leaves other workspaces running. The daemon drops an unused workspace binding after 10 minutes if it is still running. It can exit 60 seconds after the last connection closes, once pending Viewer connections, the [automatic browser Viewer](../guides/viewer.md) and background indexing have finished. Hook commands run per event.

On Windows, TAPL identifies the account running `tapl-mcp` by its security identifier (SID). Accounts that share a home directory use separate daemons, even with the same installation. Agent and Viewer connections under the same account can still share one daemon across workspaces.

After a reboot or forced shutdown, reconnect normally. On Windows, macOS and Linux, the proxy checks whether a daemon holds the runtime lock. If the lock is free, one launcher starts a daemon and waits for fresh connection details, even if the old file is corrupt. Lock acquisition, startup and the connection handshake share an eight-second budget. This limit does not apply to tool execution.

If Windows cannot report the account SID, TAPL skips daemon discovery. If access is denied while preparing the private daemon directory, reading `endpoint.json` or opening `start.lock` or `server.lock`, TAPL retries that file operation for up to about one second. On the first connection, a failed SID lookup or continued file access denial switches the proxy to standalone stdio in the same process. It restores an acknowledged Agent handshake internally, preserves the Viewer role and processes the unsent request once. A new proxy tries the shared daemon again.

This recovery leaves permissions unchanged and does not apply to lock contention, failed daemon authentication or failures after connection. See [Windows permission checks](../guides/troubleshooting.md#windows-start-lock) for diagnosis and manual fallback.

After a disconnect, check the current RUN before repeating a write. The proxy reconnects on a subsequent call and never resends a tool invocation. See [troubleshooting](../guides/troubleshooting.md) for standalone mode.

## Common contract

On an agent connection, pass the current host hook **`session_id` on every call**, including reads. Most schemas make it optional for compatibility. Codex alone permits omission and selects the isolated legacy namespace (`""`) in that case. Claude Code requires its exact namespaced owner. Identity is at most 256 characters without surrounding whitespace or control characters. `tapl_discard_run` requires an explicit owner, including `""` for a legacy RUN.

Tool responses are structured objects. When the host provides code mode, discover the needed TAPL tools together by exact name without printing the full tool catalog. Emit `structuredContent` once, falling back to parsed text when necessary. Write receipts include current recommendations and compact validation. Recommendations for host questions provide a `reason` and omit `tool`, so the agent can select from the current session's tool descriptions and schemas. All blocking errors are retained. Omitted warnings are counted in `omitted_issue_count`.

Runtime status, entry, context, validation and applicable write receipts expose `authoring_policy={configured,effective,workflow_mode}` for the selected session. `config.workflow.authoring_detail` keeps the configured value, including the default `auto`. Automatic detail maps Fast → `minimal`, Standard → `normal`, Strict → `precise`, falling back to `normal` with `workflow_mode=null` when no RUN is active. Explicit levels remain fixed. See [Authoring detail](../guides/authoring-detail.md).

PLAN IDs match `PLAN-001` or legacy `SPEC-001` with at least three digits; TASK IDs match `TASK-001` with at least three digits. A task's `spec_id` identifies its topic's existing plan. Send structured plan/task fields; the application merges them and renders Markdown. Omitted plan fields are preserved.

`custom_fields` is a JSON object for durable searchable metadata. Preserve key names and value types. Existing keys merge; a top-level `null` value deletes that key. With effective `precise` authoring (explicit or `auto` in Strict mode), every executable task uses the canonical objects below. `normal` and `minimal` allow ordinary root work to omit advisory filler, while retaining selection metadata for model choices or profile overrides and durable facts absent from standard fields:

```json
{
  "Task Profile": {"name": "none", "match_reason": "No advisory profile applies."},
  "Task Characteristics": {
    "independence": "One owned documentation file.",
    "context": "Current CLI help.",
    "risk": "Low; reversible text change.",
    "coordination_cost": "Small.",
    "parallel_value": "No useful concurrent edit."
  },
  "Execution Decision": {
    "executor": "main",
    "delegation_reason": "A bounded edit stays on the main agent.",
    "override": false
  }
}
```

When choosing a model, add `model`, `reasoning_effort`, and `model_reason` to `Execution Decision`. Dispatch records the legacy `SubAgent Model` before returning the manifest. Readable metadata is part of the record; avoid compressed prose. See [Records](../concepts/records.md) and [SubAgents](../guides/subagents.md).

## Entry, inspection, and setup

`session_id` is common and omitted from the tables except where schema-required; it remains mandatory on every Claude Code call.

| Tool | Required arguments | Optional arguments and behavior |
| --- | --- | --- |
| `tapl_get_next` | None | `known_policy_revision`; `available_models`, `catalog_complete=false` for explicit setup/settings checks. Returns policy, execution settings, state summary, and next actions. |
| `tapl_get_status` | None | Optional `source_db` (exact source filename; omission selects local). `full=false`, `include_events=false`, `events_limit=12` (0–100). Details for inspection/resume/recovery; `full=true` includes typed fields and original content. |
| `tapl_validate_state` | None | Validates plan detail, task contracts, dependencies, execution order, and approval. |
| `tapl_get_context` | None | `event="Manual"` selects lifecycle guidance. |
| `tapl_configure_subagents` | `user_confirmed`, `enabled`, `strategy`, `models`, `available_models` | `preference=""`, `profiles`. Saves confirmed settings to the effective config path; the agent supplies an [English preference summary](../guides/subagents.md#first-use-setup). `strategy`: `conservative`, `balanced`, `aggressive`. |

MCP initialization delivers a short entry gate. Before non-trivial or uncertain work, call `tapl_get_next` **once** and retain its complete `workflow_policy`, `subagent_guidance`, and `config`. SessionStart bootstrap and hook entry share that call. Ordinary entry omits model catalog arguments. `state_summary` includes RUN identity/classification, record presence, task/queue/batch counts, and execution approval. Use `tapl_get_status` only for missing details or an inspection recommendation.

Agent status, history, settings reads and settings saves below default to `compact=true`. Viewer defaults stay detailed. `tapl_get_status` retains the schema version. Both status and `tapl_get_run` report references by stage in `reference_counts` and omit a duplicate single-RUN inventory, duplicate criteria and exactly reproducible generated bodies. Use `tapl_get_status(full=true, compact=false)` for settings, model diagnostics, individual references and rendered bodies. Set `compact=false` on `tapl_validate_state`, `tapl_get_context` or `tapl_search_history` to include configuration. Omitted task status counts in write receipts are zero.

`config` contains the settings needed for current execution: source path/existence, applicable client identity, `workflow.authoring_detail`, `behavior.profiles`, `recall.enabled`, and the active SubAgent setup/enable state. Completed, enabled delegation also includes the approved preference, strategy, model/effort allowlist, profiles and applicable Claude selection semantics. Disabled or pending delegation returns only the flags, identity and guidance needed for that state. The saved `available_models` catalog, search settings and Viewer settings are omitted. Actual selections and preferences appear once in structured settings; policy and guidance supply the common rules and procedures. There is no config-detail option. Use [user settings](#user-settings), `taplctl config get`, or `taplctl doctor` for full administrative settings.

In `config.behavior`, `profiles` lists effective IDs, `delivery` is `adaptive` or `full`, `expanded` lists modules sent in full, `versions` maps selected IDs to their versions, and `revision` identifies the behavior text shared with the hook. Optional `custom` reports `personal` as `active` or `invalid` and `repository` as `approved`, `unapproved` or `invalid`. Custom instruction text appears only in `workflow_policy`. If the work type or active situation within a RUN changes built-in variants, the write receipt includes `behavior_update`. Only with the complete policy retained and a matching `config.behavior.revision` and `previous_revision`, replace the listed `modules` and update `expanded` and `revision`. Read all replacements before retiring the old `policy_revision`. If context is incomplete, revisions differ or `policy_refresh_required` is true, reload without `known_policy_revision`. See [configuration and trust](../guides/configuration.md#personal-and-workspace-instructions).

A `policy_revision` covers the exact delivered policy, guidance, execution settings and `authoring_policy`. Changes to that bundle, including RUN mode, invalidate its revision; unrelated search, Viewer or saved-catalog-only changes do not while the delivered source path/existence and client identity stay the same. Send `known_policy_revision` only while the complete bundle for that revision remains in current context. A new revision returned in a write receipt alone does not mean its full policy was loaded. A matching revision omits unchanged policy fields but still returns fresh state/recommendations and requested catalog comparisons. A complete comparison that finds model changes resends the current bundle with the delta so preference review is self-contained. Unknown revisions or changed content return the full execution-policy bundle. A recorded Codex `PostCompact` event invalidates the previous revision for that session. Omit the revision in a new session, after compaction, or whenever retention is uncertain. It is neither a state cache nor approval evidence.

For a user-requested settings comparison, supply the **complete live delegation-tool catalog**, including fixed-role models, and `catalog_complete=true`. A verified empty catalog can establish removal. Default `false` treats any supplied catalog as incomplete (`comparison_status="incomplete"`), infers no changes, and does not request reconfiguration. Never fill missing live entries from saved settings. Setup confirmation must be a real user answer or exact requested change; timeout is not confirmation. Models must be exposed by the current delegation tool, not inferred from a provider API catalog. Claude Code also supports a confirmed `models={inherit: []}` selection, which is excluded from `available_models`; an alias with `[]` leaves effort unspecified. See [Claude model selection](../getting-started/claude-code.md#models-and-agent-execution). Empty `models` is allowed only when disabled; `profiles=[]` disables advisory profiles.

`model_changes` has `baseline_recorded`, `comparison_status`, `changed` and `changes`. Each entry in `changes` is `{model, before, after}` with actual effort arrays; `null` means the model is absent on that side, while `[]` retains Claude's unspecified-effort meaning. Incomplete input produces no inferred changes. A complete legacy catalog without a saved baseline reports `"no_baseline"` without treating the current catalog as additions. See [SubAgent setup](../guides/subagents.md#first-use-setup) for update/keep confirmation.

A successful `tapl_configure_subagents` receipt returns the full confirmed `subagents` configuration, including its saved catalog, plus immediately applicable current guidance. It does not require another entry read solely to use the confirmed settings.

When Codex setup is complete and delegation is enabled, `subagent_guidance` in the save receipt and `tapl_get_next` directs Codex to load the [delegation skill](../guides/subagents.md#first-use-setup). Codex reads the skill body.

When the previous bundle is fully retained, pass `known_policy_revision` to `tapl_summarize_run`. The server reconstructs it for the same session and compaction epoch using current settings. Check `policy_update.previous_revision`. Apply `rules` in reverse order to the previous newline-separated policy, replacing zero-based `[start, stop)` with `lines`. Adopt `authoring_policy` and apply every accompanying `behavior_update` before using the new `policy_revision`. Reload in full if anything is missing.

If verification fails or a split or successor requires a reload, follow `policy_refresh_required=true` and the priority `tapl_get_next` recommendation. After archive or discard without a successor, defer entry until new work. After any change, supplement the current PLAN and unfinished TASK evidence for the new rigor. Completed/archived records are not automatically rewritten. Required evidence and Strict typed-field warnings are described in [Authoring detail](../guides/authoring-detail.md#selection-example-and-verification).

State validation uses one transactionally consistent snapshot. Reuse successful write recommendations directly: writes, read-only status checks, and Stop hooks do not require another entry call. Refresh after failure/truncation, policy/context loss, or possible workflow changes by another actor.

## User settings

`tapl_get_settings` reads the path, effective values, stored overrides and revision without initializing or mutating the workflow database. Set `compact=false` on read or save for the editable field schema and defaults.

With `supports_inherit=true`, include `"$inherit": ["viewer.language"]` in `values` to remove individual overrides. Do not set the same key in that save. For a pending `tapl_get_next.settings_upgrade`, ask once and wait for an explicit [profile choice](../guides/configuration.md#behavior-instruction-profiles). Send `values={"$upgrade":"follow"}`, `add` or `keep` alone with the supplied revision, then reload `tapl_get_next` without `known_policy_revision`.

`tapl_save_settings` requires `values` (an object keyed by canonical editable field names) and `expected_revision` from that document. Use it only for changes the user explicitly requested. Model maps and profiles are structured values and validate together before one atomic write. Optional `reset_all=true` requires `values={}` and an explicitly confirmed reset; it removes all supported Codex/Claude overrides while retaining unrelated content and catalogs. Stale revisions fail without overwriting changes. Do not automatically retry a save after a lost acknowledgement; reload first. There is no arbitrary file-path argument. Both tools retain the common client/session identity rules and operate independently of selected RUN/source ownership. See [Viewer settings](../guides/configuration.md#viewer-settings).

A save or reset that changes settings can trigger background writes to the current workspace's semantic index. The optional `reindex` field reports `status="scheduled"` when the background check is scheduled or `status="failed"` with an `error` if scheduling fails. Check the index itself with `taplctl reindex --dry-run --json`. See [Search indexing](../guides/search.md#semantic-dependencies-and-index).

## History and memory

Search, lists, and recall read multiple databases in the working folder. Preserve each result's `source_db` in detail reads and `memory_uses`. Foreign updates, deletion, and RUN discard are rejected; foreign memory uses return a read-only skip. A memory use must name its source when the same ID exists in another database. Per-source failures appear in `source_errors`. See [Local identity and shared history](../guides/storage.md).

| Tool | Required arguments | Optional arguments and behavior |
| --- | --- | --- |
| `tapl_get_run` | `run_id` (1–256 characters) | Optional `source_db`. Reads the exact active/archived RUN, items, task counts and execution metadata; does not follow its owner's newer RUN. Includes `readonly` and source provenance. |
| `tapl_list_records` | None | `query=""` (0–500 characters), `scope="all"` or `"run"`, optional `run_id`, `source_db`, `offset=0` (0–1,000,000), `limit=50` (1–50). Run scope requires an exact RUN ID; all scope federates sources. Returns literal title/body/stable-ID matches, full filtered totals, per-RUN counts and source errors. With `compact=true` (default for agents), `runs` covers only the page or selected RUN. Request summaries are capped at 160 characters. The response omits `result_summary` and the separate `active_runs` inventory. |
| `tapl_search_history` | `query` (1–500 characters) | `limit` (1–50; configuration default when omitted). Searches active/archived originals. |
| `tapl_get_item` | `item_id` (positive integer) | Optional `source_db` (exact source filename; omission selects local). `compact=true`. Reads a plan/task/finding. Compact mode omits generated body only when exactly reconstructible from canonical fields; custom/raw bodies and findings remain intact. |
| `tapl_list_archives` | None | `offset=0`, `limit=10` (1–100). Returns 160-character previews and `has_more`. With `compact=false`, returns full rows and all remaining archives if `limit` is omitted. |
| `tapl_get_archive` | `archive_id` | Optional `source_db` (exact source filename; omission selects local). Numeric ID as a string or stable slug; returns items and `event_count`. Use `include_events=true` or `compact=false` for events. |
| `tapl_recall` | None | `query=""` (at most 500 characters), `limit=3` (1–50), `offset=0` (nonnegative). Empty query lists memories. No capture/reinforcement. |
| `tapl_list_memory_cues` | None | `query=""` (at most 200 characters), `limit=20` (1–50), `offset=0` (nonnegative), optional exact `source_db`. Read-only labels and usage counts; defaults to the local writing DB. Reuse matching labels before capture/cue edits. |
| `tapl_merge_memory_cues` | `target_cue` (existing label, 1–80 characters), `cues` (1–20 existing labels to absorb, each 1–80 characters) | Optional exact `source_db` (omission selects local). Merges catalog definitions/links only in the local writing DB and retains old labels as aliases. Alias inputs resolve to representatives; foreign sources are rejected. Preserves memory content/indexes; repeated calls are idempotent. |
| `tapl_get_memory` | `memory_id` | Optional `source_db` (exact source filename; omission selects local). Returns memory and original source; missing/deleted memory returns null. |
| `tapl_use_references` | `expected_run_id`, `references`, `session_id` | Records actual use during this RUN from originals already opened in this exact conversation. Batch 1–50; each entry has source-qualified identity and trimmed `usage` (1–500 characters). Atomic, idempotent, and independent of memory reinforcement. |
| `tapl_update_memory` | `memory_id`, `expected_revision` (positive integer) | Optional `source_db` (exact source filename; omission selects local). `note` (1–240 characters), `cue` (3–5 entries), `state` (`active` or `superseded`). Explicit user request only. |
| `tapl_delete_memory` | `memory_id`, `expected_revision` (positive integer) | Optional `source_db` (exact source filename; omission selects local). Explicit user request only; tombstones the memory so recall/reinforcement cannot use it. |

Catalog lookup also searches aliases but returns only representative labels and
`usage_count`, without an aliases array. Counts include each nondeleted memory
once per representative. After establishing equivalence from inspected labels,
the agent may use `tapl_merge_memory_cues` during capture/cue selection without
per-merge user confirmation. TAPL does not merge by fuzzy similarity. The response
has `target_cue`, `merged_cues`, `affected_memories`, and
`status="merged"|"unchanged"`. Later capture/cue edits resolve aliases to
representatives and reject duplicates or fewer than three unique cues. See
[Reuse cue labels when storing](../guides/memory.md#reuse-cue-labels-when-storing)
for merge scope and an example.

Automatic recall from `tapl_summarize_run` has one final 3,600 UTF-8 byte cap
for its full `recall` object, including status, diagnostics, and source errors.
Compact hints keep the full note and exact source pointers; fewer than three may
fit or qualify. This does not change manual recall/detail fields, pagination, or
Viewer responses. Query boundaries, candidate limits, and diagnostics are described
in [Recall criteria and limits](../guides/memory.md#recall-criteria-and-limits).

Successful agent lookups may record compact pointers in the existing owned RUN for its mindmap. This does not capture/reinforce memory or write foreign history; Viewer reads are not tracked. See [Agent lookup traces](../guides/memory.md#agent-lookup-traces).

For `tapl_use_references`, `session_id` is explicitly required; blank or omitted legacy identity is unsupported. Every entry requires `kind`, exact `source_db` filename and `usage`, plus exactly one target shape: `kind="memory", target_type="memory", memory_id`; `kind="history", target_type="item", item_id` (positive integer); or `kind="history", target_type="run", run_id`. String IDs and source names are 1–256 characters. Unknown fields are rejected. Titles and source pointers come from recorded returned memory notes/details and opened originals, not caller-supplied metadata. A complete recall note qualifies without another memory-detail fetch; its exact original still needs an opened-read record.

Replace the example IDs and `source_db` with the exact values returned by earlier original reads in the same hook session:

```json
{
  "expected_run_id": "current-run-id",
  "session_id": "current-hook-session-id",
  "references": [
    {
      "kind": "history",
      "source_db": "tapl-source.db",
      "target_type": "item",
      "item_id": 123,
      "usage": "Used the verified rollback constraint to choose this implementation."
    },
    {
      "kind": "memory",
      "source_db": "tapl-source.db",
      "target_type": "memory",
      "memory_id": "memory-id",
      "usage": "Applied the checked indexing lesson."
    }
  ]
}
```

The entire batch is validated before writing. Responses contain compact `outcomes` with input `index` and `status="recorded"|"unchanged"`, plus `counts`; repeated identities preserve the first usage reason. A memory's matching original is included without duplicating an existing card or edge. The 200-used-identity limit includes these originals. Diagnostics include `invalid_reference`, `session_required`, `stale_run`, `invalid_proof` and `reference_limit`; schema errors can be rejected before application handling. Missing or discarded proof requires fetching the missing note or original, not an invented usage claim. Unrelated old lookups are never imported.

Check original evidence from `tapl_get_item` or `tapl_get_archive` before using a recalled hint. Revision conflicts require fresh review before retrying memory edits. `recall.enabled=false` disables automatic recall/capture/review/reinforcement; manual inspection remains available. See [Associative memory](../guides/memory.md) for ranking and maintenance.

## RUNs, plans, findings, and approval

When the browser Viewer is ready, a successful `tapl_summarize_run` includes `viewer_url` for the classification notice. Use that URL unchanged for the [local Viewer link](../guides/viewer.md#open-a-workspace). A RUN can be recorded successfully even if the Viewer is unavailable.

| Tool | Required arguments | Optional arguments and behavior |
| --- | --- | --- |
| `tapl_summarize_run` | `summary` (1–2000 characters), `work_type`, `workflow_mode` | `known_policy_revision` (only with full retention), `recall_query` (at most 500 characters; prefer 3–8 core terms). Omission or empty uses the first eight summary tokens. At most three relevant automatic hints once per RUN. |
| `tapl_split_run` | `requests` (2–20 objects) | Each object has `key`, `summary`, `work_type`, `workflow_mode`, optional `depends_on=[]` referencing earlier keys. For explicitly separate RUN lifecycles before planning. |
| `tapl_apply_plan` | None in schema | `requirements`, `change`, `inherit_from`, `plan_id="PLAN-001"`, `title`, `summary`, `objective`, `requirements_trace`, `selected_approach`, `affected_files`, `execution_order`, `risks`, `validation`, `approval_needs`, `notes`, `custom_fields`, `status`. Workflow validation still requires an adequate plan. |
| `tapl_add_finding` | `title` | `source=""`, `finding=""`, `impact=""`, `related_ids=""`. Record decision-relevant evidence and source. |
| `tapl_approve_execution` | `prompt` | `source="explicit_user"` or `"request_user_input"`. For `request_user_input`, pass the `approval_scope` captured before asking. |
| `tapl_reject_execution` | `prompt` | Same `source` values; preserves the explicit rejection. |
| `tapl_finish_run` | `result`, `expected_run_id` | `memory_candidates`, `memory_uses`, `memory_review`; see completion below. |
| `tapl_finish_archive` | `expected_run_id`, `slug` (1–120 characters) | `summary=""` (at most 2000 characters). After task/batch settlement and completion review. |
| `tapl_discard_run` | `run_id`, `confirmed`, `confirmation_run_id`, `session_id` | Optional `source_db` (exact source filename; omission selects local). All required; see confirmed discard below. |

`work_type`: `answer`, `investigation`, `analysis`, `planning`, `implementation`, `mixed`. `workflow_mode`: `fast`, `standard`, `strict`. TAPL derives `record_mode`; only Fast non-durable answer/investigation/analysis/planning can be lightweight. Durable or Standard/Strict work uses plans/tasks. Different topics normally receive distinct PLANs in one RUN, not separate RUNs.

`tapl_split_run` keys are 1–100 characters, start with an alphanumeric character, and then allow letters, digits, `.`, `_`, or `-`. Forward dependencies are not accepted. Keep all requirements for one outcome in the same topic plan.

When the user’s instruction and scope are clear from the conversation, finalize the plans and call `tapl_approve_execution` with `source="explicit_user"` and the authorized scope in `prompt`. For example, “deploy it” after discussing one deployment is sufficient. The agent records it and proceeds without asking again.

When execution is still undecided, use `state_summary.execution_confirmation` from `tapl_get_next` or a write receipt. In `finalize_plan`, finalize the intended plans. In `awaiting_user`, capture `scope` before asking. Disable automatic answers. After an affirmative host-tool answer, call `tapl_approve_execution` with the scope summary in `prompt`, `source="request_user_input"` and the captured `approval_scope`. TAPL checks the scope against the current session, RUN, and plans. A plan change or rejection requires authorization for the current scope. Delivery acknowledgment, cancellation, timeout, and silence leave execution on hold.

## Tasks and parallel batches

| Tool | Required arguments | Optional arguments and behavior |
| --- | --- | --- |
| `tapl_create_task` | `task_id`, `title`, `spec_id`, `goal`, `action`, `verification` | `requirement_ids`, `requirement_role`, `execution_mode="sequential"`, `executor_kind="main"`, `parallel_group`, `owned_paths`, `depends_on`, `custom_fields`. Creates Pending work. |
| `tapl_start_task` | `task_id` | `custom_fields`. Starts dependency-ready sequential work. |
| `tapl_dispatch_tasks` | `task_ids` (at least two), `execution_metadata` for new batches | `batch_id`, `failure_policy="continue"`. Atomic parallel dispatch; returns execution manifest. |
| `tapl_complete_task` | `task_id`, `verification`, `result` | `checks`, `execution_id`, `custom_fields`. Complete after implementation and verification. |
| `tapl_block_task` | `task_id`, `blocker`, `next_action` | `checks`, `execution_id`, `verification`, `custom_fields`. Preserves concrete blocker and next action. |
| `tapl_skip_task` | `task_id`, `result` | `execution_id`, `custom_fields`. Records intentional omission reason. |
| `tapl_cancel_batch` | `batch_id`, `reason` | `block_tasks=true`; false returns tasks to Pending. Cancels active executions. |
| `tapl_recover_batch` | `batch_id`, `reason` | Returns interrupted active tasks to Pending for safe retry. |

Task content, search index, timing and dependencies commit together. Missing or cyclic dependencies roll back the entire change. Use `tapl_create_task` to revise only Pending or Blocked tasks. Finish earlier work before starting a sequential task. Once a blocker clears, resume with `tapl_start_task`. Completion requires an In Progress task started under the current approval and nonblank verification and result.

Parallel tasks require `execution_mode="parallel"`, `executor_kind="subagent"`, the same plan and nonempty `parallel_group`, completed dependencies, exclusive non-overlapping `owned_paths`, and execution approval. Root dispatches atomically, checks each stored `SubAgent Model`, then spawns actual agents. `execution_metadata` maps task IDs to runtime selection objects, including an allowed `model`/`reasoning_effort` pair for each task and the selection rationale. For Claude Code, record `reasoning_effort=""` when unspecified and `model="inherit"` for confirmed host-controlled selection; omit the corresponding native Agent parameters. Root alone writes TAPL state and settles each task with its exact manifest **`execution_id`**. On interruption/spawn failure, recover or cancel the batch before retrying. A stable `batch_id` supports idempotent retry for the same RUN/task set; it is not a way to reuse a different batch.

After a successful start or dispatch, the agent emits one localized TASK notice when execution begins and another when verification begins. A retry of the same start or dispatch does not repeat the notice.

### Requirement coverage and follow-up requests

All new fields are optional for existing clients. Supply up to 200 entries per list.

- `tapl_apply_plan` accepts `requirements` with unique PLAN-local `id` (for example `REQ-1`), `text`, `required=true`, `verification_only=false` and `method=""`. A nonempty method must match the actual check exactly. TAPL renders `requirements_trace` from these entries. Plain traces still work. Unique lines such as `REQ-1: Open the panel` can be tracked. Free prose has no inferred pass status.
- A list without `change` is a snapshot. Missing IDs stay in scope with an `omitted` warning. For steering, send the delta with `change={run_id,id,kind,summary,exclude?}`. Use one unique change ID per instruction, even in one turn. An identical retry has no effect. Use `add` for extra criteria, `revise` for corrections, `replace` or `cancel` with explicit `exclude` IDs and a reason in `summary`. Use `inquiry` for questions and `confirm` when the reviewed instruction leaves scope unchanged. Send only the change and routing fields for either. Neither grants execution approval. `inherit_from={source_db,run_id,item_id}` imports definitions from an archived PLAN into a new PLAN. Compare against the original before continuing. Approvals and evidence stay with the original RUN.
- `tapl_create_task` binds `requirement_ids` to current versions in `spec_id`. Choose `requirement_role` from `implement`, `verify` or `both` (default). `planned_verification` retains the initial `verification`. On completion or blocking, `checks` records one entry per ID with `id`, `status`, `evidence` and optional `method` and `environment`. Use `implemented`, `partial`, `passed`, `failed` or `not_run`. TAPL also considers individual checks on a Blocked task if it was running under current approval immediately before the block. An unstarted task, expired approval or older Blocked record without that evidence cannot establish a pass. The check’s `eligible` flag indicates whether it can enter evaluation. ID, version, role and method still apply. Verification-only tasks cannot establish implementation. A `verification_only` criterion just needs a passing check. New implementation or a new criterion version requires fresh verification.
- `state_summary.coverage` previews up to four remaining criteria and four warnings. For a newer prompt, `review_input` adds an advisory warning and `guidance` even before task creation. A metadata edit or replay of an old change does not clear it. Record the scope change or explicit review. The compact summary can suggest up to four `pending_verification_tasks`. Extend a matching Pending task with `tapl_create_task`, retaining all applicable IDs. Inspect `tapl_get_status(full=true)` or `tapl_get_item` for details. `tapl_finish_run` and `tapl_finish_archive` return coverage for the original RUN when available. Gaps are advisory in every mode. Archived details remain available through `tapl_get_archive`.

## Sequential lifecycle example

The following is an ordered MCP call outline with `precise` explicitly selected using `taplctl config set workflow.authoring_detail precise`, not a shell command or a script to run blindly. `call(name, arguments)` means your host's MCP invocation. Replace `sid` with the actual hook identity. Load policy, inspect relevant history, and confirm material design choices before finalizing the plan. Record approval only if execution was actually authorized. Use concrete evidence for completion fields.

```javascript
const sid = "<hook session_id>";
const call = (name, args) => host.callTool(name, { ...args, session_id: sid });
await call("tapl_get_next", {});
const run = await call("tapl_summarize_run", {
  summary: "Correct an outdated CLI example and verify the documentation.",
  work_type: "implementation", workflow_mode: "standard"
});
// Refresh the complete policy when the classification receipt requests it.
if (run.policy_refresh_required) await call("tapl_get_next", {});
await call("tapl_search_history", { query: "CLI documentation example" });
// After the user confirms the plan:
await call("tapl_apply_plan", {
  plan_id: "PLAN-001", title: "Correct CLI documentation", status: "Finalized",
  summary: "Align the example with current command help.",
  objective: "Readers can run the documented command.",
  requirements: [{ id: "REQ-001", text: "Current command and matching translations.", method: "cli-help" }],
  selected_approach: "Edit the topic's English and Korean examples.",
  affected_files: "docs/reference/cli.md; docs/reference/cli.ko.md",
  execution_order: "TASK-001 edit; TASK-002 verify.",
  risks: "A copied example could become stale.",
  validation: "Compare command help, translations, links and git diff --check.",
  approval_needs: "Explicit user authorization before repository edits."
});
// Explicit precise authoring: include the canonical custom_fields on each executable task.
await call("tapl_create_task", {
  task_id: "TASK-001", title: "Update the examples", spec_id: "PLAN-001",
  requirement_ids: ["REQ-001"], requirement_role: "implement",
  goal: "Use current CLI arguments.", action: "Edit both language examples.",
  verification: "Compare both examples with command help.", custom_fields: metadata
});
await call("tapl_create_task", {
  task_id: "TASK-002", title: "Verify documentation", spec_id: "PLAN-001",
  requirement_ids: ["REQ-001"], requirement_role: "verify",
  goal: "Confirm consistent public guidance.", action: "Check links and language parity.",
  verification: "Run link checks and git diff --check.",
  depends_on: ["TASK-001"], custom_fields: metadata
});
// Only after a real execution instruction or confirmation:
await call("tapl_approve_execution", {
  source: "explicit_user", prompt: "Update and verify the CLI examples."
});
await call("tapl_start_task", { task_id: "TASK-001" });
// Perform the authorized edits and verify them before completing:
await call("tapl_complete_task", {
  task_id: "TASK-001", verification: "Both examples match current CLI help.",
  checks: [{ id: "REQ-001", status: "implemented", evidence: "Edited both examples" }],
  result: "Updated the English and Korean command examples."
});
await call("tapl_start_task", { task_id: "TASK-002" });
// Perform the declared checks before completing:
await call("tapl_complete_task", {
  task_id: "TASK-002", verification: "Links and language parity checked; diff check passed.",
  checks: [{ id: "REQ-001", status: "passed", evidence: "Compared both examples with CLI help", method: "cli-help" }],
  result: "Documentation validation passed."
});
await call("tapl_finish_run", {
  result: "Examples updated and verified.", expected_run_id: run.active_run.id,
  memory_review: { decision: "skip", reason: "No recurring lesson beyond the source documentation." }
});
// Inspect the returned memory review; resolve outstanding failures first.
await call("tapl_finish_archive", {
  expected_run_id: run.active_run.id,
  slug: "2026-10-30-cli-example", summary: "CLI examples aligned and verified."
});
```

`metadata` denotes the canonical object above; `host` denotes your MCP client adapter, which returns the parsed structured tool result. These names are explanatory, not exported TAPL APIs. After writes, use receipt recommendations without routine status/entry polling. Use `tapl_validate_state` when validation details are needed. Planning-only work remains active until the user explicitly chooses to finish/archive.

## Completion and memory arguments

`tapl_finish_run` saves the verified result before a separate archive call. All actionable tasks and active batches must be settled. Both calls require the original RUN's `expected_run_id` regardless of memory settings. Update existing clients to send this field on both requests and reconnect to refresh the MCP schema. Keep the same ID on retries. A previously archived RUN or one belonging to another session returns `stale_run`. Inspect the original ID with `tapl_get_run`. The receipt identifies the archived RUN as `archive.run_id` and any successor as `next_active_run.id`.

- `memory_candidates`: at most two objects. Each has `slot` (1 or 2), `cue` (3–5 distinct entries), `note` (1–240 characters), `source_run_id`, optional positive `source_item_id`, and optional `replaces_memory_id`. Capture only verified lessons with recurring cues that reduce future exploration. Candidates imply capture.
- `memory_uses`: at most 50 objects with `memory_id`, optional `source_db`, positive `revision`, Boolean `source_checked`, and `usage` (1–500 characters). Include only actual use after original-source verification.
- `memory_review`: `{ "decision": "capture" | "skip", "reason": "..." }`; skip requires a reason of 1–240 characters. Omitting both candidates and review leaves `review_required` when review applies.

Capture failures preserve the work result. Inspect the receipt, retry failed slots once with corrected input, then explicitly skip unresolved failures with a reason before archiving. See [Associative memory](../guides/memory.md).

<a id="confirmed-discard"></a>

## Confirmed discard

`tapl_discard_run` requires literal `confirmed=true` and `confirmation_run_id` exactly matching the full selected `run_id`, including case and whitespace. The owner session is mandatory. It processes the selected RUN and all queued RUNs with the same owner and split group, regardless of dependency links. Each RUN is deleted if truly empty or force-archived if it has retained work. Active database executions and batches are cancelled, and no other RUN starts. External agent processes continue running. See [Discard a RUN](../guides/viewer.md#discard-a-run) for the Viewer operation.

## Viewer stdio

The [VS Code extension](../guides/vscode.md) starts `tapl-mcp` with `TAPL_MCP_MODE=viewer` and checks `tools/list` for support. It connects directly to a compatible daemon and keeps stdio for older installations. The Viewer profile exposes history and memory reads, workspace settings, and these Viewer-specific tools. Its reads do not require a hook session ID. Agent calls use the [common contract](#common-contract).

| Tool | Required arguments | Options and behavior |
| --- | --- | --- |
| `tapl_viewer_get_bundle` | None | Returns `protocol`, `ctl_version`, and the absolute local `asset_root` of the installed Viewer. The extension checks the advertised protocol and asset files before loading them. |
| `tapl_viewer_dispatch` | `protocol`, `message` | Accepts protocol `1` and a Viewer command object. The MCP connection fixes the workspace. Browser-only folder commands are disabled. Settings and RUN discard retain their confirmation requirements. |
| `tapl_viewer_get_status` | None | Optional `run_id` and `source_db`. Omit `run_id` for the workspace overview. The Viewer passes the exact RUN ID and source filename when selecting a RUN. Set `full=true` to include record bodies (default `false`). Recent-event options are `include_events` (default `false`) and `events_limit` (default 12, range 0–100). |
| `tapl_viewer_discard_run` | `source_db`, `run_id`, `target_session_id`, `confirmed`, `confirmation_run_id` | Requires the exact local source filename, active RUN ID and stored owner. A legacy owner can be `""`. Pass literal `confirmed=true` and the exact full RUN ID in `confirmation_run_id`. |

## Availability and verification

Tool availability follows the connection profile. Optional semantic dependencies affect search execution, not tool registration. `searchd` is Unix-only. Disabled automatic recall does not remove manual memory inspection. Memory mutation still requires an explicit user request and current revision. See [VS Code capabilities](../guides/vscode.md#shared-viewer-and-capabilities) for older server compatibility.

Schema/session/lifecycle behavior is covered by `test_mcp_native.py`, `test_session_mcp.py`, `test_application.py`, `test_context_optimization.py`, and the memory/discard suites in `tapl/tests`. See [Architecture](../development/architecture.md), [Contributing](../development/contributing.md), and [Workflow](../concepts/workflow.md).
