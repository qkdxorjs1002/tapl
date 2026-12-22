"""Exercise an installed wheel, isolated from the real home and repository.

Run with the installed virtual environment's Python. No source-tree imports or
Codex credentials are used. Works on Windows and POSIX for release validation.
"""
from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import queue
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import sysconfig
import tempfile
import threading
import tomllib


def run(args, *, cwd, env, input=None, expected=0):
    result = subprocess.run(args, cwd=cwd, env=env, input=input, text=True,
                            encoding="utf-8", capture_output=True, timeout=60)
    assert result.returncode == expected, (args, result.returncode, result.stdout, result.stderr)
    return result.stdout


def shell_commands(command, env):
    if os.name == "nt":
        # Match Codex's raw cmd /C outer quoting, without list2cmdline rewriting
        # embedded shell quotes. Also exercise the user's PowerShell shell.
        yield f'"{env.get("COMSPEC", "cmd.exe")}" /d /s /c "{command}"'
        for name in ("powershell.exe", "pwsh.exe"):
            if executable := shutil.which(name, path=env["PATH"]):
                yield [executable, "-NoProfile", "-NonInteractive", "-Command", command]
    else:
        yield ["/bin/sh", "-c", command]


def wait_for_windows_daemon(home, env, *, required=True):
    # Closing stdio only stops the proxy. Wait for the isolated daemon's
    # normal idle exit so Windows can remove server.lock and loaded DLLs.
    endpoints = list((home / ".tapl" / "run").glob("*/endpoint.json"))
    if not required and not endpoints:
        return
    assert len(endpoints) == 1, f"Expected one shared daemon, got {len(endpoints)}"
    endpoint = endpoints[0]
    pid = int(json.loads(endpoint.read_text(encoding="utf-8"))["pid"])
    subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
         f"Wait-Process -Id {pid} -Timeout 90 -ErrorAction Stop"],
        cwd=home, env=env, check=True, timeout=100,
    )
    assert not endpoint.exists(), "Daemon exited without removing its endpoint"


def verify_windows_lock_recovery(command, home, repo, env, session_id):
    """Force a real access denial in the disposable profile before the normal shared smoke."""
    probe = "import json; from taplctl.daemon_ipc import runtime_dir; print(json.dumps(str(runtime_dir())))"
    root = Path(json.loads(run([sys.executable, "-I", "-c", probe], cwd=repo, env=env)))
    assert root.resolve().parent == (home / ".tapl" / "run").resolve()
    lock = root / "start.lock"
    lock.touch(exist_ok=False)
    try:
        lock.chmod(stat.S_IREAD)
        for viewer in (False, True):
            options = dict(env, TAPL_MCP_MODE="viewer" if viewer else "",
                           TAPL_VIEWER_HANDOFF="1" if viewer else "0")
            tool = "tapl_viewer_get_status" if viewer else "tapl_get_status"
            requests = [
                {"id": 1, "method": "initialize", "params": {
                    "protocolVersion": "2025-11-25", "capabilities": {},
                    "clientInfo": {"name": "tapl-lock-smoke", "version": "1"}}},
                {"method": "notifications/initialized"},
                {"id": 2, "method": "tools/list", "params": {}},
                {"id": 3, "method": "tools/call", "params": {
                    "name": tool, "arguments": {} if viewer else {"session_id": session_id}}},
            ]
            data = "".join(json.dumps(dict(jsonrpc="2.0", **request)) + "\n" for request in requests)
            output = run([command], input=data, env=options, cwd=repo)
            replies = [json.loads(line) for line in output.splitlines()]
            assert sorted(row["id"] for row in replies) == [1, 2, 3]
            results = {row["id"]: row["result"] for row in replies}
            names = {row["name"] for row in results[2]["tools"]}
            assert tool in names and ("tapl_summarize_run" in names) != viewer
            status = results[3]["structuredContent"]
            assert status["ok"] and (viewer or status["active_run"]["session_id"] == session_id)
            assert not lock.stat().st_mode & stat.S_IWRITE
            assert not (root / "endpoint.json").exists()
            print(f"Read-only start.lock recovered through standalone {tool}", flush=True)
    finally:
        lock.chmod(stat.S_IREAD | stat.S_IWRITE)
    return root


