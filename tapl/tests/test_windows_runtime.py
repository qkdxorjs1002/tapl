"""Windows integration regressions; platform-independent contracts run everywhere."""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import sysconfig
from unittest import mock
import venv

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from taplctl import config, daemon_ipc, db, embeddings, install, searchd, uninstall, updater, viewer_runtime
from taplctl.command_runtime import windows_hook_command, windows_hook_tokens


def test_windows_hooks_roundtrip_literal_paths_and_preserve_unrelated_hooks(tmp_path):
    executable = r"C:\Users\O'Neil & 팀\TAPL env\Scripts\tapl-hook.exe"
    command = windows_hook_command(executable, "UserPromptSubmit", "enforce")
    assert windows_hook_tokens(command) == [executable, "--event", "UserPromptSubmit", "--mode", "enforce"]
    assert uninstall.is_tapl_hook_command(command)
    assert not uninstall.is_tapl_hook_command("echo " + command)
    path = tmp_path / "hooks.json"
    unrelated = {"type": "command", "command": "echo unrelated-user-hook"}
    path.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [unrelated, {"type": "command", "command": command}]}]}}), encoding="utf-8")
    assert install.installed_hook_mode(path, "observe") == "enforce"
    remaining = json.loads(uninstall._remove_hooks(path.read_text(encoding="utf-8"), path))
    assert remaining == {"hooks": {"Stop": [{"hooks": [unrelated]}]}}


@pytest.mark.parametrize("suffix", ["; echo unsafe", "\nWrite-Output unsafe", " | Write-Output"])
def test_ownership_never_decodes_arbitrary_powershell(suffix):
    command = windows_hook_command(r"C:\TAPL\tapl-hook.exe", "Stop", "observe")
    prefix, encoded = command.rsplit(" ", 1)
    script = base64.b64decode(encoded).decode("utf-16-le")
    tampered = prefix + " " + base64.b64encode((script + suffix).encode("utf-16-le")).decode("ascii")
    assert windows_hook_tokens(tampered) is None
    assert not uninstall.is_tapl_hook_command(tampered)


def test_windows_resolves_native_executable_before_public_cmd(tmp_path, monkeypatch):
    scripts = tmp_path / "venv with spaces" / "Scripts"
    scripts.mkdir(parents=True)
    native = scripts / "taplctl.exe"
    native.touch()
    monkeypatch.setattr(install, "WINDOWS", True)
    monkeypatch.setattr(sys, "executable", str(scripts / "python.exe"))
    monkeypatch.setattr(install.shutil, "which", lambda name: str(tmp_path / "taplctl.cmd"))
    command = install.resolved_taplctl_command(None)
    assert command == str(native)
    assert install.sibling_tapl_command(command, "tapl-mcp") == str(scripts / "tapl-mcp.exe")
    assert install.resolved_taplctl_command("custom") == "custom"


def _legacy_runtime_name():
    key = [daemon_ipc.PROTOCOL, daemon_ipc.__version__, str(Path(daemon_ipc.__file__).resolve()),
           str(Path(sys.prefix).resolve()), str(Path.home()), daemon_ipc._paths()]
    return hashlib.sha256(json.dumps(key).encode()).hexdigest()[:20]


def test_windows_runtime_separates_accounts_sharing_one_profile(tmp_path, monkeypatch):
    monkeypatch.setattr(daemon_ipc, "WINDOWS", True)
    for name in ("TAPL_MODEL_CACHE", "TAPL_SEARCHD_SOCKET"):
        monkeypatch.delenv(name, raising=False)
    parent = Path.home() / ".tapl" / "run"
    legacy = parent / _legacy_runtime_name()
    legacy.mkdir(parents=True)
    (legacy / "start.lock").write_bytes(b"existing")

    identity = mock.Mock()
    monkeypatch.setattr(daemon_ipc, "_windows_user_sid", identity)
    roots = {}
    for sid in ("account", "offline", "online"):
        identity.return_value = sid
        root = daemon_ipc.runtime_dir()
        assert root.parent == parent and root != legacy
        assert not any(root.iterdir())
        (root / "start.lock").write_text(sid)
        (root / "server.lock").touch()
        (root / "endpoint.json").write_text(json.dumps({"secret": sid}))
        roots[sid] = root

    # The daemon re-enters with a different cwd and a filtered environment.
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("USERNAME", raising=False)
    monkeypatch.setenv("TAPL_MCP_MODE", "viewer")
    for sid, root in reversed(roots.items()):
        identity.return_value = sid
        assert daemon_ipc.runtime_dir() == root
        assert daemon_ipc.read_endpoint(root)["secret"] == sid
        assert (root / "start.lock").read_text() == sid
    assert (legacy / "start.lock").read_bytes() == b"existing"
    monkeypatch.setenv("TAPL_MODEL_CACHE", str(tmp_path / "other-cache"))
    assert daemon_ipc.runtime_dir() not in roots.values()


