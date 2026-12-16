## Share the TAPL backend from VS Code

With taplctl 3.4.0, the extension connects directly to the shared daemon using a single-use, workspace-specific Viewer ticket. The launcher exits after the handoff. Older installations continue to use stdio.

- Concurrent requests for the same folder share one connection. Removing a folder or leaving a connection idle for 60 seconds releases it after pending requests finish.
- Reopening the dashboard waits for the previous connection to close. The extension protects pending writes during the transition.
- The bundled settings page explains how updates affect newly added default profiles and profiles you have turned off.

Reload the VS Code window after upgrading. See the [VS Code guide](https://github.com/qkdxorjs1002/tapl/blob/viewer-2.30.0/docs/guides/vscode.md) for workspace and connection settings.
