"""One TAPL backend per user and compatible installation."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass
import json
import os
from pathlib import Path
import secrets
import time

from mcp.server.stdio import stdio_server

from . import auto_reindex, daemon_ipc as ipc, embeddings, mcp_server, viewer_runtime
from .clients import client_scope, resolve_client

DISCONNECT_GRACE = 60
WORKSPACE_IDLE = 600
TICKET_TTL = 15
MAX_LINE = 64 * 1024 * 1024


@dataclass(frozen=True)
class Binding:
    root: Path
    client: str
    viewer: bool


class Wire:
    """Adapt the local byte stream to the pinned SDK's explicit stdio streams.

    Each connection owns a distinct SDK protocol session. A proxy that already
    answered discovery replays only the initial handshake, never any tools.
    """

    def __init__(self, reader, writer, initialize, touch):
        self.reader = reader
        self.writer = writer
        self.initialize = initialize
        self.touch = touch
        self.initializing = initialize is not None

    async def __aiter__(self):
        if self.initializing:
            yield json.dumps({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": self.initialize})
            yield '{"jsonrpc":"2.0","method":"notifications/initialized"}'
        async for line in self.reader:
            self.touch()
            yield line.decode("utf-8", errors="replace")

    async def write(self, line: str):
        if self.initializing:
            self.initializing = False
            if "error" in json.loads(line):
                raise ValueError("Invalid TAPL initialization")
            return
        self.writer.write(line.encode("utf-8"))

    async def flush(self):
        await self.writer.drain()


class Backend:
    def __init__(self, root: Path):
        self.root = root
        self.secret = secrets.token_hex(32)
        self.address = {}
        self.tickets: dict[str, tuple[float, Binding]] = {}
        self.servers = {}
        self.last_used: dict[Binding, float] = {}
        self.active: dict[Binding, int] = {}
        self.idle_since = time.monotonic()
        self.clients: set[asyncio.Task] = set()
        self.starting = asyncio.Lock()
        self.browser = viewer_runtime.SharedBrowser()

    async def server_for(self, binding: Binding):
        async with self.starting:
            if binding not in self.servers:
                self.servers[binding] = await asyncio.to_thread(
                    mcp_server.create_server, workspace_root=binding.root, client=binding.client,
                    viewer_mode=binding.viewer, refresh_install=True,
                    agent_viewer=None if binding.viewer else self.browser,
                )
            return self.servers[binding]

    def bind(self, header: dict) -> Binding:
        if "ticket" in header:
            ticket = self.tickets.pop(header["ticket"], None)
            if ticket is None or ticket[0] < time.monotonic():
                raise ValueError("Invalid or expired Viewer ticket")
            return ticket[1]
        if not secrets.compare_digest(header.get("secret", ""), self.secret):
            raise ValueError("Invalid TAPL connection")
        if not isinstance(header.get("viewer"), bool) or not isinstance(header.get("client"), str):
            raise ValueError("Invalid TAPL profile")
        root = Path(header["root"])
        if not root.is_absolute() or not root.is_dir() or root.resolve() != root:
            raise ValueError("Invalid TAPL workspace")
        return Binding(root, resolve_client(header["client"]), header["viewer"])

    async def read_header(self, reader):
        line = await asyncio.wait_for(reader.readline(), ipc.START_TIMEOUT)
        if not line or len(line) > ipc.MAX_HEADER:
            raise ValueError("Missing or oversized TAPL header")
        header = json.loads(line)
        if not isinstance(header, dict):
            raise ValueError("Invalid TAPL header")
        return header

    async def handle(self, reader, writer):
        header = await self.read_header(reader)
        if "nonce" in header:
            if not isinstance(header["nonce"], str) or len(header["nonce"]) != 64:
                raise ValueError("Invalid TAPL challenge")
            writer.write(ipc.proof(self.secret, header["nonce"]))
            await writer.drain()
            header = await self.read_header(reader)
        binding = self.bind(header)
        if header.get("handoff"):
            if not binding.viewer or "ticket" in header:
                raise ValueError("Only the Viewer may request a direct connection")
            ticket = secrets.token_hex(32)
            self.tickets[ticket] = (time.monotonic() + TICKET_TTL, binding)
            writer.write(json.dumps(dict(self.address, protocol=ipc.PROTOCOL, ticket=ticket)).encode() + b"\n")
            await writer.drain()
            return
        with client_scope(binding.client):
            self.active[binding] = self.active.get(binding, 0) + 1
            try:
                server = await self.server_for(binding)
                if "ticket" not in header:
                    writer.write(json.dumps({"protocol": ipc.PROTOCOL}).encode() + b"\n")
                    await writer.drain()
                wire = Wire(reader, writer, header.get("initialize"), lambda: self.touch(binding))
                low = server._lowlevel_server
                async with stdio_server(stdin=wire, stdout=wire) as streams:
                    await low.run(*streams, low.create_initialization_options())
            finally:
                self.touch(binding)
                self.active[binding] -= 1
                if not self.active[binding]:
                    del self.active[binding]
                if not binding.viewer and not any(not b.viewer for b in self.active):
                    await asyncio.to_thread(self.browser.release)

    def touch(self, binding: Binding) -> None:
        self.last_used[binding] = time.monotonic()

    async def accept(self, reader, writer):
        task = asyncio.current_task()
        self.clients.add(task)
        try:
            await self.handle(reader, writer)
        except (KeyError, TypeError, ValueError, OSError, RuntimeError) as exc:
            with suppress(OSError):
                writer.write(json.dumps({"error": str(exc)}).encode() + b"\n")
                await writer.drain()
        finally:
            writer.close()
            self.clients.remove(task)
            self.idle_since = time.monotonic()

    def maintain(self, now: float) -> bool:
        for ticket, (expires, _) in list(self.tickets.items()):
            if now >= expires:
                del self.tickets[ticket]
        for binding, used in list(self.last_used.items()):
            if binding not in self.active and now - used >= WORKSPACE_IDLE:
                self.last_used.pop(binding)
                self.servers.pop(binding, None)
        embeddings.release_idle_model(now)
        return (not (self.clients or self.tickets or self.browser.serving() or auto_reindex.busy())
                and now - self.idle_since >= DISCONNECT_GRACE)

    async def run(self):
        path = self.root / "mcp.sock"
        if os.name == "nt":
            listener = await asyncio.start_server(self.accept, "127.0.0.1", 0, limit=MAX_LINE)
            self.address = {"port": listener.sockets[0].getsockname()[1]}
        else:
            path.unlink(missing_ok=True)
            listener = await asyncio.start_unix_server(self.accept, path, limit=MAX_LINE)
            self.address = {"path": str(path)}
        async with listener:
            ipc.publish(self.root, dict(self.address, secret=self.secret, pid=os.getpid()))
            try:
                while True:
                    await asyncio.sleep(0.5)
                    if self.maintain(time.monotonic()):
                        listener.close()
                        break
            finally:
                (self.root / "endpoint.json").unlink(missing_ok=True)
                if os.name != "nt":
                    path.unlink(missing_ok=True)
        if self.clients:
            await asyncio.gather(*self.clients, return_exceptions=True)


def main() -> None:
    root = ipc.runtime_dir()
    with ipc.exclusive(root / "server.lock", ipc.START_TIMEOUT):
        asyncio.run(Backend(root).run())


if __name__ == "__main__":
    main()
