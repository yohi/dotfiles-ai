#!/usr/bin/env python3
"""Validate Host V2 path roots before configuration or runtime operations."""
from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
from pathlib import Path
import socket
import stat
import subprocess
import sys
from urllib.parse import urlsplit


VERSION = "2.5.1"
PRIVATE_ROOTS = (
    ".config/opencode-v2",
    ".local/share/opencode-v2",
    ".local/share/opencode-v2/apm-host-snapshots",
    ".cache/opencode-v2",
    ".local/state/opencode-v2",
    f".local/opt/opencode-v2-{VERSION}",
)
V1_ROOTS = (
    ".config/opencode",
    ".local/share/opencode",
    ".cache/opencode",
    ".local/state/opencode",
    ".local/opt/opencode",
)
PRIVATE_CONFIG_DIR = ".config/opencode-v2/opencode"
CONFIG_ROOT_RECEIPT = ".config/opencode-v2/.dotfiles-config-root"
RUNTIME_PROFILE_RECEIPT = ".config/opencode-v2/.runtime-profile.json"
PROFILE_NAMES = frozenset({"personal", "work"})
PRIVATE_DATA_DIR = ".local/share/opencode-v2/opencode"
APM_SNAPSHOT_DIR = ".local/share/opencode-v2/apm-host-snapshots"
PRIVATE_CACHE_DIR = ".cache/opencode-v2/opencode"
PRIVATE_STATE_DIR = ".local/state/opencode-v2/opencode"
PRIVATE_DIRECTORIES = (
    PRIVATE_DATA_DIR,
    APM_SNAPSHOT_DIR,
    PRIVATE_CACHE_DIR,
    ".cache/opencode-v2/npm",
    PRIVATE_STATE_DIR,
)
PRIVATE_FILES = (
    f"{PRIVATE_CONFIG_DIR}/opencode.json",
    f"{PRIVATE_CONFIG_DIR}/model-host-sync-state.json",
    f"{PRIVATE_CONFIG_DIR}/apm-host-sync-state.json",
    f"{PRIVATE_CONFIG_DIR}/cli.json",
    f"{PRIVATE_CONFIG_DIR}/justice.jsonc",
)


def fail(message: str) -> None:
    raise RuntimeError(message)


def absolute_home(home: Path) -> Path:
    if not home.is_absolute() or home.is_symlink() or not home.is_dir():
        fail("HOME must be an existing, non-symlink absolute directory")
    return home.absolute()


def check_chain(home: Path, relative: str, *, leaf_may_be_symlink: bool = False) -> Path:
    """Reject symlinked ancestors, including dangling links, below HOME."""
    root = absolute_home(home)
    current = root
    parts = Path(relative).parts
    for index, part in enumerate(parts):
        current = current / part
        is_leaf = index == len(parts) - 1
        if current.is_symlink() and not (is_leaf and leaf_may_be_symlink):
            fail(f"Host V2 path contains a symlink: {current}")
        if current.exists() and not is_leaf and not current.is_dir():
            fail(f"Host V2 path ancestor is not a directory: {current}")
    return current


def overlaps(left: Path, right: Path) -> bool:
    return left == right or left in right.parents or right in left.parents


def validate_config_target(home: Path, target: Path) -> None:
    """Authorize a canonical owned checkout directory, not arbitrary redirected roots."""
    if (not target.is_absolute() or target.name != "opencode"
            or target.resolve(strict=True) != target or not target.is_dir()  # nosec S6549 -- bounded by the managed receipt and checkout validation
            or target.stat().st_uid != os.getuid()):
        fail("Host V2 dotfiles config target is not a canonical owned directory")
    source = target / "opencode.jsonc"
    if source.is_symlink() or not source.is_file():
        fail("Host V2 dotfiles config target lacks its tracked user configuration")
    roots = [(home / item).resolve(strict=False) for item in (*V1_ROOTS, *PRIVATE_ROOTS)]
    if any(overlaps(target, root) for root in roots):
        fail("Host V2 dotfiles config target overlaps a V1 or private runtime root")
    # The source-tree writer must use this checkout, never another checkout.
    here = Path(__file__).resolve()
    if here.parent.name == "opencode2" and here.parent.parent.name == "host":
        if target != here.parents[2] / "opencode":
            fail("Host V2 config root points to a different dotfiles-ai checkout")


