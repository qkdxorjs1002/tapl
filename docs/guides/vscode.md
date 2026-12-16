# VS Code extension

[Documentation](../README.md) · [한국어](vscode.ko.md)

TAPL Workflow Viewer adds active-work and archive trees, history search, and a dashboard to VS Code. It uses a workspace-specific MCP connection to the [shared daemon](../reference/mcp.md#shared-daemon) when available. A running browser Viewer service is not required.

Select Codex and Claude Code RUNs from the same dashboard, including RUNs stored in one database. RUN selection, shared history results, and details preserve their database source. See [Viewer](viewer.md).

## Install and open

You need VS Code **1.90+**, an initialized workspace containing `.tapl/tapl-{UUID}.db`, and a reachable `tapl-mcp` executable. Follow [Installation](../getting-started/installation.md) and [Agent integration](../getting-started/integrations.md) first.

Install `paragonnov.tapl-workflow-viewer` from Marketplace, or download a `.vsix` from a `viewer-*` entry in [GitHub Releases](https://github.com/qkdxorjs1002/tapl/releases) and run **Extensions: Install from VSIX…**. Open the initialized folder, select **TAPL** in the Activity Bar, then run **TAPL Workflow: Open TAPL Dashboard**.

Starting with extension **2.26.0** and `taplctl` **2.27.0**, VS Code loads the dashboard from the `taplctl` installation that provides the selected `tapl-mcp`. After updating `taplctl`, close and reopen the dashboard to load the new Viewer. If that installation has an older ctl, an unsupported protocol, or missing Viewer assets, the extension uses its bundled compatibility Viewer.

The dashboard uses the workspace opened in VS Code and has no workspace-change button or folder-selection modal. Folder selection inside the Viewer is available only in the [browser Viewer](viewer.md#navigate-the-viewer).

With `viewer.mcp_path` empty, the extension looks for `tapl-mcp` on the extension host's `PATH` (`tapl-mcp.exe` on Windows) and checks these installation locations.

- For **Homebrew**, the extension checks the host's `HOMEBREW_PREFIX` if available and common bin directories, including `/home/linuxbrew/.linuxbrew/bin` on Linux and `/opt/homebrew/bin` and `/usr/local/bin` on macOS.
- For **standalone installs on Linux and Windows**, the extension reads `install.json` and uses the MCP executable in the active installation. It checks the host's `TAPL_INSTALL_ROOT` if set and the default installation root for that platform. The Linux default is `${XDG_DATA_HOME:-$HOME/.local/share}/tapl`. The Windows default is `%LOCALAPPDATA%\tapl`.

For a custom installation outside these locations, set `viewer.mcp_path` to the full executable path.

```toml
# .tapl/config.toml (or ~/.tapl/config.toml)
[viewer]
mcp_path = "/absolute/path/to/tapl-mcp"
layout = "auto"
language = "auto"
```

## Commands and settings

| Command ID | Command Palette label | Purpose |
| --- | --- | --- |
| `taplWorkflow.refresh` | Refresh Workflow Views | Refresh trees and the open dashboard. |
| `taplWorkflow.openOverview` | Open TAPL Dashboard | Open the workspace dashboard. |
| `taplWorkflow.openArchive` | Open TAPL Archive | Open the selected archive tree entry. |
| `taplWorkflow.search` | Search TAPL Workflow | Search earlier workspace records. |
| `taplWorkflow.showTour` | Show Product Tour | Open the Viewer and its help menu. |

Labels above are the English labels under **TAPL Workflow**; the UI also supports Korean.

**Show Product Tour** opens the same help menu as the Viewer’s question mark. Tour choices are remembered in the current VS Code profile across workspaces. See [Product tours](viewer.md#product-tours).

| Setting | Accepted values | Default |
| --- | --- | --- |
| `viewer.mcp_path` | Command name or executable path | Empty string: automatic discovery |
| `viewer.layout` | `auto`, `small`, `medium`, `large` | `auto` |
| `viewer.language` | `auto`, `ko`, `en` | `auto`: follow VS Code's display language |

Manage these fields in the [TAPL configuration file](configuration.md#workspace-and-file-selection), rather than VS Code settings. Native TOML bootstrap reads them before MCP starts, including a custom executable. Saving applies language/layout; external file edits also refresh the Viewer. Workspace-defined and workspace-relative executables respect Workspace Trust. If an invalid MCP path prevents connection, edit the file directly or run `taplctl config unset viewer.mcp_path` to restore discovery.

TAPL's sun/moon button switches only its own local light/dark appearance. VS Code retains its chosen theme and settings. Initially TAPL follows the host's appearance; a local choice is remembered across reloads and workspace changes. The browser Viewer also keeps its appearance choice local.

TAPL continues to follow VS Code's live color palette. A matching light/dark appearance uses the native colors and border roles unchanged. For the opposite appearance, TAPL derives readable surfaces, text and boundaries from those colors while retaining their hue and the native primary-button color pair. High-contrast boundaries remain distinct. A host theme change updates the palette while preserving the selected TAPL brightness. See [theming webview content](https://code.visualstudio.com/api/extension-guides/webview#theming-webview-content).

## Workspace and session routing

The initial target is the first VS Code workspace folder. Change folders in VS Code. The extension resolves the executable and database for the selected folder, then starts `tapl-mcp` there with `TAPL_MCP_MODE=viewer`. A compatible launcher supplies a single-use Viewer ticket and exits after handing the connection to the extension. Older installations keep the stdio process.

Concurrent requests for a folder share a connection. Removing the folder or leaving its connection idle for 60 seconds retires it after pending requests finish. The next request can reconnect. Agent connections continue to use their host hook session rules. See [Viewer stdio tools](../reference/mcp.md#viewer-stdio).

Connections are pooled by workspace. Database and WAL events are coalesced for two seconds, then checked for a changed database or WAL with data frames. SHM bookkeeping and empty WAL creation/removal do not reload the screens. Overlapping refresh requests are combined; a change during a read schedules a follow-up check. Visible Viewer panels keep loading updates even when the VS Code window has no focus. Hidden panels defer data loading and coalesce pending changes into one catch-up refresh when visible again; focusing or clicking the window is not required. **Refresh Workflow Views** still forces a reload.

Changing the executable invalidates connections. Changing workspace resets the dashboard route. The dashboard remembers the selected source database and RUN ID for each workspace. A stale read cannot overwrite a newer navigation or workspace selection. The webview retains compact UI preferences and navigation state and fetches screen data from TAPL on reload.

## Shared Viewer and capabilities

The browser and extension share React screens, CSS, and protocol types. The VS Code host supplies the open workspace, editor theme, Activity Bar, and command palette. The browser supplies HTTP and local folder selection. Both provide memory list/search/detail and original-source navigation. Memory editing and deletion require an explicit agent request.

The extension discovers the server's supported tools when it connects. Earlier servers with `tapl_get_run` can still open exact RUNs. **Management → Discard RUN** requires an eligible local RUN and a server that advertises `tapl_viewer_discard_run`. The dialog requires the full matching RUN ID and explicit confirmation. See [Discard a RUN](viewer.md#discard-a-run).

The shared [Viewer navigation guide](viewer.md#navigate-the-viewer) describes the Current RUN and workspace-centered memory relationship mindmaps, fixed RUN tabs, collapsible icon navigation with pinning and hover expansion, Explore flyouts, per-RUN TASK filters, record browsing and Back. `small` uses a navigation drawer. Other layouts retain the fixed shell when width permits. The record library and memory screens require their corresponding server capabilities.

Open **Management → Settings** to edit, save or reset all `taplctl config` preferences; language selection also lives there. The MCP server must support the settings tools. Older versions show an update notice. See [Viewer settings](configuration.md#viewer-settings) for file scope, revision conflicts and reset behavior.

## Validate or diagnose

Run **Developer: Show Running Extensions** to check activation. Verify the executable path, restart VS Code if needed, then use **Refresh Workflow Views**. For source changes, run from `vscode-extension`:

```sh
npm run test:host
npm run compile
```

Host tests cover executable discovery, workspace routing, refresh/navigation, session and memory views, execution timing, and confirmed discard. Compilation bundles the extension and shared webview and syncs browser assets. See [Contributing](../development/contributing.md) for dependency setup and [Troubleshooting](troubleshooting.md) for reports.
