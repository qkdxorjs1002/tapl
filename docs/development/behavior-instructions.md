# Behavior instruction profiles

<a id="behavior-instruction-drafts"></a>

[Documentation](../README.md) · [한국어](behavior-instructions.ko.md)

TAPL composes [feature instruction sources](../../prompts/behavior/README.md) for the agent. `behavior.profiles` selects ten features independently, with all ten including Ouroboros enabled by default. [Configuration](../guides/configuration.md#behavior-instruction-profiles) is the reference for CLI/Viewer selection and legacy migration.

The features rewrite the historical Codex and Claude Code ports by responsibility. The [feature mapping](../../prompts/behavior/feature-mapping.json) connects each source, packaged copy and responsibility to retained evidence. The [earlier CLI conversation comparison](../reference/benchmarks.md#behavior-profile-comparison) concerns the previous single-profile implementation; it does not establish a general quality improvement for the new combinations or Ouroboros.

## Drafts and traceability

The three ports below are retained historical evidence; runtime selection uses the feature catalog.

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
| Codex catalog | Client `0.173.0`, 2026-12-04 snapshot | Exact `gpt-6-astra` and `gpt-6.1-sol` templates and shared conditional persistence field | `codex61` is retained as a legacy configuration input. |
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

The [configuration table](../guides/configuration.md#behavior-instruction-profiles) owns the feature responsibility list. Intent continuity and clarification, completion and recovery/monitoring, and factual exploration and initiative are separate. Each selected profile contributes only its own additional responsibility. Historical model names are not execution modes for the new feature catalog.

Ouroboros follows planning scenarios from trigger to result, checking targets, state changes, dependencies, failure boundaries and ownership after waits. It reflects material omissions in the plan, then reviews the change for impacts on earlier assumptions and downstream steps. Review ends when no new material gap appears or a finite, productive review budget is reached; unresolved gaps and required decisions remain explicit. This is a separately requested planning adaptation, not an extracted historical source feature.

A common boundary applies once to the selected set. Feature selection does not change user scope, host hierarchy, approvals or preservation of user work. Clearing all removes the additional body while retaining the [TAPL workflow](../concepts/workflow.md). A plan request ends at the planning stage; implementation and external publication remain within their own authority.

The ports do not import provider identity, proprietary tool names, hook authority, permission exemptions, delegation settings or background Git rules. Raw catalogs, downloaded packages, recovered strings and analysis outputs are excluded from the repository. Committed assets contain rewritten instructions, source identities, mappings and documentation.

## Review boundary

Static review checks source hashes and selectors, mapping references, draft
headings, conditional behavior, and documentation links. Component checks cover
profile configuration, MCP policy selection and revisions, hook reminders,
compaction, and package loading. These checks do not establish improved model
performance or identical behavior across host/model versions.

The runtime loads feature copies under `taplctl/_behavior`; parity checks compare them with canonical sources under `prompts/behavior/features`. The common boundary also has source/package parity. Checks cover composition of all 1,024 selections, empty arrays, canonical order, selected-content revisions, legacy migration and MCP/hook delivery. Correct delivery and actual model planning effects require distinct evidence.

The complete selected body is in `tapl_get_next.workflow_policy`; prompt hooks carry a short selection/refresh reminder. `[]` adds no behavior body. Existing approval, Stop, session ownership and Viewer read-only contracts remain in force. See [Contributing and verification](contributing.md) for the requirement to use morae-mcp for isolated real Codex conversations.
