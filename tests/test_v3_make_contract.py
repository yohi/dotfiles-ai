"""Offline contract tests for the v3 Make / install / launcher entry points.

Task 4 of the v3 native simplification (plan:
docs/superpowers/plans/2026-11-29-v3-native-simplification.md, design §5.1/§6/§7).

Everything runs offline against a copied fixture repo, a fixture HOME, and
fake uv/apm/npm/curl/git CLIs that record every invocation into a trace file.
The real Makefile is executed in the fixture cwd; real repo scripts
(generate-config.py, host/opencode2/*) run through the real project venv.
"""
from __future__ import annotations

import fcntl
import json
import hashlib
import os
import shutil
import shlex
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
INSTALLER = REPO_ROOT / "host/opencode2/install.sh"

# Normal-path APM expectations always follow the manifest pin.
APM_PIN = yaml.safe_load(
    (REPO_ROOT / "apm.yml").read_text(encoding="utf-8"))["x-versions"]["apm"]
OPENCODE_PIN = "2.5.1"
UV_PIN = "0.11.19"

FAKE_CLI = """#!/usr/bin/env python3
import json, os, sys
if sys.argv[1:] == ["--version"]:
    print("opencode v2.5.1")
else:
    keys = ["XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME",
        "OPENCODE_DB", "OPENCODE_CONFIG", "OPENCODE_CONFIG_DIR", "OPENCODE_CONFIG_CONTENT",
        "OPENCODE_CLI_CONFIG_CONTENT", "OPENCODE_TEST_HOME", "OPENCODE_PASSWORD",
        "OPENCODE_SERVER_HOSTNAME", "OPENCODE_SERVER_PORT", "OPENCODE_SERVER_PASSWORD",
        "OPENCODE_DISABLE_PROJECT_CONFIG", "OPENCODE_DISABLE_AUTOUPDATE",
        "OPENCODE_DISABLE_CLAUDE_CODE"]
    print(json.dumps({"args": sys.argv[1:], "env": {k: os.environ.get(k) for k in keys}}))
"""

FAKE_CLI_OLD = FAKE_CLI.replace("opencode v2.5.1", "opencode v2.3.2")

_ANTIGRAVITY_FIXTURE_MCP = (
    '{"mcpServers":{"fixture-antigravity-server":'
    '{"command":"fixture-antigravity","args":["serve","--mcp"]}}}'
)

# The placeholder is replaced by the fixture artifact definition below so the
# fake APM writer and the canonical-sync assertions share one source.
_FAKE_UV_TEMPLATE = r"""#!/usr/bin/env bash
set -uo pipefail
printf '%s\n' "uv $*" >> "$V3_TRACE"
if [[ "${1:-}" == "--version" ]]; then
    echo "uv ${V3_UV_PIN}"
    exit 0
fi
if [[ "${1:-}" == "sync" ]]; then
    exit 0
fi
if [[ "${1:-}" == "tool" ]]; then
    if [[ "${2:-}" == "install" ]]; then
        if [[ "${V3_FAIL_UV_TOOL_INSTALL:-0}" == "1" ]]; then
            echo "fake uv: tool install failed" >&2
            exit 1
        fi
        pkg="${3:-}"
        if [[ "$pkg" == apm-cli==* ]]; then
            cat > "$V3_FAKEBIN/apm" <<'EOS'
#!/usr/bin/env bash
set -uo pipefail
if [[ "${1:-}" == "--version" ]]; then
    echo "Agent Package Manager (APM) CLI version ${V3_APM_PIN} (build abc123)"
    exit 0
fi
printf '%s\n' "apm $*" >> "$V3_TRACE"
if [[ "${V3_FAIL_APM_ANTIGRAVITY:-0}" == "1" ]] && [[ " $* " == *" --target antigravity"* ]]; then
    echo "fake apm: antigravity replay failed" >&2
    exit 7
fi
if [[ "${1:-}" == "install" ]]; then
    prev=""
    root=""
    for a in "$@"; do
        if [[ "$prev" == "--root" ]]; then
            root="$a"
            mkdir -p "$root"
            if [[ " $* " == *" --target opencode"* ]]; then
                # A real APM produces stage output matching the SSOT; the
                # fixture mirrors that with one local MCP entry so the sync's
                # "no applicable assets" guard behaves as it would for real.
                printf '%s\n' '{"mcp": {"servers": {"codegraph": {"type": "local", "command": ["codegraph", "serve", "--mcp"]}}}}' > "$root/opencode.json"
                if [[ -n "${V3_STAGE_SKILLS:-}" ]]; then
                    IFS=',' read -ra skills <<< "$V3_STAGE_SKILLS"
                    for skill in "${skills[@]}"; do
                        mkdir -p "$root/.agents/skills/$skill"
                        printf 'stage:%s\n' "$skill" > "$root/.agents/skills/$skill/SKILL.md"
                    done
                fi
            elif [[ " $* " == *" --only mcp"*" --target antigravity"* ]]; then
                # A real APM writes the Antigravity project MCP output inside
                # the staged root; the fixture mirrors that with one server
                # entry (V3-R2-F002 canonical wiring).
                mkdir -p "$root/.agents"
                printf '%s\n' '@ANTIGRAVITY_FIXTURE_MCP@' > "$root/.agents/mcp_config.json"
            fi
        fi
        prev="$a"
    done
    if [[ " $* " == *" --frozen"* ]]; then
        if [[ -z "$root" ]]; then
            root="."
            # Root-level frozen install is the one-time fresh-checkout seed
            # for the gitignored shared skill runtime.
            mkdir -p .agents/skills
        fi
        # Real APM reads the lock beside the manifest (--root redirects the
        # writes only) and verifies locked deployed files with `git
        # check-ignore` against that root: the frozen stage must hold the
        # lock and the staged gitignore worktree.
        [[ -f "$root/apm.lock.yaml" && -f "$root/.gitignore" && -e "$root/.git" ]] || {
            echo "fake apm: --frozen requires the staged apm.lock.yaml, .gitignore and git worktree" >&2
            exit 1
        }
    fi
fi
exit 0
EOS
            chmod 755 "$V3_FAKEBIN/apm"
        fi
        exit 0
    fi
    exit 0
fi
if [[ "${1:-}" == "run" ]]; then
    shift
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --with|--with-requirements|--project|--config|--path) shift 2 ;;
            --no-project|--locked|--frozen|-q|--quiet) shift ;;
            *) break ;;
        esac
    done
    if [[ "${1:-}" == python3 || "${1:-}" == python ]]; then
        shift
        exec "$V3_PY_REAL" "$@"
    fi
    exec "$@"
fi
exit 0
"""

FAKE_UV = _FAKE_UV_TEMPLATE.replace(
    "@ANTIGRAVITY_FIXTURE_MCP@", _ANTIGRAVITY_FIXTURE_MCP)

FAKE_NPM = r"""#!/usr/bin/env bash
set -uo pipefail
printf '%s\n' "npm $*" >> "$V3_TRACE"
if [[ "${1:-}" == "--prefix" ]]; then
    prefix="$2"
    shift 2
    if [[ "${1:-}" == "install" ]]; then
        mkdir -p "$prefix/node_modules/.bin"
        cp "$FAKE_CLI_SOURCE" "$prefix/node_modules/.bin/opencode"
        chmod 755 "$prefix/node_modules/.bin/opencode"
    fi
    exit 0
fi
if [[ "${1:-}" == "show" ]]; then
    echo "9.9.9"
    exit 0
fi
if [[ "${1:-}" == "install" && "${2:-}" == "-g" ]]; then
    for pair in ${V3_NPM_STUB_MAP:-}; do
        name="${pair%%:*}"
        bin="${pair##*:}"
        pkg="${3:-}"
        if [[ "$pkg" == "$name" || "$pkg" == "$name@"* ]]; then
            mkdir -p "$V3_STUB_BIN"
            stub="$V3_STUB_BIN/$bin"
            if [ ! -e "$stub" ]; then
                printf '#!/usr/bin/env bash\necho "%s 1.2.3"\n' "$bin" > "$stub"
                chmod 755 "$stub"
            fi
            exit 0
        fi
    done
    exit 0
fi
exit 0
"""

FAKE_CURL = r"""#!/usr/bin/env bash
set -uo pipefail
printf '%s\n' "curl $*" >> "$V3_TRACE"
exit 0
"""

FAKE_SKILLPORT = r"""#!/usr/bin/env bash
# Fixture-only, deterministic SkillPort stub for _scripts/sync_agents.sh's
# `doc` generation; the real tool is unavailable offline.
set -uo pipefail
printf '%s\n' "skillport $*" >> "$V3_TRACE"
prev=""
out=""
for a in "$@"; do
    if [[ "$prev" == "--output" ]]; then out="$a"; fi
    prev="$a"
done
if [[ -n "$out" ]]; then
    mkdir -p "$(dirname "$out")"
    printf '<!-- SKILLPORT_START -->\nfixture skill catalog\n<!-- SKILLPORT_END -->\n' > "$out"
fi
exit 0
"""


@dataclass
class Fixture:
    root: Path
    repo: Path
    home: Path
    fakebin: Path
    runtime: Path
    trace: Path
    env: dict[str, str]

    # -- construction -----------------------------------------------------
    @classmethod
    def create(cls, tmp_path: Path) -> "Fixture":
        """Copy the worktree while isolating HOME and user-installed tools.

        The fixture removes real ``~``-scoped executables from PATH, redirects
        HOME/XDG roots, strips OPENCODE_* and other host overrides, shares only
        the project ``.venv`` symlink, strips Antigravity root overrides, and
        propagates this environment to Make and every child process.
        """
        root = tmp_path / "fixture"
        repo = root / "repo"
        home = root / "home"
        fakebin = root / "fakebin"
        runtime = root / "runtime"
        trace = root / "trace.log"
        for path in (repo, home, fakebin, runtime):
            path.mkdir(parents=True)

        # Snapshot the current working tree (tracked + non-ignored untracked
        # files) so the fixture exercises the tree under test, not HEAD.
        listed_files = subprocess.run(
            ["git", "ls-files", "-co", "--exclude-standard", "-z"],
            cwd=REPO_ROOT, check=True, capture_output=True,
        ).stdout
        file_list = b"\0".join(
            entry for entry in listed_files.split(b"\0")
            if entry and os.path.lexists(REPO_ROOT / os.fsdecode(entry))
        ) + b"\0"
        bundle = subprocess.run(
            ["tar", "--null", "-T", "-", "-cf", "-"],
            cwd=REPO_ROOT, input=file_list, check=True, capture_output=True,
        ).stdout
        subprocess.run(
            ["tar", "-xf", "-"], cwd=repo, input=bundle, check=True,
            capture_output=True,
        )
        # These established fixtures exercise the pre-profile compatibility
        # path. Profile-native publication has its own transaction tests.
        manifest = repo / "apm.yml"
        if manifest.is_file():
            text = manifest.read_text(encoding="utf-8")
            if "\nx-runtime-profiles:\n" in text:
                profile_start = text.index("x-runtime-profiles:\n")
                profile_end = text.index("x-opencode:\n", profile_start)
                manifest.write_text(text[:profile_start] + text[profile_end:], encoding="utf-8")
        # The fake SkillPort stub below is the only doc generator available
        # offline, so make the fixture's committed catalog equal the
        # toolchain's deterministic regeneration output. Otherwise every sync
        # leaves a deliberately-committable catalog diff behind and pristine
        # tree contracts (update-lock isolation, idempotent setup) trip on it.
        available = repo / "agent-skills" / "AVAILABLE_SKILLS.md"
        if available.is_file():
            start = "<!-- SKILLPORT_START -->"
            end = "<!-- SKILLPORT_END -->"
            text = available.read_text(encoding="utf-8")
            s, e = text.find(start), text.rfind(end)
            if 0 <= s < e:
                prefix = text[:s].rstrip("\n")
                suffix = text[e + len(end):].lstrip("\n")
                block = f"{start}\nfixture skill catalog\n{end}"
                available.write_text(
                    prefix + "\n\n" + block + "\n" + suffix, encoding="utf-8")
        subprocess.run(
            ["git", "init", "-q"], cwd=repo, check=True, capture_output=True,
        )
        subprocess.run(
            ["git", "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid",
             "add", "-A"], cwd=repo, check=True, capture_output=True,
        )
        # Mirror the real repository: the lockfile is tracked
        # even though its path is listed in .gitignore.
        if (repo / "apm.lock.yaml").is_file():
            subprocess.run(
                ["git", "add", "-f", "apm.lock.yaml"],
                cwd=repo, check=True, capture_output=True,
            )
        subprocess.run(
            ["git", "-c", "commit.gpgsign=false",
             "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid",
             "commit", "-q", "-m", "fixture"], cwd=repo, check=True, capture_output=True,
        )
        (repo / ".venv").symlink_to(REPO_ROOT / ".venv", target_is_directory=True)
        (repo / ".git" / "info" / "exclude").write_text(".venv\n", encoding="utf-8")

        real_git = shutil.which("git")
        assert real_git is not None
        fake_apm_guard = fakebin / "apm"
        fake_apm_guard.write_text(
            "#!/usr/bin/env bash\n"
            "echo 'fixture APM was not installed through fake uv' >&2\n"
            "exit 97\n",
            encoding="utf-8",
        )
        fake_apm_guard.chmod(0o755)
        fakes = {
            "uv": FAKE_UV,
            "npm": FAKE_NPM,
            "curl": FAKE_CURL,
            "skillport": FAKE_SKILLPORT,
            "git": f"#!/usr/bin/env bash\nset -o pipefail\n"
                   f"printf '%s\\n' \"git $*\" >> \"$V3_TRACE\"\n"
                   f"exec {real_git} \"$@\"\n",
        }
        for name, body in fakes.items():
            tool = fakebin / name
            tool.write_text(body, encoding="utf-8")
            tool.chmod(0o755)

        real_home = str(Path.home())
        env = {**os.environ,
               # Shadow every tool that lives under the real user HOME so the
               # fixtures only see the fake CLIs plus system binaries.
               "PATH": os.pathsep.join(
                   [str(fakebin)]
                   + [d for d in os.environ.get("PATH", "").split(os.pathsep)
                      if d and not d.startswith(real_home)]),
               "HOME": str(home),
               "XDG_CONFIG_HOME": str(home / ".config"),
               "XDG_DATA_HOME": str(home / ".local/share"),
               "XDG_CACHE_HOME": str(home / ".cache"),
               "XDG_STATE_HOME": str(home / ".local/state"),
               "XDG_RUNTIME_DIR": str(runtime),
               "V3_TRACE": str(trace),
               "V3_FAKEBIN": str(fakebin),
               "V3_STUB_BIN": str(root / "stubbin"),
               "V3_PY_REAL": str(REPO_ROOT / ".venv/bin/python"),
               "V3_UV_PIN": UV_PIN,
               "V3_APM_PIN": APM_PIN,
               "FAKE_CLI_SOURCE": "",
               }
        for key in list(env):
            if key.startswith("OPENCODE_") or key in (
                "AGENT_MODE", "OPCODE_LATEST_TAG", "HOST_V2_APM_BIN",
                "ANTIGRAVITY_MCP_REPO", "ANTIGRAVITY_APM_ROOT",
                "DOTFILES_AI_PROFILE", "DOTFILES_V3_LOCK_FD",
                "DOTFILES_V3_SHARED_LOCK_FD",
            ):
                env.pop(key)
        assert shutil.which("uv", path=env["PATH"]) == str(fakebin / "uv")
        assert shutil.which("apm", path=env["PATH"]) == str(fake_apm_guard)
        return cls(root=root, repo=repo, home=home, fakebin=fakebin,
                   runtime=runtime, trace=trace, env=env)

    # -- helpers ----------------------------------------------------------
    def make(self, *targets: str, jobs: int | None = None,
             timeout: int = 300, env_overrides: dict[str, str] | None = None,
             pass_fds: tuple[int, ...] = ()) -> subprocess.CompletedProcess:
        """Run Make with the isolated fixture environment inherited by children."""
        argv = ["make", "--no-print-directory"]
        if jobs is not None:
            argv.append(f"-j{jobs}")
        argv.extend(targets)
        return subprocess.run(
            argv, cwd=self.repo, env={**self.env, **(env_overrides or {})},
            pass_fds=pass_fds, capture_output=True, text=True,
            timeout=timeout, check=False,
        )

    def trace_lines(self) -> list[str]:
        if not self.trace.exists():
            return []
        return self.trace.read_text(encoding="utf-8").splitlines()

    def write_fake_cli(self, body: str = FAKE_CLI) -> Path:
        fake = self.root / "fake-opencode"
        fake.write_text(body, encoding="utf-8")
        fake.chmod(0o755)
        self.env["FAKE_CLI_SOURCE"] = str(fake)
        return fake

    def home_files(self) -> set[str]:
        return {
            str(p.relative_to(self.home))
            for p in self.home.rglob("*")
        }

    def home_file_hashes(self) -> dict[str, str]:
        """Hash readable HOME files (following fixture-owned deployment links)."""
        return {
            str(path.relative_to(self.home)): hashlib.sha256(
                path.read_bytes()).hexdigest()
            for path in self.home.rglob("*") if path.is_file()
        }

    def lock_path(self) -> Path:
        uid = os.getuid()
        return (self.home / ".local/state/dotfiles-ai-v3"
                / f"apply.{uid}.lock")


