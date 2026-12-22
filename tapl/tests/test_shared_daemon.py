"""Public stdio, IPC and resource ownership with an isolated user profile."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import AsyncExitStack
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
from time import monotonic, sleep
from unittest.mock import Mock
from urllib.request import urlopen

import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters, stdio_client

from taplctl import daemon, daemon_ipc as ipc, db, embeddings, mcp_catalog, mcp_proxy, viewer_runtime


def wait_until(condition, timeout=12):
    end = monotonic() + timeout
    while monotonic() < end:
        if condition():
            return
        sleep(0.05)
    pytest.fail("TAPL process did not reach the expected state")


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    for name in ("TAPL_DAEMON", "TAPL_VIEWER_HANDOFF", "TAPL_SEARCHD_SOCKET", "TAPL_MODEL_CACHE"):
        monkeypatch.delenv(name, raising=False)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as control:
        control.bind(("127.0.0.1", 0))
        port = control.getsockname()[1]
    monkeypatch.setattr(viewer_runtime, "CONTROL_PORT", port)
    children = []
    real_launch = ipc._launch
    popen = subprocess.Popen

    def launch(root, instance):
        # Accelerate expiry, use isolated ports and retain handles for cleanup.
        def start(cmd, **kwargs):
            assert cmd[1:3] == ["-I", "-c"]
            cmd[3] = cmd[3].replace("from taplctl.daemon import main; ", (
                "from taplctl import daemon, viewer_runtime, viewer; "
                "from taplctl.daemon import main; daemon.DISCONNECT_GRACE = 2; "
                f"viewer_runtime.CONTROL_PORT = {port}; viewer.DEFAULT_PORT = 0; "
            ))
            assert "TAPL_SESSION_ID" not in kwargs["env"]
            return popen(cmd, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(ipc.subprocess, "Popen", start)
            child = real_launch(root, instance)
        children.append(child)
        return child

    monkeypatch.setenv("TAPL_SESSION_ID", "never-inherit")
    monkeypatch.setattr(ipc, "_launch", launch)
    root = ipc.runtime_dir()
    try:
        yield root / "endpoint.json", children
    finally:
        for child in children:
            if child.poll() is None:
                child.terminate()
            child.wait(timeout=10)
        if root.parent == Path("/tmp"):
            for name in ("mcp.sock", "endpoint.json", "endpoint.new", "start.lock", "server.lock"):
                (root / name).unlink(missing_ok=True)
            root.rmdir()


def params(root, client="codex", viewer=False):
    return StdioServerParameters(
        command=sys.executable, args=["-m", "taplctl.mcp_proxy"], cwd=root,
        env={**os.environ, "PYTHONPATH": str(Path(ipc.__file__).parents[1]),
             "TAPL_CLIENT": client, "TAPL_MCP_MODE": "viewer" if viewer else ""},
    )


def test_discovery_matches_pinned_sdk_and_does_not_launch(runtime, tmp_path):
    endpoint, children = runtime
    assert json.loads(mcp_catalog.CATALOG.read_bytes()) == asyncio.run(mcp_catalog.snapshot())

    async def exercise():
        for viewer in (False, True):
            async with Client(stdio_client(params(tmp_path, viewer=viewer))) as client:
                names = {tool.name for tool in (await client.list_tools()).tools}
                assert ("tapl_summarize_run" in names) is not viewer
                assert ("tapl_viewer_get_bundle" in names) is viewer
                assert not endpoint.exists()

    asyncio.run(exercise())
    assert not children and not (tmp_path / ".tapl").exists()
    check = subprocess.run(
        [sys.executable, "-c", "from taplctl.mcp_proxy import Proxy; import sys; Proxy(); assert 'mcp' not in sys.modules"],
        cwd=tmp_path, env=params(tmp_path).env, capture_output=True, text=True, timeout=5,
    )
    assert check.returncode == 0, check.stderr


def binding(root, *, viewer=False):
    return {"root": str(root.resolve()), "client": "codex", "viewer": viewer}


@pytest.mark.parametrize("contents", [b"{", b"\xff", b"[]", b'{"pid":1}'])
def test_interrupted_publication_recovers_once(runtime, tmp_path, contents):
    endpoint, children = runtime
    root = endpoint.parent
    endpoint.write_bytes(contents)
    (root / "endpoint.new").write_bytes(b"interrupted")
    for name in ("start.lock", "server.lock"):
        (root / name).touch()
    with ThreadPoolExecutor(max_workers=4) as workers:
        connections = list(workers.map(ipc.connect, [binding(tmp_path, viewer=v) for v in (True, False) * 2]))
    for sock, reply in connections:
        sock.close()
        assert reply == {"protocol": ipc.PROTOCOL}
    assert len(children) == 1
    current = json.loads(endpoint.read_bytes())
    assert current["pid"] == children[0].pid and current["instance"]
    assert not (root / "endpoint.new").exists()


@pytest.mark.skipif(os.name == "nt", reason="Unix socket path")
@pytest.mark.parametrize("kind", ["file", "symlink", "listener"])
def test_start_preserves_foreign_socket_path(runtime, tmp_path, kind):
    endpoint, _ = runtime
    path = endpoint.parent / "mcp.sock"
    with socket.socket(socket.AF_UNIX) as foreign:
        if kind == "file":
            path.write_text("unrelated")
        elif kind == "symlink":
            path.symlink_to(tmp_path / "missing")
        else:
            foreign.bind(str(path))
            foreign.listen()
        before = path.lstat()
        with pytest.raises((RuntimeError, OSError)):
            ipc.connect(binding(tmp_path))
        assert os.path.samestat(before, path.lstat())
        assert not endpoint.exists()


def test_live_daemon_with_invalid_metadata_is_not_replaced(runtime, tmp_path, monkeypatch):
    endpoint, children = runtime
    sock, _ = ipc.connect(binding(tmp_path))
    with sock:
        original = endpoint.read_bytes()
        endpoint.write_bytes(b"{")
        monkeypatch.setattr(ipc, "CONNECT_TIMEOUT", 0.25, raising=False)
        with pytest.raises(TimeoutError, match="endpoint"):
            ipc.connect(binding(tmp_path))
        assert endpoint.read_bytes() == b"{" and len(children) == 1
        assert children[0].poll() is None
        endpoint.write_bytes(original)
        other, _ = ipc.connect(binding(tmp_path))
        other.close()
        assert len(children) == 1


def test_concurrent_start_ticket_replay_crash_recovery_and_idle_exit(runtime, tmp_path):
    endpoint, children = runtime
    with ThreadPoolExecutor(max_workers=6) as workers:
        connections = list(workers.map(ipc.connect, [binding(tmp_path)] * 6))
    assert len(children) == 1
    assert json.loads(endpoint.read_bytes())["pid"] == children[0].pid
    assert viewer_runtime.status() is None
    for sock, reply in connections:
        assert reply == {"protocol": ipc.PROTOCOL}
        sock.close()
    # A legacy stdio peer may close stdin immediately after sending a batch.
    requests = [
        {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                                       "clientInfo": {"name": "test", "version": "1"}}},
        {"method": "notifications/initialized"},
        {"id": 2, "method": "tools/call", "params": {"name": "tapl_get_next", "arguments": {"session_id": "a"}}},
    ]
    batch = "".join(json.dumps(dict(row, jsonrpc="2.0")) + "\n" for row in requests)
    result = subprocess.run(
        [sys.executable, "-m", "taplctl.mcp_proxy"], input=batch, cwd=tmp_path, env=params(tmp_path).env,
        text=True, capture_output=True, timeout=12,
    )
    assert result.returncode == 0, result.stderr
    replies = [json.loads(row) for row in result.stdout.splitlines()]
    assert [row["id"] for row in replies] == [1, 2]
    assert replies[1]["result"]["structuredContent"]["session_id"] == "a"
    with pytest.raises(RuntimeError, match="Only the Viewer"):
        ipc.connect(dict(binding(tmp_path), handoff=True))
    sock, info = ipc.connect(dict(binding(tmp_path, viewer=True), handoff=True))
    sock.close()
    assert "secret" not in info
    for attempt in (1, 2):
        if os.name == "nt":
            direct = socket.create_connection(("127.0.0.1", info["port"]))
        else:
            direct = socket.socket(socket.AF_UNIX)
            direct.connect(info["path"])
        with direct, direct.makefile("rb") as stream:
            direct.settimeout(5)
            # An attempted workspace or role override cannot change a ticket.
            direct.sendall(json.dumps(dict(binding(tmp_path.parent), ticket=info["ticket"])).encode() + b"\n")
            if attempt == 2:
                assert "expired" in json.loads(stream.readline())["error"]
                continue
            direct.sendall(b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":'
                           b'"2025-06-18","capabilities":{},"clientInfo":{"name":"test","version":"1"}}}\n')
            assert json.loads(stream.readline())["result"]["serverInfo"]["title"] == "TAPL Viewer"
    children[0].kill()
    children[0].wait(timeout=5)
    sock, _ = ipc.connect(binding(tmp_path))
    assert len(children) == 2 and json.loads(endpoint.read_bytes())["pid"] == children[1].pid
    sock.close()
    assert children[1].wait(timeout=10) == 0
    assert not endpoint.exists() and not (endpoint.parent / "mcp.sock").exists()


def test_agent_viewer_and_hosts_share_one_backend_and_keep_dbs_separate(runtime, tmp_path):
    endpoint, children = runtime
    a, b = tmp_path / "first workspace", tmp_path / "둘째"
    for root in (a, b):
        db.initialize_workspace(root)
    # Start through the actual election and keep a connection during SDK startup.
    keeper, _ = ipc.connect(binding(a))

    async def exercise():
        async with AsyncExitStack() as stack:
            async def connect(*args, **kwargs):
                return await stack.enter_async_context(Client(stdio_client(params(*args, **kwargs))))

            first = await connect(a)
            second = await connect(a)
            other = await connect(b)
            claude = await connect(a, "claude-code")
            viewer = await connect(a, viewer=True)
            result = await viewer.call_tool("tapl_viewer_get_bundle", {})
            assert not result.is_error, result.content
            assert (await viewer.call_tool("tapl_summarize_run", {})).is_error
            assert (await claude.call_tool("tapl_get_next", {"session_id": "one"})).is_error
            assert viewer_runtime.status() is None

            async def write(client, owner):
                result = await client.call_tool("tapl_summarize_run", {
                    "summary": owner, "session_id": owner, "work_type": "analysis", "workflow_mode": "fast"})
                assert not result.is_error, result.content
                return result.structured_content

            calls = [(first, "one"), (second, "two"), (other, "one"), (claude, "claude-code:one")]
            receipts = await asyncio.gather(*(write(*args) for args in calls))
            assert len({row["active_run"]["id"] for row in receipts}) == len(calls)
            running = viewer_runtime.status()
            assert running.owner == "mcp"
            for (client, owner), receipt in zip(calls, receipts):
                result = await client.call_tool("tapl_get_next", {"session_id": owner})
                assert result.structured_content["state_summary"]["active_run"]["id"] == receipt["active_run"]["id"]
                assert receipt["viewer_url"].startswith(running.url + "/")
            assert json.loads(endpoint.read_bytes())["pid"] == children[0].pid
            with urlopen(running.url, timeout=4) as page:
                assert page.status == 200

    try:
        asyncio.run(asyncio.wait_for(exercise(), 30))
    finally:
        keeper.close()
    sleep(3)  # Both the last-agent release grace and test daemon grace have elapsed.
    assert viewer_runtime.status() is not None and children[0].poll() is None
    children[0].terminate()
    children[0].wait(timeout=5)
    wait_until(lambda: viewer_runtime.status() is None)


def test_proxy_preserves_handshake_and_never_replays_an_unacknowledged_write(monkeypatch):
    proxy = mcp_proxy.Proxy()
    replies = []
    monkeypatch.setattr(proxy, "emit", replies.append)
    init = {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}
    proxy.send(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": init}).encode())
    start = Mock()
    monkeypatch.setattr(ipc, "connect", start)
    for ident, tool in [(2, "tapl_save_settings"), (3, "tapl_get_settings")]:
        client, peer = socket.socketpair()
        start.return_value = (client, {})
        message = {"jsonrpc": "2.0", "id": ident, "method": "tools/call", "params": {"name": tool}}
        proxy.send(json.dumps(message).encode())
        with peer, peer.makefile("rb") as stream:
            peer.settimeout(2)
            assert json.loads(stream.readline()) == message
        proxy.reader.join(2)
        assert replies[-1]["error"]["code"] == -32000 and replies[-1]["id"] == ident
        assert start.call_count == ident - 1 and start.call_args.args[0]["initialize"] == init


def test_inactive_workspace_expiry_and_shared_encoder(monkeypatch, tmp_path):
    backend = daemon.Backend(tmp_path)
    key = daemon.Binding(tmp_path, "codex", False)
    backend.servers[key] = object()
    backend.last_used[key] = 0
    backend.active[key] = 1
    backend.maintain(daemon.WORKSPACE_IDLE)
    assert key in backend.servers
    backend.active.clear()
    backend.maintain(daemon.WORKSPACE_IDLE)
    assert not backend.servers
    encoder = Mock()
    encoder.return_value.encode.return_value = [b"vector"]
    monkeypatch.setattr(embeddings.embedding_model, "Encoder", encoder)
    embeddings._local_model.cache_clear()
    with ThreadPoolExecutor(max_workers=6) as pool:
        assert list(pool.map(embeddings.local_query_embedding_blob, ["q"] * 12, ["model"] * 12)) == [b"vector"] * 12
    assert encoder.call_count == 1
    embeddings.release_idle_model(embeddings._last_query + 299)
    assert embeddings._local_model.cache_info().currsize == 1
    embeddings.release_idle_model(embeddings._last_query + 300)
    assert embeddings._local_model.cache_info().currsize == 0


@pytest.mark.parametrize("connected", [False, True])
def test_proxy_does_not_convert_other_errors_or_reconnects_to_standalone(monkeypatch, connected):
    import io
    from taplctl import mcp_server

    proxy = mcp_proxy.Proxy()
    if connected:
        proxy.reader = Mock()  # A previously connected daemon is now gone.
    cause = PermissionError("unclassified permission error")
    failure = ipc.DaemonAccessDenied("start.lock", cause) if connected else cause
    monkeypatch.setattr(ipc, "connect", Mock(side_effect=failure))
    fallback = Mock()
    monkeypatch.setattr(mcp_server, "continue_stdio", fallback)
    request = b'{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"tapl_save_settings"}}\n'
    monkeypatch.setattr(sys, "stdin", Mock(buffer=io.BytesIO(request)))
    with pytest.raises(PermissionError):
        proxy.run()
    fallback.assert_not_called()
