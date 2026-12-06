"""Exercise Viewer ownership and readiness across real local processes."""

import asyncio
import json
import os
import socket
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from time import monotonic, sleep
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request, urlopen

import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters, stdio_client

from taplctl import db, viewer, viewer_runtime


def free_port(kind=socket.SOCK_STREAM):
    with socket.socket(socket.AF_INET, kind) as sock:
        sock.bind((viewer.DEFAULT_HOST, 0))
        return sock.getsockname()[1]


def wait_for(predicate, timeout=12):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        result = predicate()
        if result:
            return result
        sleep(0.05)
    pytest.fail("Timed out waiting for the Viewer state to change")


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    workspace = tmp_path / "agent workspace"
    (workspace / ".git").mkdir(parents=True)
    db.initialize_workspace(workspace)
    control_port = free_port(socket.SOCK_DGRAM)
    browser_port = free_port()
    key_path = tmp_path / "viewer-stop.key"
    monkeypatch.setattr(viewer_runtime, "CONTROL_PORT", control_port)
    source = Path(viewer.__file__).parents[1]
    env = {**os.environ, "PYTHONPATH": str(source), "TAPL_CLIENT": "codex", "TAPL_MCP_MODE": ""}
    startup = (
        "from pathlib import Path; from taplctl import viewer, viewer_runtime; "
        f"viewer_runtime.CONTROL_PORT = {control_port}; viewer.DEFAULT_PORT = {browser_port}; "
        f"viewer_runtime._key_path = lambda: Path({str(key_path)!r}); "
    )

    def cli(*args):
        return [sys.executable, "-c", startup + "from taplctl.cli import main; raise SystemExit(main())", "viewer", *args]

    def agent(mode=""):
        return StdioServerParameters(
            command=sys.executable,
            args=["-c", startup + "from taplctl import mcp_server; "
                  "mcp_server.tapl_install.auto_install_if_needed = lambda **_: None; mcp_server.main()"],
            cwd=workspace,
            env={**env, "TAPL_MCP_MODE": mode},
        )

    def invoke(*args):
        return subprocess.run(cli(*args), env=env, cwd=workspace, capture_output=True, text=True, timeout=12)

    @contextmanager
    def launch(*args):
        with subprocess.Popen(cli(*args), env=env, cwd=workspace, stdout=subprocess.DEVNULL) as child:
            try:
                yield child
            finally:
                if child.poll() is None:
                    child.terminate()
                child.wait(timeout=10)

    return browser_port, agent, invoke, launch


def assert_browser_ready(running):
    with urlopen(running.url, timeout=4) as response:
        assert response.status == 200


def assert_link_opens_run(running, link):
    target = parse_qs(urlsplit(link).fragment)
    workspace, = target["workspace"]
    run_id, = target["run"]
    source, = target["source_db"]
    message = {"command": "ready", "workspace": workspace, "runId": run_id, "source_db": source}
    request = Request(f"{running.url}/api/message", data=json.dumps(message).encode("utf-8"),
                      headers={"Origin": running.url, "Content-Type": "application/json"})
    with urlopen(request, timeout=4) as response:
        assert json.load(response)["view"]["snapshot"]["run"]["id"] == run_id


def test_cli_and_service_cannot_serve_two_ports_at_once(runtime):
    browser_port, _, invoke, launch = runtime
    second_port = free_port()
    with launch("--port", str(browser_port)) as cli, launch("--service", "--port", str(second_port)) as service:
        running = wait_for(viewer_runtime.status)
        winner, loser = (cli, service) if running.owner == "cli" else (service, cli)
        assert loser.wait(timeout=10) == 0
        assert winner.poll() is None
        assert running.port == (browser_port if running.owner == "cli" else second_port)
        assert_browser_ready(running)
        with socket.socket() as unused:
            unused.bind((viewer.DEFAULT_HOST, second_port if running.owner == "cli" else browser_port))
        assert running.url in invoke("status").stdout


