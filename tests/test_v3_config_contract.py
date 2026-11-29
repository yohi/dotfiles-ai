"""V3 SSOT contract tests (Task 2): strict manifest loader, pinned versions,
the PyYAML-free bootstrap reader, and the frozen CI replay posture.

Offline only (tests/AGENTS.md): no network access and no real APM CLI runs
here. The isolated APM 0.39.1 stage evidence (apm install --frozen / audit
--ci / lockfile v4) is recorded in .superpowers/sdd logs as separate proof.
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "_scripts" / "generate-config.py"
MANIFEST = REPO_ROOT / "apm.yml"
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"

# The pinned tool versions this SSOT must declare (design §6).
EXPECTED_VERSIONS = {"apm": "0.39.1", "opencode": "2.4.2", "uv": "0.11.19"}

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
        '  apm: "0.39.1"\n'
        '  opencode: "2.4.2"\n'
        '  uv: "0.11.19"\n'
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
            '  apm: "0.39.1"\n'
            '  opencode: "2.4.2"\n'
            '  uv: "0.11.19"\n'
        ),
        "yaml anchor and alias": (
            "name: fixture\n"
            "version: 1.0.0\n"
            "x-versions: &versions\n"
            '  apm: "0.39.1"\n'
            '  opencode: "2.4.2"\n'
            '  uv: "0.11.19"\n'
            "targets: *versions\n"
        ),
        "unknown custom key": _minimal_manifest(extra="mystery_field: true\n"),
        "invalid version value": _minimal_manifest(versions_block=(
            "x-versions:\n"
            "  apm: latest\n"
            '  opencode: "2.4.2"\n'
            '  uv: "0.11.19"\n'
        )),
        "non-mapping x-versions": _minimal_manifest(versions_block="x-versions: 4\n"),
        "missing version keys": _minimal_manifest(versions_block=(
            "x-versions:\n"
            '  apm: "0.39.1"\n'
        )),
        "not a mapping": "just a scalar\n",
    }
    # Contract split (design §4.3): load_manifest enforces the document
    # structure (duplicates, aliases, unknown keys, mapping shape, size);
    # read_versions enforces the x-versions shape. Both fail closed.
    _LOAD_VIOLATIONS = {
        "duplicate top-level key", "yaml anchor and alias",
        "unknown custom key", "not a mapping",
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
        "x-versions": {"apm": "0.39.1", "opencode": "2.4.2", "uv": "0.11.19"},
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

    # The loader and reader are read-only: beyond the fixtures the test itself
    # created, no backup, temp, or state file may have appeared anywhere.
    fixtures = {"good/apm.yml", "link.yml", "big.yml"} | {
        f"invalid/{label.replace(chr(32), '-')}.yml" for label in invalid_text
    }
    actual = {str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*") if p.is_file()}
    assert actual == fixtures, "load_manifest/read_versions must not write files"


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
    assert ok.stdout == "0.11.19\n"

    invalid = {
        "missing": _minimal_manifest(versions_block=""),
        "duplicate": _minimal_manifest() + _minimal_manifest().split("name: fixture\n", 1)[1],
        "anchored": "x-versions: &versions\n"
                    '  apm: "0.39.1"\n'
                    '  opencode: "2.4.2"\n'
                    '  uv: "0.11.19"\n',
        "flow-style": 'x-versions: {apm: "0.39.1", opencode: "2.4.2", uv: "0.11.19"}\n',
        "bad-value": _minimal_manifest(versions_block=(
            "x-versions:\n"
            "  apm: latest\n"
            '  opencode: "2.4.2"\n'
            '  uv: "0.11.19"\n'
        )),
        "wrong-indent": "x-versions:\n"
                        'apm: "0.39.1"\n'
                        '  opencode: "2.4.2"\n'
                        '  uv: "0.11.19"\n',
    }
    for label, text in invalid.items():
        path = tmp_path / "boot" / (label + ".yml")
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")
        proc = run(manifest=path)
        assert proc.returncode != 0, f"{label}: bootstrap must fail closed"
        assert proc.stdout == "", f"{label}: failed bootstrap must print nothing"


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


_APM_INSTALL_RE = re.compile(r"\bapm\s+install\b")


def test_frozen_stage_never_falls_back() -> None:
    commands = _ci_run_commands()
    installs = [cmd for cmd in commands if _APM_INSTALL_RE.search(cmd)]
    assert installs, "CI must replay the APM stage install"
    for cmd in installs:
        assert re.search(r"--frozen\b", cmd), f"apm install must be frozen:\n{cmd}"

    joined = "\n".join(commands)
    for flag in _FORBIDDEN_FLAGS:
        assert flag not in joined, (
            f"{flag} bypasses the frozen stage contract; the workflow must "
            "never fall back to a non-frozen or forced run"
        )
    # A literal version would drift from the SSOT; only the generated pin is
    # allowed to install APM.
    assert not re.search(r"apm-cli==[0-9]", joined), "APM version must come from apm.yml"
    assert "generate-config.py" in joined, "CI must read pinned versions from the SSOT"
    for sync_cmd in [cmd for cmd in commands if re.search(r"\buv\s+sync\b", cmd)]:
        assert re.search(r"--locked\b", sync_cmd), f"uv sync must be locked:\n{sync_cmd}"


def test_apm_approval_not_bypassed() -> None:
    text = _ci_text()
    # Approval/security gates must surface as failures, never be swallowed.
    assert "continue-on-error" not in text, "steps may not hide failed approval gates"
    assert "|| true" not in text, "steps may not hide failed approval gates"
    assert "always()" not in text, "APM steps may not run unconditionally after failure"

    joined = "\n".join(_ci_run_commands())
    for flag in _FORBIDDEN_FLAGS:
        assert flag not in joined, f"{flag} bypasses APM approval/security gates"
