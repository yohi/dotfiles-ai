"""Bounded execution helpers for profile deployment subprocesses."""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import os
from pathlib import Path
import queue
import signal
import subprocess
import threading
import time


@dataclass(frozen=True)
class ProcessResult:
    args: Sequence[str]
    returncode: int
    stdout: str | bytes
    stderr: str | bytes
    timed_out: bool = False


def _signal_group(process_group: int, sig: signal.Signals) -> None:
    try:
        os.killpg(process_group, sig)
    except ProcessLookupError:
        pass


def _stop_group(
    process: subprocess.Popen, grace_seconds: float, *, text: bool,
) -> tuple[str | bytes, str | bytes]:
    _signal_group(process.pid, signal.SIGTERM)
    # Wait briefly for cooperative children, then kill the whole isolated group.
    time.sleep(grace_seconds)
    _signal_group(process.pid, signal.SIGKILL)
    stdout, stderr = process.communicate()
    return stdout or ("" if text else b""), stderr or ("" if text else b"")


def run_bounded(
    command: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str] | None = None,
    stdin: int | None = subprocess.DEVNULL,
    timeout: float,
    pass_fds: tuple[int, ...] = (),
    text: bool = False,
) -> ProcessResult:
    """Run one process in its own group; on timeout kill the group before return."""
    if timeout <= 0:
        raise ValueError("process timeout must be positive")
    process = subprocess.Popen(
        command,
        cwd=cwd,
        env=env,
        stdin=stdin,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=text,
        pass_fds=pass_fds,
        start_new_session=True,
    )
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        stdout, stderr = _stop_group(process, grace_seconds=0.2, text=text)
        return ProcessResult(command, 124, stdout, stderr, timed_out=True)
    except BaseException:
        _stop_group(process, grace_seconds=0.2, text=text)
        raise
    return ProcessResult(command, process.returncode, stdout or ("" if text else b""),
                         stderr or ("" if text else b""))


def run_bounded_streaming(
    command: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str] | None = None,
    timeout: float,
    pass_fds: tuple[int, ...] = (),
    on_line: Callable[[str], None],
) -> ProcessResult:
    """Run in its own group, forwarding each stderr line as it appears.

    stdout is discarded; the caller decides which forwarded lines are safe.
    The full stderr stream is still returned so failure reasons can be
    classified without re-reading the child. On timeout the whole process
    group is terminated and reaped before returning.
    """
    if timeout <= 0:
        raise ValueError("process timeout must be positive")
    process = subprocess.Popen(
        command,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        pass_fds=pass_fds,
        start_new_session=True,
    )
    lines: queue.Queue[tuple[str, str | None]] = queue.Queue()
    finished = threading.Event()

    def reader() -> None:
        try:
            stream = process.stderr
            assert stream is not None  # Popen always uses stderr=PIPE here.
            for line in stream:
                lines.put(("line", line.rstrip("\n")))
        finally:
            lines.put(("eof", ""))
            finished.set()

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    collected: list[str] = []
    deadline = time.monotonic() + timeout
    try:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise queue.Empty
            kind, line = lines.get(timeout=remaining)
            if kind == "eof":
                break
            collected.append(line or "")
            on_line(line or "")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise queue.Empty
        process.wait(timeout=remaining)
    except (queue.Empty, subprocess.TimeoutExpired):
        _signal_group(process.pid, signal.SIGTERM)
        time.sleep(0.2)
        _signal_group(process.pid, signal.SIGKILL)
        finished.wait(timeout=1)
        process.wait()
        return ProcessResult(command, 124, "", "\n".join(collected), timed_out=True)
    except BaseException:
        _signal_group(process.pid, signal.SIGTERM)
        time.sleep(0.2)
        _signal_group(process.pid, signal.SIGKILL)
        process.wait()
        raise
    return ProcessResult(command, process.returncode, "", "\n".join(collected))
