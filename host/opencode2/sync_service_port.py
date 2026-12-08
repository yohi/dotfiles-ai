#!/usr/bin/env python3
"""Install the SSOT port into the stable V2 native service configuration.

The upstream service set port command stops the current service. Installation
must not do that, so update just the port of the native service.json while
the dedicated namespace is stopped. No registration, password or process
is created here.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import tempfile
import sys

from path_safety import config_directory, validate_host_paths, validate_service_namespace


def reconcile(home: Path, port: int, *, apply: bool) -> str:
    if not 1024 <= port <= 65535:
        raise RuntimeError("Host V2 service port outside 1024..65535")
    validate_host_paths(home)
    validate_service_namespace(home)
    directory = config_directory(home)
    path = directory / "service.json"
    original = path.read_bytes() if path.exists() else None
    current = json.loads(original) if original is not None else {}
    if not isinstance(current, dict):
        raise RuntimeError("Host V2 service config must be an object")
    if type(current.get("port")) is int and current["port"] == port:
        return f"Host V2 service port: {port} (unchanged)"
    state = home / ".local/state/opencode-v2/opencode"
    # A registration can refer to active or recovering work. Do not attempt
    # to determine liveness or remove it as part of installation.
    if any(state.glob("service*.json")):
        raise RuntimeError("Host V2 service registration exists; stop the dedicated service explicitly before changing its port")
    if not apply:
        return f"Host V2 service port: {port} (pending install)"
    if not directory.is_dir():
        raise RuntimeError("Host V2 config directory missing")
    current["port"] = port
    fd, name = tempfile.mkstemp(prefix=".service-port-", dir=directory)
    temporary = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(current, stream, indent=2, ensure_ascii=False, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        validate_service_namespace(home)
        if any(state.glob("service*.json")):
            raise RuntimeError("Host V2 service registration appeared during port update")
        if original is None:
            # Atomic creation without replacing another writer's new config.
            os.link(temporary, path)
        else:
            if path.read_bytes() != original:
                raise RuntimeError("Host V2 service config changed during port update")
            os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return f"Host V2 service port: {port} (applied)"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--port", type=int, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        print(reconcile(args.home, args.port, apply=args.apply))
    except (OSError, RuntimeError, ValueError) as exc:
        # JSON parser diagnostics can include config content; avoid echoing it.
        if isinstance(exc, RuntimeError):
            print(f"HOST_V2_SERVICE_STOP: {exc}", file=sys.stderr)
        else:
            print("HOST_V2_SERVICE_STOP: unsafe or unreadable service config", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
