# Behavior instruction profiles

<a id="behavior-instruction-drafts"></a>

[Documentation](../README.md) · [한국어](behavior-instructions.ko.md)

TAPL packages rewritten, source-mapped behavior instructions from
[`prompts/behavior/`](../../prompts/behavior/README.md). They cover sustained
completion, intent and context, material clarification, relevant initiative,
recovery, and verification. `behavior.profile` selects `combined` (the default),
`codex61`, `claude-code`, or `off`. See [configuration](../guides/configuration.md#behavior-instruction-profiles)
for CLI and Viewer selection. Source provenance describes the acquisition scope;
activation is controlled by the current runtime setting. A [small CLI conversation comparison](../reference/benchmarks.md#behavior-profile-comparison)
verified the selected-profile path and requested behaviors, without establishing
a general quality or performance improvement.

## Drafts and traceability

- [Codex catalog port](../../prompts/behavior/codex61/prompt.md): behavior rewritten
  from identified catalog instruction fields.
- [Claude Code draft](../../prompts/behavior/claude-code/prompt.md): behavior
  rewritten from selected definitions in an official distribution.
- [Combined draft](../../prompts/behavior/combined.md): reconciles the two ports
  with the requested balance of clarification and autonomous work.

Each source directory contains `provenance.json` and `mapping.json`. Provenance
identifies artifacts, versions, exact hashes, acquisition scope, and limits.
Mappings identify source locations and explain retained, adapted, or omitted
behavior. The [draft index](../../prompts/behavior/README.md) defines the format
and maps every combined heading to source mapping IDs. The English prompt text
is the canonical instruction asset; this guide and its Korean counterpart
describe the same behavior and boundaries.

## Source coverage

| Source | Identified version | What is established | Boundary |
| --- | --- | --- | --- |
| Codex catalog | Client `0.171.0`, cache fetched `2026-11-30T11:44:29.128073Z` | `gpt-6.1-sol` and `gpt-6.1-terra` instruction templates; identical conditional persistent-mode field | Cached fields do not establish the instructions activated in a session. |
| Codex catalog | Client `0.173.0`, 2026-12-04 snapshot | Exact `gpt-6-astra` and `gpt-6.1-sol` templates and shared conditional persistence field | `codex61` remains the setting for the Codex port. |
| Official Claude Code distribution | `2.1.332`, `@anthropic-ai/claude-code-linux-arm64` | Selected behavior definitions and conditional composition recovered from stored JavaScript in the native package | Targeted static recovery, not the complete prompt delivered at runtime. |

The Codex template differences concern writing guidance and trailing whitespace.
The persistent-mode field is recorded separately so its presence is not confused
with activation. Other catalog control fields, including permissions and
delegation machinery, are outside the port.

The Claude package integrity matched the registry's SHA-512 value. This is an
integrity check, not an independent signature verification. The selected source
shows composition controlled by models, feature flags, output styles, session
state, and served values. REA completed syntax analysis of bounded excerpts;
graph and semantic results were partial. Full artifact and full module analysis
did not complete. Three additional stored modules identify the default model branches. Under ordinary
local selection, Fable 5.2 receives the `hcs` finishing-work guidance and Fable 5.1
receives the `bks` delivery guidance. Remote overrides, output modes and replay can
change selection. The Opus 5.5 source used here is its published prompting guide.
See the [Fable guide](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-fable-5-2) and [Opus guide](https://platform.claude.com/docs/en/build-with-claude/prompt-engineering/prompting-claude-opus-5-5). An older JavaScript package was considered during
source discovery but is not the basis of the Claude draft.

## Behavior and adaptation

The combined draft asks for clarification when ambiguity changes the intended
result, while allowing routine choices and independent work to proceed. It
preserves prior decisions through follow-ups and context summaries, continues
through recoverable failures, and compares the final result with the full
request and verification evidence.

When revising an artifact, the agent compares the requested change with the
original and checks its effect in the user’s workflow and each requested
environment. An answer to a design question authorizes that decision. The agent
preserves the requested output format and compares like workloads using a stated
baseline, units and scope. These checks apply to all three active profiles.

For a design, the agent follows one example from trigger to result, identifies
who acts and which targets are covered, and traces how ongoing work resumes.
If the user corrects a delivered result, the agent locates the mistaken decision
in the artifact and repairs the affected work within the requested stage. It
checks a case that distinguishes the two readings. For example, if opening a
panel belongs to a worker, the design should show the worker calling that
operation after the coordinator delegates the job.

Small, directly related, reversible improvements are allowed only within
existing authorization. This is an explicit adaptation of the source behavior;
it does not grant new permissions. A request for assessment, a plan, or limited
stages keeps that completion boundary. Required answers, explicit checkpoints,
intentional restrictions, and cancellation remain controlling.

The ports do not import provider identity, proprietary tool names, hook
authority, permission exemptions, delegation settings, or background Git rules.
The actual host and [TAPL workflow](../concepts/workflow.md) supply those
contracts. Raw catalogs, downloaded packages, recovered strings, and analysis
outputs are excluded from the repository. Committed assets contain rewritten
instructions, source identities, mappings, and documentation.

## Review boundary

Static review checks source hashes and selectors, mapping references, draft
headings, conditional behavior, and documentation links. Component checks cover
profile configuration, MCP policy selection and revisions, hook reminders,
compaction, and package loading. These checks do not establish improved model
performance or identical behavior across host/model versions.

The runtime loads packaged copies under `taplctl/_behavior`; a parity check keeps
them identical to the reviewed source ports. The complete selected body is in
`tapl_get_next.workflow_policy`; prompt hooks carry a short current-selection and
refresh reminder. `off` adds no behavior body. Existing approval, Stop, session
ownership, and Viewer read-only contracts remain in force. See
[Contributing and verification](contributing.md) for checks and the requirement
to use morae-mcp for isolated real Codex conversations.
