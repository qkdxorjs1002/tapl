# Behavior instruction drafts

[Documentation](../README.md) · [한국어](behavior-instructions.ko.md)

The repository contains rewritten, source-mapped behavior instruction drafts in
[`prompts/behavior/`](../../prompts/behavior/README.md). They cover sustained
completion, intent and context, material clarification, relevant initiative,
recovery, and verification. They are design assets: TAPL does not load or install
them, and there is no CLI, MCP argument, or configuration key that enables them.
No model conversation or performance comparison has been run for these drafts.

## Drafts and traceability

- [Codex 6.1 draft](../../prompts/behavior/codex61/prompt.md): behavior rewritten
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
did not complete. Other modules, remote configuration, and actual runtime
selection remain unobserved. An older JavaScript package was considered during
source discovery but is not the basis of the Claude draft.

## Behavior and adaptation

The combined draft asks for clarification when ambiguity changes the intended
result, while allowing routine choices and independent work to proceed. It
preserves prior decisions through follow-ups and context summaries, continues
through recoverable failures, and compares the final result with the full
request and verification evidence.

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
headings, declared conditional behavior, and documentation links. It establishes
traceability, not improved model performance. Runtime integration, settings,
policy revision changes, host delivery, and conversation evaluation remain
separate work. Existing installation, update, approval, Stop, and Viewer behavior
is unchanged. See [Contributing and verification](contributing.md) for checks and
the requirement to use morae-mcp for isolated real Codex conversations.
