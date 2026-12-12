"""Shared non-blocking lock for Host V2 writers."""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import stat
from typing import Iterator

_LOCK_FD_ENV = "DOTFILES_V3_LOCK_FD"
_SHARED_LOCK_FD_ENV = "DOTFILES_V3_SHARED_LOCK_FD"


@contextmanager
def apply_lock(home: Path) -> Iterator[None]:
    """Serialize writers with Make's per-user lock and propagate its descriptor.

    A caller cannot claim ownership with an environment marker alone: inherited
    descriptors are checked against the expected lock file and flocked
    non-blocking before they are trusted. Direct Python writers pass their
    acquired descriptor to child writers to prevent self-deadlock.
    """
    lock_dir = home / ".local/state/dotfiles-ai-v3"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / f"apply.{os.getuid()}.lock"

    inherited = os.environ.get(_LOCK_FD_ENV)
    if inherited is not None:
        try:
            descriptor = int(inherited)
            if descriptor < 3:
                raise ValueError("descriptor must not be a standard stream")
            descriptor_stat = os.fstat(descriptor)
            lock_stat = os.stat(lock_path, follow_symlinks=False)
        except (OSError, ValueError) as exc:
            raise RuntimeError(
                f"invalid shared apply lock descriptor; refusing to write ({lock_path})"
            ) from exc
        if (not stat.S_ISREG(descriptor_stat.st_mode)
                or not stat.S_ISREG(lock_stat.st_mode)
                or (descriptor_stat.st_dev, descriptor_stat.st_ino)
                != (lock_stat.st_dev, lock_stat.st_ino)):
            raise RuntimeError(
                f"shared apply lock descriptor does not match {lock_path}; "
                "refusing to write")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError(
                f"another apply/sync is running ({lock_path}); refusing to write"
            ) from exc
        # Ownership/lifetime belongs to the caller that supplied the
        # descriptor. In particular, do not unlock Make's shared open-file
        # description when this nested writer returns.
        yield
        return

    descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError(
                f"another apply/sync is running ({lock_path}); refusing to write"
            ) from exc
        previous = os.environ.get(_LOCK_FD_ENV)
        os.environ[_LOCK_FD_ENV] = str(descriptor)
        try:
            yield
        finally:
            if previous is None:
                os.environ.pop(_LOCK_FD_ENV, None)
            else:
                os.environ[_LOCK_FD_ENV] = previous
            fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)


@contextmanager
def shared_apply_lock(home: Path) -> Iterator[None]:
    """Hold the shared side of the same lock used by profile deployment.

    A shared lock may be inherited only from another shared-lock owner.
    Inheriting Make's exclusive descriptor is rejected rather than silently
    downgrading the profile writer's lock.
    """
    if _LOCK_FD_ENV in os.environ:
        raise RuntimeError("cannot launch a managed session during an apply")

    lock_dir = home / ".local/state/dotfiles-ai-v3"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / f"apply.{os.getuid()}.lock"
    inherited = os.environ.get(_SHARED_LOCK_FD_ENV)
    if inherited is not None:
        try:
            descriptor = int(inherited)
            if descriptor < 3:
                raise ValueError("descriptor must not be a standard stream")
            descriptor_stat = os.fstat(descriptor)
            lock_stat = os.stat(lock_path, follow_symlinks=False)
        except (OSError, ValueError) as exc:
            raise RuntimeError("invalid shared session lock descriptor") from exc
        if (not stat.S_ISREG(descriptor_stat.st_mode)
                or not stat.S_ISREG(lock_stat.st_mode)
                or (descriptor_stat.st_dev, descriptor_stat.st_ino)
                != (lock_stat.st_dev, lock_stat.st_ino)):
            raise RuntimeError("shared session lock descriptor does not match the apply lock")
        try:
            fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("configuration apply is in progress") from exc
        yield
        return

    descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("configuration apply is in progress") from exc
        previous = os.environ.get(_SHARED_LOCK_FD_ENV)
        os.environ[_SHARED_LOCK_FD_ENV] = str(descriptor)
        try:
            yield
        finally:
            if previous is None:
                os.environ.pop(_SHARED_LOCK_FD_ENV, None)
            else:
                os.environ[_SHARED_LOCK_FD_ENV] = previous
            fcntl.flock(descriptor, fcntl.LOCK_UN)
    finally:
        os.close(descriptor)