def test_unknown_windows_account_never_contacts_unscoped_daemon(monkeypatch):
    monkeypatch.setattr(daemon_ipc, "WINDOWS", True)
    monkeypatch.setattr(daemon_ipc, "_windows_user_sid", mock.Mock(side_effect=OSError("token unavailable")))
    with mock.patch.object(daemon_ipc, "_dial") as dial, mock.patch.object(daemon_ipc, "_launch") as launch:
        with pytest.raises(daemon_ipc.DaemonAccessDenied) as denied:
            daemon_ipc.connect({})
    assert denied.value.resource == "Windows account SID"
    assert not (Path.home() / ".tapl" / "run").exists()
    dial.assert_not_called()
    launch.assert_not_called()


@pytest.mark.skipif(os.name == "nt", reason="Unix socket path")
def test_unix_runtime_key_is_unchanged(monkeypatch):
    monkeypatch.setattr(daemon_ipc, "_windows_user_sid", mock.Mock(side_effect=AssertionError))
    name = _legacy_runtime_name()
    expected = Path.home() / ".tapl" / "run" / name
    if len(os.fsencode(expected / "mcp.sock")) >= 103:
        expected = Path("/tmp") / f"tapl-{os.getuid()}-{name}"
    root = daemon_ipc.runtime_dir()
    try:
        assert root == expected
        assert not root.stat().st_mode & 0o077
    finally:
        root.rmdir()


@pytest.mark.skipif(os.name != "nt", reason="Native Windows process token")
def test_windows_sid_matches_windows_identity(monkeypatch):
    script = (
        "$sid = [System.Security.Principal.WindowsIdentity]::GetCurrent().User; "
        "$bytes = New-Object byte[] $sid.BinaryLength; $sid.GetBinaryForm($bytes, 0); "
        "[BitConverter]::ToString($bytes).Replace('-', '').ToLowerInvariant()"
    )
    expected = subprocess.check_output(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script], timeout=20,
    ).strip().decode("ascii")
    monkeypatch.setenv("USERNAME", "unrelated-name")
    assert expected and daemon_ipc._windows_user_sid() == expected
    root = daemon_ipc.runtime_dir()
    child = subprocess.check_output(
        [sys.executable, "-I", "-c",
         "import sys, json; sys.path.insert(0, sys.argv[1]); from taplctl import daemon_ipc; "
         "print(json.dumps(str(daemon_ipc.runtime_dir())))", str(Path(daemon_ipc.__file__).parents[1])],
        cwd=root, env={k: v for k, v in os.environ.items() if k != "USERNAME"}, timeout=20,
    )
    assert Path(json.loads(child)) == root