def test_cli_stop_checks_owner_and_stops_only_its_own_viewer(runtime):
    browser_port, _, invoke, launch = runtime
    with launch("--service", "--port", str(browser_port)) as service:
        running = wait_for(viewer_runtime.status)
        assert running.owner == "service"
        assert running.url in invoke("--port", str(free_port())).stdout
        rejected = invoke("stop")
        assert rejected.returncode == 1
        assert "Homebrew service" in rejected.stderr
        assert service.poll() is None
        assert viewer_runtime.status() == running
    with launch("--port", str(browser_port)) as cli:
        running = wait_for(viewer_runtime.status)
        assert running.owner == "cli"
        rejected = viewer_runtime._request("stop", proof="invalid")
        assert not rejected
        assert viewer_runtime.status() == running
        stopped = invoke("stop")
        assert stopped.returncode == 0, stopped.stderr
        assert cli.wait(timeout=10) == 0
        assert viewer_runtime.status() is None


async def run_url(client, summary):
    result = await client.call_tool(
        "tapl_summarize_run", {"summary": summary, "work_type": "analysis", "workflow_mode": "fast"},
    )
    assert not result.is_error, result.content
    return result.structured_content.get("viewer_url")


def test_agent_mcp_shares_viewer_and_cleans_up_after_last_connection(runtime):
    browser_port, agent, invoke, launch = runtime

    async def exercise():
        ready = asyncio.get_running_loop().create_future()
        close_first = asyncio.Event()

        async def first_connection():
            async with Client(stdio_client(agent())) as first:
                ready.set_result(await run_url(first, "first"))
                await close_first.wait()

        first = asyncio.create_task(first_connection())
        try:
            link = await asyncio.wait_for(ready, 12)
            assert urlsplit(link).port == browser_port
            running = viewer_runtime.status()
            assert running is not None and running.owner == "mcp"
            assert_browser_ready(running)
            assert_link_opens_run(running, link)
            async with Client(stdio_client(agent())) as second:
                assert urlsplit(await run_url(second, "second")).port == browser_port
                with launch("--service", "--port", str(free_port())) as service:
                    assert service.wait(timeout=10) == 0
                rejected = invoke("stop")
                assert rejected.returncode == 1
                assert "agent MCP" in rejected.stderr
                close_first.set()
                await first
                restored = await asyncio.to_thread(wait_for, viewer_runtime.status)
                assert (restored.owner, restored.port) == (running.owner, running.port)
                assert_browser_ready(restored)
                assert urlsplit(await run_url(second, "after owner disconnect")).port == browser_port
        finally:
            close_first.set()
            await first

    asyncio.run(exercise())
    wait_for(lambda: viewer_runtime.status() is None)


def test_viewer_mcp_profile_skips_browser_server_and_agent_link_reuses_cli_port(runtime):
    browser_port, agent, invoke, launch = runtime
    cli_port = free_port()
    assert cli_port != browser_port

    async def exercise():
        async with Client(stdio_client(agent("viewer"))) as client:
            assert "tapl_viewer_get_status" in {tool.name for tool in (await client.list_tools()).tools}
            assert viewer_runtime.status() is None
        with launch("--port", str(cli_port)):
            running = wait_for(viewer_runtime.status)
            async with Client(stdio_client(agent())) as client:
                assert urlsplit(await run_url(client, "reuse CLI")).port == cli_port
                assert viewer_runtime.status() == running
                assert invoke("stop").returncode == 0
                await asyncio.sleep(viewer_runtime.LEASE_INTERVAL + 0.3)
                assert await run_url(client, "CLI stopped") is None
                assert viewer_runtime.status() is None

    asyncio.run(exercise())


def test_agent_retains_run_when_the_viewer_port_is_unavailable(runtime):
    browser_port, agent, _, _ = runtime

    async def exercise():
        async with Client(stdio_client(agent())) as client:
            assert await run_url(client, "viewer unavailable") is None

    with socket.socket() as unrelated:
        unrelated.bind((viewer.DEFAULT_HOST, browser_port))
        unrelated.listen()
        asyncio.run(exercise())
        assert viewer_runtime.status() is None
