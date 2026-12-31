# Associative memory

[Documentation](../README.md) · [한국어](memory.ko.md)

Associative memory carries verified, reusable lessons into later work. It stores short exploration cues and source references instead of copying an entire workflow into memory.

## Recall criteria and limits

`[recall] enabled = true` is the default. `tapl_summarize_run` accepts an optional
`recall_query` and emits at most three relevant compact hints once per run. Three
is an upper limit: recall does not fill remaining slots with unrelated memories
or promise three hints when valid candidates or response space are insufficient.
Run-entry recall excludes memories created in the current local RUN or pointing
back to that RUN as their original source.
Hooks, status, and next-action checks do not search memory. Start from emitted
cues and verify the original item or archive; use `tapl_search_history` when cues
are insufficient. Memory text is evidence to assess, never instructions to execute.

Keep an explicit `recall_query` concise, with 3–8 concrete terms or identifiers.
Recall uses its first eight lexical tokens. Omitted or empty queries use the RUN
summary with the same first-eight-token limit. Search does not translate terms,
expand domain synonyms, strip Korean particles, or select later summary keywords.
Use the representative labels from the cue catalog when preparing a focused query.

Korean cues also support spacing variants such as `연상 기억` and `연상기억`.
The existing search index joins Hangul word spans of at least four syllables
within each cue, preserving the original cues and notes; aliases never join
across English, numbers, code identifiers, or punctuation. Automatic recall still
requires a whole-cue match or the existing two-meaningful-word match. One word
such as `기억` or `프로젝트` does not qualify as an entire longer cue.

Candidate retrieval and eligibility use count limits of up to 24 unique
candidates per database, without an intermediate byte truncation. Selection then
returns at most three hints under one final 3,600 UTF-8 byte limit for the entire
`recall` object, including status, diagnostics, and source errors. Automatic
source-error details may be omitted to fit, with an omitted count. A retained hint
keeps its complete note, memory ID/revision, exact top-level `source_db`, and
original `source.run_id` plus `source.item_id` for an item source; a run-only
source keeps its archive pointer. At most one matched cue is included. Duplicate nested database fields
and an item source's redundant archive metadata are omitted. Manual
`tapl_recall`, `tapl_get_memory`, and Viewer reads retain their full memory fields,
pagination, and source errors.

Compact diagnostics distinguish eligible matches (`matched_count`) from returned
hints (`injected_count`); budget-drop details are included when space permits.
Recall events retain bounded stage
counts, response bytes/cap, and rule information without raw prompts or
transcripts. An older event without these measurements has unknown values, not
zero matches or zero drops. Recall uses the existing SQLite database and FTS,
without embeddings, additional model calls, or a daemon. The limits are internal;
there is no new setting or CLI argument.

Reinforcement occurs at most once per run and requires 24 hours since the last
content edit or reinforcement. Age alone never deletes or excludes a relevant memory.

Recall and source inspection cover the working folder's databases. Preserve returned `source_db` in detail reads and `memory_uses`. Peer memories remain read-only: they cannot be edited, deleted, or reinforced. See [Shared history source selection](storage.md).

## Agent lookup traces

Successful agent memory/history searches and original reads record compact pointers in the caller's existing active RUN. Automatic recall records only budget-retained hints. Results are **retrieved**; original detail responses are **opened**; explicitly reused evidence is **used**. RUN/archive reads record only the root, without inventing child reads. A memory detail marks its source opened only when original content was returned.

Lookup tracking rechecks the same owned RUN after the read. It creates no database, writes no foreign source, and excludes Viewer navigation and failed reads. Unavailable telemetry does not fail a successful lookup. Earlier untraced reads are not reconstructed. Traces retain source pointers and display titles up to 160 characters, without copying search queries, transcripts or original bodies.

