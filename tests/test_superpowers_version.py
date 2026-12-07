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
        dependency_refs = [
            item for item in manifest["dependencies"]["apm"]
            if isinstance(item, str) and item.startswith("obra/superpowers#")
        ]
        self.assertEqual(len(dependency_refs), 1)
        ref = dependency_refs[0]
        version = ref.split("#", 1)[1]
        self.assertRegex(version, r"^v\d+\.\d+\.\d+$")
        native = [
            item for item in manifest["plugin"]
            if isinstance(item, str) and item.startswith(
                "superpowers@git+https://github.com/obra/superpowers.git#")
        ]
        self.assertEqual(native, [
            f"superpowers@git+https://github.com/obra/superpowers.git#{version}"
        ])
        approval = manifest["executables"]["allow"]
        self.assertEqual(
            [key for key in approval if key.startswith("obra/superpowers#")],
            [ref])
        self.assertEqual(set(approval[ref]["hooks"]), {"hooks/hooks.json"})
        self.assertTrue(re.fullmatch(
            r"sha256:[0-9a-f]{64}", approval[ref]["hooks"]["hooks/hooks.json"]))


if __name__ == "__main__":
    unittest.main()
