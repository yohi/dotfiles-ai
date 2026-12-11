"""Stop legacy direct MCP writes once a runtime profile is selected."""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path


def require_legacy_allowed(root: Path, home: Path) -> None:
    receipt = home / ".config/opencode-v2/.runtime-profile.json"
    env_file = root / ".env"
    if receipt.exists() or receipt.is_symlink() or "DOTFILES_AI_PROFILE" in os.environ:
        raise RuntimeError("legacy MCP sync refused; use make sync with the runtime profile")
    if env_file.is_symlink():
        raise RuntimeError("unsafe .env for legacy MCP sync")
    if env_file.is_file() and re.search(
        r"(?m)^\s*(?:export\s+)?DOTFILES_AI_PROFILE(?=\s|=|$)",
        env_file.read_text(encoding="utf-8"),
    ):
        raise RuntimeError("legacy MCP sync refused; use make sync with the runtime profile")


if __name__ == "__main__":
    try:
        require_legacy_allowed(Path(__file__).resolve().parents[1], Path.home())
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"PROFILE_STOP: {exc}", file=sys.stderr)
        raise SystemExit(1)
