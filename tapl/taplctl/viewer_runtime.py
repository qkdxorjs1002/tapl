"""Coordinate the lifetime of the shared loopback Viewer."""

from __future__ import annotations

import errno
import hmac
import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from time import monotonic, sleep
from typing import Any, Callable, Literal

from . import viewer
from .command_runtime import background_process_options


Owner = Literal["cli", "service", "mcp"]
CONTROL_PORT = 18080
PROTOCOL = "tapl-viewer/1"
MAX_MESSAGE = 1024
POLL_INTERVAL = 0.2
REQUEST_TIMEOUT = 0.3
START_TIMEOUT = 5.0
LEASE_INTERVAL = 2.0
LEASE_TIMEOUT = 8.0
RELEASE_GRACE = 0.5


@dataclass(frozen=True)
class Status:
    owner: Owner
    port: int
    instance: str

    @property
    def url(self) -> str:
        return f"http://{viewer.DEFAULT_HOST}:{self.port}"


def _address() -> tuple[str, int]:
    return viewer.DEFAULT_HOST, CONTROL_PORT


def _message(**fields: object) -> bytes:
    return json.dumps({"protocol": PROTOCOL, **fields}).encode("ascii")


def _decode(message: bytes) -> dict[str, Any]:
    try:
        data = json.loads(message)
    except (ValueError, RecursionError):
        return {}
    if isinstance(data, dict) and data.get("protocol") == PROTOCOL:
        return data
    return {}


def _request(command: str, **fields: str) -> dict[str, Any]:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
            client.settimeout(REQUEST_TIMEOUT)
            client.connect(_address())
            client.send(_message(command=command, **fields))
            return _decode(client.recv(MAX_MESSAGE))
    except OSError:
        return {}


def _status(response: dict[str, Any]) -> Status | None:
    owner = response.get("owner")
    port = response.get("port")
    instance = response.get("instance")
    if owner in ("cli", "service", "mcp") and type(port) is int and 0 < port <= 65535 and isinstance(instance, str):
        return Status(owner, port, instance)
    return None


def status() -> Status | None:
    return _status(_request("status"))


def _key_path() -> Path:
    return Path.home() / ".tapl" / "viewer-stop.key"


def _write_stop_key(key: bytes) -> Path:
    path = _key_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
        temporary_path = Path(temporary.name)
        try:
            temporary.write(key)
            temporary.close()
            temporary_path.replace(path)
        finally:
            temporary_path.unlink(missing_ok=True)
    return path


def _stop_proof(key: bytes, instance: str) -> str:
    return hmac.digest(key, instance.encode("utf-8"), "sha256").hex()


def stop_cli() -> bool:
    running = status()
    if running is None:
        return False
    if running.owner != "cli":
        source = "Homebrew service" if running.owner == "service" else "agent MCP"
        raise viewer.ViewerError(f"Viewer is managed by {source} ({running.url}). Stop it from that source.")
    try:
        with _key_path().open("rb") as key_file:
            key = key_file.read(33)
    except OSError as exc:
        raise viewer.ViewerError("Run viewer stop as the user who started the Viewer.") from exc
    proof = _stop_proof(key, running.instance)
    if not _request("stop", proof=proof).get("stopping"):
        raise viewer.ViewerError("The Viewer did not accept the stop request. Check viewer status and retry.")
    deadline = monotonic() + START_TIMEOUT
    while monotonic() < deadline:
        current = status()
        if current is None or current.instance != running.instance:
            return True
        sleep(POLL_INTERVAL)
    raise viewer.ViewerError("The Viewer is still stopping. Check viewer status before retrying.")


def _reserve(control: socket.socket) -> Status | None:
    if os.name == "nt":
        control.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    deadline = monotonic() + START_TIMEOUT
    while True:
        try:
            control.bind(_address())
            return None
        except OSError as exc:
            if exc.errno not in (errno.EADDRINUSE, errno.EACCES, 10013, 10048):
                raise
            existing = status()
            if existing is not None:
                return existing
            if monotonic() >= deadline:
                raise viewer.ViewerError(f"Viewer coordination port {CONTROL_PORT}/udp is unavailable.") from exc
            sleep(POLL_INTERVAL)


def _control_loop(control: socket.socket, running: Status, key: bytes | None,
                  browser_active: Callable[[], bool] | None = None) -> None:
    info = _message(owner=running.owner, port=running.port, instance=running.instance)
    stop_proof = _stop_proof(key, running.instance) if key is not None else None
    leases: dict[str, float] = {}
    idle_until = monotonic() + LEASE_TIMEOUT
    control.settimeout(POLL_INTERVAL)
    while True:
        now = monotonic()
        if running.owner == "mcp":
            leases = {lease: expiry for lease, expiry in leases.items() if now < expiry}
            if not leases and now >= idle_until and not (browser_active and browser_active()):
                return
        try:
            packet, peer = control.recvfrom(65535)
        except TimeoutError:
            continue
        except ConnectionResetError:
            # A local requester can close before receiving its reply on Windows.
            continue
        if len(packet) > MAX_MESSAGE:
            continue
        request = _decode(packet)
        command = request.get("command")
        lease = request.get("lease")
        if command == "status":
            control.sendto(info, peer)
        elif command == "lease" and isinstance(lease, str) and len(lease) == 32:
            if running.owner == "mcp":
                leases[lease] = monotonic() + LEASE_TIMEOUT
            control.sendto(info, peer)
        elif command == "release" and isinstance(lease, str):
            if leases.pop(lease, None) is not None and not leases:
                idle_until = monotonic() + RELEASE_GRACE
            control.sendto(_message(), peer)
        elif command == "stop" and stop_proof is not None:
            proof = request.get("proof")
            if isinstance(proof, str) and proof.isascii() and hmac.compare_digest(proof, stop_proof):
                control.sendto(_message(stopping=True), peer)
                return