def verify_windows_restart(command, home, repo, env, session_id):
    root = verify_windows_lock_recovery(command, home, repo, env, session_id)
    endpoint = root / "endpoint.json"
    (root / "server.lock").touch()
    # A previous boot's PID and port can both be reassigned. Keep the port
    # listening without responding so even one stale connection is observable.
    with socket.socket() as other:
        other.bind(("127.0.0.1", 0))
        other.listen()
        stale = json.dumps({"pid": os.getpid(), "port": other.getsockname()[1],
                            "secret": "a" * 64, "instance": "b" * 32})
        endpoint.write_text(stale, encoding="utf-8")
        try:
            rpc_smoke(command, repo, env, session_id)
            current = json.loads(endpoint.read_text(encoding="utf-8"))
            assert current["instance"] != "b" * 32 and current["pid"] != os.getpid()
            # A second launcher must see the Windows lifetime lock and hand
            # the Viewer off to the same live server instead of spawning one.
            init = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                "protocolVersion": "2025-11-25", "capabilities": {},
                "clientInfo": {"name": "tapl-restart-smoke", "version": "1"}}}
            options = dict(env, TAPL_MCP_MODE="viewer", TAPL_VIEWER_HANDOFF="1")
            handoff = json.loads(run([command], input=json.dumps(init) + "\n", cwd=repo, env=options))
            assert handoff["method"] == "notifications/tapl/viewer"
            assert handoff["params"]["port"] == current["port"] and "secret" not in handoff["params"]
            assert json.loads(endpoint.read_text(encoding="utf-8"))["instance"] == current["instance"]
            other.settimeout(0.2)
            try:
                unexpected, _ = other.accept()
            except TimeoutError:
                print("Agent and Viewer reused the recovered daemon without contacting the previous port", flush=True)
            else:
                unexpected.close()
                raise AssertionError("TAPL contacted the old endpoint")
        finally:
            # Do not wait on the fixture's own PID if startup failed.
            if endpoint.exists() and endpoint.read_text(encoding="utf-8") == stale:
                endpoint.unlink()


