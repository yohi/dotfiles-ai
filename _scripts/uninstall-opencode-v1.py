#!/usr/bin/env python3
"""Safely remove the legacy OpenCode V1 home, without shell expansion."""
from __future__ import annotations

import os
from pathlib import Path
import runpy
import shutil
import sys


def main() -> int:
    home_text = os.environ.get("HOME", "")
    home_dir_text = os.environ.get("HOME_DIR", home_text)
    target_text = os.environ.get("OPENCODE_HOME", "")
    if not home_text or not home_dir_text or not target_text:
        print("❌ エラー: HOME、HOME_DIR、OPENCODE_HOME が必要です", file=sys.stderr)
        return 1

    home = Path(os.path.abspath(home_text))
    home_dir = Path(os.path.abspath(home_dir_text))
    target = Path(os.path.abspath(target_text))
    allowed_v1 = Path(os.path.abspath(home_dir / ".opencode"))
    if not home.is_absolute() or not home_dir.is_absolute():
        print("❌ エラー: HOME と HOME_DIR は絶対パスである必要があります", file=sys.stderr)
        return 1

    path_safety = Path(__file__).resolve().parents[1] / "host/opencode2/path_safety.py"
    try:
        private_roots = runpy.run_path(str(path_safety))["PRIVATE_ROOTS"]
        resolved_target = target.resolve()
        protected = [home / relative for relative in private_roots]
        protected.extend((home / ".local/opt").glob("opencode-v2-*"))
        conflicts = [
            root for root in protected
            if (root.resolve() == resolved_target
                or root.resolve() in resolved_target.parents
                or resolved_target in root.resolve().parents)
        ]
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        print(f"❌ エラー: 削除対象の検証に失敗しました: {exc}", file=sys.stderr)
        return 1

    if target != allowed_v1 or conflicts or target in (Path("/"), home):
        print(
            "❌ エラー: OPENCODE_HOME が V1 の許可パスではないか、"
            "V2 private path と重複するため削除を拒否します",
            file=sys.stderr,
        )
        return 1

    if target.is_symlink():
        target.unlink()
    elif target.exists():
        if not target.is_dir():
            print("❌ エラー: V1 の削除対象がディレクトリではありません", file=sys.stderr)
            return 1
        shutil.rmtree(target)
    print(f"✅ V1 互換領域 ({target}) を削除しました")
    print("ℹ️  V2 private config/data は保持されます")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