def _make_with_apply_lock(
    fixture: Fixture, *targets: str, env_overrides: dict[str, str] | None = None,
) -> subprocess.CompletedProcess:
    """Run actual Make targets with a fixture-owned, inherited Apply Lock."""
    script = """
import json
import os
import subprocess
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from v3_apply_lock import apply_lock
repo, home, targets = sys.argv[2], Path(sys.argv[3]), json.loads(sys.argv[4])
with apply_lock(home):
    descriptor = int(os.environ["DOTFILES_V3_LOCK_FD"])
    result = subprocess.run(
        ["make", "--no-print-directory", *targets], cwd=repo,
        env=os.environ.copy(), pass_fds=(descriptor,),
        capture_output=True, text=True, timeout=60, check=False,
    )
    sys.stdout.write(result.stdout)
    sys.stderr.write(result.stderr)
    raise SystemExit(result.returncode)
"""
    env = {**fixture.env, **(env_overrides or {})}
    env.pop("DOTFILES_V3_LOCK_FD", None)
    return subprocess.run(
        [sys.executable, "-c", script, str(REPO_ROOT / "_scripts"),
         str(fixture.repo), str(fixture.home), json.dumps(targets)],
        cwd=fixture.repo, env=env, capture_output=True, text=True,
        timeout=75, check=False,
    )


