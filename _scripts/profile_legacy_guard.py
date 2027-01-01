"""Stop legacy direct MCP writes once a runtime profile is selected."""
from __future__ import annotations

from contextlib import contextmanager
import os
import re
import shlex
import stat
import subprocess
import sys
from pathlib import Path
from collections.abc import Iterator, Sequence

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "host/opencode2"))
from path_safety import read_runtime_profile  # noqa: E402

sys.path.insert(0, str(ROOT))
from profile_resolver import PROFILE_ENV, ProfileError, select_profile  # noqa: E402
from v3_apply_lock import apply_lock  # noqa: E402


def read_profile_value(root: Path) -> str | None:
    """Read only a bounded, literal profile assignment from .env."""
    path = root / ".env"
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ProfileError("unsafe or unreadable .env runtime profile") from exc
    try:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_size > 2 * 1024 * 1024:
            raise ProfileError("unsafe or oversized .env runtime profile")
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            text = stream.read(2 * 1024 * 1024 + 1).decode("utf-8")
    finally:
        os.close(descriptor)
    if len(text.encode("utf-8")) > 2 * 1024 * 1024:
        raise ProfileError(".env runtime profile exceeds size limit")
    value = None
    prefix = re.compile(r"^\s*(?:export\s+)?" + PROFILE_ENV + r"(?=\s|=|$)")
    assignment = re.compile(r"^\s*(?:export\s+)?" + PROFILE_ENV + r"\s*=\s*(.*)$")
    for line in text.splitlines():
        if not prefix.match(line):
            continue
        match = assignment.fullmatch(line)
        if match is None or value is not None:
            raise ProfileError("invalid or duplicate runtime profile declaration")
        try:
            tokens = shlex.split(match.group(1), comments=True, posix=True)
        except ValueError as exc:
            raise ProfileError("invalid runtime profile declaration") from exc
        if len(tokens) != 1 or tokens[0] not in {"personal", "work"}:
            raise ProfileError("runtime profile must be a literal personal or work")
        value = tokens[0]
    return value


def require_legacy_allowed(root: Path, home: Path) -> None:
    if "DOTFILES_AI_PROFILE" in os.environ:
        raise RuntimeError("legacy MCP sync refused; use make sync with the runtime profile")
    receipt = read_runtime_profile(home)
    if receipt is not None:
        raise RuntimeError("legacy MCP sync refused; use make sync with the runtime profile")
    file_value = read_profile_value(root)
    if file_value is not None:
        try:
            select_profile({}, file_value)
        except ProfileError as exc:
            raise RuntimeError("invalid .env runtime profile; refusing legacy MCP sync") from exc
        raise RuntimeError("legacy MCP sync refused; use make sync with the runtime profile")


@contextmanager
def legacy_writer_lock(root: Path, home: Path) -> Iterator[None]:
    """Serialize the profile check and complete legacy write against applies."""
    with apply_lock(home):
        require_legacy_allowed(root, home)
        yield


def run_legacy_writer(
    root: Path, home: Path, command: Sequence[str],
) -> int:
    """Run one legacy writer while the checked exclusive lock remains held."""
    if not command:
        raise ValueError("legacy writer command is required")
    with legacy_writer_lock(root, home):
        descriptor = int(os.environ["DOTFILES_V3_LOCK_FD"])
        return subprocess.run(
            list(command), cwd=root, check=False, pass_fds=(descriptor,),
        ).returncode


@contextmanager
def managed_link_lock(root: Path, home: Path) -> Iterator[None]:
    """Protect links that activate MCP files, allowing canonical pending sync."""
    inherited = "DOTFILES_V3_LOCK_FD" in os.environ
    with apply_lock(home):
        receipt = read_runtime_profile(home)
        file_value = read_profile_value(root)
        selected = (
            select_profile(os.environ, file_value)
            if "DOTFILES_AI_PROFILE" in os.environ or file_value is not None
            else None
        )
        if receipt is None:
            if selected is not None:
                raise RuntimeError("profile-selected MCP links require canonical profile sync")
        elif (not inherited or receipt["status"] != "pending"
              or selected != receipt["profile"]):
            raise RuntimeError("profile MCP links require the matching canonical sync lock")
        yield


def run_managed_link(root: Path, home: Path, command: Sequence[str]) -> int:
    if not command:
        raise ValueError("managed link command is required")
    with managed_link_lock(root, home):
        descriptor = int(os.environ["DOTFILES_V3_LOCK_FD"])
        return subprocess.run(
            list(command), cwd=root, check=False, pass_fds=(descriptor,),
        ).returncode


def require_inherited_writer_lock(
    root: Path, home: Path, *, links: bool = False,
) -> None:
    """Require an owning Make caller to hold the shared Apply Lock."""
    if "DOTFILES_V3_LOCK_FD" not in os.environ:
        raise RuntimeError("internal Make writer requires an inherited Apply Lock")
    guard = managed_link_lock if links else legacy_writer_lock
    with guard(root, home):
        pass


def require_inherited_apply_lock(home: Path) -> None:
    """Verify that an internal Make writer inherited the exclusive Apply Lock."""
    if "DOTFILES_V3_LOCK_FD" not in os.environ:
        raise RuntimeError("internal Make writer requires an inherited Apply Lock")
    with apply_lock(home):
        pass


if __name__ == "__main__":
    try:
        argv = sys.argv[1:]
        if argv == ["--require-legacy-lock"]:
            require_inherited_writer_lock(ROOT, Path.home())
            raise SystemExit(0)
        if argv == ["--require-link-lock"]:
            require_inherited_writer_lock(ROOT, Path.home(), links=True)
            raise SystemExit(0)
        if argv == ["--require-apply-lock"]:
            require_inherited_apply_lock(Path.home())
            raise SystemExit(0)
        if argv[:1] == ["--run"]:
            command = argv[1:]
            if command[:1] == ["--"]:
                command = command[1:]
            raise SystemExit(run_legacy_writer(ROOT, Path.home(), command))
        if argv[:1] == ["--link-run"]:
            command = argv[1:]
            if command[:1] == ["--"]:
                command = command[1:]
            raise SystemExit(run_managed_link(ROOT, Path.home(), command))
        with legacy_writer_lock(ROOT, Path.home()):
            pass
    except (OSError, RuntimeError, ValueError, ProfileError) as exc:
        print(f"PROFILE_STOP: {exc}", file=sys.stderr)
        raise SystemExit(1)