def test_windows_endpoint_recovers_from_transient_sharing_violations(tmp_path, monkeypatch):
    monkeypatch.setattr(daemon_ipc, "WINDOWS", True)
    endpoint = {"pid": 1234, "port": 5678}
    for name, operation in (
        ("replace", lambda: daemon_ipc.publish(tmp_path, endpoint)),
        ("read_text", lambda: daemon_ipc.read_endpoint(tmp_path)),
        ("unlink", lambda: daemon_ipc.remove_endpoint(tmp_path)),
    ):
        original = getattr(Path, name)
        attempts = 0

        def busy_once(*args, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise PermissionError(13, "sharing violation")
            return original(*args, **kwargs)

        with mock.patch.object(Path, name, busy_once):
            result = operation()
            assert attempts == 2
        if name == "read_text":
            assert result == endpoint
    assert not (tmp_path / "endpoint.json").exists()


@pytest.fixture
def windows_ipc(tmp_path, monkeypatch):
    monkeypatch.setattr(daemon_ipc, "WINDOWS", True)
    monkeypatch.setattr(daemon_ipc, "runtime_dir", lambda: tmp_path)
    if os.name != "nt":
        import fcntl

        def lock(fd, mode, length):
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

        monkeypatch.setitem(sys.modules, "msvcrt", mock.Mock(locking=lock))
    return tmp_path


@pytest.mark.parametrize("viewer", [True, False])
def test_windows_does_not_contact_reused_port_before_fresh_publication(windows_ipc, monkeypatch, viewer):
    root = windows_ipc
    stale = {"pid": 123, "port": 40001, "secret": "1" * 64, "instance": "2" * 32}
    daemon_ipc.publish(root, stale)
    dial = mock.Mock(side_effect=AssertionError("old TCP address was contacted"))
    monkeypatch.setattr(socket, "create_connection", dial)
    child = mock.Mock(pid=123)  # PIDs can also be reused across boots.
    child.poll.side_effect = [None, 1]
    launch = mock.Mock(return_value=child)
    monkeypatch.setattr(daemon_ipc, "_launch", launch)
    with pytest.raises(RuntimeError, match="exited during startup"):
        daemon_ipc.connect({"viewer": viewer, "handoff": viewer})
    launch.assert_called_once()
    dial.assert_not_called()


def test_windows_live_server_timeout_never_launches_a_second_daemon(windows_ipc, monkeypatch):
    root = windows_ipc
    daemon_ipc.publish(root, {"pid": 123, "port": 40001, "secret": "1" * 64})
    monkeypatch.setattr(daemon_ipc, "CONNECT_TIMEOUT", 0.25, raising=False)
    launch = mock.Mock()
    monkeypatch.setattr(daemon_ipc, "_launch", launch)
    with daemon_ipc.exclusive(root / "server.lock", 1), mock.patch.object(
        socket, "create_connection", side_effect=TimeoutError("timed out")
    ) as dial:
        with pytest.raises(TimeoutError):
            daemon_ipc.connect({})
    assert dial.called and all(0 < call.kwargs["timeout"] <= 0.25 for call in dial.call_args_list)
    assert (root / "endpoint.json").exists()
    launch.assert_not_called()


@pytest.mark.parametrize("invalid", [{"port": True}, {"port": 65536}, {"secret": None}, {"pid": -1}])
def test_windows_malformed_live_endpoint_is_preserved(windows_ipc, monkeypatch, invalid):
    root = windows_ipc
    metadata = {"pid": 123, "port": 40001, "secret": "a" * 64, **invalid}
    daemon_ipc.publish(root, metadata)
    monkeypatch.setattr(daemon_ipc, "CONNECT_TIMEOUT", 0.15)
    monkeypatch.setattr(daemon_ipc, "_launch", mock.Mock(side_effect=AssertionError))
    monkeypatch.setattr(socket, "create_connection", mock.Mock(side_effect=AssertionError))
    with daemon_ipc.exclusive(root / "server.lock", 1), pytest.raises(TimeoutError, match="endpoint"):
        daemon_ipc.connect({})
    assert daemon_ipc.read_endpoint(root) == metadata


def test_handshake_partial_reads_do_not_reset_deadline(monkeypatch):
    sock = mock.Mock()
    sock.recv.return_value = b"x"
    clock = mock.Mock()
    clock.monotonic.side_effect = [0, 0.75, 1.1]
    monkeypatch.setattr(daemon_ipc, "time", clock)
    with pytest.raises(TimeoutError):
        daemon_ipc._reply(sock, 1, 66)
    assert sock.settimeout.call_args_list == [mock.call(1), mock.call(0.25)]


def test_windows_invalid_proof_fails_without_disclosing_secret_or_restarting(windows_ipc, monkeypatch):
    root = windows_ipc
    secret = "a" * 64
    daemon_ipc.publish(root, {"pid": 123, "port": 40001, "secret": secret})
    launch = mock.Mock(side_effect=AssertionError("authentication failure must not start a daemon"))
    monkeypatch.setattr(daemon_ipc, "_launch", launch)
    client, peer = socket.socketpair()
    with daemon_ipc.exclusive(root / "server.lock", 1), client, peer:
        peer.settimeout(1)
        peer.sendall(b"wrong proof\n")
        monkeypatch.setattr(socket, "create_connection", lambda *a, **k: client)
        with pytest.raises(RuntimeError, match="proof"):
            daemon_ipc.connect({})
        assert set(json.loads(peer.recv(4096))) == {"nonce"}
        assert peer.recv(1) == b""
    launch.assert_not_called()


def test_endpoint_permission_failure_is_bounded_and_never_launches_another_daemon(tmp_path, monkeypatch):
    monkeypatch.setattr(daemon_ipc, "runtime_dir", lambda: tmp_path)
    launch = mock.Mock()
    monkeypatch.setattr(daemon_ipc, "_launch", launch)
    monkeypatch.setattr(daemon_ipc, "time", mock.Mock(monotonic=lambda: 0))
    # Exercise both file retry policies regardless of the host locking API.
    monkeypatch.setattr(daemon_ipc, "exclusive", mock.MagicMock())
    with mock.patch.object(Path, "read_text", side_effect=PermissionError(13, "denied")) as read:
        for windows in (True, False):
            monkeypatch.setattr(daemon_ipc, "WINDOWS", windows)
            read.reset_mock()
            with pytest.raises(PermissionError, match="denied"):
                daemon_ipc.connect({})
            assert read.call_count == (26 if windows else 1)
    launch.assert_not_called()


def test_windows_daemon_is_explicitly_unavailable_and_uses_local_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(searchd, "WINDOWS", True)
    monkeypatch.setattr(searchd.subprocess, "Popen", mock.Mock(side_effect=AssertionError("must not launch unsupported daemon")))
    settings = config.SearchConfig()
    socket = tmp_path / "searchd.sock"
    socket.write_text("preserve unrelated file", encoding="utf-8")
    result = searchd.start(settings, socket_path=socket, wait=False)
    assert result["ok"] is False and result["running"] is False and result["started"] is False
    assert "Windows" in result["error"] and "local" in result["error"]
    assert not searchd.status(settings, socket_path=socket)["running"]
    with pytest.raises(searchd.SearchdUnavailable, match="Windows"):
        searchd.run_server(settings, socket_path=socket)
    monkeypatch.setattr(embeddings, "local_query_embedding_blob", lambda query, model: b"portable-local-result")
    assert embeddings.query_embedding_blob("query", settings) == b"portable-local-result"
    assert socket.read_text(encoding="utf-8") == "preserve unrelated file"


@pytest.mark.skipif(os.name != "nt", reason="requires the Windows Python venv redirector")
def test_windows_viewer_background_python_has_no_visible_console(tmp_path):
    worker = tmp_path / "viewer venv"
    venv.EnvBuilder(with_pip=False).create(worker)
    python = worker / "Scripts" / "python.exe"
    with mock.patch.object(viewer_runtime.subprocess, "Popen") as popen:
        viewer_runtime._spawn(viewer_runtime.viewer.DEFAULT_PORT)
    flags = popen.call_args.kwargs["creationflags"]
    assert flags == subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP

    probe = """
import ctypes
from ctypes import wintypes
import json
import os

kernel = ctypes.WinDLL("kernel32")
kernel.GetConsoleWindow.restype = wintypes.HWND
window = kernel.GetConsoleWindow()
visible = ctypes.WinDLL("user32").IsWindowVisible
visible.argtypes = [wintypes.HWND]
console_pids = (wintypes.DWORD * 32)()
count = kernel.GetConsoleProcessList(console_pids, len(console_pids))
print(json.dumps({"visible": bool(window and visible(window)),
                  "private_console": not count or os.getppid() in console_pids[:count]}))
"""
    result = subprocess.run([str(python), "-c", probe], creationflags=flags,
                            capture_output=True, text=True, timeout=30, check=True)
    assert json.loads(result.stdout) == {"visible": False, "private_console": True}


def test_connection_is_closed_when_wal_setup_fails(tmp_path, monkeypatch):
    real_connect = sqlite3.connect

    class LockedConnection(db.WorkflowConnection):
        was_closed = False

        def execute(self, sql, *args):
            if sql == "PRAGMA journal_mode = WAL":
                raise sqlite3.OperationalError("database is locked")
            return super().execute(sql, *args)

        def close(self):
            self.was_closed = True
            return super().close()

    opened = []

    def connect(*args, **kwargs):
        kwargs["factory"] = LockedConnection
        connection = real_connect(*args, **kwargs)
        opened.append(connection)
        return connection

    monkeypatch.setattr(db.sqlite3, "connect", connect)
    path = tmp_path / "locked.db"
    with pytest.raises(sqlite3.OperationalError, match="locked"):
        db.connect(path)
    assert opened[0].was_closed
    path.unlink()  # Windows refuses removal when a leaked handle is still open.


def test_updated_windows_venv_inventory_matches_installer_path_format(tmp_path):
    source = tmp_path / "Lib" / "site-packages" / "taplctl" / "cli.py"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"# wheel source\n")
    updater._write_windows_venv_inventory(tmp_path)
    inventory = json.loads((tmp_path / ".tapl-managed-venv.json").read_text(encoding="utf-8"))
    assert inventory["schema_version"] == 1
    assert inventory["files"] == {r"Lib\site-packages\taplctl\cli.py": hashlib.sha256(source.read_bytes()).hexdigest()}
    assert set(inventory["directories"]) == {"Lib", r"Lib\site-packages", r"Lib\site-packages\taplctl"}