def config_directory(home: Path) -> Path:
    """Resolve only the explicitly recorded config-root link; other links stay denied."""
    home = absolute_home(home)
    parent = check_chain(home, ".config/opencode-v2")
    config = parent / "opencode"
    receipt = check_chain(home, CONFIG_ROOT_RECEIPT)
    if not config.is_symlink():
        if receipt.exists():
            fail("Host V2 config root receipt exists without its managed link")
        if config.exists() and not config.is_dir():
            fail("Host V2 private configuration directory is unsafe")
        return config
    if not receipt.is_file():
        fail("Host V2 config root symlink lacks its managed identity receipt")
    info = receipt.stat()
    if (info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_nlink != 1 or info.st_size > 4096):
        fail("Host V2 config root identity receipt is unsafe")
    target = Path(receipt.read_text(encoding="utf-8").rstrip("\n"))
    validate_config_target(home, target)
    if os.readlink(config) != str(target):
        fail("Host V2 config root symlink differs from its managed identity")
    return target


def _validate_private_roots(root: Path) -> None:
    private = [check_chain(root, item) for item in PRIVATE_ROOTS]
    for path in private:
        if path.exists() and not path.is_dir():
            fail(f"Host V2 private root is not a directory: {path}")
        if path.resolve(strict=False) != path:
            fail(f"Host V2 private root resolves outside its dedicated path: {path}")

    v1 = [(root / item).resolve(strict=False) for item in V1_ROOTS]
    for private_path in private:
        resolved_private = private_path.resolve(strict=False)
        if any(overlaps(resolved_private, v1_path) for v1_path in v1):
            fail(f"Host V2 private root overlaps an OpenCode V1 path: {private_path}")


def _validate_private_directories(root: Path) -> None:
    for relative in PRIVATE_DIRECTORIES:
        directory = check_chain(root, relative)
        if directory.exists() and not directory.is_dir():
            fail(f"Host V2 private path is not a directory: {directory}")


def _validate_private_files(root: Path) -> None:
    directory = config_directory(root)
    if not directory.exists():
        return
    for relative in PRIVATE_FILES:
        path = check_chain(directory, Path(relative).name)
        if path.is_symlink() or (path.exists() and not path.is_file()):
            fail(f"Host V2 configuration file is unsafe: {path}")


def _validate_launcher_destinations(root: Path) -> None:
    standard = check_chain(root, ".local/bin/opencode")
    if standard.is_symlink():
        fail(f"Host V2 launcher destination is a symlink: {standard}")
    if standard.exists() and not standard.is_file():
        fail(f"Host V2 launcher destination is not a regular file: {standard}")
    launcher = check_chain(root, ".local/bin/opencode2")
    if launcher.is_symlink():
        fail(f"Host V2 launcher destination is a symlink: {launcher}")
    if launcher.exists() and not launcher.is_file():
        fail(f"Host V2 launcher destination is not a regular file: {launcher}")
    helper = root / ".local/bin/opencode2-path-safety.py"
    if helper.is_symlink() or (helper.exists() and not helper.is_file()):
        fail(f"Host V2 launcher helper destination is unsafe: {helper}")


def _validate_legacy_prefixes(root: Path) -> None:
    """Reject redirected (symlinked) opencode-v2-* private prefixes."""
    opt = root / ".local" / "opt"
    if not opt.is_dir():
        return
    for prefix in sorted(opt.glob("opencode-v2-*")):
        if prefix.is_symlink():
            fail(f"Host V2 private prefix is a symlink: {prefix}")
        if prefix.exists() and not prefix.is_dir():
            fail(f"Host V2 private prefix is not a directory: {prefix}")


