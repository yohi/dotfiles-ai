from pathlib import Path
import runpy


SCRIPT = (
    Path(__file__).resolve().parents[1]
    / ".claude/skills/apm-updater/scripts/check_updates.py"
)


def test_update_detector_reads_version_from_plugin_definition():
    detect = runpy.run_path(str(SCRIPT))["detect"]
    records = detect(
        'x-opencode:\n'
        '  plugins:\n'
        '    "@yohi/akane":\n'
        '      version: "3.0.1"\n'
        '      options:\n'
        '        enabled: true\n'
        '    opencode-vibeguard:\n'
        '      version: latest\n'
        '    superpowers:\n'
        '      version: "git+https://github.com/obra/superpowers.git#v7.0.2"\n'
    )

    assert [(item["name"], item["current"]) for item in records] == [
        ("@yohi/akane", "3.0.1"),
        ("opencode-vibeguard", "latest"),
    ]
