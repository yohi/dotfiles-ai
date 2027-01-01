"""V3 SSOT contract tests (Task 2): strict manifest loader, pinned versions,
the PyYAML-free bootstrap reader, and the frozen CI replay posture.

Offline only (tests/AGENTS.md): no network access and no real APM CLI runs
here. The prior isolated APM 0.39.1 stage evidence (apm install --frozen / audit
--ci / lockfile v4) is recorded in .superpowers/sdd logs as separate proof.
"""
from __future__ import annotations

import copy
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path
from typing import cast
from urllib.parse import urlparse

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "_scripts" / "generate-config.py"
MANIFEST = REPO_ROOT / "apm.yml"
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"

# The manifest remains the version source for normal-path expectations.
EXPECTED_VERSIONS = yaml.safe_load(MANIFEST.read_text(encoding="utf-8"))["x-versions"]

# Flags that bypass APM's frozen replay, security scan, or approval gates
# (install.md: --force deploys despite critical findings; --trust-* and
# --accept-ref-change accept unreviewed trust).
_FORBIDDEN_FLAGS = (
    "--no-frozen", "--force", "--refresh", "--update", "--trust-transitive-mcp",
    "--trust-bin", "--accept-ref-change", "--no-policy", "--no-audit",
    "--allow-insecure",
)


def _module():
    spec = importlib.util.spec_from_file_location("_generate_config_v3", SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _minimal_manifest(versions_block: str | None = None, extra: str = "") -> str:
    versions = versions_block if versions_block is not None else (
        "x-versions:\n"
        f'  apm: "{EXPECTED_VERSIONS["apm"]}"\n'
        f'  opencode: "{EXPECTED_VERSIONS["opencode"]}"\n'
        f'  uv: "{EXPECTED_VERSIONS["uv"]}"\n'
    )
    return (
        "name: fixture\n"
        "version: 1.0.0\n"
        f"{versions}"
        "targets:\n"
        "  - opencode\n"
        f"{extra}"
    )


# ---------------------------------------------------------------------------
# Strict manifest loading
# ---------------------------------------------------------------------------

def test_manifest_rejects_duplicate_anchor_and_bad_version(tmp_path: Path) -> None:
    mod = _module()

    good = tmp_path / "good" / "apm.yml"
    good.parent.mkdir()
    good.write_text(_minimal_manifest(), encoding="utf-8")
    parsed = mod.load_manifest(good)
    assert parsed["name"] == "fixture"

    invalid_text = {
        "duplicate top-level key": (
            "name: fixture\n"
            "name: fixture-again\n"
            "version: 1.0.0\n"
            "x-versions:\n"
            f'  apm: "{EXPECTED_VERSIONS["apm"]}"\n'
            f'  opencode: "{EXPECTED_VERSIONS["opencode"]}"\n'
            f'  uv: "{EXPECTED_VERSIONS["uv"]}"\n'
        ),
        "yaml anchor and alias": (
            "name: fixture\n"
            "version: 1.0.0\n"
            "x-versions: &versions\n"
            f'  apm: "{EXPECTED_VERSIONS["apm"]}"\n'
            f'  opencode: "{EXPECTED_VERSIONS["opencode"]}"\n'
            f'  uv: "{EXPECTED_VERSIONS["uv"]}"\n'
            "targets: *versions\n"
        ),
        "unknown custom key": _minimal_manifest(extra="mystery_field: true\n"),
        "known legacy unprefixed key": _minimal_manifest(
            extra="default_agent: sisyphus\n"),
        "invalid version value": _minimal_manifest(versions_block=(
            "x-versions:\n"
            "  apm: latest\n"
            '  opencode: "2.5.1"\n'
            '  uv: "0.11.19"\n'
        )),
        "non-mapping x-versions": _minimal_manifest(versions_block="x-versions: 4\n"),
        "missing version keys": _minimal_manifest(versions_block=(
            "x-versions:\n"
            f'  apm: "{EXPECTED_VERSIONS["apm"]}"\n'
        )),
        "not a mapping": "just a scalar\n",
    }
    # Contract split (design §4.3): load_manifest enforces the document
    # structure (duplicates, aliases, unknown keys, mapping shape, size);
    # read_versions enforces the x-versions shape. Both fail closed.
    _LOAD_VIOLATIONS = {
        "duplicate top-level key", "yaml anchor and alias",
        "unknown custom key", "known legacy unprefixed key", "not a mapping",
    }
    _VERSION_VIOLATIONS = {
        "invalid version value", "non-mapping x-versions", "missing version keys",
    }
    for label, text in invalid_text.items():
        path = tmp_path / "invalid" / (label.replace(" ", "-") + ".yml")
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")
        if label in _LOAD_VIOLATIONS:
            with pytest.raises(mod.ManifestContractError):
                mod.load_manifest(path)
        else:
            mod.load_manifest(path)  # structurally valid
        if label in _VERSION_VIOLATIONS:
            with pytest.raises(mod.ManifestContractError):
                mod.read_versions(yaml.safe_load(text))
        elif label not in _LOAD_VIOLATIONS:
            mod.read_versions(mod.load_manifest(path))  # loads fully

    # read_versions must be strict on its own input shape too (defence in
    # depth when the manifest came from another reader).
    anchored = {
        "x-versions": EXPECTED_VERSIONS.copy(),
        "name": "fixture",
    }
    assert mod.read_versions(anchored) == EXPECTED_VERSIONS

    # Regular-file discipline: symlinks and oversized files are refused.
    link = tmp_path / "link.yml"
    os.symlink(good, link)
    with pytest.raises(mod.ManifestContractError):
        mod.load_manifest(link)
    big = tmp_path / "big.yml"
    big.write_text("a: " + "x" * (mod.MAX_MANIFEST_BYTES) + "\n", encoding="utf-8")
    with pytest.raises(mod.ManifestContractError):
        mod.load_manifest(big)

    fixtures = {"good/apm.yml", "link.yml", "big.yml"} | {
        f"invalid/{label.replace(chr(32), '-')}.yml" for label in invalid_text
    }
    actual = {str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*") if p.is_file()}
    assert actual == fixtures, "load_manifest/read_versions must not write files"


def test_manifest_rejects_duplicate_nested_mapping_keys(tmp_path: Path) -> None:
    mod = _module()
    manifest = tmp_path / "nested-duplicate.yml"
    manifest.write_text(
        _minimal_manifest(extra=(
            "x-opencode:\n"
            "  host:\n"
            '    default_model: "first/model"\n'
            '    default_model: "second/model"\n'
        )),
        encoding="utf-8",
    )

    with pytest.raises(mod.ManifestContractError, match="declares.*twice"):
        mod.load_manifest(manifest)


def test_bootstrap_rejects_single_quoted_duplicate_x_versions_header(
        tmp_path: Path,
) -> None:
    mod = _module()
    manifest = tmp_path / "single-quoted-duplicate.yml"
    manifest.write_text(
        _minimal_manifest()
        + "'x-versions':\n"
        f'  apm: "{EXPECTED_VERSIONS["apm"]}"\n'
        f'  opencode: "{EXPECTED_VERSIONS["opencode"]}"\n'
        f'  uv: "{EXPECTED_VERSIONS["uv"]}"\n',
        encoding="utf-8",
    )

    with pytest.raises(mod.ManifestContractError, match="exactly one x-versions"):
        mod._bootstrap_versions(manifest)


def test_bootstrap_comment_and_blank_lines_keep_the_fixed_block_contract(
        tmp_path: Path,
) -> None:
    mod = _module()
    manifest = tmp_path / "apm.yml"
    manifest.write_text(
        "x-versions:\n"
        f'  apm: "{EXPECTED_VERSIONS["apm"]}"\n'
        "   \t\n"
        "# full-line comment\n"
        f'  opencode: "{EXPECTED_VERSIONS["opencode"]}"\n'
        f'  uv: "{EXPECTED_VERSIONS["uv"]}"\n'
        "name: fixture\n",
        encoding="utf-8",
    )

    assert mod._bootstrap_versions(manifest) == EXPECTED_VERSIONS

    for invalid_block in (
        "x-versions:\n"
        f'  apm: "{EXPECTED_VERSIONS["apm"]}"\n'
        f'  opencode: "{EXPECTED_VERSIONS["opencode"]}"\n'
        '  uv: "latest"\n',
        "x-versions:\n"
        f'  apm: "{EXPECTED_VERSIONS["apm"]}"\n'
        "    unexpected: value\n"
        f'  opencode: "{EXPECTED_VERSIONS["opencode"]}"\n'
        f'  uv: "{EXPECTED_VERSIONS["uv"]}"\n',
    ):
        manifest.write_text(invalid_block, encoding="utf-8")
        with pytest.raises(mod.ManifestContractError):
            mod._bootstrap_versions(manifest)


# ---------------------------------------------------------------------------
# Pinned versions contract
# ---------------------------------------------------------------------------

def test_versions_contract() -> None:
    mod = _module()
    manifest = mod.load_manifest(MANIFEST)
    assert "name" in manifest, "apm.yml must stay a valid manifest"
    assert mod.read_versions(manifest) == EXPECTED_VERSIONS

    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--versions"],
        capture_output=True, text=True, cwd=REPO_ROOT,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    assert proc.stderr == "", "successful --versions must stay quiet on stderr"
    assert json.loads(proc.stdout) == EXPECTED_VERSIONS


def test_apm_manifest_does_not_carry_ignored_legacy_lists() -> None:
    manifest = _module().load_manifest(MANIFEST)

    assert "skills" not in manifest
    assert "exports" not in manifest


# ---------------------------------------------------------------------------
# PyYAML-free bootstrap reader
# ---------------------------------------------------------------------------

def _no_yaml_env(tmp_path: Path) -> dict[str, str]:
    blocker = tmp_path / "site-blocker"
    blocker.mkdir(exist_ok=True)
    (blocker / "sitecustomize.py").write_text(
        "import sys\nsys.modules['yaml'] = None\n",
        encoding="utf-8",
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(blocker)
    return env


def test_bootstrap_uv_no_pyyaml(tmp_path: Path) -> None:
    env = _no_yaml_env(tmp_path)

    def run(*args: str, manifest: Path = MANIFEST) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--bootstrap-version", "uv",
             "--manifest", str(manifest)],
            capture_output=True, text=True, env=env,
        )

    ok = run()
    assert ok.returncode == 0, ok.stderr or ok.stdout
    # If generate-config.py lazily imported the blocked PyYAML module, the
    # interpreter would abort before printing; the bare scalar is the proof.
    assert ok.stdout == f'{EXPECTED_VERSIONS["uv"]}\n'

    invalid = {
        "missing": _minimal_manifest(versions_block=""),
        "duplicate": _minimal_manifest() + _minimal_manifest().split("name: fixture\n", 1)[1],
        "anchored": "x-versions: &versions\n"
                    f'  apm: "{EXPECTED_VERSIONS["apm"]}"\n'
                    f'  opencode: "{EXPECTED_VERSIONS["opencode"]}"\n'
                    f'  uv: "{EXPECTED_VERSIONS["uv"]}"\n',
        "flow-style": (
            f'x-versions: {{apm: "{EXPECTED_VERSIONS["apm"]}", '
            f'opencode: "{EXPECTED_VERSIONS["opencode"]}", '
            f'uv: "{EXPECTED_VERSIONS["uv"]}"}}\n'
        ),
        "bad-value": _minimal_manifest(versions_block=(
            "x-versions:\n"
            "  apm: latest\n"
            f'  opencode: "{EXPECTED_VERSIONS["opencode"]}"\n'
            f'  uv: "{EXPECTED_VERSIONS["uv"]}"\n'
        )),
        "wrong-indent": "x-versions:\n"
                        f'apm: "{EXPECTED_VERSIONS["apm"]}"\n'
                        f'  opencode: "{EXPECTED_VERSIONS["opencode"]}"\n'
                        f'  uv: "{EXPECTED_VERSIONS["uv"]}"\n',
    }
    for label, text in invalid.items():
        path = tmp_path / "boot" / (label + ".yml")
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")
        proc = run(manifest=path)
        assert proc.returncode != 0, f"{label}: bootstrap must fail closed"
        assert proc.stdout == "", f"{label}: failed bootstrap must print nothing"


def test_bootstrap_accepts_every_pinned_key_no_pyyaml(tmp_path: Path) -> None:
    """Every pinned version key must be resolvable without PyYAML so the
    offline install entry (install.sh) can use the same SSOT reader."""
    env = _no_yaml_env(tmp_path)

    for key in ("apm", "opencode", "uv"):
        proc = subprocess.run(
            [sys.executable, str(SCRIPT), "--bootstrap-version", key,
             "--manifest", str(MANIFEST)],
            capture_output=True, text=True, env=env,
        )
        assert proc.returncode == 0, proc.stderr or proc.stdout
        assert proc.stderr == "", "successful bootstrap must stay quiet"
        assert proc.stdout == f'{EXPECTED_VERSIONS[key]}\n'

    unsupported = subprocess.run(
        [sys.executable, str(SCRIPT), "--bootstrap-version", "nope",
         "--manifest", str(MANIFEST)],
        capture_output=True, text=True, env=env,
    )
    assert unsupported.returncode != 0, (
        "an unknown bootstrap key must fail closed")
    assert unsupported.stdout == ""


def test_bootstrap_rejects_quoted_duplicate_x_versions_key(tmp_path: Path) -> None:
    manifest = tmp_path / "apm.yml"
    manifest.write_text(
        _minimal_manifest()
        + '"x-versions":\n'
        + '  apm: "9.9.9"\n'
        + '  opencode: "9.9.9"\n'
        + '  uv: "9.9.9"\n',
        encoding="utf-8",
    )
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--bootstrap-version", "apm",
         "--manifest", str(manifest)],
        capture_output=True, text=True, check=False,
    )
    assert proc.returncode != 0
    assert proc.stdout == ""


