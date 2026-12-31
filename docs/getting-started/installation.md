# Installation

[Documentation](../README.md) · [한국어](installation.ko.md)

Install the TAPL executables for your platform, then [connect Codex or Claude Code](integrations.md). Package channel, client, and user/repository connection scope are separate choices. Both clients use the same executables. You can also [ask your agent to install and connect TAPL](integrations.md#ask-your-agent-to-install-tapl).

**We recommend upgrading to 10.x** for Codex and Claude Code. GitHub Latest, the standalone installers and the `taplctl` Homebrew formula follow the current stable line. See [Update](#update) for existing installations.

<a id="release-lines"></a>

### Staying on 3.x

Use [`maintenance/3.x`](https://github.com/qkdxorjs1002/tapl/tree/maintenance/3.x) only if you need the previous workflow. To install [3.7.0](https://github.com/qkdxorjs1002/tapl/releases/tag/3.7.0), substitute `3.7.0` for `TAG` in the [Linux pin example](#pin-a-release-or-return-to-stable) or run the [Windows entry script](#windows) with `-Version 3.7.0`. On Linux, use separate `TAPL_INSTALL_ROOT` and `TAPL_BIN_DIR` paths if you already have 10.x. The installer keeps a newer installation.

**A pin selects the installation version.** Without an override, `taplctl update` still checks Latest and `taplctl upgrade` can move 3.7.0 to 10.x. To stay on 3.x, select an exact published 3.x tag each time. On Windows rerun the entry script with `-Version`. On Linux you can also set the manifest for a single check or upgrade.

```sh
TAPL_INSTALL_MANIFEST_URL="https://github.com/qkdxorjs1002/tapl/releases/download/3.7.0/taplctl-install-manifest.json" taplctl upgrade
```

## Requirements

- Python 3.11+ with `venv`; the Homebrew formula uses `python@3.12`.
- SQLite with FTS5. Local semantic search also requires extension loading.
- Homebrew for a formula installation; `curl` for Linux installation.
- Windows 10/11 and PowerShell 5.1+ or PowerShell 7 for Windows installation.
- A browser for the optional Viewer; VS Code for the optional extension.

The TAPL wheel is platform-independent, but dependencies still need compatible wheels. Uncommon architectures, very new Python versions, and musl-based Linux distributions such as Alpine may need local build tools. Source development uses `uv`; see [contributing](../development/contributing.md).

### Automatic search setup

Official installers try to install missing local search dependencies and load SQLite's vector extension. They fetch the selected `search.model` (default `koen-e5-tiny-int8`) and tokenizer from pinned Hugging Face revisions. Only missing or invalid files are downloaded. Both files must match their SHA-256 hashes before use. Set `TAPL_MODEL_CACHE` to choose a cache location for the installer and runtime.

If the platform lacks compatible packages or setup fails, the installer warns and keeps the base CLI with full-text search. Required downloads, wheel integrity and base installation checks still have to succeed. Rerun the installer to retry. See [Search](../guides/search.md) for automatic indexing and manual recovery.

<a id="macos-with-homebrew"></a>

## Homebrew on macOS and Linux

Add the tap and choose **one** formula:

```sh
brew tap qkdxorjs1002/tap

# Stable
brew trust --formula qkdxorjs1002/tap/taplctl
brew install taplctl

# Optional rolling channel, including prereleases
brew trust --formula qkdxorjs1002/tap/taplctl-pre
brew install taplctl-pre
```

`taplctl` follows current stable releases. `taplctl-pre` also receives prereleases. Maintenance tags from 3.x update neither formula. `taplctl@pre` is an alias. Use the canonical formula name for trust and prefix lookup.

Both formulas provide `taplctl`, `tapl-mcp`, and `tapl-hook` and cannot coexist. Uninstall the current formula before switching, for example `brew uninstall taplctl`. Formulae use pinned release-hosted wheel bundles without resolving packages from PyPI at installation time.

Both formulas include semantic packages on Apple Silicon with macOS 14+ and on Linux x64 or ARM64 with glibc 2.28+. Intel Macs and older Linux systems use full-text search. Homebrew fetches declared resources before installation, so a download or checksum error at that stage can still stop the installation.

The formula keeps models in `$(brew --prefix)/var/tapl/models` across upgrades. If Homebrew's temporary home hides your settings, post-installation uses the default model. Explicitly running `taplctl install user` or `taplctl install repo` checks the model again using the target configuration. A dry run skips this step.

Homebrew has moved `taplctl-semantic` to `taplctl`. If the old Viewer service is running, stop it with `brew services stop taplctl-semantic` before migrating.

```sh
brew update
# Run only if Homebrew still lists taplctl-semantic as installed.
brew migrate taplctl-semantic
brew upgrade taplctl
```

Homebrew migration preserves TAPL settings and workspace databases. Restart the Viewer with `brew services start taplctl` if you used the service. Use the `taplctl` path when [refreshing client integrations](integrations.md).

## Linux

For both Codex and Claude Code, the standalone installer selects the latest stable release by default.

```sh
curl -fsSL https://raw.githubusercontent.com/qkdxorjs1002/tapl/main/install.sh | sh
```

The standalone installer checks the managed environment on each install. It tries a fresh environment when packages are missing. To skip optional setup, use the command below. Reinstalls and updates remember this choice. Rerun with `TAPL_INSTALL_SEMANTIC=1` to enable setup again.

```sh
curl -fsSL https://raw.githubusercontent.com/qkdxorjs1002/tapl/main/install.sh | TAPL_INSTALL_SEMANTIC=0 sh
```

The installer requires `curl`, Python 3.11+ with `venv`, and writable installation directories. It installs under `${XDG_DATA_HOME:-$HOME/.local/share}/tapl` and links the command in `${XDG_BIN_HOME:-$HOME/.local/bin}` by default.

Set `TAPL_INSTALL_ROOT` and `TAPL_BIN_DIR` to override those locations; otherwise the corresponding XDG variables apply. The script prints any required `PATH` export but does not edit shell startup files or connect either client. Apply the export and make it persistent if needed, then [connect your client](integrations.md#choose-a-connection-scope).

### Pin a release or return to stable

The Linux installer has no `-Pre` flag. Use the following command only if you want to pin a specific release. Replace `TAG` with a published taplctl release tag.

```sh
curl -fsSL https://raw.githubusercontent.com/qkdxorjs1002/tapl/main/install.sh | TAPL_INSTALL_MANIFEST_URL="https://github.com/qkdxorjs1002/tapl/releases/download/TAG/taplctl-install-manifest.json" sh
```

See [Update](#update) to move the pin to a newer release. To return to stable, run `unset TAPL_INSTALL_MANIFEST_URL` and rerun the default Linux installer above with the same installation paths. If your installed version is newer than stable, the installer keeps both the version and the pin. Rerun the installer once the stable version matches or exceeds the installed version.

## Windows

For either client, download the entry script from `main` and install the stable version.

```powershell
Invoke-WebRequest -UseBasicParsing https://raw.githubusercontent.com/qkdxorjs1002/tapl/main/install.ps1 -OutFile install.ps1
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\install.ps1
```

Or use Command Prompt:

```bat
curl.exe -fL https://raw.githubusercontent.com/qkdxorjs1002/tapl/main/install.cmd -o install.cmd
install.cmd
```

Installation is per-user without administrator access. The default root is `%LOCALAPPDATA%\tapl`, with a launcher at `%LOCALAPPDATA%\tapl\bin\taplctl.cmd`. Reopen your terminal to load the updated user `PATH`, then [connect your client](integrations.md#standalone-executable-paths).

### Channels and semantic dependencies

The `main` entry scripts select a release and download that release's installer asset. Release installer assets install their own version; they are not channel-selection entry scripts.

| Entry-script options | Selection |
| --- | --- |
| None | Latest stable release |
| `-Pre` | Newest published release, including prereleases; a newer stable release can also win |
| `-Version TAG` | Exact release tag |

`-Pre` and `-Version` cannot be combined. A tag uses `x.y.z` or `x.y.z-(alpha|beta|rc)N`, for example `2.14.0-beta1`. Replace `TAG` below with an actual release tag:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -Pre
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -Version TAG
```

```bat
install.cmd -Pre
install.cmd -Version TAG
```

Current Windows installers try local search setup automatically. The `-Semantic` switch remains for compatibility with older release installers. Windows ARM64 currently lacks a native `sqlite-vec` wheel. The Unix-socket `searchd` daemon is unavailable on Windows. Local search on x64 and full-text search work without the daemon.

### Reinstall or remove Windows executables

Use the downloaded entry script, with the release/channel options you intend to keep:

| Action | PowerShell | CMD |
| --- | --- | --- |
| Reinstall | `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -Reinstall` | `install.cmd -Reinstall` |
| Remove executables | `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -Uninstall` | `install.cmd -Uninstall` |

`-Reinstall` and `-Uninstall` cannot be combined. To switch releases, including a downgrade, run the entry script with `-Version TAG`; add `-Reinstall` when reinstalling the same release. Reinstall examples without a channel flag use the stable default.

Before removing executables, [disconnect each installed client and scope](integrations.md#disconnect-or-reconnect) and close apps using TAPL and any open Viewers. If Windows reports a file in use, retry `-Uninstall` after the [shared daemon](../reference/mcp.md#shared-daemon) exits. The daemon waits 60 seconds after the last disconnect and longer if background work is still running.

Removal preserves TAPL settings, workflow databases, and unrelated files. Legacy installations without a file inventory require `-Reinstall` first. Modified managed files stop removal for inspection.

`TAPL_INSTALL_ROOT` and `TAPL_BIN_DIR` override installation and launcher directories. `TAPL_INSTALL_MANIFEST_URL` selects a custom manifest; a release installer still requires a manifest for its own version. The installer verifies the manifest and wheel SHA-256 before use.

The TAPL UUID is stored in `~/.tapl/installation_id` and survives executable removal, `--purge-config`, and `--purge-db`. See [Local identity and shared history](../guides/storage.md) for reinstalls and existing database migration.

## Update

For standalone installations on Linux and Windows, run `taplctl update` to check for a newer release. Run `taplctl upgrade` when you want to install it.

**When moving from 3.7.0 to 10.x**, run these commands from a connected workspace. The old updater switches the CLI and refreshes the managed skill. Run `taplctl doctor` with the new CLI before restarting the client so MCP and hooks point to the new environment. For other repositories with their own connections, run the last step in each repository.

```sh
taplctl update
taplctl upgrade
taplctl doctor
```

`update` leaves the installation and index unchanged. `update --check` has the same effect. If a script used `taplctl update` to install releases, change that step to `taplctl upgrade`.

Both commands check the latest stable release for stable and pinned installations. Windows `-Pre` checks the most recently published release, including prereleases. `TAPL_INSTALL_MANIFEST_URL` takes precedence when set. Use the Windows entry script to change channels. A newly published 3.x maintenance release can also appear in the Windows `-Pre` channel. Keep the stable default for 10.x.

`upgrade` checks again and installs only a higher version. For a Windows `-Version` install or a Linux install pinned to an official release URL, a successful upgrade pins the newly installed version. The next `update` can still report a newer release.

The installer verifies the installation metadata, manifest and wheel SHA-256. It retries search setup even for older base-only installations unless you opted out on Linux. A nonfatal setup problem adds `warning` to the upgrade result.

On Windows, `taplctl upgrade` downloads the release wheel, installs it with its dependencies into a fresh virtual environment and checks it before switching the launcher. TAPL itself comes prebuilt. Dependency installation and search setup can take longer than the wheel download.

TAPL ships the `tapl-subagents` skill for Codex. Once `taplctl upgrade` activates a new release, it refreshes managed copies from that package in the connected user scope and current repository. Local edits are preserved. A failed skill refresh adds a `warning` to the upgrade result and can retry at the next automatic refresh.

Starting with the 10.x updater, a successful upgrade also refreshes existing Codex and Claude Code connections owned by the standalone installation in your user scope and current workspace. It keeps the hook mode and does not scan other repositories. If a warning mentions client refresh, run `taplctl doctor` in the affected workspace. Homebrew and other connected workspaces refresh when the new MCP or hook runs. See [automatic refresh](integrations.md#automatic-refresh).

For Homebrew, update the installed formula instead:

```sh
brew update
brew upgrade taplctl
# Use taplctl-pre if that is your installed formula.
```

Use the original installation method for source checkouts. During Homebrew upgrade/reinstall, the formula attempts to restart its Viewer service only if already running. A fresh install or stopped service remains stopped. Manually started MCP stdio and `searchd` processes are not restarted. When upgrading from a version without `taplctl viewer status`, follow the [Viewer service transition](../guides/viewer.md#run-as-a-homebrew-service).

For automatic first indexing, incremental updates and manual checks, see [Search indexing](../guides/search.md#semantic-dependencies-and-index).

Existing opted-in Codex and Claude Code integrations refresh when the Agent backend opens a workspace and on hook entry when the version or shipped templates change. Refresh preserves settings and hook mode, leaves omitted settings unset, and migrates known obsolete keys. Repeating `taplctl install` is normally unnecessary after an update; restart your coding client to reload host configuration. See [refresh boundaries](integrations.md#automatic-refresh).

Run `taplctl config upgrade` to check for a pending [behavior profile choice](../guides/configuration.md#behavior-instruction-profiles). Resetting all settings is unnecessary.

## Verify and continue

```sh
taplctl --version
taplctl doctor
```

`doctor` reports the runtime, SQLite capabilities, optional dependencies, configuration, and selected database. Missing semantic dependencies do not prevent full-text use. Run it in the intended workspace; it may initialize workspace state and refresh existing integration.

- [Quick start](quickstart.md): connect and complete your first task.
- [Agent integration](integrations.md): scopes, executable paths, hook trust, and disconnection.
- [CLI reference](../reference/cli.md): management options.
- [Troubleshooting](../guides/troubleshooting.md): installation and connection diagnosis.
