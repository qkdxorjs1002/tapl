"""Optional behavior preferences. Only an interactive CLI review can establish trust."""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import secrets
import stat
import tomllib
from typing import Iterator

from . import behavior


MAX_FILE_BYTES = 64 * 1024
MAX_INSTRUCTION_BYTES = 4096
_ERRORS = (OSError, ValueError, RuntimeError, OverflowError)
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


@dataclass(frozen=True)
class Selection:
    profiles: tuple[str, ...]
    instructions: tuple[str, ...]
    status: dict[str, str]


@dataclass(frozen=True)
class Profile:
    name: str
    modules: tuple[str, ...] | None
    instructions: str


@dataclass(frozen=True)
class Review:
    root: Path
    source: str
    digest: str
    active: Profile


def _parse(source: str) -> Profile:
    data = tomllib.loads(source)
    profiles = data.get("profiles")
    active = data.get("active")
    if (data.keys() != {"active", "profiles"} or not isinstance(profiles, dict)
            or not isinstance(active, str) or active not in profiles):
        raise ValueError
    validated = {}
    for name, item in profiles.items():
        if (not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name) or not isinstance(item, dict)
                or not item or item.keys() - {"modules", "instructions"}):
            raise ValueError
        modules = behavior.normalize_profiles(item["modules"]) if "modules" in item else None
        text = item.get("instructions", "")
        if (not isinstance(text, str) or len(text.encode()) > MAX_INSTRUCTION_BYTES
                or ("instructions" in item and not text.strip())):
            raise ValueError
        validated[name] = Profile(name, modules, text)
    return validated[active]


def _home(root: Path) -> Path:
    home = Path.home().resolve()
    # A repository must never double as a source of personal preferences or trust.
    # samefile also covers alternate casing on case-insensitive volumes.
    private = home / ".tapl"
    if len(root.parts) <= len(home.parts):
        if root.samefile(Path(*home.parts[:len(root.parts)])):
            raise ValueError
    elif private.exists() and private.samefile(Path(*root.parts[:len(private.parts)])):
        raise ValueError
    return home


def _validate(info: os.stat_result, *, directory: bool, personal: bool, private: bool) -> None:
    if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError
    if directory:
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError
    elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError
    if personal and os.name == "posix":
        if info.st_uid != os.geteuid() or info.st_mode & (0o077 if private else 0o022):
            raise ValueError


@contextmanager
def _location(
    root: Path, *, personal: bool = False, approval: bool = False, create: bool = False,
) -> Iterator[tuple[Path, int | None]]:
    """Pin each directory on POSIX. Reject links and Windows reparse points."""
    folder = _home(root) if personal else root
    name = hashlib.sha256(os.fsencode(root)).hexdigest() if approval else "behavior.toml"
    parts = (".tapl", "behavior-approvals") if approval else (".tapl",)
    fd = None
    with ExitStack() as handles:
        for part in parts:
            path = folder / part
            if create:
                try:
                    os.mkdir(path, 0o700, dir_fd=fd)
                except FileExistsError:
                    pass
            info = os.stat(path, dir_fd=fd, follow_symlinks=False)
            _validate(info, directory=True, personal=personal, private=part != ".tapl")
            if os.open in os.supports_dir_fd:
                fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | _NOFOLLOW, dir_fd=fd)
                handles.callback(os.close, fd)
                if not os.path.samestat(info, os.fstat(fd)):
                    raise ValueError
                folder = Path()
            else:
                folder = path
        yield folder / name, fd


def _read(root: Path, *, personal: bool = False, approval: bool = False) -> bytes | None:
    limit = 64 if approval else MAX_FILE_BYTES
    try:
        with _location(root, personal=personal, approval=approval) as (path, fd):
            info = os.stat(path, dir_fd=fd, follow_symlinks=False)
            _validate(info, directory=False, personal=personal, private=approval)
            if info.st_size > limit:
                raise ValueError
            flags = os.O_RDONLY | _NOFOLLOW | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
            with os.fdopen(os.open(path, flags, dir_fd=fd), "rb") as stream:
                if not os.path.samestat(info, os.fstat(stream.fileno())):
                    raise ValueError
                data = stream.read(limit + 1)
            if len(data) > limit or not os.path.samestat(info, os.stat(path, dir_fd=fd, follow_symlinks=False)):
                raise ValueError
            return data
    except FileNotFoundError:
        return None


def _digest(root: Path, data: bytes) -> str:
    return hashlib.sha256(os.fsencode(root) + b"\0" + data).hexdigest()


def resolve(workspace: Path, profiles: tuple[str, ...]) -> Selection:
    """Apply personal then approved workspace restrictions without side effects."""
    if not profiles:
        return Selection((), (), {})
    try:
        root = workspace.resolve()
    except _ERRORS:
        return Selection(profiles, (), {"repository": "invalid"})
    status = {}
    instructions = []
    for scope in ("personal", "repository"):
        try:
            data = _read(root, personal=scope == "personal")
            if data is None:
                continue
            if scope == "repository":
                trusted = _read(root, personal=True, approval=True)
                if trusted != _digest(root, data).encode():
                    status[scope] = "unapproved"
                    continue
            active = _parse(data.decode())
            status[scope] = "active" if scope == "personal" else "approved"
            if active.modules is not None:
                profiles = tuple(name for name in profiles if name in active.modules)
            if active.instructions:
                instructions.append(active.instructions)
        except _ERRORS:
            status[scope] = "invalid"
    return Selection(profiles, tuple(instructions) if profiles else (), status)


def review(workspace: Path) -> Review:
    try:
        root = workspace.resolve(strict=True)
        data = _read(root)
        if data is not None:
            source = data.decode()
            return Review(root, source, _digest(root, data), _parse(source))
    except _ERRORS:
        pass
    raise ValueError("Missing, unsafe or invalid workspace .tapl/behavior.toml.")


def _set_approval(root: Path, digest: str | None) -> None:
    with _location(root, personal=True, approval=True, create=digest is not None) as (path, fd):
        try:
            info = os.stat(path, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            if digest is None:
                return
        else:
            _validate(info, directory=False, personal=True, private=True)
        if digest is None:
            os.unlink(path, dir_fd=fd)
            return
        temporary = path.with_name("." + secrets.token_hex(16))
        handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=fd)
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(digest.encode())
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path, src_dir_fd=fd, dst_dir_fd=fd)
        finally:
            try:
                os.unlink(temporary, dir_fd=fd)
            except FileNotFoundError:
                pass


def approve(reviewed: Review) -> None:
    if review(Path.cwd()).digest != reviewed.digest:
        raise ValueError("Workspace behavior changed during review. Review it again.")
    try:
        _set_approval(reviewed.root, reviewed.digest)
    except _ERRORS:
        raise ValueError("Cannot safely store a personal behavior approval.") from None


def revoke(workspace: Path) -> None:
    try:
        _set_approval(workspace.resolve(strict=True), None)
    except FileNotFoundError:
        pass
    except _ERRORS:
        raise ValueError("Cannot safely remove the personal behavior approval.") from None
