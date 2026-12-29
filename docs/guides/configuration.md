# Configuration

[Documentation](../README.md) · [한국어](configuration.ko.md)

Choose the configuration file that controls the current working folder, inspect effective values, and change supported settings without rewriting unrelated TOML.

Delegation preferences are client-scoped: `[subagents]` belongs to Codex, while `[clients.claude-code.subagents]` belongs to Claude Code. Use `taplctl config get clients.claude-code.subagents --json` to inspect Claude settings and the same explicit prefix with `config set`/`unset`. Within a Claude MCP/hook call, logical `subagents` values resolve to that host. Claude permits empty effort arrays and an explicit inheritance selection; see [the Claude guide](../getting-started/claude-code.md#models-and-agent-execution).

## Workspace and file selection

Agent sessions write to `.tapl/tapl-{UUID}.db` in the selected workspace and read other `tapl-*.db` history there. Codex hooks resolve that workspace from validated main-session or Subagent metadata, falling back to the event's existing absolute `cwd` when validation fails. A hook `--db` must identify the resolved workspace's current local database. The MCP server stays bound to its startup folder. Parent databases, Git roots, and repository markers are not searched, so child folders keep separate history. Administrative CLI commands retain explicit `--db` and `--workspace-root` overrides. See [Local identity and shared history](storage.md) for UUID persistence and legacy migration.

Configuration selects **one file**, in this order:

1. The explicit global `--config PATH`, when supplied, even if that file does not exist.
2. `.tapl/config.toml` in the current working folder, if it exists.
3. `~/.tapl/config.toml`, if it exists.
4. Otherwise the current folder's `.tapl/config.toml` path, with runtime defaults until a file is created.

There is no parent-folder lookup or per-key merge between local and user files. When a local file exists, its missing keys use built-in defaults, not values from the user file. A repository-scoped install writes local configuration for the selected folder; this is still a working-folder rule rather than Git-root discovery.

## Read and edit

```sh
taplctl config get
taplctl config get search
taplctl config get workflow.authoring_detail
taplctl config get subagents.available_models --json
taplctl config set search.mode hybrid
taplctl config set search.max_results 20
taplctl config set subagents.strategy balanced
taplctl config unset search.mode
taplctl --config /path/to/config.toml config get search.mode --json
taplctl --config /path/to/config.toml config set search.mode bm25
```

`workflow.authoring_detail` reports the configured selection, including the default `auto`; it does not resolve a RUN mode. Runtime `authoring_policy` separately reports `configured`, `effective` and `workflow_mode`. `auto` maps Fast → `minimal`, Standard → `normal`, Strict → `precise`, with `normal` when no RUN is active. Explicit levels stay fixed and installation/updates preserve existing selections. See [Authoring detail](authoring-detail.md) for policy refresh and validation.

`get` never creates a missing file. Omit `KEY` for all effective settings, or select a section or dot-separated key. Strings print directly; other values print as JSON. `--json` includes the selected path, file existence, key and value. `--agent` keeps the JSON value in `<value format="json">`, including empty values and `null` for an unset catalog. Unknown keys and invalid config fail with a nonzero exit code.

`set KEY VALUE` accepts TOML values; enum strings may be unquoted. Shell-quote arrays and TOML strings. `unset KEY` removes the stored value so its default applies. Both commands validate the complete resulting configuration and preserve comments and unrelated settings. If neither local nor user file exists, a write creates the local path. An existing user file is selected for edits when there is no local file: use `--config` to choose the destination explicitly.

```sh
taplctl config set subagents.preference '"Prefer independent bounded tasks."'
taplctl config set viewer.allowed_origins '["https://viewer.example.invalid"]'
```

The example origin is a placeholder; replace it with the exact trusted browser origin. Origin values contain a scheme, host and optional port, with no credentials, path, query or fragment. The Viewer still listens on loopback. See [Viewer and services](viewer.md) for proxy configuration.

## Viewer settings

Open **Management → Settings** in the browser Viewer or VS Code extension. The page covers every key in the CLI's editable registry, including separate Codex and Claude Code model allowlists and ordered profiles/candidates. Model IDs, effort lists, profiles and origins use structured inputs. Display language, layout and the extension MCP executable use `viewer.language`, `viewer.layout` and `viewer.mcp_path` in this same file. Save to apply changes. `auto` follows the host language and available width.

All groups start expanded. Click a heading or focus it and press **Enter** or **Space** to collapse or expand that group. For example, under **Codex SubAgents → Task profiles**, you can collapse the list of model candidates for each profile. Reopening a parent group preserves your edits and which subgroups you collapsed. Saving includes edits in collapsed groups. A warning icon next to a heading indicates an input error in that group.

Check the displayed file path: selection follows the precedence above for the current workspace. A browser Viewer started with explicit `--config PATH` stays pinned to that file. Selecting an archived RUN or another source database does not change the configuration target. **Save changes** validates the complete candidate and writes all changed values atomically, retaining comments and unrelated settings. Concurrent external changes invalidate the document revision; reload before saving again. Failed saves preserve the draft. Returning to Settings retains edits until the workspace changes or the Viewer reloads.

TAPL processes serialize writes in the same settings directory. If two clients save different changes from one revision, the first write wins and the second receives a conflict. Reload and reapply the remaining change. External editors do not share this lock.

**Reset all to defaults** requires confirmation and removes every editable override for both clients from that file, including legacy aliases. Built-in defaults apply; comments, unrelated keys and saved model catalogs remain. To follow future defaults for just one setting, choose **Use default**, then save. This removes its override even when the stored value already equals the default. Reset returns display language and layout to `auto`. Origin changes require restarting the browser Viewer service. A backend without settings support shows an update notice; update TAPL and restart its MCP/Viewer process. The CLI commands above remain available.

A save or reset that changes settings can trigger a background rebuild of the current workspace's existing semantic index. The same applies to CLI `config set` and `config unset`. See [Search indexing](search.md#semantic-dependencies-and-index) for conditions and manual indexing.

The extension reads these bootstrap fields directly before starting MCP; settings-page reads and writes use MCP, while the browser uses HTTP to the same validated Python settings service. Workspace and user config changes refresh the Viewer; changing the MCP executable reconnects after an in-flight save reply. The retired VS Code settings `taplWorkflow.language`, `taplWorkflow.layout` and `taplWorkflow.taplMcpPath` are ignored. Set the new TOML keys explicitly; no automatic migration writes user files.

## Behavior instruction profiles

`behavior.profiles` selects independent additional behavior instructions for Codex and Claude Code, separately from SubAgent routing. **All ten profiles, including Ouroboros, are selected by default.** An omitted setting or reset restores all ten; an explicit `[]` disables additions. Installation and updates preserve explicit selections.

Starting with taplctl 3.1.0, new configuration files contain commented examples. Updates leave missing keys unset. To follow releases automatically, omit selection keys. Use `behavior.exclude` for exceptions or `behavior.profiles` for a fixed list. Choose only one. Setting either through the CLI replaces the other and removes `behavior.profile`. The list below pins all ten even when a later version changes its defaults.

| ID | Responsibility |
| --- | --- |
| `intent-continuity` | Preserve goals, context, accepted corrections and existing content. |
| `clarification` | Ask about ambiguity that materially changes the result. |
| `completion` | Complete the requested, authorized stage. |
| `verification` | Verify user behavior and match claims to evidence. |
| `exploration` | Investigate relevant facts, sources and dependencies. |
| `initiative` | Find directly related improvements within existing authorization. |
| `recovery` | Diagnose observed failures and use supported remedies. |
| `monitoring` | Manage requested observation, waits and stopping conditions. |
| `communication` | Deliver progress and results in the requested format. |
| `ouroboros` | Review plan gaps recursively and follow their downstream effects. |

```toml
[behavior]
delivery = "adaptive"
profiles = [
  "intent-continuity", "clarification", "completion", "verification",
  "exploration", "initiative", "recovery", "monitoring", "communication", "ouroboros",
]
```

Use an explicit subset, disable additions, or restore all defaults:

```sh
taplctl config get behavior.delivery
taplctl config set behavior.delivery full
taplctl config unset behavior.delivery
taplctl config get behavior.profiles
taplctl config set behavior.exclude '["communication"]'
taplctl config get behavior.exclude
taplctl config set behavior.profiles '["completion", "verification", "ouroboros"]'
taplctl config set behavior.profiles '[]'
taplctl config unset behavior.profiles
```

The CLI value uses TOML array syntax. Unknown IDs, duplicate IDs and non-string values are rejected before saving. Input order does not set instruction priority: the runtime uses the fixed catalog order.

In **Management → Settings → Behavior instruction profiles**, select the profiles you want and save. **Automatically enable new default profiles on update** controls what happens when a TAPL release adds a default profile.

Suppose you turn off only **Monitoring**, then update TAPL to a version that adds one new default profile.

- **On** — The new profile turns on automatically. Monitoring stays off. TAPL saves only the profiles you turned off in `behavior.exclude`.
- **Off** — Both the new profile and Monitoring stay off. TAPL saves your current selection in `behavior.profiles`. Select the new profile yourself to use it.

**Select all** selects every profile currently listed. **Clear all** also turns off automatic inclusion and saves an empty list. Select at least one profile before turning automatic inclusion back on. **Use default** removes both the fixed list and the exclusions on save, so TAPL follows the latest defaults. These settings are independent of model routing in `subagents.profiles`.

**Instruction detail** defaults to **Adaptive** (`adaptive`), which delivers a summary or the full text of each selected module according to work type, mode and current activity. **Full** (`full`) delivers every selected module in full. Both preserve the common permission boundary and respect disabled features. See [delivery rules](../development/behavior-instructions.md#delivery-rules). For example, a Standard task marked for a deployment wait receives detailed monitoring instructions while it runs.

### Personal and workspace instructions

Put personal preferences in `~/.tapl/behavior.toml` and repository preferences in `.tapl/behavior.toml` in the selected working folder. Both files use the same format. Switch saved combinations by changing `active`.

```toml
active = "review"

[profiles.review]
modules = ["verification", "communication"]
instructions = "Group findings by severity and cite file paths."

[profiles.daily]
instructions = "Keep the summary under five lines."
```

Names contain 1–64 ASCII letters, digits, `_` or `-`. Each profile needs `modules` or `instructions` or both. The UTF-8 file limit is 65,536 bytes. Instructions must be nonblank and at most 4,096 UTF-8 bytes. Omitting `modules` inherits the preceding selection. Only the intersection of `behavior.profiles`, personal modules and approved workspace modules applies. An empty intersection also disables custom text. Personal instructions precede approved workspace instructions. Identical texts appear once. Keep secrets out of these files because instructions enter the model context.

Workspace files have no effect before approval. Review the file in the working folder. Approve it in a terminal only if you trust its contents.

```sh
taplctl behavior review
taplctl behavior approve
```

Check the path and contents shown again by `approve` and enter the first 12 characters of the SHA-256 digest. The personal record in `~/.tapl/behavior-approvals/` covers the canonical working folder and the entire file byte for byte. Changes including comments, inactive profiles or a move to another folder require fresh approval. Run `taplctl behavior revoke` in the folder to revoke approval. Viewer reset and `config unset` leave these separate files and approvals intact.

Invalid files and symlinks are ignored. On POSIX the personal file and `~/.tapl` must belong to you and disallow group and other writes. Only you may access the approval directory and files. A workspace containing your home or inside `~/.tapl` cannot supply personal trust. Approving instructions grants no execution or delegation rights.

### Existing single-profile settings

If an older installation saved `profile = "combined"`, Codex and Claude Code can ask about Ouroboros on entry. The Viewer shows a review link on the current RUN and three actions in Settings. Check the displayed file path. `taplctl config upgrade` previews the same choice without writing. Choose one of the following commands or use the corresponding button. Each decision applies immediately and ends this prompt for that file.

| Command | Result |
| --- | --- |
| `taplctl config upgrade follow` | Inherit current and future defaults, including Ouroboros. |
| `taplctl config upgrade add` | Pin the previous nine profiles plus Ouroboros. |
| `taplctl config upgrade keep` | Pin the previous nine profiles. |

Other selections, including explicit arrays and `off`, do not trigger this prompt. To unpin a saved array, use `taplctl config unset behavior.profiles`. Model choices, permissions and unrelated settings are unchanged.

The old `behavior.profile` remains a compatibility input. `combined`, `codex61` and `claude-code` resolve to the fixed nine legacy feature profiles without automatically enabling the new Ouroboros loop; `off` resolves to `[]`. Reading or saving unrelated fields leaves the legacy file unchanged. Explicitly saving `behavior.profiles`, or using the legacy `config set behavior.profile VALUE`, writes the canonical array and removes the old key atomically. `config unset` with either key removes both aliases and restores all ten defaults. A file containing both keys is rejected; setting the canonical array through the CLI also removes the conflicting old key.

`config get behavior.profile` returns the raw scalar only while that key is actually stored. Once migrated, use `config get behavior.profiles`; arbitrary subsets are never assigned a fictitious legacy name.

### Delivery and scope

The composed text appears in `tapl_get_next.workflow_policy`; the prompt hook carries a short selection/revision reminder. Selection, selected-body, common-boundary or version changes invalidate the policy revision; editing only an unselected feature does not. Compaction also requires a full reload. Empty selection preserves the base policy and supersedes prior TAPL behavior additions, but cannot erase earlier conversation messages. A new conversation starts with fresh context.

Ouroboros traces concrete planning scenarios, repairs material omissions, and checks the changed plan for further effects. It stops when no new material gap appears or a finite, productive review budget is reached, and records unresolved items. It does not change execution approval or host permissions. See [behavior sources and review limits](../development/behavior-instructions.md).

## Public configuration keys

These canonical keys are accepted by `config set` and `config unset`. Runtime defaults below can differ from values selected during installation or first-use setup. The table uses Codex's `subagents.*` keys; the same delegation settings for Claude Code use `clients.claude-code.subagents.*`.

| Key | Type / allowed values | Built-in default |
| --- | --- | --- |
| `workflow.authoring_detail` | `auto`, `precise`, `normal`, `minimal` | `auto` |
| `behavior.delivery` | `adaptive` or `full` | `adaptive` |
| `behavior.exclude` | Unique feature IDs to omit from current and future defaults | `[]` |
| `behavior.profiles` | Unique TOML array of feature IDs; `[]` disables additions | All ten profiles |
| `recall.enabled` | Boolean | `true` |
| `search.mode` | `semantic`, `bm25`, `word`, `hybrid` | `hybrid` |
| `search.model` | `koen-e5-tiny-int8`, `multilingual-e5-small-int8` | `koen-e5-tiny-int8` |
| `search.max_results` | Integer ≥ 1 | `12` |
| `search.hybrid_semantic_ratio` | Number 0.0–1.0 | `0.65` |
| `search.semantic_provider` | `local`, `daemon`, `auto` | `auto` |
| `search.searchd_model_idle_timeout_seconds` | Integer ≥ 0; `0` disables idle model unloading | `1800` |
| `viewer.language` | `auto`, `ko`, `en` | `auto`: follow the host language |
| `viewer.layout` | `auto`, `small`, `medium`, `large` | `auto`: adapt to available width |
| `viewer.mcp_path` | One executable path or command name; no shell arguments | `""`: automatic discovery in the extension |
| `viewer.allowed_origins` | Unique HTTP(S) origins as a TOML string array | `[]` |
| `subagents.enabled` | Boolean. After setup, Codex applies the standing request across conversations when the [delegation skill](subagents.md#first-use-setup) loads | `true` |
| `subagents.strategy` | `conservative`, `balanced`, `aggressive` | `aggressive` |
| `subagents.setup_complete` | Boolean | `false` for a fresh config; inferred `true` if omitted with a nonempty model allowlist or disabled delegation |
| `subagents.preference` | TOML string; agent-authored English summary during [setup or preference updates](subagents.md#first-use-setup) | `""` |
| `subagents.models.<model-id>` | Unique reasoning-effort strings; Codex requires a nonempty array, Claude Code also accepts `[]` | No predefined model pairs |
| `subagents.profiles` | Ordered TOML inline tables; `[]` disables profiles | Four model-neutral profiles with empty candidates |

Read-only/effective values also include `search.hybrid_bm25_ratio` (`1 - hybrid_semantic_ratio`, default `0.35`) and `subagents.available_models` (the saved runtime catalog, or `null` when absent). They are not accepted by `config set`/`unset`. Catalog setup and updates use the agent's `tapl_configure_subagents` workflow. `path` and `exists` describe the selected source in structured output; they are not editable runtime settings.

Profile tables use `name`, optional `description`, `characteristics`, `delegation_bias` (`inherit`, `prefer`, `neutral`, `avoid`) and ordered `candidates` with `model` and `reasoning_effort`. For Claude Code, omitted or empty `reasoning_effort` means unspecified effort and must match an empty-effort allowlist entry; Codex requires a nonempty effort. Names must be unique and candidates must belong to the allowlist. User profiles replace built-ins. See [SubAgents](subagents.md) for setup and selection rules.

## Validate and apply

```sh
taplctl config set --help
taplctl config get --json
taplctl doctor
```

Inspect the reported source path before changing settings. A malformed selected file fails rather than falling through to another file. Removing a value must still leave the complete configuration valid; for example, completed enabled delegation requires an allowed model pair. `config get` reports defaults and inferred values, so removing a key does not necessarily make its effective value disappear.

Workflow entry returns only the [execution settings needed by the agent](../reference/mcp.md#entry-inspection-and-setup); CLI `config get` and `doctor`, Viewer settings and `tapl_get_settings(compact=false)` retain full administrative views. The next MCP policy lookup changes `policy_revision` only when delivered policy, guidance, execution settings or effective authoring policy changes. Search, Viewer and saved-catalog-only changes do not force a policy resend when the delivered source and client identity stay the same. Restart the affected host after changing its MCP/hooks integration; restart the Viewer service after changing its origin settings. Installation config merge/overwrite policies concern installation-time file updates, separately from runtime file selection; see [Installation](../getting-started/installation.md).

## Related pages

[Authoring detail](authoring-detail.md) · [SubAgents](subagents.md) · [Memory](memory.md) · [Search](search.md) · [CLI reference](../reference/cli.md)