def rpc_smoke(command, repo, env, session_id):
    process = subprocess.Popen([command], cwd=repo, env=env, stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    lines = queue.Queue()
    errors = []

    def read_stdout():
        for line in process.stdout:
            lines.put(line)
        lines.put(None)

    def read_stderr():
        errors.extend(process.stderr)

    readers = [threading.Thread(target=read_stdout, daemon=True),
               threading.Thread(target=read_stderr, daemon=True)]
    for reader in readers:
        reader.start()

    def send(payload):
        process.stdin.write(json.dumps(payload, ensure_ascii=False).encode("utf-8") + b"\n")
        process.stdin.flush()

    def request(identifier, method, params):
        send({"jsonrpc": "2.0", "id": identifier, "method": method, "params": params})
        while True:
            line = lines.get(timeout=45)
            assert line is not None, b"".join(errors).decode("utf-8", "replace")
            payload = json.loads(line)
            if payload.get("id") == identifier:
                assert "error" not in payload, payload
                return payload["result"]

    def call_tool(identifier, name, **arguments):
        result = request(identifier, "tools/call", {
            "name": name, "arguments": {"session_id": session_id, **arguments},
        })
        assert not result.get("isError"), result
        return result["structuredContent"]

    try:
        initialized = request(1, "initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                              "clientInfo": {"name": "tapl-wheel-smoke", "version": "1"}})
        assert initialized["serverInfo"]["version"] == importlib.metadata.version("taplctl")
        send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        tools = request(2, "tools/list", {})["tools"]
        assert "tapl_get_status" in {tool["name"] for tool in tools}
        status = call_tool(3, "tapl_get_status")
        assert status["active_run"]["session_id"] == session_id, status
        call_tool(4, "tapl_summarize_run", summary="Verify the installed handler",
                  work_type="investigation", workflow_mode="standard")
        call_tool(5, "tapl_apply_plan", plan_id="PLAN-001", title="Verify the handler", status="Finalized")
        call_tool(6, "tapl_create_task", task_id="TASK-001", title="Verify the handler", spec_id="PLAN-001",
                  goal="Verify the packaged runtime", action="Inspect the handler", verification="Check the result")
        approval = call_tool(7, "tapl_approve_execution", source="explicit_user",
                             prompt="Proceed with the installed handler verification")
        assert approval["approval"]["source"] == "explicit_user", approval
        assert approval["state_summary"]["execution_approval"]["approved"], approval
        started = call_tool(8, "tapl_start_task", task_id="TASK-001")
        assert started["item"]["status"] == "In Progress", started
    finally:
        process.stdin.close()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)
        for reader in readers:
            reader.join(timeout=5)
        process.stdout.close()
        process.stderr.close()
    assert process.returncode == 0, b"".join(errors).decode("utf-8", "replace")


def main():
    origin = Path(importlib.util.find_spec("taplctl").origin).resolve()
    assert origin.is_relative_to(Path(sys.prefix).resolve()), f"Expected installed wheel, got {origin}"
    scripts = Path(sysconfig.get_path("scripts"))
    executable = scripts / ("taplctl.exe" if os.name == "nt" else "taplctl")
    assert executable.is_file(), executable
    with tempfile.TemporaryDirectory(prefix="tapl runtime smoke ") as temporary:
        base = Path(temporary).resolve()
        home = base / "isolated user 한글 & O'Neil"
        repo = base / "repo with spaces 한글"
        home.mkdir()
        repo.mkdir()
        env = {key: value for key, value in os.environ.items()
               if not key.startswith(("TAPL_", "CODEX_", "PYTHON"))}
        env.update(HOME=str(home), USERPROFILE=str(home), CODEX_HOME=str(home / ".codex"),
                   APPDATA=str(home / "AppData" / "Roaming"),
                   LOCALAPPDATA=str(home / "AppData" / "Local"),
                   TAPL_INSTALL_METADATA=str(base / "no-installer-metadata.json"),
                   PATH=str(scripts) + os.pathsep + env.get("PATH", ""))
        version = run([str(executable), "--version"], cwd=repo, env=env).strip()
        assert version == "taplctl " + importlib.metadata.version("taplctl"), version
        sentinel_hook = {"type": "command", "command": "echo unrelated-user-hook"}
        for root in (home, repo):
            (root / ".codex").mkdir()
            (root / ".tapl").mkdir()
            (root / ".codex/config.toml").write_text(
                'model = "user-selected-model"\n[mcp_servers.other]\ncommand = "other-server"\n', encoding="utf-8")
            (root / ".codex/hooks.json").write_text(json.dumps({"hooks": {
                "Stop": [{"hooks": [sentinel_hook]}]}}), encoding="utf-8")
            (root / ".tapl/config.toml").write_text(
                '[search]\nmax_results = 7\n[subagents]\nenabled = false\n', encoding="utf-8")
        for scope in ("user", "repo"):
            result = json.loads(run([str(executable), "install", scope, "--mode", "enforce", "--json"], cwd=repo, env=env))
            assert result["ok"], result
        # Force a same-version refresh and verify both preference preservation
        # and the install-state fingerprint's write-free steady state.
        for root in (home, repo):
            (root / ".tapl/install-state.json").unlink()
        assert json.loads(run([str(executable), "doctor", "--json"], cwd=repo, env=env))["ok"]
        marker_bytes = {}
        for root in (home, repo):
            state = root / ".tapl/install-state.json"
            assert len(json.loads(state.read_text(encoding="utf-8"))["fingerprint"]) == 64
            marker_bytes[state] = (state.read_bytes(), state.stat().st_mtime_ns)
            settings = tomllib.loads((root / ".tapl/config.toml").read_text(encoding="utf-8"))
            assert settings["search"]["max_results"] == 7
            assert settings["subagents"]["enabled"] is False
        run([str(executable), "doctor", "--json"], cwd=repo, env=env)
        assert all((path.read_bytes(), path.stat().st_mtime_ns) == value for path, value in marker_bytes.items())
        parsed = tomllib.loads((repo / ".codex/config.toml").read_text(encoding="utf-8"))
        mcp = parsed["mcp_servers"]["tapl"]
        assert Path(mcp["command"]).is_file(), mcp
        hooks = json.loads((repo / ".codex/hooks.json").read_text(encoding="utf-8"))["hooks"]
        session_id = "native-smoke-한글"

        def run_hook(event, **fields):
            command = hooks[event][-1]["hooks"][0]["command"]
            hook_input = json.dumps({"cwd": str(repo), "session_id": session_id,
                                     "hook_event_name": event, **fields}, ensure_ascii=False)
            return [run(shell, cwd=repo, env=env, input=hook_input) for shell in shell_commands(command, env)]

        interrupted = {"session_id": "interrupted-smoke", "turn_id": "cancelled-turn"}
        run_hook("UserPromptSubmit", prompt="Interrupted", **interrupted)
        assert all(not text.strip() for text in run_hook("Interrupt", **interrupted))
        run_hook("UserPromptSubmit", prompt="유니코드 입력")
        edit = {"tool_name": "Write", "tool_input": {"file_path": str(repo / "new.txt")}}
        for output in run_hook("PreToolUse", **edit):
            decision = json.loads(output)["hookSpecificOutput"]
            assert decision["hookEventName"] == "PreToolUse", decision
            assert decision["permissionDecision"] == "deny" and decision["permissionDecisionReason"], decision

        try:
            if os.name == "nt":
                verify_windows_restart(mcp["command"], home, repo, env, session_id)
            else:
                rpc_smoke(mcp["command"], repo, env, session_id)
        finally:
            if os.name == "nt":
                wait_for_windows_daemon(home, env, required=sys.exc_info()[0] is None)
        for output in run_hook("PreToolUse", **edit):
            decision = json.loads(output or "{}").get("hookSpecificOutput", {})
            assert decision.get("permissionDecision") != "deny", decision
        # Inspect only the disposable DB, after all processes have released it.
        identity_path = home / ".tapl/installation_id"
        installation_id = identity_path.read_text(encoding="utf-8").strip()
        local_db = repo / ".tapl" / f"tapl-{installation_id}.db"
        connection = sqlite3.connect(local_db)
        try:
            assert not connection.execute(
                "SELECT 1 FROM workflow_runs WHERE session_id=?", (interrupted["session_id"],)
            ).fetchone()
            assert connection.execute(
                "SELECT count(*) FROM events WHERE event_type='Interrupt' AND session_id=?",
                (interrupted["session_id"],),
            ).fetchone()[0] == 1
            rows = connection.execute("SELECT payload_json FROM events WHERE event_type = 'UserPromptSubmit'").fetchall()
            assert rows and all("prompt" not in json.loads(row[0]) for row in rows)
            assert not connection.execute(
                "SELECT 1 FROM events WHERE event_type = 'execution_user_turn' LIMIT 1"
            ).fetchone()
        finally:
            connection.close()
        for scope, root in (("repo", repo), ("user", home)):
            assert json.loads(run([str(executable), "uninstall", scope, "--json"], cwd=repo, env=env))["ok"]
            parsed = tomllib.loads((root / ".codex/config.toml").read_text(encoding="utf-8"))
            assert parsed["model"] == "user-selected-model"
            assert parsed["mcp_servers"] == {"other": {"command": "other-server"}}
            remaining = json.loads((root / ".codex/hooks.json").read_text(encoding="utf-8"))["hooks"]
            assert remaining == {"Stop": [{"hooks": [sentinel_hook]}]}, remaining
            assert not (root / ".tapl/version").exists()
            assert not (root / ".tapl/install-state.json").exists()
            assert (root / ".tapl/config.toml").is_file()
        assert local_db.is_file()
        assert identity_path.read_text(encoding="utf-8").strip() == installation_id
        run([str(executable), "doctor", "--json"], cwd=repo, env=env)
        assert not any((root / ".tapl/version").exists() for root in (home, repo))
        peer = repo / ".tapl/tapl-peer.db"
        peer.write_bytes(b"peer history sentinel")
        run([str(executable), "uninstall", "repo", "--purge-config", "--purge-db", "--json"], cwd=repo, env=env)
        assert not local_db.exists()
        assert not (repo / ".tapl/config.toml").exists()
        assert peer.read_bytes() == b"peer history sentinel"
        assert identity_path.read_text(encoding="utf-8").strip() == installation_id
        initialized = json.loads(run([str(executable), "init", "--workspace-root", str(repo), "--json"], cwd=repo, env=env))
        assert Path(initialized["db"]) == local_db and local_db.is_file()
        assert identity_path.read_text(encoding="utf-8").strip() == installation_id
    print("Installed-wheel runtime smoke passed: CLI, refresh, MCP stdio approval, hooks, uninstall, UUID reuse after purge")


if __name__ == "__main__":
    main()
