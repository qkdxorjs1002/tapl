# SubAgents

[Documentation](../README.md) · [한국어](subagents.ko.md)

TAPL coordinates execution manifests; the host/root runtime creates and manages
SubAgents. Executable tasks need completed dependencies and exclusive,
non-overlapping file or directory ownership. Sequential work, shared state, and
cross-task decisions remain on root. Strategy and profiles guide the decision;
they do not force delegation.

Codex uses `[subagents]`. Claude Code uses `[clients.claude-code.subagents]` in the same selected config file. The examples below use Codex keys. Claude uses native `Agent` with host-specific model and effort selection. [Claude Code models and execution](../getting-started/claude-code.md#models-and-agent-execution)

For Claude Code, an observed alias with `[]` means omit `Agent.effort`. A confirmed `models.inherit = []` selection means omit both `Agent.model` and `Agent.effort`; `inherit` is excluded from `available_models`. Verify observed host capabilities and record any selection limitations rather than treating inheritance as a verified model/effort pair. In Claude dispatch metadata, use `reasoning_effort=""` for unspecified effort.

## First-use setup

In Codex, enabling delegation and completing setup saves **a standing request to delegate eligible work in this and future conversations**. You only need to ask once. A request to work without subagents takes precedence for that task. Set `subagents.enabled = false` to withdraw the standing request.

When both `setup_complete` and `enabled` are true, the `UserPromptSubmit` hook and `tapl_get_next` tell Codex to read the `tapl-subagents` skill. The initial save returns the same guidance immediately. Once Codex loads the skill, the agent assesses each task for delegation. If the skill is unavailable or unread, the root agent handles the work unless another explicit request applies. Host restrictions and task execution approval still apply.

The hook and MCP response are instructions to the host. Codex reads the installed skill and runs its delegation tool. A simple question that needs no tools can finish before setup. If the Viewer shows models under **Allowed models** and no entries under **Model candidate priority**, you can leave the candidates empty. Add candidates only to prefer a particular model and effort for that profile.

```toml
[subagents]
# Ask for preferences at the first workflow entry.
setup_complete = false
enabled = true
# strategy is a decision bias; the agent still evaluates each task.
strategy = "aggressive"
preference = ""

[subagents.models]
# Models are recorded from the current runtime during first-use setup.
```

At the first workflow entry, the agent checks the model IDs and reasoning
efforts exposed by its current runtime, then asks whether to use SubAgents and
what preferences to apply with a question tool chosen from the current session's descriptions and schemas. It saves the confirmed settings in the resolved
configuration file and marks setup complete. TAPL never calls a provider API or
ships an external model list for this step. `enabled = true` takes effect only
after setup is complete. For Codex, if the runtime catalog is unavailable, setup remains
pending and work stays on the root agent. Claude Code may use a confirmed inheritance selection with observed capabilities and an explicit catalog limitation; do not claim `catalog_complete=true` without a complete live catalog. After an answer, the agent records it
with `tapl_configure_subagents`; the answer itself is the user confirmation.
Existing configurations with an explicit model allowlist or `enabled = false`
remain complete and retain their choices; new model settings apply only when
the user requests an update.

While setup is pending, a full `tapl_get_next` response gives the host-specific
instructions in `subagent_guidance`. The `configure-subagents` recommendation
stays brief even in cached responses and write receipts. The agent waits
for your answer without repeating the question.

For setup and requested preference updates, the agent writes `subagents.preference` as a concise English summary of your priorities and constraints, preserving exact model IDs. It does not copy your reply verbatim or add unstated preferences; the conversation stays in your language. TAPL stores the summary supplied by the agent without calling a translation service. Existing text remains readable, and catalog-only **keep** preserves it. See [Configuration](configuration.md) for the stored key.

After your answer, TAPL also records the observed runtime catalog in `subagents.available_models`; use the Claude prefix for Claude Code. Do not claim completeness beyond the live tool's exposed capabilities.
Ordinary `tapl_get_next` entry omits catalog arguments and uses saved preferences.
It does not check for new models at the start of each session. Before delegating,
verify the requested selection against the live tool and the client's allowlist; skip
unavailable selections and use root if none remain. Claude's confirmed inheritance remains a host-controlled selection, not a catalog model. Saved catalog entries are not
proof that a model is still available.

Only during setup or a user-requested settings check, compare the entire live
catalog with `tapl_get_next(available_models=..., catalog_complete=true)`, including
models fixed by agent roles as well as selectable overrides. When a catalog is
supplied without explicit completeness, the response reports `comparison_status="incomplete"` with no
inferred changes or configuration prompt; continue work without a repair query.
A complete comparison reports `"compared"`, or `"no_baseline"` for legacy settings.
A complete empty catalog can establish removal, while a partial or omitted one
cannot. Confirmed additions, removals and effort changes offer update or keep.
Wait for the user's answer before saving through `tapl_configure_subagents`.
Keeping records the confirmed catalog without changing the allowlist. Existing
configurations without a catalog remain usable; record a baseline during settings review. The compact `model_changes` response reports each changed model's actual before/after effort arrays; see the [MCP response contract](../reference/mcp.md#entry-inspection-and-setup).

## Profiles and model selection

The installed template includes these model-neutral advisory profiles, listed
in safety-first order:

| Profile | Use when | Bias |
| --- | --- | --- |
| `high-risk-cross-cutting` | High-risk, cross-cutting, shared-context, or coordination-heavy work | `avoid` |
| `deep-reasoning` | Complex, uncertain, or context-heavy decisions | `neutral` |
| `general-implementation` | Ordinary bounded implementation work | `inherit` |
| `bounded-routine` | Small, local, predictable, low-risk work | `prefer` |

`inherit` follows the global strategy, `prefer` favors delegation, `neutral` adds no directional preference, and `avoid` favors root. These remain advisory biases.

The four default profiles can have empty candidate lists even after setup. When
the list is empty or no candidate is available, the agent selects a model and
effort supported by both the allowlist and the live host. If no pair qualifies,
the root agent handles the work.

An explicit `profiles = []` disables profiles. Any non-empty user
`subagents.profiles` array fully replaces the template profiles, and its
candidates must be present in `subagents.models`.

When enabled and setup is complete, `tapl_get_next` delivers approved preferences, strategy, active profiles and the model/reasoning allowlist once in its execution settings. Policy and guidance provide the common delegation rules and procedures; the saved runtime catalog is omitted. A configuration receipt retains the full confirmed settings and current guidance. Matching remains advisory: the
agent evaluates all task characteristics, prefers the most specific profile,
and uses configured order only as a tie-break. It may choose and record a
justified profile or candidate override, skips unavailable candidates, and
falls back to another allowlisted pair or root when needed. The installed
`.tapl/config.toml` records selected models and preferences, then documents
every runtime option, its type, and allowed values inline.

For example, this array replaces the template profiles with one model-neutral
preference:

```toml
[[subagents.profiles]]
name = "release-automation"
characteristics = "bounded deployment steps with a known rollback"
delegation_bias = "prefer"
candidates = []
```

## Strategy and execution boundaries

The `strategy` setting controls the delegation bias:

- `aggressive` (the default) favors delegation when tasks are independent,
  sufficiently self-contained, low enough risk, and have meaningful parallel
  value or save root context. It does not require delegation when context sharing
  or coordination cost makes root execution better.
- `balanced` weighs the same dimensions without a directional preference.
- `conservative` favors root execution and delegates only when the expected
  parallel value or root context savings clearly outweigh context transfer,
  coordination, and risk.

A parallel batch uses tasks with the same PLAN and `parallel_group`, `execution_mode="parallel"` and `executor_kind="subagent"`, started atomically with `tapl_dispatch_tasks`. Root verifies each `SubAgent Model` record and manifest before spawning one SubAgent per execution within its owned paths, then completes, blocks or skips it with the exact returned `execution_id`. Recover or cancel an interrupted batch or spawn failure before retrying; do not leave a partial batch and start another around it.

Give each task at least one relative path below the workspace. Empty lists, `.`, absolute paths, escapes and parent/child overlaps across tasks are rejected. Each new dispatch checks every model and effort against the configured allowlist. Root verifies live availability and host permission. Recovery clears the task selection while retaining the earlier model in execution history. A new batch needs fresh selections and execution IDs.

For a new batch, pass the exact task IDs in `execution_metadata`. Each value contains `model` and `reasoning_effort` directly. Use saved, live-supported values and follow the Claude Code exceptions above. See the [MCP reference](../reference/mcp.md) for the call format. The root owns TAPL writes and verifies the selection in the manifest.

At all authoring levels, record [selection metadata](../concepts/records.md#selection-metadata-for-delegated-work) for delegation, model selection or overrides. A routine root task can omit it. Setting `enabled = false` withdraws TAPL's standing request. A separate instruction in `AGENTS.md` remains in effect.

The workflow follows the scope the user authorized. An explicit request to edit
or test counts as approval for that work; an investigation-only request does not
authorize a fix. Record the applicable approval and execution state without
asking again for permission already given.

## Read-only exploration

With delegation enabled and a supported selection, use a read-only helper before or after planning when a focused investigation can save context. The root can handle quick checks. A helper needs no TASK, batch or `owned_paths`. Avoid nested delegation.

Give the helper a question, scope, constraints and a stopping condition. Request a short answer with `file:line` evidence, dependencies and unresolved risks. Stop at sufficient evidence. There is no fixed number of lookups.

Before classification, limit exploration to local reads. Edits, tests, external research, history lookup and TAPL writes wait until classification. Root alone classifies, plans and writes workflow state. Helpers cannot perform side effects or take over executable work. Approval and dispatch rules still apply to execution.

## Inspect and change settings

```sh
taplctl config get subagents --json
taplctl config set subagents.strategy balanced
taplctl config set subagents.enabled false
```

If delegation does not occur, check the effective `setup_complete` and `enabled` values, the model allowlist and any selection recorded for the task. In Codex, check that `tapl-subagents` is enabled in the skill list for the selected [installation scope](../getting-started/integrations.md#choose-a-connection-scope). Restart Codex if the skill is missing just after an update. TAPL coordinates execution state in the database. The host starts and stops the agents.

## Related pages

[Configuration](configuration.md) · [Authoring detail](authoring-detail.md) · [Workflow](../concepts/workflow.md) · [MCP tools](../reference/mcp.md)