@pytest.mark.skipif(os.name != "nt", reason="requires native Windows shells")
def test_encoded_hook_preserves_block_decision_through_windows_shells(tmp_path):
    # Use the real installed hook entry point, not a mocked subprocess. A clean
    # workspace must deny a durable edit in enforce mode through both shells.
    executable = Path(sysconfig.get_path("scripts")) / "tapl-hook.exe"
    assert executable.is_file()
    repo = tmp_path / "native repo 한글 & O'Neil"
    home = tmp_path / "isolated home"
    repo.mkdir()
    home.mkdir()
    env = {key: value for key, value in os.environ.items() if not key.startswith(("TAPL_", "CODEX_"))}
    env.update(HOME=str(home), USERPROFILE=str(home))
    command = windows_hook_command(str(executable), "PreToolUse", "enforce")
    payload = json.dumps({"cwd": str(repo), "tool_name": "Write", "prompt": "유니코드"}, ensure_ascii=False)
    shells = [f'"{env.get("COMSPEC", "cmd.exe")}" /d /s /c "{command}"',
              ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command]]
    for shell in shells:
        result = subprocess.run(shell, env=env, cwd=repo, input=payload,
                                encoding="utf-8", capture_output=True, timeout=60)
        assert result.returncode == 0, (result.stdout, result.stderr)
        decision = json.loads(result.stdout)["hookSpecificOutput"]
        assert decision["hookEventName"] == "PreToolUse"
        assert decision["permissionDecision"] == "deny"
        assert decision["permissionDecisionReason"]


