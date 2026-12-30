"""Keep the APM and native OpenCode Superpowers releases aligned."""
from pathlib import Path
import re
import unittest

import yaml


class SuperpowersVersionTests(unittest.TestCase):
    def test_apm_and_native_plugin_use_same_release(self):
        manifest = yaml.safe_load(
            (Path(__file__).resolve().parents[1] / "apm.yml").read_text(
                encoding="utf-8"))
        dependencies = [
            item for item in manifest["dependencies"]["apm"]
            if (
                isinstance(item, dict)
                and item.get("git") == "https://github.com/obra/superpowers.git"
                and item.get("targets") == ["opencode"]
            )
        ]
        self.assertEqual(len(dependencies), 1)
        dependency = dependencies[0]
        version = dependency["ref"]
        self.assertRegex(version, r"^v\d+\.\d+\.\d+$")
        native = [
            item for item in manifest["x-opencode"]["plugins"]["packages"]
            if isinstance(item, str) and item.startswith(
                "superpowers@git+https://github.com/obra/superpowers.git#")
        ]
        self.assertEqual(native, [
            f"superpowers@git+https://github.com/obra/superpowers.git#{version}"
        ])
        approval = manifest["executables"]["allow"]
        approval_key = "obra/superpowers"
        self.assertIn(approval_key, approval)
        self.assertEqual(set(approval[approval_key]["hooks"]), {
            "hooks/hooks.json", "hooks/hooks-cursor.json",
        })
        self.assertTrue(re.fullmatch(
            r"sha256:[0-9a-f]{64}",
            approval[approval_key]["hooks"]["hooks/hooks.json"],
        ))


if __name__ == "__main__":
    unittest.main()
