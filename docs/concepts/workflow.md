# Workflow

[Documentation](../README.md) · [한국어](workflow.ko.md)

TAPL preserves a request's intent, plan, approval, execution, evidence, and result in the workspace database. The connected agent manages the records through MCP while you ask for outcomes normally. The workflow adapts to the request; every answer does not need the same number of records.

Codex and Claude Code share workflow rules and history storage, with separate client/session owners. Claude requires its namespaced owner on every MCP call; see [Claude session ownership](../getting-started/claude-code.md#hooks-and-session-ownership).

## Records through the lifecycle

| Record or stage | Purpose |
| --- | --- |
| RUN | Own the request, classification, session, and final result |
| HISTORY | Recover relevant earlier work and check its original evidence |
| PLAN | Describe one topic's requirements, approach, scope, and validation |
| APPROVAL | Preserve the user's execution decision and authorized scope |
| TASK | Track concrete execution, dependencies, verification, and blockers |
| FINDING | Preserve a fact and its effect on a decision |
| ARCHIVE | Keep the settled result available for later work |

A typical planned request moves from RUN and HISTORY to PLAN, approved TASK execution, verification, result recording, and ARCHIVE. Findings can be added whenever decision-relevant evidence appears. These labels describe responsibilities rather than a fixed script of tool calls. See [records and metadata](records.md) for the stored fields.

## Work type, rigor, and record mode

The agent classifies the requested outcome as `answer`, `investigation`, `analysis`, `planning`, `implementation`, or `mixed`. It independently selects rigor:

| Mode | Selection rule | Planning depth |
| --- | --- | --- |
| Fast | All dimensions are known low: one objective/surface, reversible work, one validation, closed boundaries; implementation touches at most two files | Compact executable plan for durable work |
| Standard | Work that qualifies for neither Fast nor Strict | Concise executable plan |
| Strict | Security/privacy/permission, schema/destructive work, public compatibility, deploy/external writes, incident/data correctness, irreversible impact, or conflicting evidence | Risks, interfaces, rollback, and validation boundaries |

Unknowns do not qualify for Fast. For workspace-dependent unknowns, the agent can make a bounded read-only scout before classification: at most three targeted local lookups across the root and helpers. This scout does not perform edits or tests. Scope, risk, or uncertainty growing later requires upward reclassification.

TAPL derives the record mode rather than asking you to choose it:

- **Lightweight:** Fast, non-durable Answer/Investigation/Analysis/Planning; no PLAN or TASK records required.
- **Planned:** durable work and all Standard/Strict requests; explicit PLAN/TASK records carry execution.

Creating a plan can promote a lightweight run to planned without changing its work type or rigor. The default authoring detail is `auto`: Fast → `minimal`, Standard → `normal`, Strict → `precise`; an explicit `precise`, `normal`, or `minimal` stays fixed. With no active RUN, `auto` falls back to `normal` while classification and approval gates remain in force. Detail governs required records only: Fast lightweight work still creates no PLAN/TASK. It changes prose and grouping, preserving risk, recovery, verification, approval, ownership, and delegation requirements. See [authoring detail](../guides/authoring-detail.md).

After an upward mode change, refresh policy with `tapl_get_next` and review the current PLAN and unfinished TASK evidence against the new rigor and effective detail. Validation and policy are reevaluated; completed and archived records are not automatically rewritten or repartitioned.

## One request, one or more topics

Default to one RUN. Independent topics use separate plans in request order, such as `PLAN-001` for a parser fix and `PLAN-002` for an unrelated Viewer improvement. Write each topic's requirements, approach, and validation before designing its tasks. A task's `spec_id` points to its topic's plan.

Steps, examples, constraints, and tests that serve one outcome stay together in one plan. Two independent edits for one feature can be separate tasks within that plan. Separate RUN lifecycles are used only when explicitly requested; split queues can express stated order or consumed-result dependencies.

For example:

> Fix the configuration parser and verify it. Separately, investigate Viewer startup delays.

This usually yields one RUN with two plans, not a plan per edited file. If the requested topics have different work types, the RUN is Mixed and uses the highest topic rigor.

## Approval and execution

The agent uses a host question tool when the next stage is undecided, the request is ambiguous, or the user needs to choose between material options. This applies when moving from analysis to planning or from a plan to tasks and implementation. The agent can ask asynchronously while independent work continues. A design answer authorizes the choice it addresses.

A clear instruction to proceed authorizes the action in context. After discussing a specific deployment, “deploy it” authorizes that deployment. The agent records approval with `tapl_approve_execution` and continues without asking again. When execution is undecided, the agent presents the finalized plans and waits for an affirmative answer. Delivery acknowledgment, automatic answers, cancellation, and silence leave execution on hold. Approval applies to the current RUN and plans. If the scope changes, the updated scope requires authorization. [MCP approval contract](../reference/mcp.md#runs-plans-findings-and-approval)

For sequential execution, start a dependency-ready task immediately before work and settle it before starting the next task:

| Status | Meaning |
| --- | --- |
| Pending | Designed work that has not started |
| In Progress | Work actively executing |
| Completed | Implementation and its required verification are done |
| Blocked | Cannot proceed; preserve the blocker and concrete next action |
| Skipped | Intentionally omitted or superseded; preserve the reason |

Do not mark unverified work completed. Task grouping follows the effective authoring detail and the work's risk, dependencies, and ownership.

After rejection, wait for new explicit authorization. When plan changes invalidate approval, record approval for the revised scope. Restart sequential work or recover and redispatch the earlier batch. Pending tasks with unfinished dependencies stay off the list of executable actions.

Parallel execution uses an atomic batch dispatch. Eligible tasks share a plan and parallel group, use a real SubAgent executor, have completed dependencies, and own exclusive paths. The root verifies the dispatch manifest, starts actual agents, and settles each execution with its exact `execution_id`. Interrupted or unstarted batches require recovery/cancellation before retrying. A database batch does not launch or terminate an external agent by itself. See [SubAgents](../guides/subagents.md).

## Workspace and session boundaries

The selected workspace records to an environment-specific `.tapl/tapl-{UUID}.db` and reads `tapl-*.db` history there. TAPL does not search parent databases, Git roots, or repository markers. Selecting `repo/packages/app` as a workspace keeps its history separate; a tool running there in a Codex session selected at `repo` keeps its hook in `repo`. See [Local identity and shared history](../guides/storage.md) for workspace resolution, existing `tapl.db` migration, and UUID persistence.

Codex hooks resolve the selected workspace from validated session metadata, falling back to the event's existing absolute `cwd` when metadata is unavailable or invalid. Claude Code hooks use the event `cwd`. The MCP server stays bound to its startup working folder for its lifetime. A hook database override must identify the resolved workspace's database. Administrative CLI commands offer explicit database/workspace selection; see [CLI reference](../reference/cli.md).

Every MCP call must pass the current host hook's exact TAPL `session_id`. Claude Code uses `claude-code:<native-session-id>`; Codex keeps its native session identity. Each session owns its RUN, approval, tasks, split queue, Stop handling, and archive lifecycle. Resuming the same session continues its RUN; a new session does not adopt another session's work. For Codex only, omission selects an isolated legacy scope, and unidentified writes are rejected after session-owned records exist. Claude Code rejects omitted, raw, or foreign-client identities on all calls, including reads. Existing pre-session records remain legacy; the schema upgrade first preserves `.tapl/tapl-{UUID}.db.pre-v14.bak`.

History can be searched across the workspace, while active workflow ownership remains session-scoped. Working files are shared: coordinate simultaneous edits or use separate worktrees. Session ownership and batch path checks are not filesystem isolation.

## Verification and closure

For implementation work, track each acceptance criterion separately. When the user adds tests during a task, keep the active task and earlier criteria. Record the addition in the same PLAN and link the tests to a verification task. For a scope change, use existing authorization where it applies, record approval for the updated scope and restart the sequential task. Recover an active parallel batch before dispatching it again. A status inquiry leaves scope and approval intact. Run independent tests before tasks that need unavailable services. A Blocked task can supply valid evidence for individual criteria and still prevent RUN completion. Keep unresolved work open.

TAPL compares recorded checks with the current criteria. For example, a passing screen test using a fixed response leaves a required handoff unverified. Fast, Standard and Strict report these gaps as **warnings only**, including with `enforce`. Existing approval, task, batch and memory review rules still apply. Report the gaps alongside the result. Test correctness and evidence authenticity remain the agent’s responsibility.

Stop defers automatic archiving while memory review is required or capture failed in part or in full. Follow the review guidance in `tapl_finish_run` to correct errors or give a reason for skipping. Setting `recall.enabled=false` disables this review.

The agent checks task results against the plan's validation, records the final result with `tapl_finish_run`, and reviews memory candidates or explicitly skips capture with a reason. It inspects the finish receipt and resolves pending memory errors before `tapl_finish_archive`. The work result is saved separately from memory processing; see [associative memory](../guides/memory.md).

Leave pending, blocked, skipped, or unverified work visible rather than claiming completion. Archive when actionable work is settled, the run is superseded/stale, or the user explicitly chooses archive/discard. A planning-only request remains active until the user chooses execution or closure.

Finish and archive require the same `expected_run_id`, including on retries. Stop checks the latest root prompt and RUN in the session and compares turn IDs when both events provide them. A Stop from a different identified turn or a helper cannot archive the new work. Split RUNs need a recorded result before automatic closure. To release dependent work, record the result and explicitly archive the same RUN.

When a session's RUN still has the default **New request** title and has no saved result, PLAN, TASK, FINDING, or references, the Stop hook leaves it available for the next request. A titled short answer can still be archived automatically from the final reply, even without a PLAN or TASK.

<a id="interrupt-cleanup"></a>

**When you interrupt an active Codex turn**, the `Interrupt` hook checks the main session and the latest prompt's turn ID. If both match, TAPL deletes an empty **New request** RUN or one containing only a request summary without creating an archive. Classification and automatic recall attempts alone do not count as work. Saved results, plans, tasks, findings, approvals, explicit references, memory records and execution history protect the RUN. Split RUNs and queued work stay intact.

This applies in both `observe` and `enforce`. TAPL ignores stale, unidentified and repeated signals. Cleanup requires the host to deliver `Interrupt`. It does not run on a normal `Stop`, a forced process exit or as a sweep of older RUNs.

`observe` hooks report workflow issues; `enforce` hooks can block durable tool use or Stop for missing workflow prerequisites, incomplete tasks, or active batches. This hook setting is separate from Fast/Standard/Strict. The Viewer can show validation and provides an explicitly confirmed RUN discard action; it does not validate the correctness of your code. See [agent integration](../getting-started/integrations.md), [Claude Code hooks](../getting-started/claude-code.md#hooks-and-session-ownership), and [Viewer](../guides/viewer.md).

For a practical first run, use [quick start](../getting-started/quickstart.md). For exact lifecycle arguments and validation tools, use the [MCP reference](../reference/mcp.md).
