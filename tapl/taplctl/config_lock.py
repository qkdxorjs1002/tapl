"""Cross-process exclusion for TAPL configuration writers."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import os
from pathlib import Path


@contextmanager
def config_write_lock(path: Path) -> Iterator[None]:
    """Lock the directory across a read/modify/replace, including first creation.

    Locking the TOML inode would lose exclusion on os.replace. Use a stable
    directory identity instead, with no sidecar to clean up or race on unlink.
    Call only for writes, as the containing directory may need to be created.
    """
    directory = path.resolve().parent
    directory.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        with _windows_mutex(directory):
            yield
    else:
        import fcntl

        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)


@contextmanager
def _windows_mutex(directory: Path) -> Iterator[None]:
    """A named mutex survives file replacement and is released on process exit."""
    import ctypes
    from ctypes import wintypes
    import hashlib

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateMutexW
    create.argtypes = (wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR)
    create.restype = wintypes.HANDLE
    wait = kernel.WaitForSingleObject
    wait.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    wait.restype = wintypes.DWORD
    release = kernel.ReleaseMutex
    release.argtypes = (wintypes.HANDLE,)
    release.restype = wintypes.BOOL
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL

    identity = hashlib.sha256(os.fsencode(os.path.normcase(directory))).hexdigest()
    handle = create(None, False, f"Global\\tapl-config-{identity}")
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        # Both WAIT_OBJECT_0 and WAIT_ABANDONED grant ownership. The caller
        # always reads the current file again after acquiring the lock.
        if wait(handle, 0xFFFFFFFF) not in (0, 0x80):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            yield
        finally:
            release(handle)
    finally:
        close(handle)
