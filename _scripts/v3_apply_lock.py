"""Shared non-blocking lock for Host V2 writers."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
from typing import Iterator


@contextmanager
def apply_lock(home: Path) -> Iterator[None]:
    """Serialize writers with Make's per-user lock and propagate ownership.

    Make sets ``DOTFILES_V3_LOCK_HELD=1`` while holding this same lock. A
    Python writer that acquires it also exports the marker to child writers,
    preventing self-deadlock in the sync_apm → generate-config chain.
    """
    if os.environ.get("DOTFILES_V3_LOCK_HELD") == "1":
        yield
        return

    lock_dir = home / ".local/state/dotfiles-ai-v3"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / f"apply.{os.getuid()}.lock"
    descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError(
                f"another apply/sync is running ({lock_path}); refusing to write"
            ) from exc
        previous = os.environ.get("DOTFILES_V3_LOCK_HELD")
        os.environ["DOTFILES_V3_LOCK_HELD"] = "1"
        try:
            yield
        finally:
            if previous is None:
                os.environ.pop("DOTFILES_V3_LOCK_HELD", None)
            else:
                os.environ["DOTFILES_V3_LOCK_HELD"] = previous
            fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)
