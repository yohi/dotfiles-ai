"""Regenerate only the tracked APM lock in a clean detached worktree.

The Make entrypoint checks the pinned APM version and holds the APM lockfile
mutex. Never use the shell's APM function, copy live skills, or force an APM
install.
"""
from pathlib import Path
import os
import shutil
import subprocess
import tempfile


def git(*args: str, cwd: Path) -> bytes:
    return subprocess.check_output(["git", *args], cwd=cwd)


def main() -> None:
    repo = Path(__file__).resolve().parents[1]
    lock = repo / "apm.lock.yaml"
    if git("status", "--porcelain", cwd=repo):
        raise SystemExit("update-lock requires a clean source checkout")
    if lock.is_symlink() or not lock.is_file():
        raise SystemExit("update-lock requires a regular tracked apm.lock.yaml")
    original = lock.read_bytes()
    head = git("rev-parse", "HEAD", cwd=repo)
    apm = shutil.which("apm")
    if not apm:
        raise SystemExit("APM executable not found")
    root = Path(tempfile.mkdtemp(prefix="dotfiles-ai-lock-"))
    stage = root / "checkout"
    created = False
    temp_lock = None
    try:
        subprocess.run(["git", "worktree", "add", "--detach", str(stage),
                        head.decode().strip()], cwd=repo, check=True)
        created = True
        # Do not inherit the user's shell aliases/functions. The explicit
        # --no-frozen command remains the sole dependency update operation.
        subprocess.run([apm, "install", "--no-frozen"], cwd=stage, check=True)

        # Record MCP ownership for every supported project-scope profile.
        mcp_args = [
            "--only", "mcp",
            "--target", "codex,opencode,antigravity",
        ]
        subprocess.run(
            [apm, "install", "--no-frozen", *mcp_args],
            cwd=stage, check=True,
        )

        subprocess.run([apm, "install", "--frozen"], cwd=stage, check=True)
        subprocess.run(
            [apm, "install", "--frozen", *mcp_args],
            cwd=stage, check=True,
        )
        changed = git("diff", "--name-only", "HEAD", "-z", "--", ".",
                      ":!apm.lock.yaml", cwd=stage)
        if changed:
            raise SystemExit("APM changed additional tracked files; inspect the isolated checkout")
        candidate = stage / "apm.lock.yaml"
        if candidate.is_symlink() or not candidate.is_file():
            raise SystemExit("APM did not produce a regular lockfile")
        updated = candidate.read_bytes()
        if not updated:
            raise SystemExit("APM produced an empty lockfile")
        if (git("rev-parse", "HEAD", cwd=repo) != head
                or git("status", "--porcelain", cwd=repo)
                or lock.is_symlink() or lock.read_bytes() != original):
            raise SystemExit("source checkout changed during lock regeneration")
        if updated != original:
            fd, name = tempfile.mkstemp(prefix=".apm-lock-", dir=repo)
            temp_lock = Path(name)
            with os.fdopen(fd, "wb") as stream:
                stream.write(updated)
                stream.flush()
                os.fsync(stream.fileno())
            os.chmod(temp_lock, lock.stat().st_mode & 0o777)
            os.replace(temp_lock, lock)
        print("APM lockfile generated and frozen replay verified")
    except BaseException:
        if created:
            print(f"Preserved isolated checkout for inspection: {stage}", flush=True)
        else:
            root.rmdir() if not any(root.iterdir()) else None
        raise
    else:
        subprocess.run(["git", "worktree", "remove", "--force", str(stage)],
                       cwd=repo, check=True)
        root.rmdir()
    finally:
        if temp_lock is not None:
            temp_lock.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