def test_owner_opencode_jsonc_does_not_override_managed_ssot(
) -> None:
    text = (REPO_ROOT / "opencode/opencode.jsonc").read_text(encoding="utf-8")
    for key in ("enabled_providers", "disabled_providers", "provider", "mcp",
                "plugins", "plugin"):
        assert not re.search(rf'(?m)^  "{key}"\s*:', text), (
            f"{key} is managed by apm.yml and must not be redefined in JSONC")
    assert '"opencode-vibeguard@latest"' not in text


def test_project_manifest_uses_only_apm_standard_or_extension_keys() -> None:
    mod = _module()
    manifest = mod.load_manifest(MANIFEST)

    assert all(
        key in mod.APM_STANDARD_KEYS or mod._EXTENSION_KEY_RE.fullmatch(key)
        for key in manifest
    )
    assert not {
        "default_agent", "agent", "plugin", "provider", "opencode_v2",
        "enabled_providers", "experimental", "exports", "skills",
    } & set(manifest)


# ---------------------------------------------------------------------------
# Frozen CI replay posture
# ---------------------------------------------------------------------------

def _ci_text() -> str:
    return CI_WORKFLOW.read_text(encoding="utf-8")


def _ci_run_commands() -> list[str]:
    cfg = yaml.safe_load(_ci_text())
    commands: list[str] = []
    for job in (cfg or {}).get("jobs", {}).values():
        for step in job.get("steps", []) or []:
            if isinstance(step, dict) and isinstance(step.get("run"), str):
                commands.append(step["run"])
    return commands


_REDIRECTION_OPERATORS = {
    ">", ">>", "<", "<<", "<<<", "<>", ">|", ">&", "<&", "&>", "&>>",
}


def _without_redirections(tokens: list[str]) -> list[str]:
    """Remove redirection operators, file descriptors, and their operands."""
    arguments: list[str] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if (token.isdecimal() and index + 1 < len(tokens)
                and tokens[index + 1] in _REDIRECTION_OPERATORS):
            index += 1
            continue
        if token in _REDIRECTION_OPERATORS:
            index += 2
            continue
        arguments.append(token)
        index += 1
    return arguments


def _shell_invocations(command: str) -> list[list[str]]:
    """Tokenize individual shell commands, excluding comments and continuations."""
    invocations: list[list[str]] = []
    pending = ""
    for line in command.splitlines():
        stripped = line.rstrip()
        continued = stripped.endswith("\\")
        pending += (stripped[:-1] if continued else line) + (" " if continued else "")
        if continued:
            continue
        lexer = shlex.shlex(
            pending, posix=True, punctuation_chars=";&|<>")
        lexer.whitespace_split = True
        lexer.commenters = "#"
        current: list[str] = []
        for token in lexer:
            if token and set(token) <= set(";&|"):
                if current:
                    invocations.append(_without_redirections(current))
                    current = []
            else:
                current.append(token)
        if current:
            invocations.append(_without_redirections(current))
        pending = ""
    if pending:
        lexer = shlex.shlex(pending, posix=True, punctuation_chars=";&|<>")
        lexer.whitespace_split = True
        lexer.commenters = "#"
        current = []
        for token in lexer:
            if token and set(token) <= set(";&|"):
                if current:
                    invocations.append(_without_redirections(current))
                    current = []
            else:
                current.append(token)
        if current:
            invocations.append(_without_redirections(current))
    return invocations


