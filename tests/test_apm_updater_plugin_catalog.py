from pathlib import Path
import runpy

import yaml

SCRIPT = (
    Path(__file__).resolve().parents[1]
    / ".claude/skills/apm-updater/scripts/check_updates.py"
)


def test_update_detector_reads_version_from_plugin_definition():
    detect = runpy.run_path(str(SCRIPT))["detect"]
    manifest_path = SCRIPT.parents[4] / "apm.yml"
    manifest = yaml.safe_load(manifest_path.read_text(encoding="utf-8"))
    akane_version = manifest["x-opencode"]["plugins"]["@yohi/akane"]["version"]
    superpowers_version = manifest["x-opencode"]["plugins"]["superpowers"]["version"]
    records = detect(
        'x-opencode:\n'
        '  plugins:\n'
        '    "@yohi/akane":\n'
        f'      version: "{akane_version}"\n'
        '      options:\n'
        '        enabled: true\n'
        '    opencode-vibeguard:\n'
        '      version: latest\n'
        f'    superpowers:\n      version: "{superpowers_version}"\n'
    )

    assert [(item["name"], item["current"]) for item in records] == [
        ("@yohi/akane", akane_version),
        ("opencode-vibeguard", "latest"),
    ]
