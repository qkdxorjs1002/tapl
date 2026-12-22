"""One TAPL backend per user and compatible installation."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass
import json
import os
from pathlib import Path
import secrets
import socket
import stat
import time

from . import auto_reindex, daemon_ipc as ipc, embeddings, mcp_server, viewer_runtime
from .clients import client_scope, resolve_client
from .mcp_streams import Wire

DISCONNECT_GRACE = 60
WORKSPACE_IDLE = 600
TICKET_TTL = 15
MAX_LINE = 64 * 1024 * 1024


def _remove_unix_socket(path: Path, owned: os.stat_result | None = None) -> None:
    """Under server.lock, remove only an abandoned socket or our own listener."""
    try:
        info = path.lstat()
        if owned is None:
            if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.getuid():
                raise RuntimeError("Unexpected file at TAPL socket path")
            with socket.socket(socket.AF_UNIX) as probe:
                probe.settimeout(0.25)
                try:
                    probe.connect(str(path))
                except ConnectionRefusedError:
                    pass
                else:
                    raise RuntimeError("TAPL socket path is still in use")
            if not os.path.samestat(info, path.lstat()):
                raise RuntimeError("TAPL socket changed during startup")
        elif not os.path.samestat(owned, info):
            return
        path.unlink()
    except FileNotFoundError:
        pass


@dataclass(frozen=True)
class Binding:
    root: Path
    client: str
    viewer: bool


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
                await wire.serve(server)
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

    async def run(self, instance: str):
        path = self.root / "mcp.sock"
        if os.name == "nt":
            listener = await asyncio.start_server(self.accept, "127.0.0.1", 0, limit=MAX_LINE)
            self.address = {"port": listener.sockets[0].getsockname()[1]}
        else:
            _remove_unix_socket(path)
            listener = await asyncio.start_unix_server(self.accept, path, limit=MAX_LINE)
            owned = path.lstat()
            self.address = {"path": str(path)}
        async with listener:
            ipc.publish(self.root, dict(self.address, secret=self.secret, pid=os.getpid(), instance=instance))
            try:
                while True:
                    await asyncio.sleep(0.5)
                    if self.maintain(time.monotonic()):
                        listener.close()
                        break
            finally:
                ipc.remove_endpoint(self.root)
                if os.name != "nt":
                    _remove_unix_socket(path, owned)
        if self.clients:
            await asyncio.gather(*self.clients, return_exceptions=True)


def main(instance: str | None = None) -> None:
    root = ipc.runtime_dir()
    with ipc.exclusive(root / "server.lock", ipc.START_TIMEOUT):
        asyncio.run(Backend(root).run(instance or secrets.token_hex(16)))


if __name__ == "__main__":
    main()