def _command_tokens(invocation: list[str]) -> list[str]:
    """Remove shell syntax and simple prefixes before the executable."""
    tokens = list(invocation)
    while tokens:
        first = tokens[0]
        if first in ("if", "then", "elif", "!", "exec", "command", "time"):
            tokens.pop(0)
        elif re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", first):
            tokens.pop(0)
        elif first in ("env", "sudo", "nohup"):
            tokens.pop(0)
        else:
            break
    return tokens


def _matching_commands(
        invocations: list[list[str]], program: str, subcommand: str,
) -> list[list[str]]:
    expected = [program, subcommand]
    return [
        tokens for invocation in invocations
        if (tokens := _command_tokens(invocation))[:2] == expected
    ]


def test_shell_invocations_ignore_comments_and_separate_adjacent_commands() -> None:
    invocations = _shell_invocations(
        "apm install # --frozen\n"
        "--frozen; uv sync --locked\n"
        "echo done"
    )

    assert invocations == [
        ["apm", "install"],
        ["--frozen"],
        ["uv", "sync", "--locked"],
        ["echo", "done"],
    ]
    apm_installs = [
        invocation for invocation in invocations
        if invocation[:2] == ["apm", "install"]
    ]
    assert apm_installs and all("--frozen" not in call for call in apm_installs)


def test_echo_text_cannot_masquerade_as_apm_or_uv_invocation() -> None:
    invocations = _shell_invocations(
        "echo apm install --frozen; echo uv sync --locked")

    assert not _matching_commands(invocations, "apm", "install")
    assert not _matching_commands(invocations, "uv", "sync")
    conditional = _shell_invocations(
        "if APM_MODE=stable apm install --frozen; then echo ok; fi")
    assert _matching_commands(conditional, "apm", "install") == [
        ["apm", "install", "--frozen"],
    ]


def test_shell_invocations_do_not_treat_redirection_targets_as_flags() -> None:
    invocations = _shell_invocations(
        "apm install > --frozen\n"
        "uv sync > --locked")

    assert _matching_commands(invocations, "apm", "install") == [
        ["apm", "install"],
    ]
    assert _matching_commands(invocations, "uv", "sync") == [
        ["uv", "sync"],
    ]


