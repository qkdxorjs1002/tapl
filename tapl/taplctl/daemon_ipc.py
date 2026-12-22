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
# Leave room for the Viewer's own initialization within its 10 s timeout.
CONNECT_TIMEOUT = 8.0
PROTOCOL = 1
MAX_HEADER = 64 * 1024
WINDOWS = os.name == "nt"


class DaemonAccessDenied(PermissionError):
    """Windows could not establish a private runtime before request delivery."""

    def __init__(self, resource: str, cause: OSError):
        super().__init__(*cause.args)
        self.resource = resource


class _LockBusy(TimeoutError):
    """A lock was contested after successfully opening the file."""


def _file_io(operation, *, fallback_resource: str | None = None, deadline: float | None = None):
    # A Windows sharing violation can be transient. Never retry a tool call,
    # a socket operation, or the body of a critical section here.
    retries = 25 if WINDOWS else 0
    while True:
        try:
            return operation()
        except PermissionError as exc:
            if not retries or (deadline is not None and time.monotonic() >= deadline):
                if WINDOWS and fallback_resource:
                    raise DaemonAccessDenied(fallback_resource, exc) from exc
                raise
            retries -= 1
            _pause(deadline)


def _pause(deadline: float | None) -> None:
    delay = 0.04
    if deadline is not None:
        delay = min(delay, max(0, deadline - time.monotonic()))
    time.sleep(delay)


def _paths() -> dict[str, str]:
    # Overrides may be relative to the launcher's workspace. The daemon has
    # a different working directory and must see the same absolute paths.
    return {name: str(Path(value).expanduser().absolute())
            for name in ("TAPL_MODEL_CACHE", "TAPL_SEARCHD_SOCKET") if (value := os.environ.get(name))}