def test_start_file_open_retries_outside_lock_body(tmp_path, monkeypatch):
    monkeypatch.setattr(daemon_ipc, "WINDOWS", True)
    monkeypatch.setattr(daemon_ipc, "time", mock.Mock(monotonic=lambda: 0))
    lock = tmp_path / "start.lock"
    msvcrt = mock.Mock()
    monkeypatch.setitem(sys.modules, "msvcrt", msvcrt)
    with lock.open("a+b") as handle, mock.patch.object(
        Path, "open", side_effect=[PermissionError(13, "sharing violation"), handle],
    ) as opening:
        with pytest.raises(PermissionError, match="inside") as error:
            with daemon_ipc.exclusive(lock, timeout=10):
                raise PermissionError("inside")
        assert type(error.value) is PermissionError
        assert opening.call_count == 2 and msvcrt.locking.call_count == 1
        daemon_ipc.time.sleep.assert_called_once_with(0.04)
    with mock.patch.object(Path, "open", side_effect=PermissionError(13, "denied")) as opening:
        with pytest.raises(daemon_ipc.DaemonAccessDenied) as denied:
            with daemon_ipc.exclusive(lock, timeout=10):
                pytest.fail("no lock held")
        assert denied.value.resource == "start.lock" and opening.call_count == 26
        monkeypatch.setattr(daemon_ipc, "WINDOWS", False)
        with pytest.raises(PermissionError) as error:
            with daemon_ipc.exclusive(lock, timeout=10):
                pytest.fail("no lock held")
        assert type(error.value) is PermissionError and opening.call_count == 27


def test_contended_lock_does_not_enable_standalone(tmp_path, monkeypatch):
    monkeypatch.setattr(daemon_ipc, "WINDOWS", True)
    msvcrt = mock.Mock()
    monkeypatch.setitem(sys.modules, "msvcrt", msvcrt)
    msvcrt.locking.side_effect = PermissionError("another owner")
    with pytest.raises(TimeoutError, match="TAPL lock busy: start.lock"):
        with daemon_ipc.exclusive(tmp_path / "start.lock", timeout=0):
            pytest.fail("cannot bypass an existing lock")


