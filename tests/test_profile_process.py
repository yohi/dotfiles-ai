"""Bounded profile subprocess behavior using real local child processes."""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "_scripts"))
from profile_process import run_bounded, run_bounded_streaming  # noqa: E402


def test_bounded_process_uses_closed_stdin_by_default(tmp_path):
    script = "import sys; sys.stdout.write('eof' if sys.stdin.buffer.read() == b'' else 'data')"

    result = run_bounded(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        timeout=2,
        text=True,
    )

    assert result.returncode == 0
    assert result.stdout == "eof"


def test_timeout_kills_descendants_before_returning(tmp_path):
    started = tmp_path / "child-started"
    completed = tmp_path / "child-completed"
    child = (
        "import pathlib,signal,time;"
        f"p=pathlib.Path({str(started)!r});p.write_text('started');"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN);"
        "time.sleep(1.2);"
        f"pathlib.Path({str(completed)!r}).write_text('completed')"
    )
    parent = (
        "import pathlib,subprocess,sys,time\n"
        f"subprocess.Popen([sys.executable,'-c',{child!r}])\n"
        f"p=pathlib.Path({str(started)!r})\n"
        "deadline=time.monotonic()+2\n"
        "while not p.exists() and time.monotonic()<deadline:\n"
        "    time.sleep(.01)\n"
        "time.sleep(10)\n"
    )

    result = run_bounded(
        [sys.executable, "-c", parent],
        cwd=tmp_path,
        timeout=0.5,
        text=True,
    )

    assert result.returncode == 124
    assert result.timed_out is True
    assert started.read_text() == "started"
    time.sleep(1.3)
    assert not completed.exists()


def test_bounded_process_preserves_nonzero_exit_code(tmp_path):
    result = run_bounded(
        [sys.executable, "-c", "raise SystemExit(23)"],
        cwd=tmp_path,
        timeout=2,
    )

    assert result.returncode == 23
    assert result.timed_out is False


def test_streaming_runner_forwards_lines_and_keeps_raw_stream(tmp_path):
    lines: list[str] = []
    script = (
        "import sys;"
        "print('PROFILE_PROGRESS: fixture: install START', file=sys.stderr);"
        "print('raw non-progress token', file=sys.stderr);"
        "print('PROFILE_PROGRESS: fixture: install PASS', file=sys.stderr);"
        "print('stdout declaration must be dropped')"
    )

    result = run_bounded_streaming(
        [sys.executable, "-c", script],
        cwd=tmp_path,
        timeout=5,
        on_line=lines.append,
    )

    assert result.returncode == 0
    assert result.timed_out is False
    assert result.stdout == ""
    assert lines == [
        "PROFILE_PROGRESS: fixture: install START",
        "raw non-progress token",
        "PROFILE_PROGRESS: fixture: install PASS",
    ]
    assert result.stderr == "\n".join(lines)


def test_streaming_runner_timeout_kills_descendants_before_returning(tmp_path):
    started = tmp_path / "child-started"
    completed = tmp_path / "child-completed"
    child = (
        "import pathlib,signal,time;"
        f"p=pathlib.Path({str(started)!r});p.write_text('started');"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN);"
        "time.sleep(1.2);"
        f"pathlib.Path({str(completed)!r}).write_text('completed')"
    )
    parent = (
        "import pathlib,subprocess,sys,time\n"
        "print('PROFILE_PROGRESS: fixture: install START', file=sys.stderr, flush=True)\n"
        f"subprocess.Popen([sys.executable,'-c',{child!r}])\n"
        f"p=pathlib.Path({str(started)!r})\n"
        "deadline=time.monotonic()+2\n"
        "while not p.exists() and time.monotonic()<deadline:\n"
        "    time.sleep(.01)\n"
        "time.sleep(10)\n"
    )
    lines: list[str] = []

    result = run_bounded_streaming(
        [sys.executable, "-c", parent],
        cwd=tmp_path,
        timeout=0.5,
        on_line=lines.append,
    )

    assert result.returncode == 124
    assert result.timed_out is True
    assert lines == ["PROFILE_PROGRESS: fixture: install START"]
    time.sleep(1.3)
    assert not completed.exists()


def test_streaming_runner_preserves_nonzero_exit_code(tmp_path):
    result = run_bounded_streaming(
        [sys.executable, "-c", "raise SystemExit(7)"],
        cwd=tmp_path,
        timeout=2,
        on_line=lambda line: None,
    )

    assert result.returncode == 7
    assert result.timed_out is False


def test_streaming_runner_times_out_after_stderr_eof(tmp_path):
    started = tmp_path / "started"
    completed = tmp_path / "completed"
    script = (
        "import os,pathlib,signal,time;"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN);"
        f"pathlib.Path({str(started)!r}).touch();"
        "os.close(2);time.sleep(3);"
        f"pathlib.Path({str(completed)!r}).touch()"
    )
    before = time.monotonic()
    result = run_bounded_streaming(
        [sys.executable, "-S", "-c", script], cwd=tmp_path, timeout=0.5,
        on_line=lambda line: None,
    )
    elapsed = time.monotonic() - before
    assert started.exists()
    assert result.returncode == 124
    assert result.timed_out is True
    assert elapsed < 2.5
    assert not completed.exists()
