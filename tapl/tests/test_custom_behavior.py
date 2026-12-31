"""Personal preferences and path- and content-bound workspace approvals."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
from unittest import mock

import pytest

from taplctl import behavior, cli, custom_behavior as custom, install


ENABLED = ("completion", "verification", "communication")
PERSONAL = (
    'active = "daily"\n[profiles.daily]\n'
    'modules = ["verification", "completion", "initiative"]\n'
    'instructions = "  개인 지침  "\n[profiles.other]\ninstructions = "inactive"\n'
)
REPOSITORY = (
    'active = "team"\n[profiles.team]\nmodules = ["verification", "communication", "initiative"]\n'
    'instructions = "team note"\n[profiles.other]\ninstructions = "unused"\n'
)


def write(root: Path, data: str) -> Path:
    path = root / ".tapl" / "behavior.toml"
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.write_bytes(data.encode())
    return path


def selection():
    return custom.resolve(Path.cwd(), ENABLED)


def confirm(*, answer=None):
    with (
        mock.patch("sys.stdin.isatty", return_value=True),
        mock.patch("sys.stdout.isatty", return_value=True),
        mock.patch("builtins.input", side_effect=answer or (lambda _: custom.review(Path.cwd()).digest[:12])),
    ):
        return cli.main(["behavior", "approve"])


def approval_path(root: Path) -> Path:
    key = hashlib.sha256(os.fsencode(root.resolve())).hexdigest()
    return Path.home() / ".tapl" / "behavior-approvals" / key


def test_files_are_optional_and_never_create_state(monkeypatch):
    monkeypatch.setattr(install, "auto_install_if_needed", pytest.fail)
    assert selection() == custom.Selection(ENABLED, (), {})
    assert cli.main(["behavior", "review"]) == 1
    assert cli.main(["behavior", "revoke"]) == 0
    assert not (Path.home() / ".tapl").exists()
    assert not (Path.cwd() / ".tapl").exists()


def test_personal_then_approved_intersection_and_disabled_invariant():
    personal = write(Path.home(), PERSONAL)
    write(Path.cwd(), REPOSITORY)
    assert selection() == custom.Selection(
        ("completion", "verification"), ("  개인 지침  ",),
        {"personal": "active", "repository": "unapproved"},
    )
    assert confirm() == 0
    assert selection() == custom.Selection(
        ("verification",), ("  개인 지침  ", "team note"),
        {"personal": "active", "repository": "approved"},
    )
    assert custom.resolve(Path.cwd(), ()) == custom.Selection((), (), {})
    personal.write_text(PERSONAL.replace('"verification", ', ""))
    assert selection().profiles == selection().instructions == ()
    personal.write_text(PERSONAL.replace('active = "daily"', 'active = "other"'))
    assert selection().profiles == ("verification", "communication")
    assert selection().instructions == ("inactive", "team note")
    write(Path.home(), 'active="empty"\n[profiles.empty]\nmodules=[]')
    assert selection().profiles == selection().instructions == ()


def test_custom_modules_cannot_enable_optional_profiles_in_the_default_selection():
    write(Path.home(), PERSONAL)
    write(Path.cwd(), REPOSITORY)
    assert custom.resolve(Path.cwd(), behavior.DEFAULT_PROFILES).profiles == ("verification",)
    assert confirm() == 0
    result = custom.resolve(Path.cwd(), behavior.DEFAULT_PROFILES)
    assert result.profiles == ("verification",)
    assert result.instructions == ("  개인 지침  ", "team note")
    write(Path.home(), 'active="daily"\n[profiles.daily]\nmodules=["initiative"]\ninstructions="inactive"')
    result = custom.resolve(Path.cwd(), behavior.DEFAULT_PROFILES)
    assert result.profiles == result.instructions == ()


def test_repo_cannot_authorize_itself_or_affect_policy_without_approval():
    write(Path.cwd(), REPOSITORY)
    trust = Path.cwd() / ".tapl" / "behavior-approvals" / approval_path(Path.cwd()).name
    trust.parent.mkdir(mode=0o700)
    trust.write_text(custom.review(Path.cwd()).digest)
    trust.chmod(0o600)
    (Path.cwd() / ".tapl/config.toml").write_text("[behavior]\napproved = true\n")
    with mock.patch.object(custom, "_parse", side_effect=AssertionError("unapproved data parsed")):
        result = selection()
    assert result == custom.Selection(ENABLED, (), {"repository": "unapproved"})
    assert behavior.compose(result.profiles, custom_instructions=result.instructions) == behavior.compose(ENABLED)


def test_review_escapes_file_and_decoded_text_and_never_approves(monkeypatch, capsys):
    monkeypatch.setattr(install, "auto_install_if_needed", pytest.fail)
    path = write(Path.cwd(), REPOSITORY.replace("team note", r"team\u001b[2J\u202e note"))
    expected = hashlib.sha256(os.fsencode(Path.cwd()) + b"\0" + path.read_bytes()).hexdigest()
    assert cli.main(["behavior", "review"]) == 0
    output = capsys.readouterr().out
    assert expected in output and "unused" in output
    assert "\x1b" not in output and "\u202e" not in output
    assert r"\x1b" in output and r"\u202e" in output
    assert not (Path.home() / ".tapl").exists()
    assert cli.main(["behavior", "approve"]) == 1
    assert "team" not in capsys.readouterr().out
    for answer in (lambda _: "yes", EOFError, KeyboardInterrupt):
        assert confirm(answer=answer) == 1
    assert selection().status == {"repository": "unapproved"}
    assert not (Path.home() / ".tapl").exists()


def test_review_changed_during_confirmation_is_rejected():
    path = write(Path.cwd(), REPOSITORY)
    digest = custom.review(Path.cwd()).digest

    def change_file(_):
        path.write_bytes(path.read_bytes() + b"\n")
        return digest[:12]

    assert confirm(answer=change_file) == 1
    assert not approval_path(Path.cwd()).exists()
    assert selection().status == {"repository": "unapproved"}


def test_approval_is_specific_to_home_canonical_path_and_exact_bytes(tmp_path, monkeypatch):
    workspace = Path.cwd()
    path = write(workspace, REPOSITORY)
    first = custom.review(workspace)
    assert confirm() == 0
    record = approval_path(workspace)
    assert record.read_text() == first.digest
    assert list(record.parent.iterdir()) == [record]
    if os.name == "posix":
        assert record.stat().st_mode & 0o077 == record.parent.stat().st_mode & 0o077 == 0
        alias = tmp_path / "alias"
        alias.symlink_to(workspace, target_is_directory=True)
        assert custom.resolve(alias, ENABLED) == selection()
    other = tmp_path / "elsewhere" / workspace.name
    write(other, REPOSITORY)
    assert custom.review(other).digest != first.digest
    approval_path(other).write_text(record.read_text())
    approval_path(other).chmod(0o600)
    assert custom.resolve(other, ENABLED) == custom.Selection(ENABLED, (), {"repository": "unapproved"})
    with monkeypatch.context() as patch:
        patch.setattr(Path, "home", lambda: tmp_path / "other-user")
        assert selection().status == {"repository": "unapproved"}
    for new in (REPOSITORY + "# comment", REPOSITORY.replace("\n", "\r\n"), REPOSITORY.replace("unused", "edit")):
        path.write_bytes(new.encode())
        assert selection() == custom.Selection(ENABLED, (), {"repository": "unapproved"})
    assert confirm() == 0
    assert record.read_text() != first.digest
    path.unlink()
    assert cli.main(["behavior", "revoke"]) == 0
    assert not record.exists()
    write(workspace, new)
    assert selection().status == {"repository": "unapproved"}


@pytest.mark.parametrize("invalid", [
    b"\xff", b"[", b"active='team'", b"x=" + b"[" * 3000 + b"]" * 3000,
    REPOSITORY.replace("team", "bad name").encode(),
    REPOSITORY.replace("team", "a" * 65).encode(),
    REPOSITORY.replace('"verification"', '"unknown"').encode(),
    REPOSITORY.replace('"verification"', '"communication"').encode(),
    REPOSITORY.replace('"team note"', '123').encode(),
    REPOSITORY.replace('"team note"', '"  "').encode(),
    REPOSITORY.replace("team note", "가" * 1366).encode(),
    REPOSITORY.encode() + b"approve=true", REPOSITORY.encode() + b"#" * custom.MAX_FILE_BYTES,
])
def test_invalid_inputs_are_bounded_and_cannot_leak_or_break_runtime(invalid, capsys):
    for root in (Path.cwd(), Path.home()):
        write(root, "").write_bytes(invalid)
    result = selection()
    assert result.profiles == ENABLED and not result.instructions
    assert result.status["personal"] == "invalid"
    assert result.status["repository"] in {"invalid", "unapproved"}
    assert cli.main(["behavior", "review"]) == 1
    assert confirm() == 1
    captured = capsys.readouterr()
    assert not captured.out and "team" not in captured.err and "unknown" not in captured.err
    assert not approval_path(Path.cwd()).exists()


@pytest.mark.parametrize("name", ["--config", "--db"])
def test_explicit_paths_do_not_redirect_trust(name):
    write(Path.cwd(), REPOSITORY)
    assert cli.main([name, "other", "behavior", "review"]) == 1


@pytest.mark.parametrize("nested", [False, True])
def test_home_inside_workspace_cannot_supply_preferences_or_approval(monkeypatch, nested):
    workspace = Path.cwd()
    home = workspace / "home" if nested else workspace
    write(workspace, REPOSITORY)
    write(home, PERSONAL)
    monkeypatch.setattr(Path, "home", lambda: home)
    assert selection().profiles == ENABLED and not selection().instructions
    assert confirm() == 1
    assert not approval_path(workspace).exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX links, permissions and special files")
@pytest.mark.parametrize("kind", ["file", "folder", "hardlink", "fifo", "directory"])
@pytest.mark.parametrize("personal", [True, False])
def test_unsafe_preferences_are_ignored(kind, personal, tmp_path):
    source = write(tmp_path, REPOSITORY)
    root = Path.home() if personal else Path.cwd()
    path = root / ".tapl" / "behavior.toml"
    if kind == "folder":
        path.parent.symlink_to(source.parent)
    else:
        path.parent.mkdir(mode=0o700)
        if kind == "file":
            path.symlink_to(source)
        elif kind == "hardlink":
            path.hardlink_to(source)
        elif kind == "fifo":
            os.mkfifo(path)
        else:
            path.mkdir()
    assert selection() == custom.Selection(ENABLED, (), {"personal" if personal else "repository": "invalid"})
    if not personal:
        assert confirm() == 1


@pytest.mark.skipif(os.name != "posix", reason="POSIX links and permissions")
@pytest.mark.parametrize("kind", ["file", "folder", "tapl", "public", "fifo"])
def test_unsafe_personal_trust_is_never_used_or_written(kind, tmp_path):
    write(Path.cwd(), REPOSITORY)
    assert confirm() == 0
    record = approval_path(Path.cwd())
    target = {"folder": record.parent, "tapl": record.parent.parent}.get(kind, record)
    original = record.read_bytes()
    if kind == "public":
        record.chmod(0o644)
    elif kind == "fifo":
        record.unlink()
        os.mkfifo(record)
    else:
        link = target.rename(tmp_path / "preserved")
        target.symlink_to(link)
    status = {"repository": "invalid"}
    if kind == "tapl":
        status["personal"] = "invalid"
    assert selection() == custom.Selection(ENABLED, (), status)
    assert confirm() == 1
    assert cli.main(["behavior", "revoke"]) == 1
    if kind != "fifo":
        assert record.read_bytes() == original


def test_failed_atomic_publish_preserves_previous_approval_and_removes_temporary():
    write(Path.cwd(), REPOSITORY)
    assert confirm() == 0
    record = approval_path(Path.cwd())
    before = record.read_bytes()
    write(Path.cwd(), REPOSITORY + "# edited")
    with mock.patch("os.replace", side_effect=OSError("failed")):
        assert confirm() == 1
    assert record.read_bytes() == before and list(record.parent.iterdir()) == [record]
    assert selection().status == {"repository": "unapproved"}


def test_workspace_alias_of_home_cannot_supply_personal_preferences(tmp_path, monkeypatch):
    home = tmp_path / "HomeAlias"
    home.mkdir()
    alias = tmp_path / "homealias"
    if not alias.is_dir():
        pytest.skip("case-sensitive filesystem")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    write(home, REPOSITORY)
    result = custom.resolve(alias, ENABLED)
    assert result.instructions == ()
    assert "approved" not in result.status.values()