def test_fixture_create_ignores_tracked_files_deleted_in_worktree(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "deleted.txt").write_text("tracked then deleted\n", encoding="utf-8")
    (source / "kept.txt").write_text("kept\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=source, check=True)
    subprocess.run(
        ["git", "add", "deleted.txt", "kept.txt"], cwd=source, check=True)
    subprocess.run(
        ["git", "-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid",
         "commit", "-q", "-m", "fixture"],
        cwd=source, check=True,
    )
    (source / "deleted.txt").unlink()
    monkeypatch.setattr(sys.modules[__name__], "REPO_ROOT", source)

    fixture = Fixture.create(tmp_path / "created")

    assert not (fixture.repo / "deleted.txt").exists()
    assert (fixture.repo / "kept.txt").read_text(encoding="utf-8") == "kept\n"


def test_fixture_isolates_profile_locks_and_apm_resolution(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "DOTFILES_AI_PROFILE",
        "DOTFILES_V3_LOCK_FD",
        "DOTFILES_V3_SHARED_LOCK_FD",
    ):
        monkeypatch.setenv(name, "host-value")

    fixture = Fixture.create(tmp_path)

    assert all(name not in fixture.env for name in (
        "DOTFILES_AI_PROFILE",
        "DOTFILES_V3_LOCK_FD",
        "DOTFILES_V3_SHARED_LOCK_FD",
    ))
    assert shutil.which("uv", path=fixture.env["PATH"]) == str(fixture.fakebin / "uv")
    assert shutil.which("apm", path=fixture.env["PATH"]) == str(fixture.fakebin / "apm")
    assert not (fixture.repo / ".env").exists()

    installed = fixture.make("install-apm")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    assert shutil.which("apm", path=fixture.env["PATH"]) == str(fixture.fakebin / "apm")
    assert _has(fixture.trace_lines(), "uv", "tool", "install", f"apm-cli=={APM_PIN}")


# -- trace assertion helpers ---------------------------------------------
def _matches_any(line: str, tool: str, *needles: str) -> bool:
    if not line.startswith(f"{tool} "):
        return False
    return all(needle in line for needle in needles)


def _index(lines: list[str], tool: str, *needles: str) -> int | None:
    for i, line in enumerate(lines):
        if _matches_any(line, tool, *needles):
            return i
    return None


def _has(lines: list[str], tool: str, *needles: str) -> bool:
    return _index(lines, tool, *needles) is not None


def _nonfrozen_antigravity_installs(lines: list[str]) -> list[str]:
    """Return every APM install targeting Antigravity without --frozen."""
    violations = []
    for line in lines:
        try:
            argv = shlex.split(line)
        except ValueError:
            continue
        if (argv and argv[0] == "apm" and "install" in argv
                and any(argv[i:i + 2] == ["--target", "antigravity"]
                        for i in range(len(argv) - 1))
                and "--frozen" not in argv):
            violations.append(line)
    return violations


def _uses_retired_mcp_generator(lines: list[str]) -> bool:
    return any("_scripts/generate-gemini-codex-mcp.py" in line for line in lines)


def test_trace_guards_detect_reordered_antigravity_and_generator_calls() -> None:
    malicious = [
        "apm install --target antigravity --root /tmp/stage",
        "uv run python /repo/_scripts/generate-gemini-codex-mcp.py",
    ]

    assert _nonfrozen_antigravity_installs(malicious) == [malicious[0]]
    assert _uses_retired_mcp_generator(malicious)


# -- 1. setup = bootstrap -> install-apm -> install-opencode -> sync ------
def test_setup_installs_pinned_versions(tmp_path: Path) -> None:
    fixture = Fixture.create(tmp_path)
    fixture.write_fake_cli()
    result = fixture.make("setup")

    assert result.returncode == 0, result.stdout + result.stderr
    lines = fixture.trace_lines()
    uv_sync = _index(lines, "uv", "sync", "--locked")
    apm_install = _index(lines, "uv", "tool", "install", f"apm-cli=={APM_PIN}")
    opencode_install = _index(lines, "npm", f"@opencode/cli@{OPENCODE_PIN}", "install")
    frozen = _index(lines, "apm", "install", "--frozen")
    assert uv_sync is not None, "bootstrap must run uv sync --locked"
    assert apm_install is not None, f"install-apm must pin apm-cli=={APM_PIN}"
    assert opencode_install is not None, "install-opencode must pin @opencode/cli@2.5.1"
    assert frozen is not None, "setup's sync stage must replay the frozen lockfile"
    assert uv_sync < apm_install < opencode_install < frozen
    assert (fixture.home / ".local/bin/opencode").exists(), (
        "setup must deploy the managed launcher under the standard name"
    )
    # F-003: the first setup also seeds the .env skeleton once (a pristine
    # .env.example copy, chmod 600; no secret values printed), so the
    # downstream profile deployment sources one managed environment file.
    env_file = fixture.repo / ".env"
    assert env_file.is_file(), "setup must create the .env skeleton on the first run"
    assert (env_file.stat().st_mode & 0o777) == 0o600, (
        "the .env skeleton must be chmod 600")
    assert env_file.read_text(encoding="utf-8") == (
        REPO_ROOT / ".env.example").read_text(encoding="utf-8"), (
        "the .env skeleton must be the pristine .env.example copy")


def test_install_apm_rejects_a_non_manifest_override(tmp_path: Path) -> None:
    fixture = Fixture.create(tmp_path)
    result = fixture.make("install-apm", "APM_VERSION=0.37.0")

    assert result.returncode != 0
    assert "上書き" in result.stdout + result.stderr
    assert not _has(fixture.trace_lines(), "uv", "tool", "install")


# -- 2. re-running setup at the same version installs nothing -------------
def test_setup_is_idempotent(tmp_path: Path) -> None:
    fixture = Fixture.create(tmp_path)
    fixture.write_fake_cli()
    first = fixture.make("setup")
    assert first.returncode == 0, first.stdout + first.stderr
    second = fixture.make("setup")
    assert second.returncode == 0, second.stdout + second.stderr

    lines = fixture.trace_lines()
    # trace_lines spans both runs; inspect only the second run after its own
    # bootstrap marker.
    markers = [i for i, line in enumerate(lines)
               if _matches_any(line, "uv", "sync", "--locked")]
    assert len(markers) >= 2, "setup must run uv sync --locked on every invocation"
    tail = lines[markers[1]:]
    assert not _has(tail, "uv", "tool", "install"), (
        "second setup at the same pinned APM version must not reinstall APM"
    )
    assert not _has(tail, "npm", "install"), (
        "second setup at the same pinned OpenCode version must not reinstall"
    )


# -- 3. sync replays frozen only ------------------------------------------
def test_sync_does_not_install_or_update(tmp_path: Path) -> None:
    fixture = Fixture.create(tmp_path)
    managed = fixture.make("install-apm")
    assert managed.returncode == 0, managed.stdout + managed.stderr
    fixture.trace.unlink(missing_ok=True)
    result = fixture.make("sync")

    assert result.returncode == 0, result.stdout + result.stderr
    lines = fixture.trace_lines()
    assert _has(lines, "apm", "install", "--frozen"), "sync must replay frozen APM"
    assert _has(lines, "apm", "compile"), "sync must compile declared targets"
    assert not _has(lines, "npm"), "sync must never install npm packages"
    assert not _has(lines, "uv", "tool"), "sync must never install/update uv tools"
    assert not _has(lines, "uv", "sync"), "sync must not reinstall the project env"
    assert not _has(lines, "git", "pull"), "sync must not pull git"
    assert not _has(lines, "apm", "--no-frozen"), "sync must never rewrite the lockfile"


# -- 3b. sync boots a validated fresh private area by itself ---------------
def test_sync_bootstraps_fresh_private_area(tmp_path: Path) -> None:
    fixture = Fixture.create(tmp_path)
    managed = fixture.make("install-apm")
    assert managed.returncode == 0, managed.stdout + managed.stderr
    assert not (fixture.home / ".config/opencode-v2").exists(), (
        "the fixture must start without a private V2 area")
    result = fixture.make("sync")

    assert result.returncode == 0, result.stdout + result.stderr
    config = fixture.home / ".config/opencode-v2/opencode/opencode.json"
    assert config.is_file(), (
        "sync must deploy the first managed config without the retired Make seed")
    assert config.stat().st_mode & 0o777 == 0o600
    assert "disabled" not in json.loads(
        config.read_text(encoding="utf-8"))["mcp"]["servers"]["codegraph"]
    assert (fixture.home / ".config/opencode-v2/opencode"
            / "apm-host-sync-state.json").is_file()
    # F-002: the single managed writer also deploys the rendered model
    # selection and its ownership receipt.
    assert (fixture.home / ".config/opencode-v2/opencode"
            / "model-host-sync-state.json").is_file()
    assert json.loads(
        config.read_text(encoding="utf-8")).get("model"), (
        "sync must deploy the SSOT-managed model selection")


# -- 3c. sync never writes through a redirected private area ---------------
def test_sync_rejects_redirected_private_area_without_seed_writes(tmp_path: Path) -> None:
    fixture = Fixture.create(tmp_path)
    managed = fixture.make("install-apm")
    assert managed.returncode == 0, managed.stdout + managed.stderr
    outside = fixture.root / "outside-config"
    outside.mkdir()
    private_root = fixture.home / ".config/opencode-v2"
    private_root.parent.mkdir(parents=True)
    private_root.symlink_to(outside, target_is_directory=True)
    result = fixture.make("sync")

    assert result.returncode != 0, (
        "sync must stop at the private-area path validation")
    assert list(outside.iterdir()) == [], (
        "the retired Make seed must not write through a redirected private "
        "area; seeding lives inside sync_apm.py after path validation")


# -- 3d. F-003: canonical sync deploys configured optional profiles --------
def _sync_fixture(tmp_path: Path, *home_dirs: str) -> Fixture:
    """A sync-only fixture with the pinned APM installed in $FAKEBIN."""
    fixture = Fixture.create(tmp_path)
    managed = fixture.make("install-apm")
    assert managed.returncode == 0, managed.stdout + managed.stderr
    # The Antigravity frozen replay (F-002) validates the package manifests in
    # the repo-local apm_modules directory; the fixture mirrors its presence
    # without the real package payloads (apm_modules is gitignored).
    (fixture.repo / "apm_modules").mkdir(exist_ok=True)
    for rel in home_dirs:
        (fixture.home / rel).mkdir(parents=True)
    fixture.trace.unlink(missing_ok=True)
    return fixture


@pytest.mark.parametrize("target", [
    "sync-codex-impl",
    "sync-codex-apm-seed-impl",
    "sync-codex-apm-mcp-impl",
    "sync-claude-apm-mcp-impl",
    "setup-antigravity-mcp-impl",
    "apm-frozen-replay-impl",
    "seed-runtime-skills-impl",
])
def test_internal_make_writer_targets_refuse_direct_execution(
    tmp_path: Path, target: str,
) -> None:
    """Internal writer recipes must reject direct Make calls before side effects."""
    fixture = Fixture.create(tmp_path)
    installed = fixture.make("install-apm")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    fixture.trace.unlink(missing_ok=True)

    codex_source = fixture.home / ".codex/config.toml"
    codex_source.parent.mkdir(parents=True)
    codex_source.write_text("global-sentinel\n", encoding="utf-8")
    antigravity_source = fixture.repo / ".agents/mcp_config.json"
    antigravity_source.parent.mkdir(parents=True, exist_ok=True)
    antigravity_source.write_text(
        '{"mcpServers":{"fixture":{"command":"fixture-mcp"}}}\n',
        encoding="utf-8",
    )
    before_home = fixture.home_files()
    before_trace = fixture.trace_lines()
    before_project_codex = fixture.repo / ".codex/config.toml"
    before_project_bytes = (
        before_project_codex.read_bytes() if before_project_codex.exists() else None
    )

    result = fixture.make(target)

    assert result.returncode != 0, result.stdout + result.stderr
    assert "PROFILE_STOP:" in result.stdout + result.stderr
    assert fixture.home_files() == before_home
    assert fixture.trace_lines() == before_trace
    assert (
        before_project_codex.read_bytes() if before_project_codex.exists() else None
    ) == before_project_bytes


@pytest.mark.parametrize(("profile", "status", "declaration"), [
    ("work", "active", "environment"),
    ("personal", "active", "environment"),
    ("work", "pending", "environment"),
    ("work", None, "env-file"),
])
def test_internal_legacy_make_target_refuses_profiles_under_valid_lock(
    tmp_path: Path, profile: str, status: str | None, declaration: str,
) -> None:
    """A valid inherited lock does not authorize Legacy writes for any profile."""
    fixture = Fixture.create(tmp_path)
    global_config = fixture.home / ".codex/config.toml"
    global_config.parent.mkdir(parents=True)
    global_config.write_text("global-sentinel\n", encoding="utf-8")
    if status is not None:
        receipt = fixture.home / ".config/opencode-v2/.runtime-profile.json"
        receipt.parent.mkdir(parents=True)
        receipt.write_text(json.dumps({"profile": profile, "status": status}) + "\n")
        receipt.chmod(0o600)
    env_overrides: dict[str, str] = {}
    if declaration == "environment":
        env_overrides["DOTFILES_AI_PROFILE"] = profile
    else:
        (fixture.repo / ".env").write_text(
            f"DOTFILES_AI_PROFILE={profile}\n", encoding="utf-8",
        )

    result = _make_with_apply_lock(
        fixture, "sync-codex-apm-seed-impl", env_overrides=env_overrides,
    )

    assert result.returncode != 0, result.stdout + result.stderr
    assert "legacy MCP sync refused" in result.stdout + result.stderr
    assert global_config.read_text(encoding="utf-8") == "global-sentinel\n"
    assert not (fixture.repo / ".codex/config.toml").exists()


def test_internal_make_writer_rejects_invalid_inherited_lock_descriptor(
    tmp_path: Path,
) -> None:
    fixture = Fixture.create(tmp_path)
    global_config = fixture.home / ".codex/config.toml"
    global_config.parent.mkdir(parents=True)
    global_config.write_text("global-sentinel\n", encoding="utf-8")

    result = fixture.make(
        "sync-codex-apm-seed-impl",
        env_overrides={"DOTFILES_V3_LOCK_FD": "987654"},
    )

    assert result.returncode != 0
    assert "invalid shared apply lock descriptor" in result.stdout + result.stderr
    assert not (fixture.repo / ".codex/config.toml").exists()
    assert global_config.read_text(encoding="utf-8") == "global-sentinel\n"


def test_public_legacy_make_target_keeps_nested_seed_and_apm_write(
    tmp_path: Path,
) -> None:
    """Profile-unselected public Legacy sync retains its nested Make behavior."""
    fixture = Fixture.create(tmp_path)
    installed = fixture.make("install-apm")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    fixture.trace.unlink(missing_ok=True)
    global_config = fixture.home / ".codex/config.toml"
    global_config.parent.mkdir(parents=True)
    global_config.write_text("global-sentinel\n", encoding="utf-8")

    result = fixture.make("sync-codex-apm-mcp")

    assert result.returncode == 0, result.stdout + result.stderr
    assert (fixture.repo / ".codex/config.toml").read_text(encoding="utf-8") == (
        "global-sentinel\n"
    )
    assert _has(fixture.trace_lines(), "apm", "install", "--frozen",
                "--only", "mcp", "--target codex")


def test_canonical_profile_make_links_keep_matching_pending_lock(
    tmp_path: Path,
) -> None:
    """Canonical Pending sync may activate Codex and Antigravity links under lock."""
    fixture = Fixture.create(tmp_path)
    (fixture.repo / ".env").write_text(
        "DOTFILES_AI_PROFILE=personal\n", encoding="utf-8",
    )
    receipt = fixture.home / ".config/opencode-v2/.runtime-profile.json"
    receipt.parent.mkdir(parents=True)
    receipt.write_text(
        json.dumps({"profile": "personal", "status": "pending"}) + "\n",
        encoding="utf-8",
    )
    receipt.chmod(0o600)
    antigravity_source = fixture.repo / ".agents/mcp_config.json"
    antigravity_source.parent.mkdir(parents=True, exist_ok=True)
    antigravity_source.write_text(
        '{"mcpServers":{"fixture":{"command":"fixture-mcp"}}}\n',
        encoding="utf-8",
    )

    result = _make_with_apply_lock(
        fixture, "sync-codex", "setup-antigravity-mcp",
        env_overrides={"DOTFILES_AI_PROFILE": "personal"},
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert (fixture.home / ".codex/rules").is_symlink()
    assert (
        fixture.home / ".gemini/antigravity-cli/mcp_config.json"
    ).is_symlink()


@pytest.mark.parametrize("target", [
    "sync-codex-apm-seed", "apm-frozen-replay", "seed-runtime-skills",
])
def test_public_legacy_make_target_rejects_concurrent_apply_lock(
    tmp_path: Path, target: str,
) -> None:
    """The public entry's entire nested write remains excluded by an apply."""
    fixture = Fixture.create(tmp_path)
    global_config = fixture.home / ".codex/config.toml"
    global_config.parent.mkdir(parents=True)
    global_config.write_text("global-sentinel\n", encoding="utf-8")
    script = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from v3_apply_lock import apply_lock
with apply_lock(Path(sys.argv[2])):
    print("LOCKED", flush=True)
    sys.stdin.readline()
"""
    env = {**fixture.env}
    env.pop("DOTFILES_V3_LOCK_FD", None)
    process = subprocess.Popen(
        [sys.executable, "-c", script, str(REPO_ROOT / "_scripts"),
         str(fixture.home)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, env=env,
    )
    try:
        assert process.stdout is not None
        assert process.stdout.readline().strip() == "LOCKED"
        result = fixture.make(target)
    finally:
        if process.stdin is not None:
            process.stdin.write("\n")
            process.stdin.flush()
        process.wait(timeout=10)

    assert result.returncode != 0
    assert "another apply/sync" in result.stdout + result.stderr
    assert global_config.read_text(encoding="utf-8") == "global-sentinel\n"
    assert not (fixture.repo / ".codex/config.toml").exists()


def test_sync_deploys_configured_optional_profiles(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """F-003/F-002: the canonical sync restores the deployment responsibilities
    the retired bulk-sync entry lost: the frozen Codex MCP replay for an
    existing project output, the Antigravity frozen MCP replay plus the
    link-only setup for a configured profile, APM user-scope deployment for
    installed Claude, and the shared Commands/SkillPort catalogs. Nothing is
    activated for absent profiles and the lockfile is never rewritten."""
    monkeypatch.setenv("ANTIGRAVITY_MCP_REPO", "/external/antigravity-repo")
    fixture = _sync_fixture(tmp_path, ".claude", ".gemini/antigravity-cli", ".codex")
    assert "ANTIGRAVITY_MCP_REPO" not in fixture.env
    assert not (fixture.repo / "opencode/commands/code-review.md").is_symlink()
    # Deployed Codex state: the profile exists and its project output already
    # holds a previously generated config (F-003 exercises the replay path).
    _seed_root(
        fixture.repo / ".codex/config.toml", 'name = "sync-e2e"\n')
    # Deployed Antigravity state: a stale project MCP artifact plus lock bytes
    # that the sync must refresh through the frozen replay without rewriting
    # the lockfile.
    _seed_root(
        fixture.repo / ".agents/mcp_config.json",
        '{"mcpServers":{"stale":{"command":"stale-server"}}}')
    lock = fixture.repo / "apm.lock.yaml"
    lock_before = lock.read_bytes()
    result = fixture.make("sync")

    assert result.returncode == 0, result.stdout + result.stderr
    lines = fixture.trace_lines()
    assert _has(lines, "apm", "install", "--frozen", "--only", "mcp", "--target codex"), (
        "the Codex profile must replay the frozen MCP projection so MCP "
        "changes reach an existing project output without a lockfile write")
    assert not _has(lines, "apm", "install", "--force"), (
        "the legacy --force install must never reappear")
    assert _has(lines, "apm", "install", "--global", "--only", "mcp"), (
        "the configured Claude profile must be deployed through the APM "
        "user-scope install")
    assert _has(lines, "skillport", "doc"), (
        "the SkillPort skill catalog must be regenerated by the canonical sync")

    # F-002 wiring: the configured Antigravity profile regenerates its project
    # MCP artifact through the isolated-stage frozen replay and links it.
    antigravity_replay = _has(
        lines, "apm", "install", "--frozen", "--only mcp", "--target antigravity")
    assert antigravity_replay, (
        "the configured Antigravity profile must regenerate its MCP artifact "
        "through the frozen stage replay on the canonical sync path")
    assert not _nonfrozen_antigravity_installs(lines), (
        "no non-frozen Antigravity APM install may run on the canonical sync "
        f"path; found {_nonfrozen_antigravity_installs(lines)}")
    mcp_artifact = fixture.repo / ".agents/mcp_config.json"
    assert mcp_artifact.read_text(encoding="utf-8") == (
        _ANTIGRAVITY_FIXTURE_MCP + "\n"), (
        "the stale Antigravity MCP artifact must actually be replaced by the "
        f"frozen replay output; got {mcp_artifact.read_text(encoding='utf-8')}")
    mcp_link = fixture.home / ".gemini/antigravity-cli/mcp_config.json"
    assert mcp_link.is_symlink(), (
        "the configured Antigravity profile must link the regenerated artifact")
    assert mcp_link.resolve() == mcp_artifact.resolve()
    assert mcp_link.read_text(encoding="utf-8") == _ANTIGRAVITY_FIXTURE_MCP + "\n", (
        "the linked artifact must carry the regenerated servers")
    assert lock.read_bytes() == lock_before, (
        "the canonical sync must never rewrite the lockfile")

    # Deployed profile state, not just traces.
    assert (fixture.home / ".claude/CLAUDE.md").is_symlink(), (
        "the configured Claude profile must be linked by the sync")
    assert (fixture.home / ".claude/settings.json").is_symlink()
    assert (fixture.home / ".codex/config.toml").is_symlink()
    assert (fixture.home / ".codex/config.toml").resolve() == (
        fixture.repo / ".codex/config.toml").resolve()
    antigravity_skills = fixture.home / ".gemini/antigravity-cli/skills"
    assert antigravity_skills.is_dir() and any(
        p.is_symlink() for p in antigravity_skills.iterdir()), (
        "the configured Antigravity profile must get its skill links refreshed")

    # Shared Commands / Codex skill files are deployed again for the agents
    # whose profiles exist.
    command = "code-review.md"
    assert (fixture.repo / "agent-commands" / command).is_file()
    assert (fixture.repo / "claude/commands" / command).is_symlink(), (
        "shared commands must be deployed to the configured Claude profile")
    assert (fixture.repo / "opencode/commands").is_symlink()
    assert (fixture.repo / "opencode/commands" / command).is_file(), (
        "shared commands must be deployed by the OpenCode APM snapshot")
    assert (fixture.repo / "codex/skills" / command).is_file(), (
        "shared commands must be regenerated as Codex skill files")

    # The env skeleton belongs to setup, not to sync.
    assert not (fixture.repo / ".env").exists(), (
        "sync must not create the .env skeleton; that is setup's job")


def test_sync_skips_unconfigured_optional_profiles(tmp_path: Path) -> None:
    """F-003: absent optional profiles are never activated by the sync: no
    Claude setup, no Antigravity links, no commands for them, and no settings
    export generation. Approved targets (opencode/codex) are unconditional:
    the first sync on a fresh HOME (E-2) still deploys their repo-side
    shared command/skill catalogs without creating their profiles."""
    fixture = _sync_fixture(tmp_path)
    result = fixture.make("sync")

    assert result.returncode == 0, result.stdout + result.stderr
    lines = fixture.trace_lines()
    assert not _has(lines, "apm", "install", "--global"), (
        "an unconfigured Claude profile must not be activated or installed")
    assert not (fixture.home / ".claude").exists(), (
        "sync must not create a Claude home for an unconfigured profile")
    assert not (fixture.home / ".gemini/antigravity-cli").exists(), (
        "sync must not activate an unconfigured Antigravity profile")
    assert not _has(lines, "apm", "--target antigravity"), (
        "an unconfigured Antigravity profile must not reach the frozen MCP "
        "replay either")
    assert not (fixture.repo / "claude/settings.json").exists(), (
        "no Claude settings export without the profile")
    assert not any((fixture.repo / "claude/commands").glob("*.md") if (
        fixture.repo / "claude/commands").exists() else []), (
        "no shared commands for an unconfigured Claude profile")
    commands = sorted(p.name for p in (fixture.repo / "agent-commands").glob("*.md"))
    assert commands, "the fixture must carry the agent-commands catalog"
    assert (fixture.repo / "opencode/commands" / commands[0]).is_file(), (
        "approved OpenCode keeps its shared commands deployment")
    # E-2/M-08: opencode/codex are unconditional approved targets — the
    # shared catalogs deploy on the FIRST sync even when no home profile
    # exists yet (the profile snapshot is judged once and reused for the
    # deployment step, so a directory check must not gate them).
    assert (fixture.repo / "codex/skills" / commands[0]).is_file(), (
        "the first sync must deploy the shared Codex skill catalog without "
        "a pre-existing ~/.codex profile")


def test_sync_antigravity_seeds_missing_runtime_skills_only_once(
        tmp_path: Path) -> None:
    """A-5: a fresh checkout has no gitignored .agents/skills runtime.
    sync-antigravity must seed it with a pinned root-level frozen install
    before linking adapters; a pre-existing runtime must never be refreshed."""
    fixture = _sync_fixture(tmp_path, ".gemini/antigravity-cli")
    runtime_skills = fixture.repo / ".agents/skills"
    assert not runtime_skills.exists()

    first = fixture.make("sync-antigravity")

    assert first.returncode == 0, first.stdout + first.stderr
    assert runtime_skills.is_dir(), "the first sync must seed shared skills"
    first_install = [
        line for line in fixture.trace_lines()
        if line.startswith("apm install --frozen")
    ]
    assert any("--root" not in line for line in first_install), (
        "initial shared-runtime seed must be a root install, not a stage install")

    (runtime_skills / "owner-marker").write_text("preserve\n", encoding="utf-8")
    fixture.trace.unlink(missing_ok=True)
    second = fixture.make("sync-antigravity")

    assert second.returncode == 0, second.stdout + second.stderr
    assert (runtime_skills / "owner-marker").read_text(encoding="utf-8") == (
        "preserve\n"), "a pre-existing shared runtime must not be rewritten"
    assert not any(
        line.startswith("apm install --frozen") and "--root" not in line
        for line in fixture.trace_lines()
    ), "a pre-existing runtime must skip the one-time root seed"


def test_sync_fixture_does_not_use_inherited_antigravity_apm_roots(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    outside = tmp_path / "external-checkout"
    outside.mkdir()
    sentinel = outside / "owner-sentinel"
    sentinel.write_text("must remain untouched\n", encoding="utf-8")
    monkeypatch.setenv("ANTIGRAVITY_MCP_REPO", str(outside))
    monkeypatch.setenv("ANTIGRAVITY_APM_ROOT", str(outside))

    fixture = _sync_fixture(tmp_path / "isolated", ".gemini/antigravity-cli")

    assert "ANTIGRAVITY_MCP_REPO" not in fixture.env
    assert "ANTIGRAVITY_APM_ROOT" not in fixture.env
    result = fixture.make("sync-antigravity")

    assert result.returncode == 0, result.stdout + result.stderr
    assert sentinel.read_text(encoding="utf-8") == "must remain untouched\n"
    assert not (outside / ".agents").exists()


@pytest.mark.parametrize("target", ["apm-frozen-replay", "seed-runtime-skills"])
@pytest.mark.parametrize("condition", [
    "none", "personal-active", "work-active", "personal-pending", "work-pending",
    "environment", "env-file", "invalid-env-file", "invalid-lock", "inherited-profile",
])
def test_root_apm_writer_profile_contract(
    tmp_path: Path, target: str, condition: str,
) -> None:
    fixture = Fixture.create(tmp_path)
    fixture.env.pop("DOTFILES_AI_PROFILE", None)
    fixture.env.pop("DOTFILES_V3_LOCK_FD", None)
    installed = fixture.make("install-apm")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    fixture.trace.unlink(missing_ok=True)
    config = fixture.home / ".codex/config.toml"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text("sentinel\n", encoding="utf-8")
    overrides: dict[str, str] = {}
    if condition.endswith(("-active", "-pending")):
        profile, status = condition.split("-")
        receipt = fixture.home / ".config/opencode-v2/.runtime-profile.json"
        receipt.parent.mkdir(parents=True, exist_ok=True)
        receipt.write_text(json.dumps({"profile": profile, "status": status}))
        receipt.chmod(0o600)
    elif condition in {"environment", "inherited-profile"}:
        overrides["DOTFILES_AI_PROFILE"] = "work"
    elif condition in {"env-file", "invalid-env-file"}:
        value = "work" if condition == "env-file" else "invalid"
        (fixture.repo / ".env").write_text(f"DOTFILES_AI_PROFILE={value}\n")
    elif condition == "invalid-lock":
        overrides["DOTFILES_V3_LOCK_FD"] = "987654"
    lockfile = fixture.repo / "apm.lock.yaml"
    before_lock = lockfile.read_bytes()
    before_home = fixture.home_file_hashes()
    if condition == "inherited-profile":
        result = _make_with_apply_lock(fixture, target + "-impl", env_overrides=overrides)
    else:
        result = fixture.make(target, env_overrides=overrides)
    trace = fixture.trace_lines()
    if condition == "none":
        assert result.returncode == 0, result.stdout + result.stderr
        assert "apm install --frozen" in trace
        if target == "apm-frozen-replay":
            assert "apm compile" in trace
    else:
        assert result.returncode != 0, result.stdout + result.stderr
        assert "PROFILE_STOP:" in result.stdout + result.stderr
        assert not any(line.startswith("apm install") for line in trace)
        assert fixture.home_file_hashes() == before_home
        assert not (fixture.repo / ".agents/skills").exists()
    assert lockfile.read_bytes() == before_lock


def test_runtime_skill_seed_refuses_an_unpinned_apm_version(
        tmp_path: Path) -> None:
    """A-5: the one-time root seed must fail closed when the runtime APM
    executable does not match the manifest pin."""
    fixture = Fixture.create(tmp_path)
    # Install the fixture APM first so the guard observes a runtime that
    # drifts from the SSOT pin after a managed install. Without this step the
    # refusal path would depend on an ambient system APM that CI runners lack.
    managed = fixture.make("install-apm")
    assert managed.returncode == 0, managed.stdout + managed.stderr

    # The runtime APM drifts below the SSOT pin while the fake executable
    # stays installed: exactly the path shadow / drift case the guard exists
    # for (A-2's sibling contract at seed time).
    fixture.env["V3_APM_PIN"] = "0.37.0"
    fixture.trace.unlink(missing_ok=True)

    result = fixture.make("seed-runtime-skills")

    assert result.returncode != 0, result.stdout + result.stderr
    assert "固定版" in (result.stdout + result.stderr), (
        "the seed refusal must identify the pin mismatch")
    assert not (fixture.repo / ".agents/skills").exists()
    assert not any(
        line.startswith("apm install") for line in fixture.trace_lines()), (
        "a mismatched runtime must not reach the root-level install")


def test_sync_updates_last_sync_only_after_full_success(
        tmp_path: Path) -> None:
    """A-7: doctor must recognize a successful canonical sync, while a later
    failed sync must not replace the success marker."""
    fixture = _sync_fixture(tmp_path, ".gemini/antigravity-cli")
    result = fixture.make("sync")
    marker = fixture.repo / ".last_sync"

    assert result.returncode == 0, result.stdout + result.stderr
    assert marker.is_file(), "a completed canonical sync must write .last_sync"
    doctor = fixture.make("doctor")
    assert "同期が一度も実行されていません" not in (
        doctor.stdout + doctor.stderr), (
        "doctor must not report that sync never ran after a successful sync")
    marker_bytes = marker.read_bytes()

    fixture.env["V3_FAIL_APM_ANTIGRAVITY"] = "1"
    failed = fixture.make("sync")

    assert failed.returncode != 0, failed.stdout + failed.stderr
    assert marker.read_bytes() == marker_bytes, (
        "a failed sync must not refresh the last-success marker")


def test_sync_stops_when_the_antigravity_frozen_replay_fails(tmp_path: Path) -> None:
    """F-002 wiring: the canonical sync is fail-closed around the configured
    Antigravity profile: a failed frozen MCP replay skips the profile's link
    step and every later deployment step."""
    fixture = _sync_fixture(tmp_path, ".gemini/antigravity-cli")
    fixture.env["V3_FAIL_APM_ANTIGRAVITY"] = "1"
    lock = fixture.repo / "apm.lock.yaml"
    lock_before = lock.read_bytes()

    result = fixture.make("sync")

    assert result.returncode != 0, (
        "a failed Antigravity frozen replay must stop the canonical sync; "
        f"got: {result.stdout + result.stderr}")
    assert "ANTIGRAVITY_MCP_SYNC_STOP" in (result.stdout + result.stderr), (
        result.stdout + result.stderr)
    assert _has(
        fixture.trace_lines(), "apm", "install", "--frozen",
        "--target antigravity"), (
        "the stop must come from the frozen Antigravity replay itself")
    assert not (fixture.repo / ".agents/mcp_config.json").exists(), (
        "a failed replay must not deploy any MCP artifact")
    assert not (fixture.home
                / ".gemini/antigravity-cli/mcp_config.json").exists(), (
        "the profile link step must not run after a failed replay")
    assert not _has(fixture.trace_lines(), "skillport", "doc"), (
        "every later deployment step must be skipped after the failed replay")
    assert lock.read_bytes() == lock_before, (
        "the failed replay must not rewrite the lockfile")


def test_sync_refreshes_staged_skills_and_preserves_custom_runtime_entries(
        tmp_path: Path) -> None:
    fixture = _sync_fixture(tmp_path)
    fixture.env["V3_STAGE_SKILLS"] = "managed-skill"
    runtime_skills = fixture.repo / ".agents/skills"
    managed = runtime_skills / "managed-skill"
    managed.mkdir(parents=True)
    (managed / "SKILL.md").write_text("stale version\n", encoding="utf-8")
    custom = runtime_skills / "owner-custom"
    custom.mkdir()
    (custom / "notes.md").write_text("keep me\n", encoding="utf-8")

    result = fixture.make("sync")

    assert result.returncode == 0, result.stdout + result.stderr
    assert (managed / "SKILL.md").read_text(encoding="utf-8") == (
        "stage:managed-skill\n")
    assert (custom / "notes.md").read_text(encoding="utf-8") == "keep me\n"


def test_sync_refuses_symlinked_runtime_skill_destination(
        tmp_path: Path) -> None:
    fixture = _sync_fixture(tmp_path)
    fixture.env["V3_STAGE_SKILLS"] = "managed-skill"
    runtime_skills = fixture.repo / ".agents/skills"
    runtime_skills.mkdir(parents=True)
    outside = fixture.root / "outside-skill"
    outside.mkdir()
    sentinel = outside / "owner.md"
    sentinel.write_text("outside data\n", encoding="utf-8")
    (runtime_skills / "managed-skill").symlink_to(
        outside, target_is_directory=True)

    result = fixture.make("sync")

    assert result.returncode != 0, result.stdout + result.stderr
    assert sentinel.read_text(encoding="utf-8") == "outside data\n"
    assert (runtime_skills / "managed-skill").is_symlink()


def test_sync_refuses_when_tracked_generated_file_is_dirty(tmp_path: Path) -> None:
    """F-003: the canonical sync keeps the sync_apm_all.py tracked-edit
    protection and runs it before any install or deployment, refusing to
    overwrite unsaved edits to generated tracked files (E-1: the SSOT lock
    remains a protected generated asset)."""
    fixture = _sync_fixture(tmp_path)
    # Fixture.create already committed the ignored lockfile as tracked.
    dirty = fixture.repo / "apm.lock.yaml"
    dirty.write_text(
        dirty.read_text(encoding="utf-8") + "\n# local edit\n", encoding="utf-8")
    result = fixture.make("sync")

    assert result.returncode != 0, (
        "sync must refuse to run while a generated tracked file holds "
        "unstaged edits")
    assert "generated files have unstaged edits" in (result.stdout + result.stderr), (
        result.stdout + result.stderr)
    trace = fixture.trace_lines()
    assert not _has(trace, "apm", "install", "--frozen", "--root"), (
        "the tracked-edit protection must stop the sync before the frozen "
        "stage install")
    assert not _has(trace, "apm", "install", "--frozen", "--only", "mcp", "--target codex"), (
        "no profile deployment may run after the protection failed")


def test_sync_tolerates_owner_edits_to_the_user_config(tmp_path: Path) -> None:
    """E-1 / M-07: opencode/opencode.jsonc is the owner-edited tracked user
    asset and no generator exists for it anymore, so an owner edit must not
    trip the tracked-generated protection of the canonical sync (or of
    --print-profiles)."""
    fixture = _sync_fixture(tmp_path)
    owner_edit = fixture.repo / "opencode/opencode.jsonc"
    owner_edit.write_text(
        owner_edit.read_text(encoding="utf-8") + "\n# local edit\n", encoding="utf-8")
    result = fixture.make("sync")

    assert result.returncode == 0, result.stdout + result.stderr
    merged = result.stdout + result.stderr
    assert "generated files have unstaged edits" not in merged, merged
    assert "# local edit" in owner_edit.read_text(encoding="utf-8"), (
        "the owner edit must survive the sync unchanged")



# The real-execution contract in test_legacy_sync_entries_run_like_canonical_sync
# verifies the retired aliases. A make -n check is intentionally not used here:
# v3_locked hides the wrapped recipe from Make's dry-run output.


@pytest.mark.parametrize("entry", ["sync-mcp", "sync-apm-all"])
def test_legacy_sync_entries_run_like_canonical_sync(
    tmp_path: Path,
    entry: str,
) -> None:
    """F-005: the retired entries behave exactly like the canonical sync on a
    live run: frozen stage replay, Codex SSOT refresh, no --force, no
    non-frozen install, no implicit tool install, lockfile untouched."""
    fixture = _sync_fixture(tmp_path, ".codex")
    _seed_root(
        fixture.repo / ".codex/config.toml", 'name = "sync-e2e"\n')
    lock = fixture.repo / "apm.lock.yaml"
    lock_before = lock.read_bytes()

    result = fixture.make(entry)

    assert result.returncode == 0, result.stdout + result.stderr
    lines = fixture.trace_lines()
    assert _has(lines, "apm", "install", "--frozen", "--root"), (
        f"make {entry} must delegate to the canonical frozen stage replay")
    assert _has(lines, "apm", "install", "--frozen", "--only", "mcp", "--target codex"), (
        f"make {entry} must refresh the Codex SSOT projection like make sync")
    assert not _has(lines, "apm", "install", "--force"), (
        f"make {entry} must not reach the retired --force install")
    assert not _has(lines, "apm", "install", "--no-frozen"), (
        f"make {entry} must never run apm without --frozen "
        "(only the explicit update-lock entry may)")
    assert not _has(lines, "uv", "tool"), (
        f"make {entry} must not install tools implicitly (e.g. semgrep)")
    assert not _uses_retired_mcp_generator(lines), (
        f"make {entry} must not regenerate MCP through the retired generator")
    assert lock.read_bytes() == lock_before, (
        f"make {entry} must never rewrite the lockfile")


# -- 4. update pins versions and skips latest dances ----------------------
def test_update_respects_pinned_versions(tmp_path: Path) -> None:
    fixture = Fixture.create(tmp_path)
    fixture.write_fake_cli()
    result = fixture.make("update")

    assert result.returncode == 0, result.stdout + result.stderr
    lines = fixture.trace_lines()
    uv_sync = _index(lines, "uv", "sync", "--locked")
    apm_update = _index(lines, "uv", "tool", "install", f"apm-cli=={APM_PIN}")
    opencode_update = _index(lines, "npm", f"@opencode/cli@{OPENCODE_PIN}", "install")
    frozen = _index(lines, "apm", "install", "--frozen")
    assert uv_sync is not None
    assert apm_update is not None
    assert opencode_update is not None
    assert frozen is not None
    assert uv_sync < apm_update < opencode_update < frozen
    assert not _has(lines, "npm", "show"), (
        "update must not resolve latest versions via npm show"
    )
    assert not _has(lines, "npm", "install", "-g"), (
        "update must not install latest global npm packages"
    )


# -- 5. lockfile update only via the explicit update-lock entry -----------
def test_update_lock_explicit_only(tmp_path: Path) -> None:
    fixture = Fixture.create(tmp_path)
    lock = fixture.repo / "apm.lock.yaml"
    assert lock.exists()
    lock_before = lock.read_bytes()
    managed = fixture.make("install-apm")
    assert managed.returncode == 0, managed.stdout + managed.stderr
    assert lock.read_bytes() == lock_before
    sync = fixture.make("sync")
    assert sync.returncode == 0, sync.stdout + sync.stderr
    assert lock.read_bytes() == lock_before
    assert not _has(fixture.trace_lines(), "apm", "--no-frozen")

    # The existing ignored runtime must not enter the isolated update checkout.
    sentinel = fixture.repo / ".agents/skills/local-only/SKILL.md"
    sentinel.parent.mkdir(parents=True, exist_ok=True)
    sentinel.write_text("local-only", encoding="utf-8")
    fixture.trace.unlink(missing_ok=True)
    update_lock = fixture.make("update-lock")
    assert update_lock.returncode == 0, update_lock.stdout + update_lock.stderr
    lines = fixture.trace_lines()
    assert _has(lines, "apm", "install", "--no-frozen")
    assert _has(lines, "apm", "install", "--frozen")
    assert _has(lines, "git", "worktree", "add", "--detach")
    assert _has(lines, "git", "worktree", "remove", "--force")
    assert sentinel.read_text(encoding="utf-8") == "local-only"
    assert lock_before == lock.read_bytes(), "fixture APM does not change lock bytes"

    # An edited checkout is not isolated; update-lock must refuse.
    tracked = fixture.repo / "README.md"
    tracked.write_text(tracked.read_text(encoding="utf-8") + "\nedited\n",
                       encoding="utf-8")
    fixture.trace.unlink(missing_ok=True)
    refused = fixture.make("update-lock")
    assert refused.returncode != 0, (
        "update-lock must refuse a non-isolated (dirty) checkout"
    )
    assert not _has(fixture.trace_lines(), "apm", "install", "--no-frozen")


def _hold_fixture_apm_lock(fixture: Fixture, operation: int) -> int:
    lock_dir = fixture.home / ".local/state/dotfiles-ai-v3"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock = lock_dir / f"apm-lock.{os.getuid()}.lock"
    descriptor = os.open(lock, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(descriptor, operation | fcntl.LOCK_NB)
    return descriptor


def test_update_lock_runs_while_managed_session_holds_apply_lock(
        tmp_path: Path,
) -> None:
    fixture = Fixture.create(tmp_path)
    installed = fixture.make("install-apm")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    apply_lock = os.open(fixture.lock_path(), os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(apply_lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
    try:
        result = fixture.make("update-lock")
    finally:
        os.close(apply_lock)

    assert result.returncode == 0, result.stdout + result.stderr
    lines = fixture.trace_lines()
    assert _has(lines, "apm", "install", "--no-frozen")
    assert _has(lines, "apm", "install", "--frozen")


def test_update_lock_refuses_apm_consumer_holding_shared_mutex(
        tmp_path: Path,
) -> None:
    fixture = Fixture.create(tmp_path)
    installed = fixture.make("install-apm")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    apm_lock = _hold_fixture_apm_lock(fixture, fcntl.LOCK_SH)
    try:
        fixture.trace.unlink(missing_ok=True)
        result = fixture.make("update-lock")
    finally:
        os.close(apm_lock)

    assert result.returncode != 0, result.stdout + result.stderr
    assert "APM lockfile operation is in progress" in result.stdout + result.stderr
    assert not _has(fixture.trace_lines(), "apm", "install", "--no-frozen")


def test_sync_refuses_apm_lock_update_in_progress(tmp_path: Path) -> None:
    fixture = Fixture.create(tmp_path)
    installed = fixture.make("install-apm")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    apm_lock = _hold_fixture_apm_lock(fixture, fcntl.LOCK_EX)
    try:
        fixture.trace.unlink(missing_ok=True)
        result = fixture.make("sync")
    finally:
        os.close(apm_lock)

    assert result.returncode != 0, result.stdout + result.stderr
    assert "APM lockfile operation is in progress" in result.stdout + result.stderr
    assert not any(
        line.startswith("apm install --frozen") for line in fixture.trace_lines()
    )


def test_sync_apm_stage_refuses_apm_lock_update_in_progress(
        tmp_path: Path,
) -> None:
    fixture = Fixture.create(tmp_path)
    installed = fixture.make("install-apm")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    apm_lock = _hold_fixture_apm_lock(fixture, fcntl.LOCK_EX)
    try:
        fixture.trace.unlink(missing_ok=True)
        result = fixture.make("sync-apm-stage")
    finally:
        os.close(apm_lock)

    assert result.returncode != 0, result.stdout + result.stderr
    assert "APM lockfile operation is in progress" in result.stdout + result.stderr
    assert not fixture.trace_lines()


@pytest.mark.parametrize(
    "entry",
    [
        "sync-impl",
        "sync-apm-stage-impl",
        "apm-frozen-replay-run-impl",
        "apm-frozen-replay-impl",
        "seed-runtime-skills-run-impl",
        "profile-plan-impl",
        "profile-stage-impl",
        "profile-client-stage-impl",
        "profile-plan",
        "profile-stage",
        "profile-client-stage",
        "sync-codex-apm-seed-impl",
        "sync-codex-apm-mcp-impl",
        "sync-codex-apm-mcp",
        "sync-antigravity-mcp",
    ],
)
def test_direct_apm_consumers_refuse_lock_update_before_side_effects(
        tmp_path: Path, entry: str,
) -> None:
    fixture = Fixture.create(tmp_path)
    installed = fixture.make("install-apm")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    lock = _hold_fixture_apm_lock(fixture, fcntl.LOCK_EX)
    try:
        fixture.trace.unlink(missing_ok=True)
        result = fixture.make(entry)
    finally:
        os.close(lock)

    assert result.returncode != 0, result.stdout + result.stderr
    assert "APM lockfile operation is in progress" in (
        result.stdout + result.stderr)
    assert not fixture.trace_lines(), (
        f"make {entry} must refuse before invoking APM or another writer")


def test_antigravity_refusal_precedes_codex_config_seed(
        tmp_path: Path,
) -> None:
    fixture = Fixture.create(tmp_path)
    installed = fixture.make("install-apm")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    _seed_root(fixture.home / ".codex/config.toml", 'name = "existing"\n')
    project_config = fixture.repo / ".codex/config.toml"
    assert not project_config.exists()
    lock = _hold_fixture_apm_lock(fixture, fcntl.LOCK_EX)
    try:
        result = fixture.make("sync-antigravity-mcp")
    finally:
        os.close(lock)

    assert result.returncode != 0, result.stdout + result.stderr
    assert not project_config.exists()


def test_direct_update_lock_impl_refuses_shared_apm_consumer(
        tmp_path: Path,
) -> None:
    fixture = Fixture.create(tmp_path)
    installed = fixture.make("install-apm")
    assert installed.returncode == 0, installed.stdout + installed.stderr
    lockfile = fixture.repo / "apm.lock.yaml"
    before = lockfile.read_bytes()
    lock = _hold_fixture_apm_lock(fixture, fcntl.LOCK_SH)
    try:
        fixture.trace.unlink(missing_ok=True)
        result = fixture.make("update-lock-impl")
    finally:
        os.close(lock)

    assert result.returncode != 0, result.stdout + result.stderr
    assert "APM lockfile operation is in progress" in (
        result.stdout + result.stderr)
    assert not fixture.trace_lines()
    assert lockfile.read_bytes() == before


# -- 5b. update-lock refuses a runtime APM that drifted from the SSOT pin --
def test_update_lock_refuses_a_runtime_apm_version_mismatch(
        tmp_path: Path) -> None:
    """A-2: update-lock is the one writer of apm.lock.yaml, so an APM
    executable whose version no longer matches the SSOT pin (PATH shadow,
    drift) must stop it before any lock write — update-lock must never
    perform an implicit APM update."""
    fixture = Fixture.create(tmp_path)
    managed = fixture.make("install-apm")
    assert managed.returncode == 0, managed.stdout + managed.stderr

    # The runtime APM drifts away from the SSOT pin while the checkout stays
    # isolated: exactly the case a version check before any write catches.
    fixture.env["V3_APM_PIN"] = "0.37.0"
    fixture.trace.unlink(missing_ok=True)
    result = fixture.make("update-lock")

    assert result.returncode != 0, result.stdout + result.stderr
    merged = result.stdout + result.stderr
    assert "update-apm" in merged, (
        "the refusal must point at the explicit APM update entry")
    assert "0.37.0" in merged and APM_PIN in merged, (
        "the refusal must name the executed and the pinned versions")
    assert not _has(fixture.trace_lines(), "apm", "install", "--no-frozen"), (
        "no lock write may happen under a mismatched runtime APM")


def test_update_lock_rejects_apm_version_override(
        tmp_path: Path) -> None:
    """APM_VERSION is a consistency witness, not an alternate lock resolver."""
    fixture = Fixture.create(tmp_path)
    managed = fixture.make("install-apm")
    assert managed.returncode == 0, managed.stdout + managed.stderr
    fixture.trace.unlink(missing_ok=True)

    result = fixture.make("update-lock", "APM_VERSION=9.9.9")

    assert result.returncode != 0, result.stdout + result.stderr
    assert "APM_VERSION" in result.stdout + result.stderr
    assert not _has(fixture.trace_lines(), "apm", "install", "--no-frozen"), (
        "a command-line APM_VERSION override must not reach the lock writer")


def test_update_lock_rejects_empty_pin_and_unparseable_runtime_version(
        tmp_path: Path) -> None:
    """Two empty version observations must not compare equal and permit a write."""
    fixture = Fixture.create(tmp_path)
    managed = fixture.make("install-apm")
    assert managed.returncode == 0, managed.stdout + managed.stderr
    fixture.env["V3_APM_PIN"] = ""
    fixture.trace.unlink(missing_ok=True)

    result = fixture.make("update-lock", "APM_PINNED_VERSION=")

    assert result.returncode != 0, result.stdout + result.stderr
    assert "固定版" in result.stdout + result.stderr
    assert not _has(fixture.trace_lines(), "apm", "install", "--no-frozen"), (
        "missing pin and undetectable APM version must fail closed")


# -- 6. a failing install step stops all dependent steps ------------------
def test_failed_install_stops_dependent_steps(tmp_path: Path) -> None:
    fixture = Fixture.create(tmp_path)
    fixture.write_fake_cli()
    failing_env = {**fixture.env, "V3_FAIL_UV_TOOL_INSTALL": "1"}
    process = subprocess.run(
        ["make", "--no-print-directory", "setup"], cwd=fixture.repo,
        env=failing_env, capture_output=True, text=True, timeout=300, check=False,
    )

    assert process.returncode != 0, "a failed install-apm must fail setup"
    lines = fixture.trace_lines()
    assert _has(lines, "uv", "sync", "--locked"), "bootstrap runs first"
    assert _has(lines, "uv", "tool", "install"), "the failing install was attempted"
    assert not _has(lines, "npm", "install"), (
        "install-opencode is a dependent step and must not run"
    )
    assert not _has(lines, "apm", "install", "--frozen"), (
        "sync must not run after a failed install"
    )


# -- 7. make -j8 keeps the required serial order --------------------------
def test_parallel_make_preserves_required_order(tmp_path: Path) -> None:
    fixture = Fixture.create(tmp_path)
    fixture.write_fake_cli()
    result = fixture.make("setup", jobs=8)

    assert result.returncode == 0, result.stdout + result.stderr
    lines = fixture.trace_lines()
    uv_sync = _index(lines, "uv", "sync", "--locked")
    apm_install = _index(lines, "uv", "tool", "install", f"apm-cli=={APM_PIN}")
    opencode_install = _index(lines, "npm", f"@opencode/cli@{OPENCODE_PIN}", "install")
    frozen = _index(lines, "apm", "install", "--frozen")
    assert uv_sync is not None and apm_install is not None
    assert opencode_install is not None and frozen is not None
    assert uv_sync < apm_install < opencode_install < frozen


# -- 8. concurrent mutating invocations are refused ------------------------
def test_concurrent_apply_refused(tmp_path: Path) -> None:
    fixture = Fixture.create(tmp_path)
    fake_apm = fixture.root / "fake-host-apm"
    fake_apm.write_text(
        f"#!/usr/bin/env sh\nprintf '%s\\n' 'APM CLI version {APM_PIN}'\n",
        encoding="utf-8",
    )
    fake_apm.chmod(0o755)
    fixture.env["HOST_V2_APM_BIN"] = str(fake_apm)
    lock = fixture.lock_path()
    lock.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fixture.env["XDG_RUNTIME_DIR"] = str(fixture.root / "other-runtime")
        result = fixture.make("sync")
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

    assert result.returncode != 0, "a second mutating invocation must be refused"
    assert "拒否" in result.stdout + result.stderr or "progress" in (
        result.stdout + result.stderr)
    assert not _has(fixture.trace_lines(), "apm"), (
        "the refused invocation must not have touched anything"
    )


def test_opencode_install_and_setup_share_the_apply_lock(tmp_path: Path) -> None:
    fixture = Fixture.create(tmp_path)
    lock = fixture.lock_path()
    lock.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = fixture.make("opencode")
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

    assert result.returncode != 0
    assert "拒否" in result.stdout + result.stderr
    assert not _has(fixture.trace_lines(), "npm", "install")


def test_setup_opencode_rejects_v2_path_overlapping_v1(tmp_path: Path) -> None:
    fixture = Fixture.create(tmp_path)
    v1 = fixture.home / ".config/opencode"
    v1.mkdir(parents=True)
    sentinel = v1 / "opencode.jsonc"
    sentinel.write_text("owner-v1-config\n", encoding="utf-8")
    (fixture.home / ".config/opencode-v2").symlink_to(
        v1, target_is_directory=True)

    result = fixture.make("setup-opencode")

    assert result.returncode != 0
    assert sentinel.read_text(encoding="utf-8") == "owner-v1-config\n"


def test_uninstall_opencode_refuses_v2_private_config_as_target(
    tmp_path: Path,
) -> None:
    fixture = Fixture.create(tmp_path)
    target = fixture.home / ".config/opencode-v2/opencode"
    target.mkdir(parents=True)
    sentinel = target / "opencode.json"
    sentinel.write_text('{"owner":"v2"}\n', encoding="utf-8")

    result = fixture.make("uninstall-opencode", f"OPENCODE_HOME={target}")

    assert result.returncode != 0
    assert sentinel.read_text(encoding="utf-8") == '{"owner":"v2"}\n'


def test_uninstall_opencode_still_removes_default_v1_home(
        tmp_path: Path) -> None:
    fixture = Fixture.create(tmp_path)
    v1_home = fixture.home / ".opencode"
    v1_home.mkdir()
    sentinel = v1_home / "owner-v1-data"
    sentinel.write_text("remove-v1\n", encoding="utf-8")

    result = fixture.make("uninstall-opencode")

    assert result.returncode == 0, result.stdout + result.stderr
    assert not v1_home.exists()


def test_uninstall_opencode_refuses_arbitrary_path(
        tmp_path: Path) -> None:
    fixture = Fixture.create(tmp_path)
    target = tmp_path / "unmanaged-data"
    target.mkdir()
    sentinel = target / "owner-data"
    sentinel.write_text("preserve\n", encoding="utf-8")

    result = fixture.make("uninstall-opencode", f"OPENCODE_HOME={target}")

    assert result.returncode != 0
    assert sentinel.read_text(encoding="utf-8") == "preserve\n"


def test_uninstall_opencode_does_not_execute_shell_syntax_in_target(
        tmp_path: Path) -> None:
    fixture = Fixture.create(tmp_path)
    marker = tmp_path / "shell-expansion-ran"

    result = fixture.make(
        "uninstall-opencode", f"OPENCODE_HOME=`touch {marker}`")

    assert result.returncode != 0
    assert not marker.exists()


@pytest.mark.parametrize("version", [OPENCODE_PIN, "2.3.2"])
def test_uninstall_opencode_refuses_any_v2_cli_prefix(
        tmp_path: Path, version: str,
) -> None:
    fixture = Fixture.create(tmp_path)
    target = fixture.home / f".local/opt/opencode-v2-{version}"
    target.mkdir(parents=True)
    sentinel = target / "owner-data"
    sentinel.write_text("preserve-v2\n", encoding="utf-8")

    result = fixture.make("uninstall-opencode", f"OPENCODE_HOME={target}")

    assert result.returncode != 0
    assert sentinel.read_text(encoding="utf-8") == "preserve-v2\n"


# -- 9. doctor is read-only; check-updates may only read releases ----------
def test_doctor_is_read_only(tmp_path: Path) -> None:
    fixture = Fixture.create(tmp_path)
    home_before = fixture.home_files()
    home_hashes_before = fixture.home_file_hashes()
    status_before = subprocess.run(
        ["git", "status", "--porcelain"], cwd=fixture.repo, env=fixture.env,
        capture_output=True, text=True, check=False,
    ).stdout.splitlines()

    doctor = fixture.make("doctor")
    assert doctor.returncode == 0, doctor.stdout + doctor.stderr
    assert fixture.home_file_hashes() == home_hashes_before, (
        "doctor must not create, remove, or modify HOME file contents")
    lines = fixture.trace_lines()
    forbidden: tuple[tuple[str, list[str]], ...] = (
        ("uv", []), ("npm", []), ("apm", []),
        ("git", ["pull"]),
        ("curl", []),
    )
    for entry in forbidden:
        tool, needles = entry[0], entry[1]
        assert not _has(lines, tool, *needles), (
            f"doctor must not invoke {tool} {needles}"
        )

    # check-updates is the only target allowed to read release metadata
    # (npm show / curl); it must still not install, sync, pull or write.
    fixture.trace.unlink(missing_ok=True)
    updates = fixture.make("check-updates")
    assert updates.returncode == 0, updates.stdout + updates.stderr
    lines = fixture.trace_lines()
    update_forbidden: tuple[tuple[str, list[str]], ...] = (
        ("uv", ["sync"]), ("uv", ["tool", "install"]), ("npm", ["install"]),
        ("apm", ["install"]), ("git", ["pull"]),
    )
    for entry in update_forbidden:
        tool, needles = entry[0], entry[1]
        assert not _has(lines, tool, *needles), (
            f"check-updates must not invoke {tool} {needles}"
        )
    assert fixture.home_files() == home_before
    assert fixture.home_file_hashes() == home_hashes_before
    status_after = subprocess.run(
        ["git", "status", "--porcelain"], cwd=fixture.repo, env=fixture.env,
        capture_output=True, text=True, check=False,
    ).stdout.splitlines()
    assert status_after == status_before


# -- 10. dotfiles-core and existing caller target compatibility -----------
def test_dotfiles_core_target_compatibility(tmp_path: Path) -> None:
    fixture = Fixture.create(tmp_path)

    # help must work standalone (repo modules are self-contained).
    help_result = fixture.make("help")
    assert help_result.returncode == 0, help_result.stdout + help_result.stderr
    assert "setup" in help_result.stdout

    # dry-run parses of the public entry points must succeed.
    for target in ("all", "setup", "status", "test", "clean", "install"):
        dry = fixture.make("-n", target)
        assert dry.returncode == 0, (target, dry.stdout + dry.stderr)

    # status runs live and stays read-only.
    status = fixture.make("status")
    assert status.returncode == 0, status.stdout + status.stderr
    assert not _has(fixture.trace_lines(), "uv", "tool", "install")
    assert not _has(fixture.trace_lines(), "uv", "sync", "--locked")

    # clean runs live and preserves the runtime skills directory.
    clean = fixture.make("clean")
    assert clean.returncode == 0, clean.stdout + clean.stderr
    assert "Preserved runtime skills" in clean.stdout


# -- fixture helpers for the install.sh migration tests --------------------
def _installer_run(fixture: Fixture, *args: str,
                   env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    env = {**fixture.env, "OPENCODE_V2_VERSION": OPENCODE_PIN}
    env.update(env_extra or {})
    return subprocess.run(
        ["bash", str(INSTALLER), *args], env=env, capture_output=True,
        text=True, cwd=fixture.repo, timeout=120, check=False,
    )


def _seed_root(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    if path.suffix == ".json":
        path.chmod(0o600)
    return path


# -- 11. new and existing V2 installs keep the same private roots ----------
def test_migration_new_and_existing_v2_preserve_roots(tmp_path: Path) -> None:
    # Case: existing V2 machine — all private roots keep their identity.
    # NOTE: npm is mocked by copying FAKE_CLI_SOURCE, so the installer's
    # staged pinned-version preflight requires the pin-reporting fake; the
    # retired 2.3.2 CLI is seeded directly at the private prefix.
    fixture = Fixture.create(tmp_path)
    fixture.write_fake_cli()
    prefix = _seed_root(
        fixture.home / ".local/opt/opencode-v2-2.3.2/node_modules/.bin/opencode",
        FAKE_CLI_OLD,
    )
    prefix.chmod(0o755)
    auth_sentinel = _seed_root(
        fixture.home / ".local/share/opencode-v2/opencode/auth.json",
        "DATA-SENTINEL",
    )
    config_sentinel = _seed_root(
        fixture.home / ".config/opencode-v2/opencode/opencode.json",
        json.dumps({"mcp": {"servers": {}}}),
    )
    result = _installer_run(fixture, "--install")
    assert result.returncode == 0, result.stdout + result.stderr
    assert auth_sentinel.read_text() == "DATA-SENTINEL", (
        "data root must never move")
    assert json.loads(config_sentinel.read_text())["mcp"]["servers"] == {}
    assert (fixture.home / ".local/opt/opencode-v2-2.3.2").is_dir(), (
        "the old private prefix must be preserved")
    assert (fixture.home / ".local/opt/opencode-v2-2.5.1" / "node_modules/.bin/opencode"
            ).exists(), "the pinned new prefix must be installed alongside"
    assert (fixture.home / ".local/bin/opencode").exists(), (
        "the standard-name launcher must be deployed")

    # Case: fresh machine — roots are created at the same private paths.
    fresh = Fixture.create(tmp_path / "fresh")
    fresh.write_fake_cli()
    created = _installer_run(fresh, "--install")
    assert created.returncode == 0, created.stdout + created.stderr
    for relative in (
        ".config/opencode-v2/opencode",
        ".local/share/opencode-v2/opencode",
        ".cache/opencode-v2/opencode",
        ".local/state/opencode-v2/opencode",
    ):
        assert (fresh.home / relative).is_dir(), relative
    assert (fresh.home / ".local/bin/opencode").exists()


# -- 12. an occupied standard name stops the install -----------------------
def test_migration_v1_collision_stops(tmp_path: Path) -> None:
    fixture = Fixture.create(tmp_path)
    fixture.write_fake_cli(FAKE_CLI_OLD)
    v1 = _seed_root(fixture.home / ".local/bin/opencode", "#!/bin/sh\necho V1\n")
    v1.chmod(0o755)
    result = _installer_run(fixture, "--install")

    assert result.returncode == 73, (
        "the installer must refuse to overwrite the existing standard name"
    )
    assert v1.read_text() == "#!/bin/sh\necho V1\n"
    assert not (fixture.home
                / ".local/opt/opencode-v2-2.3.2/node_modules/.bin/opencode").exists(), (
        "the collision must stop before any npm install")
    assert not (fixture.home
                / ".local/opt/opencode-v2-2.5.1/node_modules/.bin/opencode").exists()
    assert not _has(fixture.trace_lines(), "npm", "install"), (
        "the V1 collision must stop before npm is invoked")


# -- 13. interrupted migration: identity mismatch stops before writes -----
def test_migration_interrupted_identity_mismatch_stops(tmp_path: Path) -> None:
    fixture = Fixture.create(tmp_path)
    fixture.write_fake_cli()
    source = (REPO_ROOT / "host/opencode2/opencode2").read_text(encoding="utf-8")
    stale = _seed_root(
        fixture.home / ".local/bin/opencode", source + "\n# stale generation\n")
    result = _installer_run(fixture, "--install")

    assert result.returncode == 73, (
        "an existing standard-name launcher that does not match the managed "
        "identity must stop the install"
    )
    assert stale.read_text(encoding="utf-8") == source + "\n# stale generation\n"
    assert not (fixture.home
                / ".local/opt/opencode-v2-2.5.1/node_modules/.bin/opencode").exists()


# -- 14. the standard-name launcher keeps every safety guard ---------------
def test_launcher_preserves_guards(tmp_path: Path) -> None:
    fixture = Fixture.create(tmp_path)
    fixture.write_fake_cli()
    install = _installer_run(fixture, "--install")
    assert install.returncode == 0, install.stdout + install.stderr
    launcher = fixture.home / ".local/bin/opencode"
    assert launcher.exists()

    def run(*args: str, env_extra: dict[str, str] | None = None,
            ) -> subprocess.CompletedProcess:
        env = {**fixture.env,
               "OPENCODE_DB": "/tmp/v1.sqlite",
               "OPENCODE_CONFIG": "/tmp/v1.json",
               "OPENCODE_CONFIG_DIR": "/tmp/v1dir",
               "OPENCODE_CONFIG_CONTENT": "secret",
               "OPENCODE_CLI_CONFIG_CONTENT": "secret",
               "OPENCODE_TEST_HOME": "/tmp/other-home",
               "OPENCODE_PASSWORD": "pw",
               "OPENCODE_SERVER_HOSTNAME": "host",
               "OPENCODE_SERVER_PORT": "1",
               "OPENCODE_SERVER_PASSWORD": "pw",
               }
        env.update(env_extra or {})
        return subprocess.run(["bash", str(launcher), *args], env=env,
                              capture_output=True, text=True, cwd=fixture.repo,
                              timeout=60, check=False)

    result = run("run", "hello world")
    assert result.returncode == 0, result.stderr
    obj = json.loads(result.stdout)
    assert obj["args"] == ["run", "hello world"]
    for key, suffix in (
        ("XDG_CONFIG_HOME", ".config/opencode-v2"),
        ("XDG_DATA_HOME", ".local/share/opencode-v2"),
        ("XDG_CACHE_HOME", ".cache/opencode-v2"),
        ("XDG_STATE_HOME", ".local/state/opencode-v2"),
    ):
        assert obj["env"][key] == str(fixture.home / suffix)
    for key in (
        "OPENCODE_DB", "OPENCODE_CONFIG", "OPENCODE_CONFIG_DIR",
        "OPENCODE_CONFIG_CONTENT", "OPENCODE_CLI_CONFIG_CONTENT",
        "OPENCODE_TEST_HOME", "OPENCODE_PASSWORD", "OPENCODE_SERVER_HOSTNAME",
        "OPENCODE_SERVER_PORT", "OPENCODE_SERVER_PASSWORD",
    ):
        assert obj["env"][key] is None, key
    assert obj["env"]["OPENCODE_DISABLE_PROJECT_CONFIG"] == "1"
    assert obj["env"]["OPENCODE_DISABLE_AUTOUPDATE"] == "1"
    assert obj["env"]["OPENCODE_DISABLE_CLAUDE_CODE"] == "1"

    # explicit opt-in only for project config
    assert run(env_extra={"OPENCODE2_ALLOW_PROJECT_CONFIG": "1"}).returncode == 64
    allowed = run("--standalone", env_extra={"OPENCODE2_ALLOW_PROJECT_CONFIG": "1"})
    assert allowed.returncode == 0, allowed.stderr
    assert json.loads(allowed.stdout)["env"]["OPENCODE_DISABLE_PROJECT_CONFIG"] is None
    bad = run(env_extra={"OPENCODE2_ALLOW_PROJECT_CONFIG": "yes"})
    assert bad.returncode == 64

    # Explicit foreign servers and destructive subcommands stay rejected.
    for args in (
        ("--server", "http://localhost"), ("--server=http://localhost",),
        ("upgrade",), ("uninstall",), ("service", "set", "remote", "true"),
    ):
        assert run(*args).returncode == 64, args
    assert json.loads(run("--standalone", "run", "hello").stdout)["args"] == [
        "--standalone", "run", "hello"]
    assert json.loads(run("service", "status").stdout)["args"] == ["service", "status"]


# -- 15. unmanaged symlinks at the destination are refused -----------------
def test_launcher_rejects_unmanaged_symlink(tmp_path: Path) -> None:
    fixture = Fixture.create(tmp_path)
    fixture.write_fake_cli()
    outside = fixture.root / "outside-bin"
    outside.mkdir()
    local_bin = fixture.home / ".local/bin"
    local_bin.parent.mkdir(parents=True)
    local_bin.symlink_to(outside, target_is_directory=True)
    result = _installer_run(fixture, "--install")

    assert result.returncode != 0, (
        "an unmanaged symlink at the launcher destination must stop the install"
    )
    local_bin.unlink()  # the symlink itself must not have been followed
    assert list(outside.iterdir()) == [], "nothing may be written outside HOME"
    assert not (fixture.home
                / ".local/opt/opencode-v2-2.5.1/node_modules/.bin/opencode").exists()


# -- 16. no V1 managed execution route remains -----------------------------
V1_RETIRED_ROUTES = (
    "sync-opencode",
    "check-sync-opencode",
    "opencode-personal",
    "opencode-work",
    "opencode-update",
)


def test_no_v1_managed_execution_path(tmp_path: Path) -> None:
    """Task 5: the V1 OpenCode routes are retired, not merely renamed.

    Reachable-route contract: the retired Make routes no longer resolve, the
    surviving V2 profile deploy no longer regenerates the user config, and
    the user config is deployed from the tracked dotfiles-owned asset.
    """
    fixture = Fixture.create(tmp_path)
    managed = fixture.make("install-apm")
    assert managed.returncode == 0, managed.stdout + managed.stderr
    sync = fixture.make("sync")
    assert sync.returncode == 0, sync.stdout + sync.stderr

    for target in V1_RETIRED_ROUTES:
        dry = fixture.make("-n", target)
        assert dry.returncode != 0, (
            f"V1 route `{target}` must be retired, not still reachable")

    dry = fixture.make("-n", "setup-opencode")
    assert dry.returncode == 0, dry.stdout + dry.stderr
    assert "generate-opencode-jsonc" not in dry.stdout, (
        "setup-opencode must deploy the tracked user config, not run the "
        "retired V1 generator")

    link = fixture.home / ".config/opencode-v2/opencode/opencode.jsonc"
    assert link.parent.is_symlink(), "the V2 config root link must be deployed by sync"
    assert link.resolve() == (
        fixture.repo / "opencode/opencode.jsonc").resolve()

    # Transferred V1-generator protection: sync never writes the project-root
    # opencode.json (the APM-managed file lives only behind the stage flow).
    assert not (fixture.repo / "opencode.json").exists()


# -- 17. retained safety implementations and external aliases --------------
def test_retained_safety_and_external_aliases(tmp_path: Path) -> None:
    """Task 5 keeps guard, backup and private-root mechanisms plus the
    external entry points; only the V1 execution routes are removed."""
    fixture = Fixture.create(tmp_path)
    fixture.write_fake_cli()
    setup = fixture.make("setup")
    assert setup.returncode == 0, setup.stdout + setup.stderr

    for relative in (
        "host/opencode2/opencode2",
        "host/opencode2/path_safety.py",
        "host/opencode2/install.sh",
        "_scripts/backup-config-path.sh",
    ):
        assert (fixture.repo / relative).is_file(), relative

    # The legacy uninstall keeps its destructive-path guard.
    sentinel = fixture.home / "sentinel.txt"
    sentinel.write_text("keep", encoding="utf-8")
    refused = fixture.make("uninstall-opencode", "OPENCODE_HOME=$(HOME)")
    assert refused.returncode != 0, "the uninstall guard must refuse HOME"
    assert sentinel.read_text() == "keep"

    # External entry points stay reachable for dotfiles-core and humans.
    for target in (
        "all", "setup", "status", "test", "clean", "install", "check",
        "install-packages-opencode", "install-agents", "check-opencode",
    ):
        dry = fixture.make("-n", target)
        assert dry.returncode == 0, (target, dry.stdout + dry.stderr)


# -- 18. integrated end-to-end: one setup on an existing-V2 home ------------
def test_v3_end_to_end_fake_setup(tmp_path: Path) -> None:
    """Task 6 integration evidence.

    One `make setup` on a coexisting (already-V2) machine must run the whole
    locked chain in order, preserve the existing private roots and the
    correctly deployed user config, deploy the Codex harness, keep the repo
    sandbox/ byte-identical, and stay idempotent on the second run.
    """
    fixture = Fixture.create(tmp_path)
    lock_before = (fixture.repo / "apm.lock.yaml").read_bytes()
    fixture.write_fake_cli()

    # Existing V2 machine state: private data sentinel, an APM-managed
    # opencode.json and a user config already linked to the tracked asset.
    auth_sentinel = _seed_root(
        fixture.home / ".local/share/opencode-v2/opencode/auth.json",
        "E2E-SENTINEL",
    )
    _seed_root(
        fixture.home / ".config/opencode-v2/opencode/opencode.json",
        json.dumps({"mcp": {"servers": {}}}),
    )
    user_link = _seed_root(
        fixture.home / ".config/opencode-v2/opencode/opencode.jsonc", "")
    user_link.unlink()
    user_link.symlink_to(fixture.repo / "opencode/opencode.jsonc")
    (fixture.home / ".codex").mkdir()
    # The Codex project output already exists on this machine (deployed
    # state): setup-codex must refresh it through the idempotent frozen MCP
    # replay instead of skipping APM (F-003).
    codex_project = _seed_root(
        fixture.repo / ".codex/config.toml", "name = \"e2e-codex\"\n")

    sandbox_probe = fixture.repo / "sandbox" / "scripts" / "prepare_opencode_v2.py"
    sandbox_before = sandbox_probe.read_bytes()

    first = fixture.make("setup")
    assert first.returncode == 0, first.stdout + first.stderr
    assert (fixture.repo / "apm.lock.yaml").read_bytes() == lock_before

    lines = fixture.trace_lines()
    uv_sync = _index(lines, "uv", "sync", "--locked")
    apm_install = _index(lines, "uv", "tool", "install", f"apm-cli=={APM_PIN}")
    opencode_install = _index(lines, "npm", f"@opencode/cli@{OPENCODE_PIN}", "install")
    frozen = _index(lines, "apm", "install", "--frozen")
    assert uv_sync is not None and apm_install is not None
    assert opencode_install is not None and frozen is not None
    assert uv_sync < apm_install < opencode_install < frozen, (
        "the integrated chain must run bootstrap, then pinned APM, then the "
        "pinned OpenCode, then the frozen APM sync")

    # Existing state survived the whole chain.
    assert auth_sentinel.read_text() == "E2E-SENTINEL", (
        "the V2 data root must never move or be rewritten"
    )
    assert user_link.parent.is_symlink()
    assert user_link.resolve() == (
        fixture.repo / "opencode/opencode.jsonc").resolve(), (
        "the already-correct user config must be preserved by the root link")

    # The canonical stage flow deployed the APM-managed config + state.
    managed_config = fixture.home / ".config/opencode-v2/opencode/opencode.json"
    assert managed_config.is_file()
    assert (fixture.home / ".config/opencode-v2/opencode"
            / "apm-host-sync-state.json").is_file(), (
        "sync must leave the APM ownership state receipt")
    # Other harness (Codex) is deployed through its own profile. The
    # existing project output stays linked and is refreshed by the
    # idempotent frozen MCP replay (F-003), never by a lockfile rewrite.
    assert (fixture.home / ".codex/config.toml").is_symlink(), (
        "the Codex profile must be linked for the existing .codex home")
    assert (fixture.home / ".codex/config.toml").resolve() == codex_project.resolve()
    assert _has(lines, "apm", "install", "--frozen", "--only", "mcp", "--target codex"), (
        "F-003: setup's sync must replay the frozen Codex MCP even when the "
        "project output already exists")
    assert not _has(lines, "apm", "install", "--force"), (
        "the legacy --force install entry must never reappear")
    # The standard-name launcher is in place.
    assert (fixture.home / ".local/bin/opencode").exists()
    # The repo sandbox/ and the frozen lockfile are byte-identical.
    assert sandbox_probe.read_bytes() == sandbox_before, (
        "setup must not touch sandbox/")
    # Idempotency at the integrated level: nothing is reinstalled, the
    # managed config content is stable, state survives.
    state_path = (fixture.home / ".config/opencode-v2/opencode"
                  / "apm-host-sync-state.json")
    config_bytes = managed_config.read_bytes()
    second = fixture.make("setup")
    assert second.returncode == 0, second.stdout + second.stderr
    assert (fixture.repo / "apm.lock.yaml").read_bytes() == lock_before
    final = fixture.trace_lines()
    markers = [i for i, line in enumerate(final)
               if _matches_any(line, "uv", "sync", "--locked")]
    assert len(markers) >= 2, "both setups must bootstrap"
    tail = final[markers[-1]:]
    assert not _has(tail, "uv", "tool", "install"), (
        "the second setup at the same pinned version must not reinstall APM")
    assert not _has(tail, "npm", "install")
    assert not _has(tail, "apm", "--no-frozen")
    assert auth_sentinel.read_text() == "E2E-SENTINEL"
    assert state_path.is_file()
    assert managed_config.read_bytes() == config_bytes, (
        "the second sync must not change the already-deployed config")
    assert (fixture.repo / "apm.lock.yaml").read_bytes() == lock_before, (
        "the frozen sync must leave apm.lock.yaml unchanged")


# -- fixture helpers for the SSOT pin-linkage tests (V3-R2-F001) ------------
def _set_fixture_opencode_pin(fixture: Fixture, pin: str) -> None:
    """Change the fixture SSOT pin without touching any managed file."""
    manifest = fixture.repo / "apm.yml"
    text = manifest.read_text(encoding="utf-8")
    old = f'  opencode: "{OPENCODE_PIN}"'
    assert text.count(old) == 1, (
        "the fixture apm.yml must carry exactly one pinned opencode line")
    manifest.write_text(
        text.replace(old, f'  opencode: "{pin}"', 1), encoding="utf-8")


def _fixture_installer_run(fixture: Fixture, *args: str,
                           env_extra: dict[str, str] | None = None,
                           ) -> subprocess.CompletedProcess:
    """Run the installer copy inside the fixture repo.

    The installer resolves the SSOT pin relative to its own location, so the
    alternate-pin tests must execute the fixture's install.sh (whose repo
    root is the fixture), not the real repo script.
    """
    env = dict(fixture.env)
    env.update(env_extra or {})
    installer = fixture.repo / "host/opencode2/install.sh"
    return subprocess.run(
        ["bash", str(installer), *args], env=env, capture_output=True,
        text=True, cwd=fixture.repo, timeout=120, check=False,
    )


def _home_snapshot(fixture: Fixture) -> dict[str, bytes]:
    """Byte content of every regular file under the fixture HOME."""
    snapshot: dict[str, bytes] = {}
    for relative in sorted(fixture.home_files()):
        path = fixture.home / relative
        if path.is_file() and not path.is_symlink():
            snapshot[relative] = path.read_bytes()
    return snapshot


def _rendered_repo_bytes(name: str, pin: str,
                         old: str = OPENCODE_PIN) -> bytes:
    """The deployed artifact bytes install.sh must render from the repo copy."""
    data = (REPO_ROOT / "host/opencode2" / name).read_bytes()
    if name == "opencode2":
        old_line = f"version='{old}'".encode()
        new_line = f"version='{pin}'".encode()
    else:
        old_line = f'VERSION = "{old}"'.encode()
        new_line = f'VERSION = "{pin}"'.encode()
    assert data.count(old_line) == 1, (
        f"{name} must carry exactly one pinned version line")
    return data.replace(old_line, new_line, 1)


# -- 19. SSOT pin linkage: every consumer follows apm.yml x-versions (F001) --
def test_installer_follows_ssot_pin_end_to_end(tmp_path: Path) -> None:
    """Changing x-versions.opencode alone must move package/prefix/launcher/
    path-safety/version-check; no hardcoded value is edited."""
    alt = "2.5.2"
    fixture = Fixture.create(tmp_path)
    _set_fixture_opencode_pin(fixture, alt)
    fixture.write_fake_cli(FAKE_CLI.replace(f"opencode v{OPENCODE_PIN}",
                                            f"opencode v{alt}"))
    repo_files = {
        path.name: path.read_bytes()
        for path in sorted((fixture.repo / "host/opencode2").iterdir())
        if path.is_file()
    }

    result = fixture.make("install-opencode")
    assert result.returncode == 0, result.stdout + result.stderr

    assert _has(fixture.trace_lines(), "npm", f"@opencode/cli@{alt}", "install"), (
        "the installer must request the SSOT pin from npm, not the edited value")
    assert not (fixture.home
                / f".local/opt/opencode-v2-{OPENCODE_PIN}").exists(), (
        "no prefix for the old hardcoded pin may appear")
    prefix_cli = (fixture.home / f".local/opt/opencode-v2-{alt}"
                  / "node_modules/.bin/opencode")
    assert prefix_cli.is_file(), "the SSOT-pinned prefix must be installed"
    launcher = (fixture.home / ".local/bin/opencode")
    compat = (fixture.home / ".local/bin/opencode2")
    helper = (fixture.home / ".local/bin/path_safety.py")
    compat_helper = (fixture.home / ".local/bin/opencode2-path-safety.py")
    expected_launcher = _rendered_repo_bytes("opencode2", alt)
    expected_helper = _rendered_repo_bytes("path_safety.py", alt)
    for deployed in (launcher, compat):
        assert deployed.read_bytes() == expected_launcher, (
            "the deployed launchers must be rendered at the SSOT pin")
    for deployed in (helper, compat_helper):
        assert deployed.read_bytes() == expected_helper, (
            "the deployed path helpers must be rendered at the SSOT pin")
    # The deployed launcher serves the SSOT-pinned prefix (launcher startup
    # needs neither the repo, the venv, nor the network).
    run = subprocess.run(["bash", str(launcher), "--version"], env=fixture.env,
                         capture_output=True, text=True, cwd=fixture.repo,
                         timeout=60, check=False)
    assert run.returncode == 0, run.stderr
    # The propagation path: make must hand the SSOT pin to the installer.
    dry = fixture.make("-n", "install-opencode-impl")
    assert dry.returncode == 0, dry.stdout + dry.stderr
    assert f'OPENCODE_V2_VERSION="{alt}"' in dry.stdout, (
        "make must propagate the SSOT-resolved pin to install.sh")
    # Nothing in the fixture repo's managed sources was edited.
    for name, before in repo_files.items():
        assert (fixture.repo / "host/opencode2" / name).read_bytes() == before, (
            f"host/opencode2/{name} must not require a hardcode edit")


def test_installer_rejects_invalid_ssot_pin(tmp_path: Path) -> None:
    """An unpinned SSOT value must fail closed before any write."""
    fixture = Fixture.create(tmp_path)
    fixture.write_fake_cli()
    _set_fixture_opencode_pin(fixture, "2.5")

    result = _fixture_installer_run(fixture, "--install")
    assert result.returncode == 73, result.stdout + result.stderr
    assert "SSOT" in result.stderr
    assert fixture.home_files() == set(), (
        "an invalid pin must stop before creating anything")
    assert not _has(fixture.trace_lines(), "npm", "install"), (
        "an invalid pin must never reach npm")

    check = _fixture_installer_run(fixture, "--check")
    assert check.returncode == 73, check.stdout + check.stderr
    assert fixture.home_files() == set()


def test_installer_check_reports_pin_mismatch(tmp_path: Path) -> None:
    """--check stays read-only and reports deploy/prefix pins that disagree
    with the SSOT instead of silently passing."""
    fixture = Fixture.create(tmp_path)
    fixture.write_fake_cli()
    install = _fixture_installer_run(fixture, "--install")
    assert install.returncode == 0, install.stdout + install.stderr
    before = _home_snapshot(fixture)

    _set_fixture_opencode_pin(fixture, "2.5.2")
    result = _fixture_installer_run(
        fixture, "--check", env_extra={"OPENCODE_V2_VERSION": "2.5.2"})
    assert result.returncode == 1, result.stdout + result.stderr
    assert OPENCODE_PIN in result.stdout + result.stderr, (
        "the check must report the deployed pin")
    assert "2.5.2" in result.stdout + result.stderr, (
        "the check must report the SSOT pin")
    after = _home_snapshot(fixture)
    assert after == before, "the check must stay read-only"

    # The make check entry follows the SSOT the same way (make surfaces the
    # installer's own failure code as a nonzero exit).
    via_make = fixture.make("opencode-install-check")
    assert via_make.returncode != 0, via_make.stdout + via_make.stderr
    assert OPENCODE_PIN in via_make.stdout + via_make.stderr
    assert _home_snapshot(fixture) == before, (
        "the make check entry must stay read-only")


def test_installer_migrates_previous_pin_deployments(tmp_path: Path) -> None:
    """Deployed artifacts of the previous managed pin migrate to the new SSOT
    pin; the old private prefix is preserved untouched."""
    alt = "2.5.2"
    fixture = Fixture.create(tmp_path)
    _set_fixture_opencode_pin(fixture, alt)
    fixture.write_fake_cli(FAKE_CLI.replace(f"opencode v{OPENCODE_PIN}",
                                            f"opencode v{alt}"))
    # Seed the machine state of the previous managed generation (2.5.1).
    launcher = fixture.home / ".local/bin/opencode"
    launcher.parent.mkdir(parents=True, exist_ok=True)
    launcher.write_bytes(_rendered_repo_bytes("opencode2", OPENCODE_PIN))
    launcher.chmod(0o755)
    compat = fixture.home / ".local/bin/opencode2"
    compat.write_bytes(_rendered_repo_bytes("opencode2", OPENCODE_PIN))
    compat.chmod(0o755)
    helper = fixture.home / ".local/bin/path_safety.py"
    helper.write_bytes(_rendered_repo_bytes("path_safety.py", OPENCODE_PIN))
    helper.chmod(0o644)
    compat_helper = fixture.home / ".local/bin/opencode2-path-safety.py"
    compat_helper.write_bytes(_rendered_repo_bytes("path_safety.py", OPENCODE_PIN))
    compat_helper.chmod(0o644)
    old_fake = (fixture.home / ".local/opt/opencode-v2-2.5.1"
                / "node_modules/.bin/opencode")
    old_fake.parent.mkdir(parents=True, exist_ok=True)
    old_fake.write_text(FAKE_CLI, encoding="utf-8")
    old_fake.chmod(0o755)
    old_prefix = old_fake.parents[2]

    result = _fixture_installer_run(
        fixture, "--install", env_extra={"OPENCODE_V2_VERSION": alt})
    assert result.returncode == 0, result.stdout + result.stderr

    new_cli = (fixture.home / f".local/opt/opencode-v2-{alt}"
               / "node_modules/.bin/opencode")
    assert new_cli.is_file(), "the new pinned prefix must be installed"
    assert old_prefix.is_dir(), "the previous private prefix must be preserved"
    assert old_fake.read_text(encoding="utf-8") == FAKE_CLI, (
        "the previous prefix content must stay untouched")
    expected_launcher = _rendered_repo_bytes("opencode2", alt)
    expected_helper = _rendered_repo_bytes("path_safety.py", alt)
    for deployed in (launcher, compat):
        assert deployed.read_bytes() == expected_launcher, (
            "the previous-pin launchers must migrate to the SSOT pin")
    for deployed in (helper, compat_helper):
        assert deployed.read_bytes() == expected_helper, (
            "the previous-pin path helpers must migrate to the SSOT pin")
    assert launcher.stat().st_mode & 0o777 == 0o755
    assert helper.stat().st_mode & 0o777 == 0o644
    run = subprocess.run(["bash", str(launcher), "--version"], env=fixture.env,
                         capture_output=True, text=True, cwd=fixture.repo,
                         timeout=60, check=False)
    assert run.returncode == 0, run.stderr


def test_installer_rejects_env_pin_disagreement(tmp_path: Path) -> None:
    """OPENCODE_V2_VERSION is a consistency witness, never an authority."""
    fixture = Fixture.create(tmp_path)
    fixture.write_fake_cli()
    result = _fixture_installer_run(
        fixture, "--install", env_extra={"OPENCODE_V2_VERSION": "9.9.9"})
    assert result.returncode == 73, result.stdout + result.stderr
    assert "OPENCODE_V2_VERSION" in result.stderr
    assert fixture.home_files() == set(), (
        "a witness disagreement must stop before any write")
    assert not _has(fixture.trace_lines(), "npm", "install")


if __name__ == "__main__":
    sys.exit(pytest.main([__file__]))