def validate_host_paths(home: Path) -> None:
    """Validate all dedicated roots and reject overlap with OpenCode V1."""
    root = absolute_home(home)
    _validate_private_roots(root)
    _validate_private_directories(root)
    _validate_private_files(root)
    _validate_launcher_destinations(root)
    _validate_legacy_prefixes(root)


def validate_cli(home: Path) -> Path:
    """Allow npm's executable symlink only when it resolves inside the V2 prefix."""
    validate_host_paths(home)
    root = absolute_home(home)
    prefix = root / f".local/opt/opencode-v2-{VERSION}"
    cli = prefix / "node_modules/.bin/opencode"
    check_chain(root, f".local/opt/opencode-v2-{VERSION}/node_modules/.bin")
    if cli.is_symlink():
        target = cli.resolve(strict=False)
        if not cli.exists() or target != cli.resolve(strict=True):
            fail("Host V2 npm executable is a dangling symlink")
        if target != prefix and prefix not in target.parents:
            fail("Host V2 npm executable resolves outside its private prefix")
    if not cli.is_file() or not os.access(cli, os.X_OK):
        fail("Host V2 executable is missing or not executable")
    return cli


def _validate_service_registration(value: dict) -> None:
    url = value.get("url")
    if not isinstance(url, str):
        fail("Host V2 service registration lacks a local URL")
    parsed = urlsplit(url)
    if (parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "::1")
            or parsed.username is not None or parsed.password is not None
            or parsed.port is None or parsed.path not in ("", "/")
            or parsed.query or parsed.fragment):
        fail("Host V2 service registration must use a loopback HTTP endpoint")


def _validate_service_settings(value: dict) -> None:
    if value.get("hostname", "127.0.0.1") not in ("127.0.0.1", "::1"):
        fail("Host V2 shared service must bind to loopback")
    if value.get("remote") not in (None, False):
        fail("Host V2 remote service exposure is not authorized")
    env = value.get("env", {})
    if not isinstance(env, dict):
        fail("Host V2 service environment must be an object")
    for key in env:
        if (key in {"HOME", "OPENCODE_DB", "OPENCODE_TEST_HOME",
                    "OPENCODE_PASSWORD", "OPENCODE_CLI_CONFIG_CONTENT",
                    "OPENCODE2_ALLOW_PROJECT_CONFIG"}
                or key.startswith(("XDG_", "OPENCODE_CONFIG",
                                   "OPENCODE_DISABLE_", "OPENCODE_SERVER_"))):
            fail("Host V2 service environment would override launcher isolation")


def _validate_service_object(path: Path, *, registration: bool) -> dict:
    """Read only owned, private native service metadata; never print its secrets."""
    if path.is_symlink() or not path.is_file():
        fail("Host V2 service metadata must be a regular file")
    info = path.stat()
    if (info.st_uid != os.getuid() or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) & 0o077 or info.st_size > 1024 * 1024):
        fail("Host V2 service metadata is not private and owned")
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        fail("Host V2 service metadata must be a JSON object")
    if registration:
        _validate_service_registration(value)
    else:
        _validate_service_settings(value)
    return dict(value)


def validate_service_namespace(home: Path) -> None:
    """Validate native service files in the private V2 XDG roots.

    The pinned CLI discovers a channel-specific registration in state and
    reads its settings from config. Include legacy channel filenames because
    the native CLI can migrate them. Port allocation and service lifecycle
    remain native responsibilities.
    """
    config = config_directory(home)
    state = check_chain(home, PRIVATE_STATE_DIR)
    for directory, registration in ((config, False), (state, True)):
        if not directory.exists():
            continue
        for path in sorted(directory.glob("service*.json")):
            _validate_service_object(path, registration=registration)