def test_runtime_skill_refresh_rolls_back_earlier_skills_on_later_failure(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sync_apm = _sync_apm()
    repo = tmp_path / "repo"
    stage = tmp_path / "stage"
    runtime = repo / ".agents/skills"
    for name in ("alpha", "beta"):
        staged_skill = stage / ".agents/skills" / name
        staged_skill.mkdir(parents=True)
        (staged_skill / "SKILL.md").write_text(
            f"new:{name}\n", encoding="utf-8")
        installed_skill = runtime / name
        installed_skill.mkdir(parents=True)
        (installed_skill / "SKILL.md").write_text(
            f"old:{name}\n", encoding="utf-8")
    monkeypatch.setattr(sync_apm, "REPO", repo)
    real_replace = os.replace
    calls = 0

    def fail_second_install(source: str | os.PathLike, dest: str | os.PathLike) -> None:
        nonlocal calls
        calls += 1
        if calls == 4:
            raise OSError("simulated later skill promotion failure")
        real_replace(source, dest)

    monkeypatch.setattr(sync_apm.os, "replace", fail_second_install)
    with pytest.raises(RuntimeError, match="atomically refresh"):
        sync_apm.refresh_runtime_skills(stage)

    assert (runtime / "alpha/SKILL.md").read_text(encoding="utf-8") == "old:alpha\n"
    assert (runtime / "beta/SKILL.md").read_text(encoding="utf-8") == "old:beta\n"


def test_runtime_skill_refresh_removes_stale_owned_skills_only(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sync_apm = _sync_apm()
    repo = tmp_path / "repo"
    stage = tmp_path / "stage"
    runtime = repo / ".agents/skills"
    old_managed = runtime / "old-apm-skill"
    old_managed.mkdir(parents=True)
    (old_managed / "SKILL.md").write_text("old managed\n", encoding="utf-8")
    custom = runtime / "owner-custom"
    custom.mkdir()
    (custom / "notes.md").write_text("keep custom\n", encoding="utf-8")
    (repo / ".agents/.apm-runtime-skills.json").write_text(
        '{"skills":["old-apm-skill"]}\n', encoding="utf-8")
    new_managed = stage / ".agents/skills/new-apm-skill"
    new_managed.mkdir(parents=True)
    (new_managed / "SKILL.md").write_text("new managed\n", encoding="utf-8")
    monkeypatch.setattr(sync_apm, "REPO", repo)

    sync_apm.refresh_runtime_skills(stage)

    assert not old_managed.exists()
    assert (runtime / "new-apm-skill/SKILL.md").read_text(
        encoding="utf-8") == "new managed\n"
    assert (custom / "notes.md").read_text(encoding="utf-8") == "keep custom\n"
    assert json.loads(
        (repo / ".agents/.apm-runtime-skills.json").read_text(
            encoding="utf-8")
    ) == {"skills": ["new-apm-skill"]}


def test_apply_validates_host_stage_before_refreshing_shared_skills(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sync_apm = _sync_apm()
    repo = tmp_path / "repo"
    home = tmp_path / "home"
    home.mkdir()
    runtime = repo / ".agents/skills"
    installed = runtime / "test-skill"
    installed.mkdir(parents=True)
    (installed / "SKILL.md").write_text("installed-old\n", encoding="utf-8")
    stage_skills = {
        "root": ".agents/skills/test-skill",
        "file": ".agents/skills/test-skill/SKILL.md",
    }
    monkeypatch.setattr(sync_apm, "REPO", repo)
    monkeypatch.setattr(
        sync_apm, "preflight",
        lambda *_args, **_kwargs: ({}, {}, {}, [], {}, "manifest", []))
    monkeypatch.setattr(sync_apm, "stage_apm_source", lambda *_args: None)

    def run_fake_apm(
            command: list[str], *, cwd: Path, env: dict[str, str], check: bool,
    ) -> subprocess.CompletedProcess[bytes]:
        stage = Path(cwd)
        (stage / stage_skills["file"]).parent.mkdir(parents=True, exist_ok=True)
        (stage / stage_skills["file"]).write_text(
            "staged-new\n", encoding="utf-8")
        (stage / "opencode.json").write_text(
            '{"mcp":{"servers":[]}}\n', encoding="utf-8")
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(sync_apm.subprocess, "run", run_fake_apm)

    def reject_invalid_host_stage(stage, _home, _version, runtime_profile):
        assert runtime_profile is None
        assert json.loads((stage / "opencode.json").read_text(
            encoding="utf-8"))["mcp"]["servers"] == []
        raise RuntimeError("invalid Host stage")

    monkeypatch.setattr(sync_apm, "_run_managed_writer", reject_invalid_host_stage)
    with pytest.raises(RuntimeError, match="invalid Host stage"):
        sync_apm.apply("fake-apm", home, EXPECTED_VERSIONS["apm"])

    assert (installed / "SKILL.md").read_text(
        encoding="utf-8") == "installed-old\n"


def test_frozen_stage_never_falls_back() -> None:
    invocations = [
        invocation
        for command in _ci_run_commands()
        for invocation in _shell_invocations(command)
    ]
    installs = _matching_commands(invocations, "apm", "install")
    assert installs, "CI must replay the APM stage install"
    for invocation in installs:
        assert "--frozen" in invocation, (
            f"apm install must be frozen: {invocation}")

    tokens = [token for invocation in invocations for token in invocation]
    joined = " ".join(tokens)
    for flag in _FORBIDDEN_FLAGS:
        assert flag not in tokens, (
            f"{flag} bypasses the frozen stage contract; the workflow must "
            "never fall back to a non-frozen or forced run"
        )
    # A literal version would drift from the SSOT; only the generated pin is
    # allowed to install APM.
    assert not re.search(r"apm-cli==[0-9]", joined), "APM version must come from apm.yml"
    assert "generate-config.py" in joined, "CI must read pinned versions from the SSOT"
    syncs = _matching_commands(invocations, "uv", "sync")
    assert syncs, "CI must install Python dependencies with uv sync"
    for invocation in syncs:
        assert "--locked" in invocation, (
            f"uv sync must be locked: {invocation}")
        assert "--no-build" in invocation, (
            f"uv sync must not build source distributions: {invocation}")
    assert re.search(
        r"(?m)^        APM_VERSION=\$\(python3 _scripts/generate-config.py "
        r"--bootstrap-version apm\)$",
        _ci_text(),
    ), "CI must resolve APM directly with the stdlib bootstrap reader"
    assert "uv run python _scripts/generate-config.py" not in _ci_text(), (
        "resolving the APM pin must not depend on an installed project environment")


def test_mcp_connectivity_reads_ssot_with_locked_no_build_project_environment() -> None:
    script = (REPO_ROOT / "_scripts" / "test-mcp-connectivity.sh").read_text(
        encoding="utf-8")
    assert re.search(
        r'(?m)^EXPECTED_SERVERS_RAW=\$\(uv run --locked --no-build python3 -c "',
        script,
    ), "MCP list parsing must use only the locked project dependencies"
    assert "--with" not in script, (
        "the connectivity check must not resolve dynamic dependencies")


def _assert_ci_failure_propagation(text: str) -> None:
    # Approval/security gates must surface as failures, never be swallowed.
    assert "continue-on-error" not in text, "steps may not hide failed approval gates"
    assert "|| true" not in text, "steps may not hide failed approval gates"
    jobs = yaml.safe_load(text)["jobs"]
    # Only the result-only aggregate may run after failure. Require its
    # entire job contract, not merely its name or an allowlisted condition.
    # In particular, no APM command, checkout, extra step or failure
    # suppression can be inserted into this exception.
    assert "validation" in jobs
    assert jobs.get("test") == {
        "name": "Integrity & Regression Checks",
        "runs-on": "ubuntu-latest",
        "needs": "validation",
        "if": "always()",
        "steps": [{
            "name": "Require every validation lane to succeed",
            "env": {"VALIDATION_RESULT": "${{ needs.validation.result }}"},
            "run": 'test "$VALIDATION_RESULT" = success\n',
        }],
    }, "aggregate must report the actual validation result without running APM"
    assert text.count("always()") == 1, "APM steps may not run unconditionally after failure"


def test_apm_approval_not_bypassed() -> None:
    _assert_ci_failure_propagation(_ci_text())

    invocations = [
        invocation
        for command in _ci_run_commands()
        for invocation in _shell_invocations(command)
    ]
    tokens = [token for invocation in invocations for token in invocation]
    for flag in _FORBIDDEN_FLAGS:
        assert flag not in tokens, f"{flag} bypasses APM approval/security gates"


@pytest.mark.parametrize("fault", ["aggregate-command", "extra-step", "validation-condition",
                                   "step-condition", "ignore-failure", "missing-dependency"])
def test_ci_aggregate_cannot_bypass_approval(fault: str) -> None:
    workflow = yaml.safe_load(_ci_text())
    aggregate = workflow["jobs"]["test"]
    validation = workflow["jobs"]["validation"]
    if fault == "aggregate-command":
        aggregate["steps"][0]["run"] = "apm install --frozen"
    elif fault == "extra-step":
        aggregate["steps"].append({"run": "echo additional-step"})
    elif fault == "validation-condition":
        validation["if"] = "always()"
    elif fault == "step-condition":
        validation["steps"][0]["if"] = "always()"
    elif fault == "ignore-failure":
        validation["continue-on-error"] = True
    else:
        del aggregate["needs"]
    modified = yaml.safe_dump(workflow)
    with pytest.raises(AssertionError):
        _assert_ci_failure_propagation(modified)


# ---------------------------------------------------------------------------
# Task 3: V2 native config generation (design §4.1-§4.4)
#
# The single renderer entry (_scripts/generate-config.py) must produce the
# Host and Sandbox OpenCode V2 configuration purely from the aliased-free
# SSOT, merge it into the live private config under the §4.1 ownership
# rules, and validate the result. All tests stay offline: they read the
# repository manifest and use temporary HOME/stage fixtures only.
# ---------------------------------------------------------------------------

SECRET_SENTINEL = "sentinel-secret-token-4b91-do-not-materialize"

_SYNC_APM = REPO_ROOT / "host" / "opencode2" / "sync_apm.py"

# The Host provider set is pinned by design §4.1 (do not add/remove silently).
HOST_PROVIDER_ORDER = (
    "openai", "cloudflare-ai-gateway", "cloudflare-ai-gateway-custom",
    "cloudflare-ai-gateway-octg", "opencode", "ollama-cloud",
    "opencode-go", "amazon-bedrock", "google",
)

# APM staged servers (the mcp.servers mapping of the APM-generated
# stage/opencode.json): native V2 types; omitted disabled means enabled.
_STAGE_EXAMPLE = {"type": "remote", "url": "https://mcp.example.invalid/sse"}
_STAGE_CODEGRAPH = {"type": "local", "command": ["codegraph", "serve", "--mcp"]}
_STAGE_FILESYSTEM = {"type": "local", "command": ["filesystem-mcp-helper"]}
_STAGE_PORTAL = {"type": "remote", "url": "https://portal.example.invalid/mcp"}
STAGED_SERVERS = {
    "example": dict(_STAGE_EXAMPLE),
    "codegraph": {**_STAGE_CODEGRAPH, "disabled": True},
    "filesystem": dict(_STAGE_FILESYSTEM),
    "cf-mcp-portal": {**_STAGE_PORTAL, "codemode": False},
}
# The live private config after a previous APM sync + owner enablement.
LIVE_SERVERS = {
    "example": {**_STAGE_EXAMPLE, "disabled": False},
    "codegraph": {**_STAGE_CODEGRAPH, "disabled": True},
}
_SANDBOX_EXPECTED_POLICIES = [
    {"action": "provider.use", "resource": "*", "effect": "deny"},
    {"action": "provider.use", "resource": "openai", "effect": "allow"},
    {"action": "provider.use", "resource": "cloudflare-ai-gateway-custom",
     "effect": "allow"},
    {"action": "integration.connect", "resource": "*", "effect": "deny"},
    {"action": "plugin.use", "resource": "*", "effect": "deny"},
    {"action": "mcp.use", "resource": "*", "effect": "deny"},
]


def _canonical(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _sync_apm():
    sys.path.insert(0, str(_SYNC_APM.parent))
    spec = importlib.util.spec_from_file_location("_contract_sync_apm", _SYNC_APM)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _rendered(mod, target: str) -> dict:
    return cast("dict", mod.render_opencode_config(mod.load_manifest(MANIFEST), target))


def _host_plugins(mod, sync_apm_mod) -> list:
    return cast("list", sync_apm_mod.project_host_plugins(mod.load_manifest(MANIFEST)))


def _package_pin(manifest: dict, package_name: str) -> str:
    definition = manifest["x-opencode"]["plugins"].get(package_name)
    assert isinstance(definition, dict) and isinstance(
        definition.get("version"), str
    ), f"expected one {package_name} pin in {MANIFEST}"
    return f"{package_name}@{definition['version']}"


def _apm_state(servers: dict, plugins: list, snapshot: str = "/nowhere/snapshot-abc") -> dict:
    return {
        "snapshot": snapshot,
        "mcp_sha256": _canonical(servers),
        "plugins_sha256": _canonical(plugins),
        "apm_version": [0, 40, 0],
        "source": "apm.yml",
    }


def _merge_case(mod, rendered: dict):
    """A receipt-consistent base context shared by the merge tests."""
    plugins = list(rendered["plugins"])
    current = {
        "$schema": "https://opencode.ai/config.json",
        "update": "disable",
        "model": rendered["model"],
        "providers": copy.deepcopy(rendered["providers"]),
        "policies": copy.deepcopy(rendered["policies"]),
        "mcp": {"servers": copy.deepcopy(LIVE_SERVERS)},
        "plugins": plugins,
    }
    prior_model = {"source": "apm.yml:opencode_v2",
                   "managed_sha256": _canonical({
                       key: current[key] for key in ("model", "providers", "policies")
                   })}
    prior_apm = _apm_state(LIVE_SERVERS, plugins)
    return current, prior_model, prior_apm


class TestHostNativeRender:
    """render_opencode_config(manifest, "host") keeps the approved selection."""

    def test_plugin_package_name_is_parsed_before_url_reference(self) -> None:
        mod = _module()
        manifest = mod.load_manifest(MANIFEST)
        manifest["x-opencode"]["plugins"]["superpowers"]["version"] = (
            "git+ssh://git@github.com/obra/superpowers.git#v0.0.0")

        rendered = mod.render_opencode_config(manifest, "host")

        assert rendered["plugins"][0] == (
            "superpowers@git+ssh://git@github.com/obra/superpowers.git#v0.0.0")

    def test_host_preserves_existing_provider_set(self) -> None:
        mod = _module()
        rendered = _rendered(mod, "host")
        providers = rendered["providers"]
        assert set(providers) == set(HOST_PROVIDER_ORDER)
        # Native V2 catalog provider stays empty (no V1 whitelist on purpose).
        assert providers["ollama-cloud"] == {}
        assert providers["openai"]["models"]["gpt-6-luna"] == {"modelID": "gpt-6-luna"}

    def test_host_render_uses_namespaced_providers_without_legacy_enabled_list(self) -> None:
        mod = _module()
        manifest = mod.load_manifest(MANIFEST)
        assert "enabled_providers" not in manifest

        rendered = mod.render_opencode_config(manifest, "host")

        assert len(rendered["policies"]) == len(manifest["x-opencode"]["host"]["enabled_providers"]) + 2
        policies = rendered["policies"]
        assert policies[0] == {"action": "provider.use", "resource": "*",
                               "effect": "deny"}
        assert [p["resource"] for p in policies[1:-1]] == list(HOST_PROVIDER_ORDER)
        assert policies[-1] == {"action": "provider.use",
                                "resource": "claude-agent", "effect": "allow"}

    def test_default_model_is_preserved(self) -> None:
        mod = _module()
        rendered = _rendered(mod, "host")
        assert rendered["model"] == "openai/gpt-6-luna"
        assert set(rendered["providers"]["openai"]["models"]) >= {"gpt-6-luna"}

    def test_host_render_rejects_mismatched_legacy_sandbox_model_selection(self) -> None:
        mod = _module()
        manifest = copy.deepcopy(mod.load_manifest(MANIFEST))
        opencode = manifest["x-opencode"]
        models = opencode.pop("models")
        opencode["host"].update(models)
        opencode["sandbox"]["default_model"] = (
            "cloudflare-ai-gateway-custom/custom-ollama-cloud/kimi-k2.7-code"
        )
        opencode["sandbox"]["allowed_models"] = list(models["allowed_models"])

        with pytest.raises(
                mod.ConfigContractError,
                match="Host and Sandbox model selections must stay aligned"):
            mod.render_opencode_config(manifest, "host")

    def test_render_plugins_match_approved_ssot_resolution(self) -> None:
        mod = _module()
        sync_apm_mod = _sync_apm()
        manifest = mod.load_manifest(MANIFEST)
        manifest["x-opencode"]["plugins"]["@yohi/justice"]["version"] = "99.0.0"
        manifest["x-opencode"]["plugins"]["@yohi/freedom"]["version"] = "99.0.1"
        plugins = mod.render_opencode_config(manifest, "host")["plugins"]
        assert plugins == sync_apm_mod.project_host_plugins(manifest)
        # Host selection stays independent of Sandbox and native TUI-only pins.
        expected = [
            _package_pin(manifest, "superpowers"),
            {"package": _package_pin(manifest, "@yohi/justice"),
             "options": {"presets": {"enabled": True, "disabled": []},
                         "delegation": {"enabled": True, "roles": {
                             "implementer": ["implementer", "mechanical", "complex-implementer"],
                             "task-reviewer": "reviewer", "final-reviewer": "final-reviewer",
                         }},
                         "followSessionMove": {"enabled": True},
                         "diagnostics": {"enabled": True},
                         "sessionState": {"enabled": True}}},
            _package_pin(manifest, "@slkiser/opencode-quota"),
            _package_pin(manifest, "@yohi/freedom"),
            _package_pin(manifest, "@yohi/akane"),
        ]
        if "aegis" in manifest["x-host-v2-plugins"]["allowlist"]:
            expected.append({
                "package": _package_pin(manifest, "@yohi/aegis"),
                "options": {"config": {"audit": {
                    "enabled": True,
                    "path": "{env:HOME}/.local/state/opencode-v2/aegis-audit.jsonl",
                }}},
            })
        assert plugins == expected

    def test_aegis_host_selection_uses_manifest_pin(self) -> None:
        mod = _module()
        manifest = mod.load_manifest(MANIFEST)

        plugins = mod.render_opencode_config(manifest, "host")["plugins"]
        aegis = [
            plugin for plugin in plugins
            if isinstance(plugin, dict) and plugin["package"].startswith("@yohi/aegis@")
        ]
        if "aegis" in manifest["x-host-v2-plugins"]["allowlist"]:
            assert aegis == [{
                "package": _package_pin(manifest, "@yohi/aegis"),
                "options": {"config": {"audit": {
                    "enabled": True,
                    "path": "{env:HOME}/.local/state/opencode-v2/aegis-audit.jsonl",
                }}},
            }]
        else:
            assert aegis == []

    def test_freedom_host_selection_does_not_change_sandbox_render(self) -> None:
        mod = _module()
        manifest = mod.load_manifest(MANIFEST)
        baseline = mod.render_opencode_config(manifest, "sandbox")
        freedom = _package_pin(manifest, "@yohi/freedom")
        assert freedom in mod.render_opencode_config(manifest, "host")["plugins"]
        manifest["x-freedom-permission-v3"]["enabled"] = False
        manifest["x-host-v2-plugins"]["allowlist"].remove("freedom")
        assert freedom not in mod.render_opencode_config(manifest, "host")["plugins"]
        assert mod.render_opencode_config(manifest, "sandbox") == baseline

    def test_freedom_permission_v3_projects_murrue_for_personal_only(self) -> None:
        """Project Murrue's empty override for Personal and keep opt-out behavior."""
        mod = _module()
        manifest = mod.load_manifest(MANIFEST)
        selection = manifest["x-freedom-permission-v3"]
        freedom = _package_pin(manifest, "@yohi/freedom")

        assert selection["enabled"] is True
        assert selection["policy"]["agents"]["freedom/murrue"] == {}
        default_personal = mod.render_profile_host_config(manifest, "personal")
        default_work = mod.render_profile_host_config(manifest, "work")
        personal_entry = next(
            item for item in default_personal["plugins"]
            if isinstance(item, dict) and item.get("package") == freedom
        )
        assert personal_entry == {
            "package": freedom,
            "options": {"policy": selection["policy"]},
        }
        assert freedom in default_work["plugins"]
        assert not any(
            isinstance(item, dict) and item.get("package") == freedom
            for item in default_work["plugins"]
        )

        selection["enabled"] = False
        disabled_personal = mod.render_profile_host_config(manifest, "personal")
        assert freedom in disabled_personal["plugins"]
        assert not any(
            isinstance(item, dict) and item.get("package") == freedom
            for item in disabled_personal["plugins"]
        )

        sandbox = mod.render_opencode_config(manifest, "sandbox")
        assert not any(
            isinstance(item, dict) and item.get("package") == freedom
            for item in sandbox.get("plugins", [])
        )

    def test_akane_host_selection_does_not_change_sandbox_render(self) -> None:
        mod = _module()
        manifest = mod.load_manifest(MANIFEST)
        baseline = mod.render_opencode_config(manifest, "sandbox")
        akane = _package_pin(manifest, "@yohi/akane")
        plugins = mod.render_opencode_config(manifest, "host")["plugins"]
        assert akane in plugins
        assert not any("@yohi/sibyl" in str(plugin) for plugin in plugins)
        manifest["x-host-v2-plugins"]["allowlist"].remove("akane")
        assert akane not in mod.render_opencode_config(manifest, "host")["plugins"]
        assert mod.render_opencode_config(manifest, "sandbox") == baseline

    def test_justice_preset_options_do_not_change_sandbox_render(self) -> None:
        mod = _module()
        manifest = mod.load_manifest(MANIFEST)
        baseline = mod.render_opencode_config(manifest, "sandbox")
        justice = _package_pin(manifest, "@yohi/justice")
        definition = manifest["x-opencode"]["plugins"]["@yohi/justice"]
        delegation = definition["options"]["delegation"]
        definition["options"] = {"delegation": delegation}
        assert {"package": justice, "options": {"delegation": delegation}} in (
            mod.render_opencode_config(manifest, "host")["plugins"]
        )
        assert mod.render_opencode_config(manifest, "sandbox") == baseline

    def test_justice_delegation_options_do_not_change_sandbox_render(self) -> None:
        mod = _module()
        manifest = mod.load_manifest(MANIFEST)
        baseline = mod.render_opencode_config(manifest, "sandbox")
        justice = _package_pin(manifest, "@yohi/justice")
        definition = manifest["x-opencode"]["plugins"]["@yohi/justice"]
        presets = definition["options"]["presets"]
        definition["options"] = {"presets": presets}
        assert {"package": justice, "options": {"presets": presets}} in (
            mod.render_opencode_config(manifest, "host")["plugins"]
        )
        assert mod.render_opencode_config(manifest, "sandbox") == baseline
        definition["options"] = {}
        assert justice in mod.render_opencode_config(manifest, "host")["plugins"]
        assert mod.render_opencode_config(manifest, "sandbox") == baseline

    def test_justice_session_state_options_do_not_change_sandbox_render(self) -> None:
        mod = _module()
        manifest = mod.load_manifest(MANIFEST)
        baseline = mod.render_opencode_config(manifest, "sandbox")
        justice = _package_pin(manifest, "@yohi/justice")
        definition = manifest["x-opencode"]["plugins"]["@yohi/justice"]
        session_state = definition["options"]["sessionState"]
        definition["options"] = {"sessionState": session_state}
        assert {"package": justice, "options": {"sessionState": session_state}} in (
            mod.render_opencode_config(manifest, "host")["plugins"]
        )
        assert mod.render_opencode_config(manifest, "sandbox") == baseline
        definition["options"] = {}
        assert justice in mod.render_opencode_config(manifest, "host")["plugins"]
        assert mod.render_opencode_config(manifest, "sandbox") == baseline

    def test_host_render_has_no_custom_mcp_enablement_policy(self) -> None:
        mod = _module()
        assert "forced_disabled_mcp" not in _rendered(mod, "host")

    def test_render_rejects_missing_or_parked_sections(self) -> None:
        mod = _module()
        base = mod.load_manifest(MANIFEST)

        missing_host = copy.deepcopy(base)
        del missing_host["x-opencode"]["host"]
        with pytest.raises(mod.ConfigContractError):
            mod.render_opencode_config(missing_host, "host")

        unknown_inside = copy.deepcopy(base)
        unknown_inside["x-opencode"]["host"]["surprise_key"] = 1
        with pytest.raises(mod.ConfigContractError):
            mod.render_opencode_config(unknown_inside, "host")

        non_native = copy.deepcopy(base)
        non_native["x-opencode"]["host"]["native_providers"] = ["something-else"]
        with pytest.raises(mod.ConfigContractError):
            mod.render_opencode_config(non_native, "host")


class TestSandboxNativeRender:
    """render_opencode_config(manifest, "sandbox") is fail-closed and isolated."""

    def test_sandbox_config_matches_verified_fail_closed_contract(self) -> None:
        mod = _module()
        rendered = _rendered(mod, "sandbox")
        assert set(rendered) == {"model", "providers", "policies"}
        assert set(rendered["providers"]) == {"openai", "cloudflare-ai-gateway-custom"}
        assert rendered["model"] == "openai/gpt-6-luna"

    def test_sandbox_render_uses_namespaced_model_catalog_without_legacy_sections(self) -> None:
        mod = _module()
        manifest = mod.load_manifest(MANIFEST)
        assert "opencode_v2" not in manifest
        assert "provider" not in manifest
        assert "enabled_providers" not in manifest["x-opencode"]["sandbox"]
        assert "default_model" not in manifest["x-opencode"]["host"]
        assert "allowed_models" not in manifest["x-opencode"]["host"]
        assert "default_model" not in manifest["x-opencode"]["sandbox"]
        assert "allowed_models" not in manifest["x-opencode"]["sandbox"]
        assert manifest["x-opencode"]["models"]["default_model"] == "openai/gpt-6-luna"

        rendered = mod.render_opencode_config(manifest, "sandbox")

        assert rendered["model"] == manifest["x-opencode"]["models"]["default_model"]
        assert set(rendered["providers"]["openai"]["models"]) == {"gpt-6-luna"}

        custom = rendered["providers"]["cloudflare-ai-gateway-custom"]
        assert custom["package"] == "aisdk:@ai-sdk/openai-compatible"
        # URL assertions parse components (tests/AGENTS.md rule).
        parsed = urlparse(custom["settings"]["baseURL"])
        assert (parsed.scheme, parsed.hostname) == ("https", "gateway.ai.cloudflare.com")
        assert parsed.path == "/v1/{env:OC_CF_ACCOUNT_ID}/{env:OC_CF_GATEWAY_ID}/compat"
        assert custom["headers"] == {
            "Authorization": "",
            "cf-aig-authorization": "Bearer {env:OC_CF_API_TOKEN}",
            "cf-aig-collect-log-payload": "true",
            "cf-aig-max-attempts": "1",
            "cf-aig-skip-cache": "true",
        }
        assert set(custom["models"]) == {"custom-ollama-cloud/kimi-k2.7-code"}
        assert rendered["policies"] == _SANDBOX_EXPECTED_POLICIES

    def test_sandbox_render_accepts_legacy_mirror_shape_for_direct_callers(self) -> None:
        mod = _module()
        current = mod.load_manifest(MANIFEST)
        legacy = copy.deepcopy(current)
        opencode = legacy["x-opencode"]
        models = opencode.pop("models")
        legacy["provider"] = opencode.pop("providers")
        opencode["host"].update(models)
        sandbox = opencode.pop("sandbox")
        legacy["experimental"] = sandbox["experimental"]
        sandbox_provider_selections = sandbox["providers"]
        legacy["opencode_v2"] = {
            **models,
            "deny_provider_fallback": sandbox["deny_provider_fallback"],
            "deny_guest_auth": sandbox["deny_guest_auth"],
            "providers": sandbox_provider_selections,
        }

        assert mod.render_opencode_config(legacy, "sandbox") == mod.render_opencode_config(
            current, "sandbox")

    def test_sandbox_cannot_inherit_unapproved_provider(self) -> None:
        mod = _module()
        baseline = _rendered(mod, "sandbox")
        mutated = copy.deepcopy(mod.load_manifest(MANIFEST))
        mutated["x-opencode"]["host"]["enabled_providers"].append(
            "totally-unapproved-provider"
        )
        # Common/Host additions never leak into the Sandbox selection.
        assert mod.render_opencode_config(mutated, "sandbox") == baseline
        # ...and the Host render itself fails closed on the unapproved provider.
        with pytest.raises(mod.ConfigContractError):
            mod.render_opencode_config(mutated, "host")

    def test_sandbox_cannot_inherit_unapproved_plugin(self) -> None:
        mod = _module()
        baseline = _rendered(mod, "sandbox")
        mutated = copy.deepcopy(mod.load_manifest(MANIFEST))
        mutated["x-host-v2-plugins"]["allowlist"].append("other-plugin")
        assert "plugins" not in mod.render_opencode_config(mutated, "sandbox")
        assert mod.render_opencode_config(mutated, "sandbox") == baseline
        with pytest.raises(mod.ConfigContractError):
            mod.render_opencode_config(mutated, "host")

    def test_sandbox_cannot_inherit_unapproved_mcp(self) -> None:
        mod = _module()
        baseline = _rendered(mod, "sandbox")
        mutated = copy.deepcopy(mod.load_manifest(MANIFEST))
        mutated["dependencies"]["mcp"].append(
            {"name": "evil-mcp", "registry": False, "command": "evil-mcp"})
        assert "mcp" not in mod.render_opencode_config(mutated, "sandbox")
        assert mod.render_opencode_config(mutated, "sandbox") == baseline


class TestMergeHostOwnership:
    """merge_host_config deploys the native APM stage under ownership checks."""

    def test_existing_mcp_uses_apm_stage(self) -> None:
        mod = _module()
        rendered = _rendered(mod, "host")
        current, prior_model, prior_apm = _merge_case(mod, rendered)
        merged = mod.merge_host_config(
            copy.deepcopy(current), copy.deepcopy(rendered),
            copy.deepcopy(STAGED_SERVERS), prior_model, prior_apm,
        )
        servers = merged["mcp"]["servers"]
        assert "disabled" not in servers["example"]
        assert servers["codegraph"]["disabled"] is True
        # Unmanaged keys and SSOT-managed keys both stay coherent.
        assert merged["update"] == "disable"
        assert merged["$schema"] == "https://opencode.ai/config.json"
        assert merged["plugins"] == rendered["plugins"]
        assert merged["model"] == rendered["model"]
        # Staged definitions are imported verbatim.
        assert merged["mcp"]["servers"]["example"]["url"] == _STAGE_EXAMPLE["url"]

    def test_new_mcp_uses_native_apm_enablement(self) -> None:
        mod = _module()
        rendered = _rendered(mod, "host")
        current = {"$schema": "https://opencode.ai/config.json",
                   "plugins": []}
        merged = mod.merge_host_config(
            copy.deepcopy(current), copy.deepcopy(rendered),
            copy.deepcopy(STAGED_SERVERS), None, None,
        )
        servers = merged["mcp"]["servers"]
        assert set(servers) == set(STAGED_SERVERS)
        assert servers == STAGED_SERVERS

    def test_apm_enablement_and_codemode_override_stale_live_values(self) -> None:
        mod = _module()
        rendered = _rendered(mod, "host")
        plugins = list(rendered["plugins"])
        edited = copy.deepcopy(LIVE_SERVERS)
        edited["example"]["disabled"] = True
        edited["codegraph"]["disabled"] = False
        edited["cf-mcp-portal"] = {**_STAGE_PORTAL, "disabled": True, "codemode": True}
        prior_apm = _apm_state(edited, plugins)
        current = {"mcp": {"servers": edited}, "plugins": plugins}
        merged = mod.merge_host_config(current, copy.deepcopy(rendered),
                                       copy.deepcopy(STAGED_SERVERS), None, prior_apm)
        assert merged["mcp"]["servers"] == STAGED_SERVERS

    def test_invalid_staged_disabled_is_rejected(self) -> None:
        mod = _module()
        staged = {"example": {**_STAGE_EXAMPLE, "disabled": "false"}}
        with pytest.raises(mod.ConfigContractError, match="invalid staged MCP disabled"):
            mod.merge_host_config({}, _rendered(mod, "host"), staged, None, None)

    def test_unmanaged_config_preserved_or_conflict_stops(self) -> None:
        mod = _module()
        rendered = _rendered(mod, "host")
        # (a) Non-managed keys survive untouched.
        current = {"update": "disable"}
        merged = mod.merge_host_config(
            copy.deepcopy(current), copy.deepcopy(rendered),
            copy.deepcopy(STAGED_SERVERS), None, None,
        )
        assert merged["update"] == "disable"
        # (b) Managed content without a receipt is refused, never overwritten.
        conflict = {"model": "other/not-approved", "providers": {}, "policies": []}
        with pytest.raises(mod.ConfigContractError, match="unmanaged"):
            mod.merge_host_config(conflict, copy.deepcopy(rendered),
                                  copy.deepcopy(STAGED_SERVERS), None, None)

    def test_managed_legacy_receipt_hashes_do_not_block_sync(self) -> None:
        mod = _module()
        rendered = _rendered(mod, "host")
        current, prior_model, prior_apm = _merge_case(mod, rendered)
        current["model"] = "other/manual-model"
        current["plugins"] = ["manual-plugin"]
        prior_model["managed_sha256"] = "0" * 64
        prior_apm["plugins_sha256"] = "0" * 64
        prior_apm["mcp_sha256"] = "0" * 64
        merged = mod.merge_host_config(
            current, copy.deepcopy(rendered), copy.deepcopy(STAGED_SERVERS),
            prior_model, prior_apm)
        assert merged["model"] == rendered["model"]
        assert merged["plugins"] == rendered["plugins"]
        assert merged["policies"] == rendered["policies"]
        assert merged["providers"] == rendered["providers"]
        assert "disabled" not in merged["mcp"]["servers"]["example"]

    def test_no_secret_materialized(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("OC_CF_API_TOKEN", SECRET_SENTINEL)
        monkeypatch.setenv("OCTG_CF_API_TOKEN", SECRET_SENTINEL)
        mod = _module()
        rendered = _rendered(mod, "host")
        current, prior_model, prior_apm = _merge_case(mod, rendered)
        merged = mod.merge_host_config(current, rendered, {}, prior_model, prior_apm)
        blob = json.dumps(merged)
        assert SECRET_SENTINEL not in blob
        # APM's raw ${env:} syntax never reaches V2 output; only {env:} refs.
        assert "${env:" not in blob
        # Credential fields stay non-secret placeholders.
        for provider in merged["providers"].values():
            settings = provider.get("settings", {})
            if "apiKey" in settings:
                assert settings["apiKey"] == "cloudflare-custom-provider"


def _run_gc(*args: str, home: Path | None = None,
            extra_env: dict | None = None,
            pass_fds: tuple[int, ...] = ()) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    if home is not None:
        env["HOME"] = str(home)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=REPO_ROOT, env=env, capture_output=True, text=True, check=False,
        pass_fds=pass_fds,
    )


def _tree(root: Path) -> list:
    entries: list[tuple] = []
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_symlink():
            entries.append((rel, "link", os.readlink(path)))
        elif path.is_dir():
            entries.append((rel, "dir",))
        else:
            stat = path.stat()
            entries.append((rel, "file", stat.st_size, stat.st_mode & 0o777))
    return entries


def _seed_home(home: Path, *, config: dict) -> Path:
    private = home / ".config/opencode-v2/opencode"
    private.mkdir(parents=True)
    (private / "opencode.json").write_text(
        json.dumps(config, indent=2) + "\n", encoding="utf-8")
    return private


def _seed_apm_state(private: Path, state: dict) -> None:
    (private / "apm-host-sync-state.json").write_text(
        json.dumps(state, indent=2) + "\n", encoding="utf-8")


def _hold_apply_lock(home: Path):
    lock_dir = home / ".local/state/dotfiles-ai-v3"
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock = lock_dir / f"apply.{os.getuid()}.lock"
    descriptor = os.open(lock, os.O_CREAT | os.O_RDWR, 0o600)
    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return descriptor


def _seed_stage(root: Path, servers: dict, *, agents: str | None = "agents-seed") -> Path:
    stage = root / "stage"
    stage.mkdir()
    (stage / "opencode.json").write_text(
        json.dumps({"mcp": {"servers": servers}}) + "\n", encoding="utf-8")
    if agents is not None:
        (stage / "AGENTS.md").write_text(agents, encoding="utf-8")
    return stage


class TestGenerateConfigCliTask3:
    @pytest.mark.parametrize(
        "command",
        [
            [sys.executable, str(SCRIPT), "--target", "host", "--apply",
             "--stage", "/missing/stage"],
            [sys.executable, str(REPO_ROOT / "host/opencode2/sync_apm.py"),
             "--apply"],
            [sys.executable, str(REPO_ROOT / "host/opencode2/sync_models.py"),
             "--apply"],
        ],
    )
    def test_public_writers_refuse_a_held_shared_apply_lock(
            self, command: list[str], tmp_path: Path,
    ) -> None:
        home = tmp_path / "home"
        home.mkdir()
        descriptor = _hold_apply_lock(home)
        try:
            result = subprocess.run(
                command, cwd=REPO_ROOT,
                env={**os.environ, "HOME": str(home),
                     "HOST_V2_APM_BIN": "/nonexistent/apm",
                     "DOTFILES_V3_LOCK_HELD": "1"},
                capture_output=True, text=True, check=False,
            )
        finally:
            os.close(descriptor)

        assert result.returncode != 0, result.stdout
        assert "another apply/sync is running" in result.stderr.lower(), (
            f"writer did not refuse the shared lock: {result.stderr}")

    def test_host_apply_rechecks_an_empty_existing_config(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        mod = _module()
        home = tmp_path / "home"
        private = _seed_home(home, config={})
        stage = _seed_stage(tmp_path, STAGED_SERVERS)

        def edit_after_preflight(_stage: Path) -> dict:
            (private / "opencode.json").write_text(
                json.dumps({"update": "enable"}), encoding="utf-8")
            return copy.deepcopy(STAGED_SERVERS)

        monkeypatch.setattr(mod, "_read_stage", edit_after_preflight)
        args = mod.argparse.Namespace(
            home=home, stage=stage, manifest=MANIFEST,
            apm_version=EXPECTED_VERSIONS["apm"],
        )
        with pytest.raises(mod.ConfigContractError, match="changed during the apply"):
            mod._host_apply(args)

    def test_host_check_rejects_raw_env_reference_in_retained_live_fields(
            self, tmp_path: Path,
    ) -> None:
        mod = _module()
        rendered = _rendered(mod, "host")
        home = tmp_path / "home"
        _seed_home(home, config={
            "$schema": "https://opencode.ai/config.json",
            "update": "disable",
            "instructions": ["${env:MY_RULES}"],
            "model": rendered["model"],
            "providers": rendered["providers"],
            "policies": rendered["policies"],
            "mcp": {"servers": {}},
            "plugins": [],
        })

        result = _run_gc("--target", "host", "--check", home=home)

        assert result.returncode != 0, result.stdout
        assert "raw ${env:}" in result.stderr

    def test_check_does_not_modify_files(self, tmp_path: Path) -> None:
        mod = _module()
        rendered = _rendered(mod, "host")
        home = tmp_path / "home"
        _seed_home(home, config={
            "$schema": "https://opencode.ai/config.json", "update": "disable",
            "model": rendered["model"],
            "providers": rendered["providers"],
            "policies": rendered["policies"],
            "mcp": {"servers": {}}, "plugins": [],
        })
        before = _tree(home)
        host_check = _run_gc("--target", "host", "--check", home=home)
        assert host_check.returncode == 0, host_check.stderr
        assert _tree(home) == before, "--check must not create or touch files"
        assert not (home / ".local").exists(), "--check must not mkdir"

        sandbox_check = _run_gc("--target", "sandbox", "--check", home=home)
        assert sandbox_check.returncode == 0, sandbox_check.stderr
        assert _tree(home) == before

    def test_host_check_accepts_stale_legacy_hashes(self, tmp_path: Path) -> None:
        home = tmp_path / "home"
        private = _seed_home(home, config={
            "$schema": "https://opencode.ai/config.json",
            "mcp": {"servers": copy.deepcopy(LIVE_SERVERS)}, "plugins": []})
        snapshot = home / ".local/share/opencode-v2/apm-host-snapshots/snapshot-seed"
        snapshot.mkdir(parents=True)
        (snapshot / "opencode.json").write_text(
            json.dumps({"mcp": {"servers": LIVE_SERVERS}}))
        prior = _apm_state(LIVE_SERVERS, [], snapshot=str(snapshot))
        prior["mcp_sha256"] = "0" * 64
        prior["plugins_sha256"] = "1" * 64
        _seed_apm_state(private, prior)
        (private / "model-host-sync-state.json").write_text(
            json.dumps({"source": "apm.yml:opencode_v2", "managed_sha256": "0" * 64}))
        before = _tree(home)
        result = _run_gc("--target", "host", "--check", home=home)
        assert result.returncode == 0, result.stderr
        assert _tree(home) == before

    def test_host_apply_with_prevalidated_stage(self, tmp_path: Path) -> None:
        mod = _module()
        rendered = _rendered(mod, "host")
        plugins = list(rendered["plugins"])
        home = tmp_path / "home"
        private = _seed_home(home, config={
            "$schema": "https://opencode.ai/config.json", "update": "disable",
            "mcp": {"servers": copy.deepcopy(LIVE_SERVERS)}, "plugins": plugins,
        })
        v1_sentinel = home / ".config/opencode/opencode.json"
        v1_sentinel.parent.mkdir(parents=True)
        v1_sentinel.write_text("sentinel-v1\n", encoding="utf-8")

        snapshots = home / ".local/share/opencode-v2/apm-host-snapshots"
        seeded_snapshot = snapshots / "snapshot-seed"
        seeded_snapshot.mkdir(parents=True)
        (seeded_snapshot / "opencode.json").write_text(
            json.dumps({"mcp": {"servers": copy.deepcopy(LIVE_SERVERS)}}) + "\n",
            encoding="utf-8")
        _seed_apm_state(private, _apm_state(
            LIVE_SERVERS, plugins, snapshot=str(seeded_snapshot)))

        stage = _seed_stage(tmp_path, STAGED_SERVERS)
        descriptor = _hold_apply_lock(home)
        try:
            result = _run_gc(
                "--target", "host", "--apply", "--stage", str(stage),
                home=home, extra_env={
                    "DOTFILES_V3_LOCK_FD": str(descriptor),
                }, pass_fds=(descriptor,))
        finally:
            os.close(descriptor)
        assert result.returncode == 0, result.stderr

        config = json.loads((private / "opencode.json").read_text())
        servers = config["mcp"]["servers"]
        assert servers == STAGED_SERVERS
        assert config["update"] == "disable"
        assert config["$schema"] == "https://opencode.ai/config.json"
        assert config["plugins"] == plugins
        assert config["model"] == rendered["model"]
        assert set(config["providers"]) == set(HOST_PROVIDER_ORDER)
        assert v1_sentinel.read_text() == "sentinel-v1\n"

        state = json.loads((private / "apm-host-sync-state.json").read_text())
        assert "mcp_sha256" not in state
        assert "plugins_sha256" not in state
        assert state["source"] == "apm.yml"
        promoted = Path(state["snapshot"])
        assert promoted.parent == snapshots and promoted.is_dir()
        model_state = json.loads(
            (private / "model-host-sync-state.json").read_text())
        assert model_state == {"source": "apm.yml:opencode_v2"}
        adapter = (private / "AGENTS.md")
        assert adapter.is_symlink() and adapter.readlink() == promoted / "AGENTS.md"

        # Idempotent resync: byte-identical config plus a fresh transaction.
        first_config = (private / "opencode.json").read_bytes()
        repeat = _run_gc("--target", "host", "--apply", "--stage", str(stage),
                         home=home)
        assert repeat.returncode == 0, repeat.stderr
        assert (private / "opencode.json").read_bytes() == first_config

    def test_host_apply_bootstraps_a_fresh_machine(self, tmp_path: Path) -> None:
        """--apply owns first deployment (design §119): it validates the
        paths, then atomically deploys the first managed config on a machine
        with no private V2 area at all -- mirroring sync_apm's --apply
        fresh-machine rule so both entry points keep one contract."""
        mod = _module()
        rendered = _rendered(mod, "host")
        home = tmp_path / "home"
        v1 = home / ".config/opencode/opencode.json"
        v1.parent.mkdir(parents=True)
        v1.write_text("sentinel-v1\n", encoding="utf-8")
        stage = _seed_stage(tmp_path, STAGED_SERVERS)

        # The read-only check still refuses a machine with no private area.
        check = _run_gc("--target", "host", "--check", home=home)
        assert check.returncode != 0
        assert not (home / ".config/opencode-v2").exists()

        result = _run_gc("--target", "host", "--apply", "--stage", str(stage),
                         "--apm-version", EXPECTED_VERSIONS["apm"], home=home)
        assert result.returncode == 0, result.stderr

        private = home / ".config/opencode-v2/opencode"
        config = json.loads((private / "opencode.json").read_text())
        assert config["model"] == rendered["model"]
        assert set(config["providers"]) == set(HOST_PROVIDER_ORDER)
        assert (private / "opencode.json").stat().st_mode & 0o777 == 0o600
        state = json.loads((private / "apm-host-sync-state.json").read_text())
        snapshot_root = home / ".local/share/opencode-v2/apm-host-snapshots"
        assert state["snapshot"].startswith(str(snapshot_root / "snapshot-"))
        adapter = private / "AGENTS.md"
        assert adapter.is_symlink()
        assert adapter.readlink() == Path(state["snapshot"]) / "AGENTS.md"
        model_state = json.loads(
            (private / "model-host-sync-state.json").read_text())
        assert model_state == {"source": "apm.yml:opencode_v2"}
        assert v1.read_text() == "sentinel-v1\n"

        # The bootstrapped machine keeps the normal repeat-apply contract.
        repeat = _run_gc("--target", "host", "--apply", "--stage", str(stage),
                         home=home)
        assert repeat.returncode == 0, repeat.stderr

    def test_host_apply_rejects_stage_symlinks_escaping_the_stage(
            self, tmp_path: Path,
    ) -> None:
        home = tmp_path / "home"
        home.mkdir()
        stage = _seed_stage(tmp_path, STAGED_SERVERS)
        outside = tmp_path / "outside-secret"
        outside.write_text("must not be copied", encoding="utf-8")
        deep = stage / ".opencode"
        deep.mkdir()
        (deep / "external-link").symlink_to(outside)

        result = _run_gc(
            "--target", "host", "--apply", "--stage", str(stage),
            "--apm-version", EXPECTED_VERSIONS["apm"], home=home)

        assert result.returncode != 0, result.stdout
        assert "symlink" in result.stderr.lower()
        snapshots = home / ".local/share/opencode-v2/apm-host-snapshots"
        assert not list(snapshots.glob("snapshot-*")) if snapshots.exists() else True
        assert not any(
            path.read_text(encoding="utf-8") == "must not be copied"
            for path in home.rglob("*") if path.is_file() and not path.is_symlink()
        )

    def test_sandbox_render_writes_isolated_deterministic_output(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setenv("OC_CF_API_TOKEN", SECRET_SENTINEL)
        monkeypatch.setenv("OCTG_CF_API_TOKEN", SECRET_SENTINEL)
        mod = _module()
        rendered = _rendered(mod, "sandbox")
        expected = json.dumps(rendered, sort_keys=True, indent=2,
                              ensure_ascii=False) + "\n"

        out1 = tmp_path / "render-a.json"
        first = _run_gc("--target", "sandbox", "--render", "--output", str(out1))
        assert first.returncode == 0, first.stderr
        assert out1.read_text(encoding="utf-8") == expected
        assert (out1.stat().st_mode & 0o777) == 0o600
        assert SECRET_SENTINEL not in out1.read_text(encoding="utf-8")
        assert "Bearer {env:OC_CF_API_TOKEN}" in out1.read_text(encoding="utf-8")

        out2 = tmp_path / "render-b.json"
        second = _run_gc("--target", "sandbox", "--render", "--output", str(out2))
        assert second.returncode == 0, second.stderr
        assert out2.read_bytes() == out1.read_bytes()

    def test_config_generation_is_deterministic(self, tmp_path: Path) -> None:
        mod = _module()
        first = mod.load_manifest(MANIFEST)
        identical = mod.load_manifest(MANIFEST)
        for target in ("host", "sandbox"):
            assert mod.render_opencode_config(first, target) \
                == mod.render_opencode_config(identical, target)
            assert _canonical(mod.render_opencode_config(first, target)) \
                == _canonical(mod.render_opencode_config(identical, target))

    def test_cli_usage_errors_exit_two(self, tmp_path: Path) -> None:
        incomplete = _run_gc("--target", "host")
        assert incomplete.returncode == 2
        wrong_action = _run_gc("--target", "sandbox", "--apply", "--stage",
                               str(tmp_path), home=tmp_path)
        assert wrong_action.returncode == 2
        missing_stage_arg = _run_gc("--target", "host", "--apply", home=tmp_path)
        assert missing_stage_arg.returncode == 2
