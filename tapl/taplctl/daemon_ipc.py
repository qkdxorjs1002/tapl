"""Private local transport and startup election. Keep the client side stdlib-only."""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import socket
import stat
import subprocess
import sys
import threading
import time

from . import __version__
from .command_runtime import background_process_options

START_TIMEOUT = 10.0
PROTOCOL = 1
MAX_HEADER = 64 * 1024
WINDOWS = os.name == "nt"


class DaemonAccessDenied(PermissionError):
    """Only a local Windows runtime file was inaccessible before request delivery."""

    def __init__(self, resource: str, cause: PermissionError):
        super().__init__(*cause.args)
        self.resource = resource


def _file_io(operation, *, fallback_resource: str | None = None):
    # A Windows sharing violation can be transient. Never retry a tool call,
    # a socket operation, or the body of a critical section here.
    retries = 25 if WINDOWS else 0
    while True:
        try:
            return operation()
        except PermissionError as exc:
            if not retries:
                if WINDOWS and fallback_resource:
                    raise DaemonAccessDenied(fallback_resource, exc) from exc
                raise
            retries -= 1
            time.sleep(0.04)


def _paths() -> dict[str, str]:
    # Overrides may be relative to the launcher's workspace. The daemon has
    # a different working directory and must see the same absolute paths.
    return {name: str(Path(value).expanduser().absolute())
            for name in ("TAPL_MODEL_CACHE", "TAPL_SEARCHD_SOCKET") if (value := os.environ.get(name))}


def runtime_dir() -> Path:
    # Incompatible installations and explicitly different model stores cannot
    # share an interpreter. In particular, never inherit a different searchd.
    key = [PROTOCOL, __version__, str(Path(__file__).resolve()), str(Path(sys.prefix).resolve()), str(Path.home()),
           _paths()]
    name = hashlib.sha256(json.dumps(key).encode()).hexdigest()[:20]
    root = Path.home() / ".tapl" / "run" / name
    if not WINDOWS and len(os.fsencode(root / "mcp.sock")) >= 103:
        root = Path("/tmp") / f"tapl-{os.getuid()}-{name}"
    # The endpoint holds a secret. Do not relax the directory ACL for a
    # differently restricted process, even if it shares the same home path.
    def prepare():
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        return root.lstat()

    info = _file_io(prepare, fallback_resource="runtime directory")
    if not stat.S_ISDIR(info.st_mode) or (
        not WINDOWS and (info.st_uid != os.getuid() or info.st_mode & 0o077)
    ):
        raise PermissionError(f"TAPL runtime directory must be private: {root}")
    return root


@contextmanager
def exclusive(path: Path, timeout: float):
    """Kernel releases the lock even if a launcher or server is killed."""
    # Opening a lock file and contending for its lock are distinct failures.
    # An active owner must never cause a launcher to bypass startup election.
    resource = "start.lock" if path.name == "start.lock" else None
    with _file_io(lambda: path.open("a+b"), fallback_resource=resource) as handle:
        end = time.monotonic() + timeout
        while True:
            try:
                if WINDOWS:
                    import msvcrt
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except (BlockingIOError, PermissionError):
                if time.monotonic() >= end:
                    raise TimeoutError(f"TAPL lock busy: {path.name}")
                time.sleep(0.04)
        yield


def read_endpoint(root: Path) -> dict:
    path = root / "endpoint.json"
    return json.loads(_file_io(lambda: path.read_text(encoding="utf-8"), fallback_resource="endpoint.json"))


def remove_endpoint(root: Path) -> None:
    path = root / "endpoint.json"
    _file_io(lambda: path.unlink(missing_ok=True))


def publish(root: Path, endpoint: dict) -> None:
    temporary = root / "endpoint.new"
    temporary.unlink(missing_ok=True)
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
        out.write(json.dumps(endpoint).encode())
    _file_io(lambda: temporary.replace(root / "endpoint.json"))


def proof(secret: str, nonce: str) -> bytes:
    return hmac.digest(secret.encode(), nonce.encode(), "sha256").hex().encode() + b"\n"


def _dial(root: Path, header: dict) -> tuple[socket.socket, dict]:
    endpoint = read_endpoint(root)
    if WINDOWS:
        sock = socket.create_connection(("127.0.0.1", endpoint["port"]), timeout=1)
    else:
        sock = socket.socket(socket.AF_UNIX)
    try:
        sock.settimeout(START_TIMEOUT)
        if not WINDOWS:
            sock.connect(str(root / "mcp.sock"))
        with sock.makefile("rb") as stream:
            if WINDOWS:
                # A stale port can be reused by an unrelated local service.
                nonce = secrets.token_hex(32)
                sock.sendall(json.dumps({"nonce": nonce}).encode() + b"\n")
                if not hmac.compare_digest(stream.readline(66), proof(endpoint["secret"], nonce)):
                    raise ConnectionResetError("Invalid TAPL daemon proof")
            sock.sendall(json.dumps(dict(header, secret=endpoint["secret"])).encode() + b"\n")
            data = stream.readline(MAX_HEADER)
            if not data:
                raise ConnectionResetError("TAPL closed the handshake")
            answer = json.loads(data)
        if "error" in answer:
            raise RuntimeError(answer["error"])
        if answer.get("protocol") != PROTOCOL:
            raise RuntimeError("Incompatible TAPL daemon")
        sock.settimeout(None)
        return sock, answer
    except BaseException:
        sock.close()
        raise


def _launch(root: Path) -> subprocess.Popen:
    # Do not import from a requesting project or its PYTHONPATH. The explicit
    # path also works for editable installs and the development test runner.
    source = Path(__file__).resolve().parents[1]
    bootstrap = ("import sys; sys.path.insert(0, sys.argv[1]); "
                 "from taplctl.daemon import main; main()")
    # Keep the host session, credentials and project-specific Python settings
    # out of a process that will outlive its first caller.
    keep = {"HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "SYSTEMROOT", "WINDIR", "APPDATA",
            "LOCALAPPDATA", "COMSPEC", "PATH", "PATHEXT", "LANG", "LC_ALL", "LC_CTYPE", "TZ",
            "TMPDIR", "TEMP", "TMP", "SSL_CERT_FILE", "SSL_CERT_DIR", "HTTPS_PROXY", "NO_PROXY"}
    env = {key: value for key, value in os.environ.items() if key.upper() in keep}
    env.update(_paths())
    child = subprocess.Popen(
        [sys.executable, "-I", "-c", bootstrap, str(source)], cwd=root, env=env,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        **background_process_options(),
    )
    threading.Thread(target=child.wait, daemon=True).start()
    return child


def connect(header: dict) -> tuple[socket.socket, dict]:
    """Only retry the binding handshake. A tool message is never replayed."""
    root = runtime_dir()
    unavailable = (FileNotFoundError, ConnectionRefusedError, ConnectionResetError, BrokenPipeError)
    try:
        return _dial(root, header)
    except unavailable:
        pass
    with exclusive(root / "start.lock", START_TIMEOUT):
        try:
            return _dial(root, header)
        except unavailable:
            pass
        child = _launch(root)
        end = time.monotonic() + START_TIMEOUT
        while time.monotonic() < end:
            try:
                return _dial(root, header)
            except unavailable:
                if child.poll() is not None:
                    raise RuntimeError(f"TAPL daemon exited during startup ({child.returncode})")
                time.sleep(0.04)
    raise TimeoutError("Timed out starting TAPL daemon")
