---
name: tapl-subagents
description: Apply saved TAPL delegation settings when the Codex root agent evaluates read-only exploration or independent parallel tasks in a TAPL workflow.
---

# TAPL subagent delegation

Use the current session's `tapl_get_next` settings and `subagent_guidance`. Reuse
the current response or the latest successful `tapl_configure_subagents` receipt.
If neither is available, follow TAPL entry instructions with the hook session ID.

When both `subagents.setup_complete` and `subagents.enabled` are true, **delegate
eligible work to subagents** without asking for delegation consent again. This
request applies only to the root agent. Stop applying it if settings are unavailable,
pending or disabled, or if the user or host restricts delegation.

- Follow the configured strategy and task profiles. If a profile has no usable
  candidates, choose from the saved allowlist intersected with live tool support.
  Keep work on the root when no eligible selection exists.
- Use bounded read-only helpers for independent exploration when useful. Keep
  trivial checks local. Give helpers a focused question and stop when the
  evidence resolves it. Do not delegate recursively.
- For executable tasks, obtain execution approval and follow TAPL's dependency,
  exclusive path and atomic dispatch rules. Verify the manifest before spawning.
  Only the root writes TAPL state and settles each execution by its exact ID.