def _windows_user_sid() -> str:
    """Read the account SID from the process token, independent of the inherited profile."""
    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    security = ctypes.WinDLL("advapi32", use_last_error=True)
    current = kernel.GetCurrentProcess
    current.argtypes = ()
    current.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL
    open_token = security.OpenProcessToken
    open_token.argtypes = (wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE))
    open_token.restype = wintypes.BOOL
    query = security.GetTokenInformation
    query.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD,
                      ctypes.POINTER(wintypes.DWORD))
    query.restype = wintypes.BOOL
    sid_length = security.GetLengthSid
    sid_length.argtypes = (wintypes.LPVOID,)
    sid_length.restype = wintypes.DWORD

    token = wintypes.HANDLE()
    if not open_token(current(), 0x0008, ctypes.byref(token)):  # TOKEN_QUERY
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        token_user = 1  # TOKEN_INFORMATION_CLASS.TokenUser
        size = wintypes.DWORD()
        query(token, token_user, None, 0, ctypes.byref(size))
        if ctypes.get_last_error() != 122 or not size.value:  # ERROR_INSUFFICIENT_BUFFER
            raise ctypes.WinError(ctypes.get_last_error())
        data = ctypes.create_string_buffer(size.value)
        if not query(token, token_user, data, len(data), ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        # TOKEN_USER begins with SID_AND_ATTRIBUTES.Sid. Only the SID bytes
        # are stable across processes, never the pointer or struct padding.
        sid = wintypes.LPVOID.from_buffer(data).value
        if not sid or not (length := sid_length(sid)):
            raise OSError("Missing Windows account SID")
        return ctypes.string_at(sid, length).hex()
    finally:
        close(token)


def runtime_dir() -> Path:
    # Incompatible installations and explicitly different model stores cannot
    # share an interpreter. In particular, never inherit a different searchd.
    key = [PROTOCOL, __version__, str(Path(__file__).resolve()), str(Path(sys.prefix).resolve()), str(Path.home()),
           _paths()]
    if WINDOWS:
        # Sandbox accounts can share USERPROFILE. Never touch another
        # account's locks or endpoint, even when token lookup fails.
        try:
            key.append(_windows_user_sid())
        except OSError as exc:
            raise DaemonAccessDenied("Windows account SID", exc) from exc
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
def exclusive(path: Path, timeout: float, *, deadline: float | None = None):
    """Kernel releases the lock even if a launcher or server is killed."""
    # Opening a lock file and contending for its lock are distinct failures.
    # An active owner must never cause a launcher to bypass startup election.
    end = time.monotonic() + timeout
    if deadline is not None:
        end = min(end, deadline)

    def open_lock():
        _check_metadata_path(path)
        return path.open("a+b")

    with _file_io(open_lock, fallback_resource=path.name, deadline=deadline) as handle:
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
                    raise _LockBusy(f"TAPL lock busy: {path.name}")
                _pause(end)
        yield


def _check_metadata_path(path: Path) -> None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISREG(info.st_mode):
        raise RuntimeError(f"Unexpected file type at TAPL {path.name}")


def read_endpoint(root: Path, *, deadline: float | None = None) -> dict:
    path = root / "endpoint.json"

    def read():
        _check_metadata_path(path)
        return path.read_text(encoding="utf-8")

    return json.loads(_file_io(read, fallback_resource="endpoint.json", deadline=deadline))


def _published_endpoint(root: Path, deadline: float) -> dict | None:
    # Only local metadata can be stale. Never classify an invalid response
    # from an authenticated peer as a stale file.
    try:
        value = read_endpoint(root, deadline=deadline)
    except (FileNotFoundError, ValueError, RecursionError):
        return None
    if not isinstance(value, dict) or type(value.get("pid")) is not int or value["pid"] <= 0:
        return None
    secret = value.get("secret")
    if not isinstance(secret, str) or len(secret) != 64 or any(c not in "0123456789abcdef" for c in secret):
        return None
    if WINDOWS:
        if type(value.get("port")) is not int or not 0 < value["port"] < 65536:
            return None
    elif value.get("path") != str(root / "mcp.sock"):
        return None
    return value


def remove_endpoint(root: Path) -> None:
    path = root / "endpoint.json"
    _file_io(lambda: path.unlink(missing_ok=True))


def publish(root: Path, endpoint: dict) -> None:
    temporary = root / "endpoint.new"
    _check_metadata_path(root / "endpoint.json")
    _check_metadata_path(temporary)
    _file_io(lambda: temporary.unlink(missing_ok=True))
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as out:
        out.write(json.dumps(endpoint).encode())
    _file_io(lambda: temporary.replace(root / "endpoint.json"))


def proof(secret: str, nonce: str) -> bytes:
    return hmac.digest(secret.encode(), nonce.encode(), "sha256").hex().encode() + b"\n"


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError("Timed out connecting to TAPL daemon")
    return remaining


def _reply(sock: socket.socket, deadline: float, limit: int) -> bytes:
    # Socket timeouts apply per recv. A trickle of partial data must not
    # extend the deadline. Neither side pipelines handshake messages.
    data = bytearray()
    while len(data) < limit:
        sock.settimeout(_remaining(deadline))
        chunk = sock.recv(min(limit - len(data), 4096))
        if not chunk:
            raise ConnectionResetError("TAPL closed the handshake")
        data.extend(chunk)
        if b"\n" in chunk:
            return bytes(data)
    raise RuntimeError("Oversized TAPL daemon reply")


def _dial(root: Path, header: dict, endpoint: dict, deadline: float) -> tuple[socket.socket, dict]:
    timeout = min(1.0, _remaining(deadline))
    if WINDOWS:
        sock = socket.create_connection(("127.0.0.1", endpoint["port"]), timeout=timeout)
    else:
        sock = socket.socket(socket.AF_UNIX)
    try:
        sock.settimeout(timeout)
        if not WINDOWS:
            sock.connect(str(root / "mcp.sock"))
        # Verify the listener before disclosing credentials on either transport.
        nonce = secrets.token_hex(32)
        sock.settimeout(_remaining(deadline))
        sock.sendall(json.dumps({"nonce": nonce}).encode() + b"\n")
        signature = _reply(sock, min(deadline, time.monotonic() + 1), 66)
        if not hmac.compare_digest(signature, proof(endpoint["secret"], nonce)):
            raise RuntimeError("Invalid TAPL daemon proof")
        sock.settimeout(_remaining(deadline))
        sock.sendall(json.dumps(dict(header, secret=endpoint["secret"])).encode() + b"\n")
        answer = json.loads(_reply(sock, deadline, MAX_HEADER))
        if not isinstance(answer, dict):
            raise RuntimeError("Invalid TAPL daemon reply")
        if "error" in answer:
            raise RuntimeError(answer["error"])
        if answer.get("protocol") != PROTOCOL:
            raise RuntimeError("Incompatible TAPL daemon")
        sock.settimeout(None)
        return sock, answer
    except BaseException:
        sock.close()
        raise


def _launch(root: Path, instance: str) -> subprocess.Popen:
    # Do not import from a requesting project or its PYTHONPATH. The explicit
    # path also works for editable installs and the development test runner.
    source = Path(__file__).resolve().parents[1]
    bootstrap = ("import sys; sys.path.insert(0, sys.argv[1]); "
                 "from taplctl.daemon import main; main(sys.argv[2])")
    # Keep the host session, credentials and project-specific Python settings
    # out of a process that will outlive its first caller.
    keep = {"HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "SYSTEMROOT", "WINDIR", "APPDATA",
            "LOCALAPPDATA", "COMSPEC", "PATH", "PATHEXT", "LANG", "LC_ALL", "LC_CTYPE", "TZ",
            "TMPDIR", "TEMP", "TMP", "SSL_CERT_FILE", "SSL_CERT_DIR", "HTTPS_PROXY", "NO_PROXY"}
    env = {key: value for key, value in os.environ.items() if key.upper() in keep}
    env.update(_paths())
    child = subprocess.Popen(
        [sys.executable, "-I", "-c", bootstrap, str(source), instance], cwd=root, env=env,
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        **background_process_options(),
    )
    threading.Thread(target=child.wait, daemon=True).start()
    return child


def _server_locked(root: Path, deadline: float) -> bool:
    # Only probe under start.lock. Release before launching the new owner.
    try:
        with exclusive(root / "server.lock", 0, deadline=deadline):
            return False
    except _LockBusy:
        return True


def _select_endpoint(root: Path, deadline: float) -> dict:
    """Serialize election through publication, never through SDK initialization."""
    with exclusive(root / "start.lock", CONNECT_TIMEOUT, deadline=deadline):
        child = None
        instance = None
        while time.monotonic() < deadline:
            endpoint = _published_endpoint(root, deadline)
            if child is not None:
                if child.poll() is not None:
                    raise RuntimeError(f"TAPL daemon exited during startup ({child.returncode})")
                # PID, port and even socket path may all be reused after a reboot.
                if endpoint is not None and endpoint.get("instance") == instance:
                    return endpoint
            elif not _server_locked(root, deadline):
                _remaining(deadline)
                instance = secrets.token_hex(16)
                child = _launch(root, instance)
            elif endpoint is not None:
                return endpoint
            _pause(deadline)
    raise TimeoutError("Timed out waiting for TAPL daemon endpoint")


def connect(header: dict) -> tuple[socket.socket, dict]:
    """Only retry the binding handshake. A tool message is never replayed."""
    deadline = time.monotonic() + CONNECT_TIMEOUT
    root = runtime_dir()
    while time.monotonic() < deadline:
        endpoint = _select_endpoint(root, deadline)
        try:
            return _dial(root, header, endpoint, deadline)
        except (FileNotFoundError, ConnectionRefusedError, ConnectionResetError, BrokenPipeError, TimeoutError):
            # A timeout alone never authorizes a replacement. Recheck the
            # lifetime lock under start.lock before any further launch.
            _pause(deadline)
    raise TimeoutError("Timed out connecting to TAPL daemon")