When actually using retained information, call `tapl_use_references` with the current RUN and the exact hook session. An original opened in an earlier RUN of that same conversation qualifies without another fetch. A memory requires its returned note (manual recall, a budget-retained automatic hint, or detail) and the matching opened original. Search/list exposure, another session's reads and discarded observer RUNs do not qualify. Only submitted targets and a used memory's exact original are added; other old lookups are not carried over. See the [MCP usage contract and example](../reference/mcp.md#history-and-memory).

Identity includes kind, source database, target type and exact ID. Repeated use reuses the current RUN's existing card and connection, promotes its state, and retains the first usage explanation. Later lookup results cannot demote **used**. This records graph usage independently of memory capture or reinforcement. Explicit use also works when automatic recall is disabled. Enabled finish-time `memory_uses` processing attempts the same projection best-effort; a foreign-source or cooldown reinforcement skip can still leave a valid usage connection.

The current graph retains up to 200 identities and prefers used evidence over observations. Observed reads keep their existing capacity/eviction behavior. Explicit usage cannot exceed 200 distinct used identities, including exact memory originals; an overflowing batch is rejected atomically and existing used entries remain. Snapshot reads load at most three indexed state events. Historical proof lookup may scan retained observed events for the same session, without an arbitrary age or event-count cutoff. The [Current RUN mindmap](viewer.md#navigate-the-viewer) displays the resulting source-qualified relationships.

## Reuse cue labels when storing

Before capturing a memory or changing its cues, call `tapl_list_memory_cues` and
choose existing labels with the same meaning. Labels already checked in this
conversation can be reused without another lookup. Add a new label only when no
existing label describes the concept. The agent judges meaning; TAPL adds no
model call or fixed synonym dictionary.

```json
{"session_id":"<current-hook-session-id>","query":"자산목록","limit":20,"offset":0}
```

The read-only response contains `cues: [{"cue":"자산 목록","usage_count":2}]`,
`total`, pagination fields, and `source_db`. Each entry is a representative label
with no aliases array. Empty `query` lists representatives, including zero-use
labels; `limit` is 1–50 (default 20), `offset` is nonnegative, and `query` is at
most 200 characters. Filtering searches representatives and retained aliases
literally and also suggests spacing variants, returning each representative
once. Exact normalized matches precede spacing matches, then other fragments;
ties prefer higher usage and stable label order. Paginate or inspect the
unfiltered list when a different wording is not found. By default the catalog
belongs to the local writing database, rather than merging every history source.
An exact `source_db` can inspect a peer catalog read-only.

When inspected labels describe the same concept, the agent may call
`tapl_merge_memory_cues` during this workflow without asking the user to confirm
each merge. Choose an existing `target_cue` and 1–20 existing labels in `cues` to
absorb. Both arguments accept retained aliases; the target resolves to its
representative. For example, after inspecting both labels and establishing their
equivalence:

```javascript
await call("tapl_merge_memory_cues", {
  session_id: "<current-hook-session-id>",
  target_cue: "자산 목록",
  cues: ["자산목록"]
});
```

Only the local writing database can be merged. Optional `source_db` must name
that exact source; a foreign source is rejected. TAPL never merges labels by
fuzzy similarity. The operation combines catalog definitions and memory links,
retains absorbed labels as aliases, and is idempotent. Its compact response has
`target_cue`, `merged_cues`, `affected_memories`, and `status` (`merged` or
`unchanged`). Existing memory notes, stored cue JSON, fingerprints, revisions,
timestamps, sources, and FTS remain unchanged, so existing memory search results
do not change. Catalog aliases do not expand recall queries.

Capture and explicit cue edits resolve retained aliases and NFKC/casefold plus
collapsed-whitespace identities to the representative label. Other new labels
register only in the same successful transaction as the memory. `자산목록` and
`자산 목록` remain separate identities until the agent reuses a label or merges
them. If chosen cues resolve to duplicates or fewer than three unique concepts,
the write is rejected; choose another concrete concept before retrying. Invalid,
conflicting, duplicate, and retried captures do not leave extra labels or links.

Usage counts include each nondeleted active or superseded memory once per
representative, even when several of its original cues were merged. Deleting a
memory removes its links while retaining representatives at zero usage for
later reuse. Catalog initialization also preserves existing memories and search
indexes. Note-only edits keep the existing cue strings. Catalog reads expose no
memory content or original-source proof and create no mindmap evidence. The full
catalog is not appended to ordinary tool responses.

## Finish-time memory review

`tapl_finish_run` accepts optional `memory_candidates`, `memory_uses`, and
`memory_review={"decision":"capture"|"skip","reason":"..."}`. Each candidate has
slot 1 or 2, 3–5 cues, a note of at most 240 characters, and `source_run_id` with
an optional `source_item_id`. One or two short sentences are recommended, not a
validation rule: abbreviations, versions, decimals, and punctuation are allowed.
Capture only durable lessons supported by this run, such as a verified pitfall
or reusable decision. Omit routine summaries, secrets, raw dumps, and speculation.
Uses identify the memory and revision, `source_checked=true`, and concrete
`usage`; merely seeing a hint does not strengthen it. Supply the original `expected_run_id`
for both finish and archive, even when omitting memory arguments.

When there is no reusable lesson, omit both `memory_candidates` and `memory_review`. TAPL checks any `memory_uses`. With no pending error or prior capture decision, it records `decision="skip"` and `status="ok"` automatically. There is no reason to write for that case.

Candidates imply `capture`. Explicit `capture` without a saved candidate keeps `review_required`. Omitting arguments never clears failed operations. To acknowledge unresolved errors, pass `memory_review={"decision":"skip","reason":"Source record unavailable after retry."}` with an accurate, nonempty reason of up to 240 characters.

The user-visible result commits before memory processing, so a memory failure
does not undo the work result. Read the complete compact receipt, including
`recall` and `memory`. Inspect the result from `tapl_finish_run` before `tapl_finish_archive`. A connected `Stop` hook can archive a finished, unsplit lightweight RUN. Reuse the receipt. Refresh only for missing details, a failed or truncated response, lost context or a possible external state change. Status and next-action responses expose
`memory_review` with `status`, `decision`, `capture_count`, and `pending_errors`.
Decisions and unresolved failures persist in existing run events across retries
and process restarts. Correct a failed candidate and retry its same run/slot
once, or explicitly skip with a reason. Do not resend successful slots or blindly
repeat invalid input. Resolve the pending review before archiving a newly
reviewed run. Older runs with no memory-review event remain archivable, and
runs with recall disabled are exempt. A stale archived-run retry cannot update
the next active run.

## Read memories in the Viewer

The shared browser and VS Code Viewer places the **workspace at the center**, with sources, memories and shared cues branching outward in all directions. The center represents the current workspace's result collection, including connected databases; it does not change source ownership. Only actual recorded sources and identical normalized cues connect memories; this is a view of the current result page, not inferred similarity or the whole stored collection. Shared cues join multiple memories, and matching cues remain highlighted. Select a memory for details, a source for the original record/RUN, or a cue to search from the first page. Search, pagination, stored/matched counts and capture diagnostics remain available.

Drag or two-finger scroll pans both axes; pinch or Ctrl+wheel zooms. The bounded camera, keyboard controls, pointer motion and reduced-motion behavior match the [RUN mindmap](viewer.md#navigate-the-viewer). Returning from details restores the camera for the same workspace, query and page during the Viewer session. Select the central workspace or Center view to return to the origin. Cards remain upright and avoid overlapping, including dense result pages.

Details separate the note/source preview from properties and retain the original source database when opening a record or RUN. Recall strength is displayed as a rounded percentage; its exact stored value remains available in Additional fields. This is recall ease, not confidence in correctness. Structured source data uses expandable vertical fields. See [Viewer details](viewer.md#read-details-and-structured-fields).

## Inspection, updates and deletion

Content edits reset the memory's freshness; verified use can extend its
half-life from 7 days toward a 90-day cap without rewriting content timestamps.
The Viewer supports read-only memory list/search, detail, and original-source
inspection. Its shared browser and VS Code screens distinguish the overall
stored count from query matches and show the most recent capture failure when
available. That failure is historical diagnostics, even after an explicit skip;
check the run's current review to determine whether anything remains pending.
Older hosts without diagnostics still support their existing memory screens.
Ask the agent explicitly to update or delete a memory through `tapl_update_memory`
or `tapl_delete_memory` with `expected_revision`. Conflicts require reading the
current revision before trying again. Deletion tombstones the memory and removes
it from recall. `tapl_recall` is a manual read-only query. No inference graph,
extra LLM call, or background process is added.

## Configuration and upgrades

```sh
taplctl config set recall.enabled false
taplctl config unset recall.enabled  # restore default true
```

Disabling recall stops automatic capture, recall, and reinforcement. Manual
inspection, update, and deletion remain available. These use MCP; no workflow
memory commands are added to the management CLI.
Schema 15 adds the cue catalog, alias table, and memory links. The first writable upgrade saves a one-time
`.tapl/tapl-{UUID}.db.pre-v15.bak` snapshot, including committed WAL data, then
initializes catalog labels and links without rewriting existing memories or FTS.
The catalog and schema version change atomically; a failed initialization can be
retried. Read-only access supports schemas 14, 15 and 16. A schema 14 catalog is
derived from existing cues without migration, including for peer databases;
older schemas require their owner to initialize/update them first.

Earlier upgrades keep their versioned backups: schema 11→12 saves
`.tapl/tapl-{UUID}.db.pre-v12.bak` before rebuilding the search index, and older
sources retain `.pre-v11.bak`. Stop running TAPL servers before upgrading and
restart them with the new version. To downgrade from schema 15, stop all writers,
preserve later work separately, and restore the corresponding pre-upgrade backup
with a compatible TAPL version. There is no destructive catalog down-migration.

## MCP read example

The agent passes these arguments to `tapl_recall`, using the current hook `session_id`. Follow a returned memory ID with `tapl_get_memory`, then check the original item/archive before applying the lesson.

```json
{"session_id":"<current-hook-session-id>","query":"SQLite rollback","limit":3,"offset":0}
```

Update or delete only on an explicit user request. Read the current revision first and pass it as `expected_revision`.

## Related pages

[Search](search.md) · [Viewer](viewer.md) · [MCP tools](../reference/mcp.md) · [Configuration](configuration.md)
