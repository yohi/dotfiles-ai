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


def test_update_detector_reads_inline_plugin_mapping_versions_and_lines():
    detect = runpy.run_path(str(SCRIPT))["detect"]
    records = detect(
        'x-opencode:\n'
        '  plugins:\n'
        '    "@yohi/inline": {version: "1.2.3"}\n'
        '    unscoped: {version: latest, options: {enabled: true}}\n'
    )

    assert [
        (item["name"], item["current"], item["line"]) for item in records
    ] == [
        ("@yohi/inline", "1.2.3", 3),
        ("unscoped", "latest", 4),
    ]


def test_update_detector_reads_legacy_plugin_package_list_versions_and_lines():
    detect = runpy.run_path(str(SCRIPT))["detect"]
    records = detect(
        'x-opencode:\n'
        '  plugins:\n'
        '    packages:\n'
        '      - "@yohi/legacy@2.3.4"\n'
        '      - package: unscoped@latest\n'
        '        options: {enabled: true}\n'
    )

    assert [
        (item["name"], item["current"], item["line"]) for item in records
    ] == [
        ("@yohi/legacy", "2.3.4", 4),
        ("unscoped", "latest", 5),
    ]
