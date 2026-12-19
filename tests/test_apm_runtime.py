from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "_scripts"))
from apm_runtime import isolated_apm_env


def test_isolated_apm_env_overrides_only_the_scoped_apm_home() -> None:
    """Verify normal exit scopes APM_HOME and preserves the caller's environment."""
    base_env = {
        "APM_HOME": "/user/apm-state",
        "KEEP_ME": "unchanged",
    }

    with isolated_apm_env(base_env) as scoped_env:
        isolated_home = Path(scoped_env["APM_HOME"])
        assert isolated_home.is_dir()
        assert scoped_env["APM_HOME"] != base_env["APM_HOME"]
        assert scoped_env["KEEP_ME"] == "unchanged"
        assert base_env == {
            "APM_HOME": "/user/apm-state",
            "KEEP_ME": "unchanged",
        }

    assert not isolated_home.exists()


def test_isolated_apm_env_cleans_up_after_exception() -> None:
    """Verify exceptional exit removes the temporary APM directory."""
    isolated_home: Path | None = None

    with pytest.raises(RuntimeError, match="stop replay"):
        with isolated_apm_env({}) as scoped_env:
            isolated_home = Path(scoped_env["APM_HOME"])
            assert isolated_home.is_dir()
            raise RuntimeError("stop replay")

    assert isolated_home is not None
    assert not isolated_home.exists()