def serve(app: viewer.ViewerApplication, *, owner: Owner, port: int, allowed_origins: tuple[str, ...],
          embedded: bool = False) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as control:
        existing = _reserve(control)
        if existing is not None:
            print(f"tapl viewer: {existing.url} (already running via {existing.owner})", flush=True)
            return
        index_path = app.asset_root / viewer.INDEX_PATH
        if not index_path.is_file():
            raise viewer.ViewerError(f"Viewer assets are missing: {index_path}")
        with viewer.create_server(app, port=port, allowed_origins=allowed_origins) as http:
            http.embedded = embedded
            running = Status(owner, http.server_address[1], secrets.token_hex(16))
            key = secrets.token_bytes(32) if owner == "cli" else None
            key_file = _write_stop_key(key) if key is not None else None
            worker = threading.Thread(target=http.serve_forever, kwargs={"poll_interval": POLL_INTERVAL}, daemon=True)
            try:
                worker.start()
                print(f"tapl viewer: {running.url}", flush=True)
                workspace = app.default_workspace or "choose one in the browser"
                print(f"workspace: {workspace}", flush=True)
                _control_loop(control, running, key, http.browser_active if embedded else None)
            except KeyboardInterrupt:
                print("\ntapl viewer stopped", flush=True)
            finally:
                if worker.ident is not None:
                    http.shutdown()
                    worker.join()
                if key_file is not None:
                    key_file.unlink(missing_ok=True)


def _spawn(port: int) -> subprocess.Popen[bytes]:
    return subprocess.Popen(
        [sys.executable, "-m", "taplctl.viewer_runtime", str(CONTROL_PORT), str(port)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        **background_process_options(),
    )


class AgentViewer:
    """Request Viewer startup and keep an MCP-owned Viewer available while connected."""

    def __init__(self) -> None:
        self._lease = secrets.token_hex(16)
        self._ready = threading.Event()
        self._closed = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def __enter__(self) -> AgentViewer:
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._closed.set()
        self._thread.join()
        _request("release", lease=self._lease)

    def status(self) -> Status | None:
        self._ready.wait(START_TIMEOUT)
        return status()

    def _renew(self) -> Status | None:
        return _status(_request("lease", lease=self._lease))

    def _launch(self, port: int) -> None:
        child = _spawn(port)
        threading.Thread(target=child.wait, daemon=True).start()

    def _start(self, port: int) -> Status | None:
        if self._closed.is_set():
            return None
        try:
            self._launch(port)
        except OSError:
            return None
        deadline = monotonic() + START_TIMEOUT
        while not self._closed.wait(POLL_INTERVAL):
            running = self._renew()
            if running is not None or monotonic() >= deadline:
                return running
        return None

    def _run(self) -> None:
        try:
            running = self._renew() or self._start(viewer.DEFAULT_PORT)
        finally:
            self._ready.set()
        while not self._closed.wait(LEASE_INTERVAL):
            current = self._renew()
            if current is None and running is not None and running.owner == "mcp":
                # Some hosts terminate the original MCP process tree on disconnect.
                current = self._start(running.port)
            running = current or running


class SharedBrowser:
    """Lazily hold one Agent lease. An owned HTTP listener runs inside the daemon."""

    def __init__(self):
        self._lock = threading.Lock()
        self._lease: AgentViewer | None = None
        self._worker: threading.Thread | None = None

    def status(self) -> Status | None:
        with self._lock:
            if self._lease is None:
                self._lease = _EmbeddedLease(self).__enter__()
            return self._lease.status()

    def release(self) -> None:
        with self._lock:
            if self._lease is not None:
                self._lease.__exit__()
                self._lease = None

    def serving(self) -> bool:
        return self._worker is not None and self._worker.is_alive()

    def launch(self, port: int) -> None:
        if self.serving():
            return

        def run() -> None:
            try:
                serve(viewer.ViewerApplication(), owner="mcp", port=port, allowed_origins=(), embedded=True)
            except (OSError, viewer.ViewerError):
                # A failed link must not turn a committed RUN into a failed write.
                return

        self._worker = threading.Thread(target=run, daemon=True)
        self._worker.start()


class _EmbeddedLease(AgentViewer):
    def __init__(self, browser: SharedBrowser):
        super().__init__()
        self.browser = browser

    def _launch(self, port: int) -> None:
        self.browser.launch(port)


if __name__ == "__main__":
    CONTROL_PORT = int(sys.argv[1])
    serve(viewer.ViewerApplication(), owner="mcp", port=int(sys.argv[2]), allowed_origins=())