def read_runtime_profile(home: Path) -> dict | None:
    """Read only the private runtime receipt, never resolve provider secrets."""
    path = check_chain(home, RUNTIME_PROFILE_RECEIPT)
    if not path.exists():
        return None
    info = path.stat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_size > 4096):
        fail("runtime profile receipt is unsafe")
    value = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(value, dict) or value.get("profile") not in PROFILE_NAMES
            or value.get("status") not in ("pending", "active")):
        fail("runtime profile receipt is invalid")
    expected = {"profile", "status"}
    if value["status"] == "active":
        expected |= {"config_sha256", "user_config_sha256"}
    if "justice_sha256" in value:
        digest = value["justice_sha256"]
        if not isinstance(digest, str) or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            fail("runtime profile Justice digest is invalid")
        expected.add("justice_sha256")
    if set(value) != expected:
        fail("runtime profile receipt contains unexpected fields")
    return dict(value)


def runtime_config_hashes(home: Path) -> dict[str, str | None]:
    """Bind the native configuration and its tracked user overlay to a receipt."""
    directory = config_directory(home)
    result: dict[str, str | None] = {}
    for name, key, required in (
        ("opencode.json", "config_sha256", True),
        ("opencode.jsonc", "user_config_sha256", False),
        ("justice.jsonc", "justice_sha256", True),
    ):
        path = check_chain(directory, name)
        if not required and not path.exists():
            result[key] = None
            continue
        if not path.is_file() or path.stat().st_size > 2 * 1024 * 1024:
            fail("runtime profile configuration file is missing or unsafe")
        if key == "justice_sha256":
            info = path.stat()
            if info.st_uid != os.getuid() or info.st_nlink != 1 or stat.S_IMODE(info.st_mode) != 0o600:
                fail("runtime Justice configuration is unsafe")
        result[key] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def require_runtime_profile(home: Path) -> None:
    """Gate managed launcher startup after a profile has been selected."""
    receipt = read_runtime_profile(home)
    requested = os.environ.get("DOTFILES_AI_PROFILE")
    if receipt is None:
        if requested is not None:
            fail("runtime profile not deployed; run the explicit profile sync")
        return
    if receipt["status"] != "active":
        fail("runtime profile deployment incomplete; complete the explicit profile sync")
    if requested is not None and requested != receipt["profile"]:
        fail("requested runtime profile differs from the deployed profile")
    if os.environ.get("OPENCODE2_ALLOW_PROJECT_CONFIG", "0") != "0":
        fail("project configuration overrides are unavailable with runtime profiles")
    for key, digest in runtime_config_hashes(home).items():
        if receipt.get(key) != digest:
            fail("runtime profile configuration changed; repeat explicit profile sync")


class ProfileQuiescenceError(RuntimeError):
    """Safe, actionable liveness diagnostic (never contains native output)."""


