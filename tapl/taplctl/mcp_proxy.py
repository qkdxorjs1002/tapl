"""Lightweight TAPL stdio entry point. The MCP SDK lives in the shared process."""

from __future__ import annotations

import json
from contextlib import suppress
import os
from pathlib import Path
import socket
import sys
import threading

from . import __version__, daemon_ipc
from .clients import resolve_client
from .command_runtime import configure_stdio

_CATALOG = Path(__file__).with_name("mcp_catalog.json")


class Discovery:
    """Reply to metadata requests without importing the SDK or opening a DB."""

    def __init__(self, profile: str):
        self.catalog = json.loads(_CATALOG.read_bytes())
        self.options = self.catalog[profile]
        self.info = dict(self.options["serverInfo"], version=__version__)
        self.initialize: dict | None = None
        self.modern = False

    def answer(self, request: dict) -> dict | None:
        method = request.get("method")
        params = request.get("params") or {}
        if not isinstance(params, dict):
            return None
        meta = params.get("_meta") or {}
        version = meta.get("io.modelcontextprotocol/protocolVersion") if isinstance(meta, dict) else None
        modern = version in self.catalog["modern"]
        if method == "initialize" and not self.modern and self.initialize is None:
            if not (isinstance(params.get("clientInfo"), dict) and isinstance(params.get("capabilities"), dict)
                    and isinstance(params.get("protocolVersion"), str)):
                return None
            self.initialize = params
            requested = params["protocolVersion"]
            return {
                "protocolVersion": requested if requested in self.catalog["handshake"] else self.catalog["latest"],
                "capabilities": self.options["capabilities"], "serverInfo": self.info,
                "instructions": self.options["instructions"],
            }
        if modern and self.initialize is None:
            self.modern = True
        elif self.initialize is None or version is not None:
            return None
        if method == "server/discover" and modern:
            result = {"supportedVersions": self.catalog["modern"], "capabilities": self.options["modernCapabilities"],
                      "instructions": self.options["instructions"]}
        elif method == "tools/list":
            result = {"tools": self.options.get("tools", self.catalog["codex"]["tools"])}
        elif method in ("resources/list", "resources/templates/list", "prompts/list"):
            result = {method.split("/")[0] if method != "resources/templates/list" else "resourceTemplates": []}
        elif method == "ping":
            result = {}
        else:
            return None
        if modern:
            result.update(resultType="complete", _meta={"io.modelcontextprotocol/serverInfo": self.info})
            if method != "ping":
                result.update(ttlMs=0, cacheScope="private")
        return result


class Proxy:
    def __init__(self) -> None:
        self.viewer = os.environ.get("TAPL_MCP_MODE") == "viewer"
        client = resolve_client()
        self.discovery = Discovery("viewer" if self.viewer else client)
        self.header = {"root": str(Path.cwd().resolve()), "client": client, "viewer": self.viewer}
        self.sock: socket.socket | None = None
        self.reader: threading.Thread | None = None
        self.lock = threading.Condition()
        self.pending: set[int | str] = set()

    def emit(self, message: dict) -> None:
        sys.stdout.buffer.write(json.dumps(message, separators=(",", ":")).encode() + b"\n")
        sys.stdout.buffer.flush()

    def disconnected(self, sock: socket.socket) -> None:
        if self.sock is sock:
            self.sock = None
            for key in self.pending:
                self.emit({"jsonrpc": "2.0", "id": key, "error": {
                    "code": -32000, "message": "TAPL connection lost. Check state before repeating a write."}})
            self.pending.clear()
            self.lock.notify_all()
        with suppress(OSError):
            sock.shutdown(socket.SHUT_RDWR)
        sock.close()

    def receive(self, sock: socket.socket) -> None:
        try:
            with sock.makefile("rb") as stream:
                for line in stream:
                    response = json.loads(line)
                    if not isinstance(response, dict) or response.get("jsonrpc") != "2.0":
                        break
                    with self.lock:
                        if self.sock is not sock:
                            return
                        if "method" not in response:
                            self.pending.discard(response.get("id"))
                            if not self.pending:
                                self.lock.notify_all()
                        sys.stdout.buffer.write(line)
                        sys.stdout.buffer.flush()
        except (ValueError, OSError):
            pass
        finally:
            with self.lock:
                self.disconnected(sock)

    def send(self, line: bytes) -> None:
        try:
            message = json.loads(line)
        except ValueError:
            with self.lock:
                self.emit({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}})
            return
        if (not isinstance(message, dict) or message.get("jsonrpc") != "2.0"
                or ("id" in message and not isinstance(message["id"], (int, str)))):
            with self.lock:
                self.emit({"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid request"}})
            return
        with self.lock:
            if self.sock is None:
                if message.get("method") == "notifications/initialized":
                    return
                if (self.viewer and os.environ.get("TAPL_VIEWER_HANDOFF") == "1"
                        and message.get("method") == "initialize" and "id" in message):
                    # A new extension uses this launcher only to discover the
                    # selected install and obtain a one-use Viewer-only ticket.
                    sock, reply = daemon_ipc.connect(dict(self.header, handoff=True))
                    sock.close()
                    self.emit({"jsonrpc": "2.0", "method": "notifications/tapl/viewer", "params": reply})
                    return
                result = self.discovery.answer(message)
                if result is not None:
                    if "id" in message:
                        self.emit({"jsonrpc": "2.0", "id": message["id"], "result": result})
                    return
                self.sock, _ = daemon_ipc.connect(dict(self.header, initialize=self.discovery.initialize))
                self.reader = threading.Thread(target=self.receive, args=(self.sock,), daemon=True)
                self.reader.start()
            sock = self.sock
            if "method" in message and isinstance(message.get("id"), (int, str)):
                self.pending.add(message["id"])
        try:
            sock.sendall(line if line.endswith(b"\n") else line + b"\n")
        except OSError:
            with self.lock:
                self.disconnected(sock)

    def run(self) -> None:
        try:
            for line in sys.stdin.buffer:
                try:
                    self.send(line)
                except daemon_ipc.DaemonAccessDenied as exc:
                    # Only an initial, unsent request can change transports. A
                    # previously attached proxy must never replay uncertain work.
                    if self.reader is not None or self.sock is not None:
                        raise
                    from .mcp_server import continue_stdio

                    print(f"tapl-mcp: access denied to {exc.resource}. "
                          "Using standalone stdio for this connection.", file=sys.stderr, flush=True)
                    continue_stdio(line, self.discovery.initialize)
                    return
        finally:
            with self.lock:
                # EOF on stdin can follow a piped request while stdout is
                # still open. The SDK cancels outstanding calls on socket EOF.
                self.lock.wait_for(lambda: not self.pending, timeout=daemon_ipc.START_TIMEOUT)
                sock = self.sock
                if sock is not None:
                    with suppress(OSError):
                        sock.shutdown(socket.SHUT_WR)
            if self.reader is not None:
                self.reader.join(timeout=daemon_ipc.START_TIMEOUT)
            with self.lock:
                if self.sock is not None:
                    with suppress(OSError):
                        self.sock.shutdown(socket.SHUT_RDWR)
                    self.disconnected(self.sock)


def main() -> None:
    configure_stdio()
    if os.environ.get("TAPL_DAEMON") == "0":
        from .mcp_server import main as standalone
        standalone()
        return
    try:
        Proxy().run()
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"tapl-mcp: {exc}", file=sys.stderr)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