@pytest.mark.parametrize("resource", ["runtime directory", "endpoint.json", "start.lock", "server.lock"])
def test_private_runtime_permission_denial_is_classified_before_launch(tmp_path, monkeypatch, resource):
    monkeypatch.setattr(daemon_ipc, "WINDOWS", True)
    monkeypatch.setattr(daemon_ipc, "_windows_user_sid", lambda: "account")
    monkeypatch.setattr(daemon_ipc, "time", mock.Mock(monotonic=lambda: 0))
    if os.name != "nt":
        monkeypatch.setitem(sys.modules, "msvcrt", mock.Mock())
    launch = mock.Mock()
    monkeypatch.setattr(daemon_ipc, "_launch", launch)
    original = Path.open

    def open_file(path, *args, **kwargs):
        if path.name == resource:
            raise PermissionError(13, "denied")
        return original(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        if resource == "runtime directory":
            patch.setattr(Path, "mkdir", mock.Mock(side_effect=PermissionError(13, "denied")))
        else:
            patch.setattr(daemon_ipc, "runtime_dir", lambda: tmp_path)
            patch.setattr(Path, "open", open_file)
        with pytest.raises(daemon_ipc.DaemonAccessDenied) as error:
            daemon_ipc.connect({})
    assert error.value.resource == resource
    assert daemon_ipc.time.sleep.call_count == 25
    launch.assert_not_called()


@pytest.mark.parametrize(("client", "viewer"), [("codex", False), ("claude-code", False), ("codex", True)])
def test_denied_proxy_preserves_first_call_and_buffered_input(tmp_path, client, viewer):
    owner = "claude-code:local-test" if client == "claude-code" else "local-test"
    path = db.initialize_workspace(tmp_path)["db"]
    with db.connect(path, session_id=owner) as conn:
        db.ensure_active_run(conn, request_summary="Confirm one delivery")
    env = {**os.environ, "PYTHONPATH": str(Path(daemon_ipc.__file__).parents[1]),
           "TAPL_CLIENT": client, "TAPL_DAEMON": "1", "TAPL_VIEWER_HANDOFF": "1" if viewer else "0",
           "TAPL_MCP_MODE": "viewer" if viewer else ""}
    script = """
from taplctl import daemon_ipc as ipc, mcp_proxy
def denied(*args):
    raise ipc.DaemonAccessDenied("start.lock", PermissionError(13, "denied"))
ipc.connect = denied
mcp_proxy.main()
"""
    # Send a complete batch in one pipe write. The proxy's read-ahead must
    # survive the switch, including a real request with the internal init ID.
    requests = [
        {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25", "capabilities": {},
                                                     "clientInfo": {"name": "test", "version": "1"}}},
        {"method": "notifications/initialized"},
        {"id": 2, "method": "tools/list", "params": {}},
        {"id": 0, "method": "tools/call", "params": (
            {"name": "tapl_viewer_get_status", "arguments": {}} if viewer else
            {"name": "tapl_add_finding", "arguments": {"session_id": owner, "title": "Exactly once"}}
        )},
        {"id": 3, "method": "ping", "params": {}},
    ]
    payload = "".join(json.dumps(dict(jsonrpc="2.0", **msg)) + "\n" for msg in requests)
    result = subprocess.run([sys.executable, "-c", script], cwd=tmp_path, env=env, input=payload, timeout=35,
                            capture_output=True, text=True, encoding="utf-8")
    assert result.returncode == 0 and "standalone stdio" in result.stderr, result.stderr
    replies = [json.loads(line) for line in result.stdout.splitlines()]
    assert sorted(msg["id"] for msg in replies) == [0, 1, 2, 3]
    results = {msg["id"]: msg["result"] for msg in replies}
    tools = {tool["name"] for tool in results[2]["tools"]}
    assert ("tapl_viewer_get_status" in tools) == viewer
    assert ("tapl_add_finding" in tools) != viewer
    assert results[0]["structuredContent"]["ok"]
    if not viewer:
        assert results[0]["structuredContent"]["session_id"] == owner
    with db.connect(path, session_id=owner) as conn:
        assert conn.execute("SELECT count(*) FROM items WHERE title='Exactly once'").fetchone()[0] == int(not viewer)