def _require_native_service_stopped(home: Path) -> None:
    """Ask the managed native CLI for status, not for a lifecycle change."""
    launcher = check_chain(home, ".local/bin/opencode")
    if not launcher.is_file() or not os.access(launcher, os.X_OK):
        raise ProfileQuiescenceError("cannot verify native service status; guarded launcher unavailable")
    try:
        result = subprocess.run(
            [str(launcher), "service", "status"], cwd=home,
            env={**os.environ, "HOME": str(home), "OPENCODE2_ALLOW_PROJECT_CONFIG": "0"},
            capture_output=True, check=False, timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ProfileQuiescenceError("cannot verify native service status; status probe failed") from exc
    if result.returncode != 0:
        raise ProfileQuiescenceError("cannot verify native service status; status probe returned an error")
    if result.stdout.strip() != b"stopped" or result.stderr.strip():
        raise ProfileQuiescenceError(
            "native service is running or status is uncertain; run 'opencode service stop' "
            "and confirm 'opencode service status' reports stopped"
        )


def _probe_loopback(hostname: str | None, port: int) -> int:
    """The network sink only receives literal loopback addresses, never file data."""
    if not 1 <= port <= 65535:
        raise ValueError("invalid loopback port")
    if hostname == "127.0.0.1":
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(1.0)
            return sock.connect_ex(("127.0.0.1", port))
    if hostname == "::1":
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as sock:
            sock.settimeout(1.0)
            return sock.connect_ex(("::1", port))
    raise ValueError("invalid loopback endpoint")


def _require_registration_endpoints_closed(registrations: list[Path]) -> None:
    """Independently verify all recorded loopback listeners are absent."""
    for path in registrations:
        try:
            # Use exactly the validated metadata, not a second file read.
            value = _validate_service_object(path, registration=True)
            parsed = urlsplit(value["url"])
            port = parsed.port
            if port is None or not 1 <= port <= 65535:
                raise ValueError("invalid loopback port")
            result = _probe_loopback(parsed.hostname, port)
        except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
            raise ProfileQuiescenceError("cannot verify registered native service endpoint") from exc
        if result == 0:
            raise ProfileQuiescenceError(
                "registered native service endpoint is still listening; stop the service before sync"
            )
        if result != errno.ECONNREFUSED:
            raise ProfileQuiescenceError("cannot verify registered native service endpoint is stopped")


def _potential_opencode_name(value: bytes) -> bool:
    """Conservative fallback for processes with incomplete path evidence."""
    name = value.rsplit(b"/", 1)[-1].lower()
    return (name.startswith(b"opencode") or name in
            {b"bun", b"bun.exe", b"node", b"nodejs", b"deno"})


def _owned_process(path: Path) -> bool:
    try:
        return path.stat().st_uid == os.getuid()
    except (FileNotFoundError, ProcessLookupError):
        return False
    except PermissionError as exc:
        raise ProfileQuiescenceError(
            f"cannot verify process ownership (PID {path.name})"
        ) from exc


def _process_args(path: Path) -> list[bytes] | None:
    try:
        with (path / "cmdline").open("rb") as stream:
            raw = stream.read(1024 * 1024 + 1)
        if len(raw) <= 1024 * 1024:
            return raw.split(b"\0") if raw else []
    except (FileNotFoundError, ProcessLookupError, PermissionError):
        pass
    return None


def _process_executable(path: Path) -> str | None:
    try:
        return os.readlink(path / "exe")
    except (FileNotFoundError, ProcessLookupError, PermissionError):
        return None


def _incomplete_process_candidate(
    path: Path, args: list[bytes] | None, executable: str | None,
) -> bool:
    if args is not None and executable is not None:
        return False
    # A process that disappeared between reads no longer blocks deployment.
    try:
        with (path / "comm").open("rb") as stream:
            name = stream.read(256).strip()
    except (FileNotFoundError, ProcessLookupError):
        if not path.exists():
            return False
        name = b""
    except PermissionError:
        name = b""
    argv_name = args[0] if args else b""
    exe_name = os.fsencode(executable) if executable is not None else b""
    candidates = (name, argv_name, exe_name)
    named_opencode = any(
        value.rsplit(b"/", 1)[-1].lower().startswith(b"opencode") for value in candidates
    )
    return named_opencode or (args is None and (
        not any(candidates) or any(_potential_opencode_name(value) for value in candidates)
    ))


def _require_process_quiescent(path: Path, prefix: str) -> None:
    """Supplement the managed launch lock with independent process evidence."""
    if not _owned_process(path):
        return
    args = _process_args(path)
    # Check readable argv before attempting the more restricted exe link.
    running = f"exit running private OpenCode sessions before profile deployment (PID {path.name})"
    if args is not None and any(arg.startswith(os.fsencode(prefix)) for arg in args):
        raise ProfileQuiescenceError(running)
    executable = _process_executable(path)
    if executable is not None and executable.startswith(prefix):
        raise ProfileQuiescenceError(running)
    if _incomplete_process_candidate(path, args, executable):
        raise ProfileQuiescenceError(
            f"cannot verify OpenCode-related process quiescence (PID {path.name}); "
            "exit the session or inspect the process before retrying"
        )


def _require_sandbox_exec_quiescent(path: Path) -> None:
    """Reject a surviving local ``sbx exec`` relay after its launcher exits."""
    if not _owned_process(path):
        return
    args = _process_args(path)
    if args is not None:
        for index, value in enumerate(args[:-1]):
            if (value.rsplit(b"/", 1)[-1].lower() in {b"sbx", b"sbx.exe"}
                    and args[index + 1] == b"exec"):
                raise ProfileQuiescenceError(
                    f"exit the managed Sandbox session before profile deployment "
                    f"(PID {path.name})"
                )
        return

    executable = _process_executable(path)
    executable_name = (
        os.fsencode(executable).rsplit(b"/", 1)[-1].lower()
        if executable is not None else b""
    )
    try:
        with (path / "comm").open("rb") as stream:
            process_name = stream.read(256).strip().lower()
    except (FileNotFoundError, ProcessLookupError):
        if not path.exists():
            return
        process_name = b""
    except PermissionError:
        process_name = b""
    if executable_name in {b"sbx", b"sbx.exe"} or process_name in {b"sbx", b"sbx.exe"}:
        raise ProfileQuiescenceError(
            f"cannot verify managed Sandbox session quiescence (PID {path.name})"
        )


def _require_no_private_processes(home: Path, proc: Path = Path("/proc")) -> None:
    # Pre-existing CLI processes may predate the launcher lock.
    prefix = str(home / f".local/opt/opencode-v2-{VERSION}") + "/"
    if not proc.is_dir():
        raise ProfileQuiescenceError("runtime profile deployment requires Linux process visibility")
    for path in proc.iterdir():
        if path.name.isdecimal() and int(path.name) != os.getpid():
            _require_process_quiescent(path, prefix)
            _require_sandbox_exec_quiescent(path)


def require_profile_quiescence(home: Path) -> None:
    """Allow retained registrations only with positive evidence of quiescence.

    The existing apply lock excludes managed launches. Never remove a
    registration, stop a service, or treat an uncertain probe as stopped.
    """
    try:
        validate_service_namespace(home)
        state = check_chain(home, PRIVATE_STATE_DIR)
        registrations = sorted(state.glob("service*.json")) if state.exists() else []
    except (OSError, RuntimeError, ValueError) as exc:
        raise ProfileQuiescenceError("native service metadata is unsafe or unreadable") from exc
    if registrations:
        _require_native_service_stopped(home)
        _require_registration_endpoints_closed(registrations)
    _require_no_private_processes(home)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--check-cli", action="store_true")
    parser.add_argument("--check-service", action="store_true")
    parser.add_argument("--check-runtime-profile", action="store_true")
    parser.add_argument("--check-launch-lock", action="store_true")
    args = parser.parse_args(argv)
    if args.check_cli:
        validate_cli(args.home)
    else:
        validate_host_paths(args.home)
    if args.check_service:
        validate_service_namespace(args.home)
    if args.check_runtime_profile:
        require_runtime_profile(args.home)
    if args.check_launch_lock:
        lock_dir = check_chain(args.home, ".local/state/dotfiles-ai-v3")
        lock_file = check_chain(args.home, f".local/state/dotfiles-ai-v3/apply.{os.getuid()}.lock")
        if lock_dir.exists() and not lock_dir.is_dir():
            fail("unsafe apply lock directory")
        if lock_file.exists() and not lock_file.is_file():
            fail("unsafe apply lock file")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"HOST_V2_PATH_STOP: {exc}", file=sys.stderr)
        sys.exit(1)
