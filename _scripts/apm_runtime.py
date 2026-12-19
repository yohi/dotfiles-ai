"""Temporary APM configuration scopes for repository-owned replays."""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import tempfile
from collections.abc import Iterator, Mapping


@contextmanager
def isolated_apm_env(
    base_env: Mapping[str, str] | None = None,
) -> Iterator[dict[str, str]]:
    """Yield an environment with temporary APM state without changing its source."""
    environment = dict(os.environ if base_env is None else base_env)
    with tempfile.TemporaryDirectory(prefix="dotfiles-ai-apm-home-") as apm_home:
        environment["APM_HOME"] = str(Path(apm_home))
        yield environment
