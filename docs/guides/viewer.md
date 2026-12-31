# Viewer and services

[Documentation](../README.md) · [한국어](viewer.ko.md)

The browser Viewer shows active RUNs, plans, tasks, approvals, findings, archives, history search, and associative memories from a local TAPL workspace. Memory lists, searches, details, and original sources are read-only; ask the agent explicitly to edit or delete a memory.

The browser and VS Code Viewers list Codex and Claude Code RUNs together, including RUNs in the same database. Select a RUN tab to open that exact source database and RUN ID. Codex keeps its raw session ID, Claude Code keeps `claude-code:<native-session-id>`, and legacy RUNs can have an empty owner. This requires no database migration. See [Claude Code session ownership](../getting-started/claude-code.md#hooks-and-session-ownership).

The Viewer reads the folder's `tapl-*.db` files together and preserves the source database through details and refresh. Peer RUNs are viewable but cannot be discarded. Read-only discovery does not create a UUID. See [Local identity and shared history](storage.md).

## Open a workspace

From the initialized working folder:

```sh
taplctl viewer
# tapl viewer: http://127.0.0.1:8000

# Use another port if needed:
taplctl viewer --port 9000
```

Open the printed URL in your browser. TAPL runs one browser Viewer in each local OS environment, even when startup requests specify different ports or workspaces. If a Viewer is already running, `taplctl viewer` prints its address and exits. Run `taplctl viewer status` to see the address and how it was started.

| Started by | How to stop it |
| --- | --- |
| `taplctl viewer` | Press `Ctrl+C` in the starting terminal or run `taplctl viewer stop` as the same user. |
| `brew services start taplctl` | Run `brew services stop taplctl` for the formula that started it. |
| Codex or Claude Code's `tapl-mcp` | Close the last connected Agent session and any active browser tabs. |

The Viewer listens on `127.0.0.1`. For a new CLI start, it selects `.tapl/tapl-{UUID}.db` in the starting folder, without searching parent folders. A child directory is a separate workspace when initialized there.

If the starting folder has no database, choose a folder containing `.tapl/tapl-{UUID}.db` on the page. The browser remembers its last successful selection. This is useful when a login service starts outside your repository. Selection does not initialize a folder; use `taplctl init --workspace-root /path/to/workspace` first. There is no Viewer `--workspace` option.

The workspace picker lists subfolders, including hidden folders. Click a folder to enter it, use the first **../** row to go to its parent or **Home** to go home, then choose **Open workspace** for the current folder. It starts at the selected workspace, or the server's starting folder when no workspace is selected. Paths refer to the computer running the Viewer server, including when the page is opened through a proxy. The path field and **Go to folder** remain available as shortcuts. Browsing does not create or initialize folders, and a folder without a TAPL database cannot be opened as a workspace. Permission and missing-folder errors leave the current workspace intact; navigate back or try another path. Folder listing requests require an allowed HTTP `Origin`, like settings requests.

RUN tabs open the selected RUN's records. Archives and history let you revisit earlier work, and the memory view links reusable cues to their original evidence.

When `tapl_summarize_run` first needs a RUN link, the [shared daemon](../reference/mcp.md#shared-daemon) reuses a running Viewer or starts its own HTTP listener in the same process. Tool discovery and VS Code alone leave the browser Viewer stopped. A CLI or Homebrew Viewer keeps its original owner.

After the last Agent disconnects, the automatic listener waits for active HTTP requests to finish. Opening the page or polling for revisions keeps it available for another 45 seconds. A visible tab polls periodically. A hidden tab can stop polling and lose its connection.

The agent can share a `viewer_url` for a workspace and RUN. This link uses the running Viewer’s actual port. Open it on the same host. A missing RUN leads to the workspace overview. The link applies to the current tab without changing the remembered selection. Recording continues if the Viewer is unavailable. [Direct answers](../concepts/workflow.md#direct-answers) leave no separate RUN to open.

On Windows, automatic Viewer startup runs without opening a terminal window. After upgrading TAPL, reconnect any agent sessions still using an older MCP process to pick up the new launcher.

## Navigate the Viewer

### Product tours

On first use, an invitation appears on Current RUN after a TAPL workspace is ready. It closes when you click elsewhere in the Viewer. **Quick start** uses an example RUN to show how to choose a RUN, read PLAN and TASK cards, use automatic following, search records, and find the source of a saved memory. Tours use built-in examples, including in workspaces with no RUNs or saved records. Use **Next** or **Previous** to move through the guide and **Esc** to close it. Closing or completing a tour returns you to the page and RUN you were viewing.

Use the **TAPL Help** question mark next to the theme button to replay Quick start, view recent changes, or open guides for blocked tasks, references, and display settings. **Later** hides the invitation until the next page load. Completing it or choosing **Don’t show again** records that choice. The browser remembers choices for the current address and port. VS Code keeps its own choices in your profile.

After loading a newer Viewer build, the invitation shows up to three applicable features introduced since the last recorded build. The **What’s new** entry displays the version covered by the guide. The release link at the bottom can announce a version before you install it.

The current build version stays small at the bottom center. The browser and the installed Viewer in VS Code display the `taplctl` release version. The bundled compatibility Viewer in VS Code displays the extension version. When a newer stable release is available, the footer shows `vCURRENT → vLATEST` with a soft ambient glow. Each version links to its own GitHub release. System reduced-motion preferences keep the glow static.

The installed Viewer checks GitHub Latest for stable ctl updates. The bundled compatibility Viewer checks published stable `viewer-*` releases. Both use the public GitHub API without authentication while the document is visible, including when another window has focus. Successful checks are cached for one hour. Failed checks retry after at least five minutes. Hidden pages defer checks until visible. Offline or blocked requests keep the current version link and any previously confirmed update. After updating the package, reload the browser page or close and reopen the VS Code dashboard. [Release channels](../development/releases.md#tags-and-injected-versions)

When available, **Back** floats at the top right of the content area and stays in place as settings or record details scroll. It returns through the existing page history and supports keyboard activation. The browser Viewer and the installed Viewer in VS Code keep up to 20 recent page snapshots in memory for navigation.

The RUN bar stays fixed. Desktop navigation starts as an icon rail: hover or keyboard focus expands labels over the page. Leaving the panel delays collapse by 0.6 seconds and returning cancels it. Clicking outside collapses an unpinned panel immediately, including during this delay; clicks inside the sidebar or Explore flyout do not. The rightmost pin control after the theme control keeps it expanded and reserves page width. Pinning is remembered separately from RUN preferences. The collapsed rail shows icons without count badges. Expanded navigation shows full counts with units; tooltips and accessible names retain the full count. The sidebar scrolls independently on short screens; narrow windows use the navigation drawer. The Current RUN canvas pans instead of scrolling the page. In the web Viewer, the folder icon beside the Workspace heading opens a folder-selection modal. Cancel, invalid paths and selecting the same folder preserve the current RUN, page, filters and scroll; a validated different folder resets workspace-specific navigation. Theme and pin controls sit beside the text brand. Choose the UI language in Management → Settings; stored records keep their original language. The theme button changes only TAPL's local light/dark appearance and remembers the choice. In VS Code, its colors continue to derive from the editor's current palette; see [VS Code appearance](vscode.md#commands-and-settings).

Mindmaps keep rendering and following updates while visible, even when another window has focus; no click is needed to resume updates. Motion pauses when the document is hidden or the map is outside the viewport, and resumes when visible again. Visibility follows the browser or editor host's reported state. Timing-only updates keep the existing layout; changes to titles, states and relationships still update it. Opening a node uses its latest record content.

- **Current RUN** shows the RUN → PLAN → TASK workflow and the agent's memory/history references. It includes every TASK state; a TASK without a valid parent PLAN connects directly to RUN. The RUN shows integer completion, PLANs show completed/total counts, and PLAN/TASK nodes open the original details.

  A TASK card shows a small agent icon and the model recorded for its delegated execution. Hover over the model to read the full value, including reasoning effort when recorded. **Inherited model** means the execution inherited its model setting.

  Memory cards sit below the workflow on the left, and history cards sit on the right. As either group grows, its cards spread outward across more columns.

  Memory/history cards use separate theme-aware purple/orange accents. Results without an opened original remain unconnected; original reads establish only exact source-qualified relationships. References explicitly reused from earlier RUNs in the same conversation show **Used** and connect to this RUN. Existing cards and exact connections are reused once per source identity; search-only or unused past lookups are not carried over. A memory links to its original only when the pointer matches an opened record. Connections select the left, right, top, or bottom side from relative node positions, then move only within its central 35% (32.5%–67.5% of the side length). This also applies to reference branches below the RUN. Facing endpoints are selected together across a clear horizontal or vertical gap, preferring the shorter pair. Curve handles stay inside that gap so nearby PLAN/TASK columns connect through their facing sides without bending into sibling cards. Multiple lines on one side spread evenly across its central 35%, ordered by the opposite nodes; single lines retain their natural projection. Static slots persist during pointer motion, and graph changes recalculate them. Reference reads leave TASK progress and executing-edge flow unchanged. Memory/History count buttons jump to their cards and turn following OFF. Cards open the existing details; Back returns to the owning RUN. See [Agent lookup traces](memory.md#agent-lookup-traces) for recording limits.

  Active RUNs start with automatic following ON. On pointer hover or keyboard focus, the button tooltip shows **Turn off automatic following** when ON and **Turn on automatic following** when OFF. It centers and adjusts zoom to frame **In Progress** TASKs together with their actual parent PLANs and the RUN, keeping concurrent work visible and limiting enlargement for readability. If no TASK is in progress, it follows **In Progress** PLANs; if none are in progress, it follows **Draft** and **Finalized** PLANs, including before any TASK exists. Without a matching PLAN or TASK, it follows the RUN alone. The RUN stays in view with the selected branches; reference cards do not expand the automatic follow target. Turning it ON recenters immediately, and record updates or viewport resizing refresh the target. Hovering or clicking a node keeps following ON.

  Drags, two-finger or wheel pans, and pinch zooms bend the view softly, with resistance increasing over a long elastic stroke. Releasing early returns smoothly to the follow target; a new gesture during return starts from the visible position, and a remaining pinch finger keeps the current view. Pulling far enough turns following OFF and continues into free navigation without a jump. Release depends on gesture distance or scale, with no hold-time requirement. Continuous gestures accumulate movement, while separate small gestures start fresh so incidental trackpad motion keeps following ON. Toolbar zoom and keyboard camera controls turn following OFF immediately; use the follow button to resume. The camera and ON/OFF choice are remembered per source database and RUN during detail visits and RUN switches in the same page session. Reloading starts active RUNs with following ON again; archived or ended RUNs have no automatic following or follow button.

  Archived RUNs open with the full mindmap fitted to **Current RUN**, including any reference cards. The map refits while the full view is active and the available space changes. After panning or zooming, use **Fit all** or press **Escape** on the map to restore the full view.

  Return motion has a small elastic rebound before settling. Live updates in the same RUN preserve ongoing gestures and return motion; after a gesture ends, the view follows the latest RUN, PLAN, and TASK positions.

  While following, two-finger panning compensates accelerated input and responds without extra camera easing. Its corrected release distance uses the same threshold as click dragging, so a moderate continuous push switches following OFF and keeps the view at that position. Before release, an input pause triggers the usual elastic return even if a finger remains on the trackpad. Remaining scroll inertia starts the elastic return instead of stretching the view further or releasing following. A new stroke resumes from the visible position. Browsers with a [wheel momentum signal](https://w3c.github.io/pointerevents/#interface-wheelevent) use it directly; others estimate inertia from sustained deceleration, so the feel can vary by device.

  While following is ON, the selected TASKs or PLANs and their ancestor paths stay highlighted as on hover, using the same priority as the camera target and falling back to the RUN. Automatic highlighting does not extend to descendant or sibling TASKs, including pending TASKs under a selected PLAN. Direct hover or keyboard focus takes priority, and leaving restores the automatic highlight. With following OFF or an archived or ended RUN, only direct hover/focus highlights items. Highlighting includes both the executing glass tube and travelling light without restarting the flow. Idle paths remain still.

  Drag or two-finger scroll pans both axes; pinch or Ctrl+wheel zooms around the gesture position, and Shift+wheel pans horizontally. Arrow keys and +/− work; On an active RUN, Escape or **Center view** turns following OFF and returns to a readable RUN-centered view. Pan limits and minimum zoom follow actual node bounds and viewport size to prevent distant empty-space travel. Clicking or dragging does not draw a canvas focus outline; keyboard focus remains visible. Nodes and connectors respond together to the pointer; motion is enabled by default and follows the system reduced-motion setting.
- **Settings**, beneath Management, edits all CLI-supported preferences and the Viewer language. Save changes or confirm a reset to defaults; the selected workspace controls the target file. See [Viewer settings](configuration.md#viewer-settings).

- **Task profiles** can have empty model candidates. The host then uses the supported part of your allowlist. Under **Behavior instruction profiles**, 10.x follows six defaults. An optional profile switches to a fixed list. For a [legacy upgrade](configuration.md#behavior-instruction-profiles), compare the six defaults, fixed ten and original nine before saving.
- **TASK status** filters the full TASK list. Selecting a TASK opens its detailed page; **Back** returns to the preceding filter, query, scroll and focus.
- **Explore** opens one PLAN, TASK or FINDING list to the right on hover or click. Its list scrolls independently. Keyboard users can open it with Enter or Right Arrow and close it with Escape.
- **Record search** starts with all records and collapsed RUN groups. Switch between all records and the selected RUN, or grouped and flat results. With no query, grouped results include empty RUNs and RUNs whose records are on other pages. Group labels use up to 160 characters of the request summary. Open the source RUN for the full summary. See [Search](search.md#browse-records-in-the-viewer).
- **Associative memory** places the workspace at the center and branches through sources, memories and cues in all directions for the current results page. The center groups results from connected databases without changing their actual provenance. Shared sources and identical normalized cues join branches. Select a memory for details, a source for its original record/RUN, or a cue to search. It keeps direct pan, pinch, keyboard and reduced-motion controls without automatic following; returning restores the workspace/query/page camera. Search, pagination and diagnostics stay available. See [Memory](memory.md#read-memories-in-the-viewer). The Debug control sits beside Management.

The top bar lists unarchived RUNs. Each tab keeps its title on the first line and its slug or short RUN ID on the second at every screen size, truncating long values within the tab. When the RUN you are viewing is archived, the Viewer keeps its final state in a temporary read-only tab at the right. The next RUN in that agent session automatically replaces the temporary tab. Opening an archived source from records or memory also opens a temporary tab. Its **X** closes the tab and returns to the previous screen outside that temporary RUN; you can also focus the tab and press **Delete**. If no previous screen remains, the Viewer opens an available active RUN. With no active RUNs, closing an automatically opened archive tab returns to **Current RUN**. A tab opened from records or memory falls back to all records when there is no previous screen or active RUN. When **Current RUN** is empty, a newly started RUN is selected automatically. Closing a tab never archives, discards or deletes its RUN. Selecting another RUN also removes the temporary tab. Source database and RUN ID remain paired during navigation. Internal links provide Back. Clicking the already selected RUN tab preserves its page and return trail; switching RUNs, direct sidebar navigation and reload clear the trail. Per-RUN filters and theme/language choices persist separately from that trail.

Page, RUN, source and detail changes use brief transitions without replaying them on polling or filter edits; menus and dialogs also ease in and out, while system reduced motion removes animations and transition waits.

Both maps keep every node available for keyboard navigation. Pointer motion updates nearby nodes and their connectors. In an active RUN, layered glow surrounds light traveling inside glass-like connection channels only toward **In Progress** records and along their ancestor paths; hovering another record does not start its flow. Other states, ended RUNs and associative memory links do not carry moving light. Moving light is limited to 24 visible executing connections at 30 frames per second. Stationary node/connector geometry is reused, and decorative work stops when the map is hidden or system reduced motion is enabled. Camera movement retains its separate frame rate.

Repeated snapshots reuse unchanged map data and viewport geometry. Record content still updates immediately; changes to layout, connections or execution rebuild the affected viewport caches. Camera movement checks only executing connections for moving light.

## Read details and structured fields

Open a PLAN to see **Requirement coverage** for each ID, version, status, required method and linked tasks. An omission from the latest snapshot is marked separately. Open a related TASK to compare **Planned verification**, the current verification text and **Recorded evidence** with the actual method and environment. **Recorded before the blocker** identifies evidence eligible for evaluation on a Blocked task. Check the PLAN for the current verdict. Older records without these fields retain their original view.

PLAN, TASK and FINDING details use a reading column with a separate properties rail. PLAN purpose, requirements, approach, scope, sequence, risks, validation and approval needs appear when recorded. PLAN has no separate Content section; original body text remains inspectable in collapsed additional fields. TASK goal, action, result, verification, blocker and next action are likewise visible; FINDING content and impact remain readable. Related-record links use actual references within the source RUN. Generated TASK Markdown that exactly repeats structured fields is shown once.

Ownership, timestamps, status, source database and parent PLAN belong in properties. Additional/custom/execution fields use vertical nested entries with expandable objects and arrays, rather than serialized JSON blocks. Zero, false, null and empty containers remain distinguishable. The same field presentation is used in memory and diagnostics.

In VS Code automatic theme mode, the shell, both maps, status indicators, controls, dialogs, tooltips and reading surfaces follow the host's current colors, including live theme changes. General boundaries use the host's editor/surface border color without extra transparency; older themes fall back to sidebar, panel or editor-group borders. Inputs, popups and tooltips use their corresponding border tokens. Keyboard focus and high-contrast boundaries remain distinct. See the [VS Code theme color reference](https://code.visualstudio.com/api/references/theme-color). A local light/dark choice keeps the host palette's hue and adapts brightness when needed; see [VS Code appearance](vscode.md#commands-and-settings).

Icon-only controls have short localized hover/focus tooltips. Status labels retain text and distinct indicators and follow the host semantic colors. Deferred PLANs display **Deferred** in English and **보류** in Korean, including in archived RUNs. The built-in palettes use slate for pending, blue for in progress, terracotta for blocked, green for completed and violet for skipped. Diagnostics show hook events chronologically with expandable payloads. Loading, errors and unsupported capabilities remain inside the fixed shell.

## Database access and protected services

Saving settings also requires write access to the selected configuration file and its directory; database records keep the read-only access below.

Viewer data requests open the selected database with SQLite `mode=ro` and `query_only`, using a read transaction per connection. They do not create a database, change journal mode, migrate the schema, or update metadata. A service can start without `~/.tapl/tapl-{UUID}.db`; do not require it in a startup check. A successful page load or `revision` response confirms the web server or file metadata, not that SQLite queries succeed.

The database must match the installed TAPL schema. If migration is required, run this outside the protected Viewer service, with write access to the database directory, then refresh:

```sh
taplctl --db /path/to/history.db init
```

This command can create migration backups beside the database. A newer-than-supported schema requires upgrading TAPL instead; the Viewer never downgrades a database.

For systemd services using `ProtectSystem=strict` or `ProtectHome=read-only`, the service user needs read and directory traversal access to the workspace. SQLite WAL databases also need readable existing `tapl-{UUID}.db-wal` and `tapl-{UUID}.db-shm` files, or permission to create them in the database directory. With usable sidecars, the Viewer reads committed WAL changes while another process writes, without taking a database write lock. Uncommitted changes stay invisible.

When all writers close, SQLite can remove the sidecars. A WAL database without them can therefore fail in a fully read-only directory. Keep a trusted writer connection open with usable sidecars, or allow writes only to the selected `.tapl` directory with systemd `ReadWritePaths=/path/to/workspace/.tapl`. Do not create sidecars by hand or use `immutable=1` against a live database: it bypasses SQLite's change detection and can miss committed WAL data. See [SQLite's read-only WAL requirements](https://www.sqlite.org/wal.html#read_only_databases).

Confirmed [RUN discard](#discard-a-run) uses the separate write API and still needs directory write access. A service with only read access can inspect records but cannot discard RUNs. Optional semantic search may also need its model cache; see [Search](search.md) for provider configuration and BM25 fallback.

## Discard a RUN

Select the RUN tab, then choose **Management → Discard RUN** in the sidebar. In the dialog, type or paste the **full RUN ID** exactly as displayed. This is the RUN identifier, not `PLAN-001`, a session ID, or a shortened hash. Confirmation remains disabled unless case and whitespace also match. Cancel or Escape changes nothing.

After confirmation:

- The selected RUN and all queued RUNs with the same owner and split group are processed together, whether or not they have dependency links.
- Each RUN with retained work is force-archived with its plans, tasks and findings; each truly empty RUN is deleted without an archive. Results, execution history, memories and retained references count as records to preserve.
- Active database executions and batches are cancelled, and task timers stop. No queued RUN starts automatically.
- Other sessions and unrelated requests remain unchanged. An external agent process continues running; discard only changes TAPL state.

Discard is available for RUNs in the local database. The browser requires an allowed `Origin` and verifies the selected workspace, RUN, owner, and confirmation. In VS Code, availability also depends on whether the connected server advertises the Viewer discard tool. See [VS Code capabilities](vscode.md#shared-viewer-and-capabilities).

## Run as a Homebrew service

Start the formula you installed. If CLI or MCP already owns the Viewer, the Homebrew service reports that address and exits. Stop the existing Viewer first if you want Homebrew to manage it.

```sh
brew services start taplctl
# Rolling channel: taplctl-pre
brew services restart taplctl
brew services stop taplctl
```

When upgrading from a version without `taplctl viewer status`, stop the old Viewer before upgrading. For Homebrew, use `brew services stop taplctl` before the upgrade and `brew services start taplctl` afterward to load the new service definition. On later upgrades, the formula attempts to restart a running service. Opening a workspace after an upgrade can trigger a background semantic index rebuild. See [Search indexing](search.md#semantic-dependencies-and-index).

The semantic formula does not preload a search daemon. On Unix, start it separately when wanted:

```sh
taplctl searchd start
taplctl searchd status
```

`searchd` uses Unix sockets and is unavailable on Windows. Optional local semantic search can run on Windows without that daemon; BM25/full-text search remains available. See [Search](search.md).

## Reverse proxies and tunnels

When a trusted proxy or tunnel exposes the Viewer under another browser origin, allow that exact origin:

```sh
taplctl viewer --allowed-origin https://tapl.example.com
```

For a persistent Homebrew service, edit the effective configuration and restart the matching formula:

```toml
[viewer]
allowed_origins = [
  "https://tapl.example.com",
  "https://tapl.internal.example",
]
```

```sh
brew services restart taplctl
```

An origin contains only an HTTP(S) scheme, host, and optional port; paths, credentials, queries, fragments, and wildcards are not accepted. Repeat `--allowed-origin` for multiple values. CLI and configured origins are combined with the local origin when the Viewer starts. For a proxy, start it from the CLI or the service, since automatic MCP startup allows loopback origins only. This permits requests from those browser origins; it does not enable general CORS or change loopback binding. The proxy must provide authentication and TLS before exposing access to local workflow data.

## Verification and related pages

The browser and VS Code use the same React screens and protocol types. Browser HTTP origin/workspace checks are covered in `tapl/tests/test_viewer.py` and `test_viewer_discard.py`; database permissions, schema compatibility and WAL snapshots are covered in `test_viewer_readonly.py`. Discard lifecycle checks are in `test_run_discard.py`. Shared UI confirmation and routing checks live in `vscode-extension/tests`.

- [VS Code extension](vscode.md) for editor workspace routing and prerequisites.
- [Configuration](configuration.md) for configuration scope and effective values.
- [Troubleshooting](troubleshooting.md) for missing workspaces, ports, and origin errors.
