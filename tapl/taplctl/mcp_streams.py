"""Adapt the daemon and a proxy switching to in-process stdio to the same SDK session."""

from __future__ import annotations

import asyncio
import json
import sys

from mcp.server.stdio import stdio_server

from . import daemon_ipc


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

    async def serve(self, server):
        low = server._lowlevel_server
        async with stdio_server(stdin=self, stdout=self) as streams:
            await low.run(*streams, low.create_initialization_options())


class BufferedStdio:
    """Continue on the proxy's existing buffers, including any pipelined input."""

    def __init__(self, first: bytes):
        self.first = first
        self.stdin = sys.stdin.buffer
        self.stdout = sys.stdout.buffer
        self.pending: set[int | str] = set()
        self.drained = asyncio.Event()

    def track(self, line: bytes):
        try:
            message = json.loads(line)
        except ValueError:
            return  # The SDK owns protocol errors.
        if isinstance(message, dict) and "method" in message and isinstance(message.get("id"), (int, str)):
            self.pending.add(message["id"])
            self.drained.clear()

    async def __aiter__(self):
        self.track(self.first)
        yield self.first
        while line := await asyncio.to_thread(self.stdin.readline):
            self.track(line)
            yield line
        # As in Proxy.run, allow piped requests to finish before the SDK sees EOF.
        if self.pending:
            try:
                await asyncio.wait_for(self.drained.wait(), daemon_ipc.START_TIMEOUT)
            except TimeoutError:
                pass

    def write(self, line: bytes):
        message = json.loads(line)
        if "method" not in message:
            self.pending.discard(message.get("id"))
            if not self.pending:
                self.drained.set()
        self.stdout.write(line)

    async def drain(self):
        self.stdout.flush()
