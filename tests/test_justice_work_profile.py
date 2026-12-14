"""Work Justice role routing contract; no network or live model calls."""
from pathlib import Path
import json

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def _config():
    text = (ROOT / "opencode/justice.source.jsonc").read_text(encoding="utf-8")
    return json.loads("\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("//")
    ))


def _expand(ref, aliases, seen=()):
    if not ref.startswith("@"):
        return [ref]
    name = ref[1:]
    assert name not in seen
    spec = aliases[name]
    return [
        model
        for candidate in (spec["models"] if "models" in spec else [spec["model"]])
        for model in _expand(candidate, aliases, (*seen, name))
    ]


def test_work_justice_requests_are_bedrock_only():
    config = _config()
    manifest = yaml.safe_load((ROOT / "apm.yml").read_text(encoding="utf-8"))
    work = config["profiles"]["work"]
    aliases = {**config["modelAliases"], **work["modelAliases"]}
    whitelist = {
        "amazon-bedrock/" + model
        for model in manifest["provider"]["amazon-bedrock"]["whitelist"]
    }
    assert whitelist == {
        "amazon-bedrock/global.anthropic.claude-sonnet-5-5",
        "amazon-bedrock/global.anthropic.claude-opus-5-5",
        "amazon-bedrock/global.anthropic.claude-haiku-5-5",
        "amazon-bedrock/global.openai.gpt-6-luna",
        "amazon-bedrock/global.openai.gpt-6.1-terra",
        "amazon-bedrock/global.openai.gpt-6.2-sol",
    }
    assert config["activeProfile"] == "standard"
    assert manifest["x-runtime-profiles"]["work"]["providers"]["enabled"] == ["amazon-bedrock"]
    assert set(work) == {"modelAliases"}
    used = set()
    for request in config["requests"].values():
        agent = config["agents"][request["agent"]]
        category = config["categories"][request["category"]]
        policy = config["policy"]["agents"][request["agent"]]
        assert request["category"] in agent["categories"]
        assert request["category"] in policy["categories"]
        for ref in (agent["model"], category["model"]):
            candidates = _expand(ref, aliases)
            assert candidates and len(candidates) == len(set(candidates))
            assert set(candidates) <= whitelist
            used.update(candidates)
            assert set(candidates) <= set(policy["models"])
            for model in candidates:
                assert config["policy"]["models"][model]["billingRef"] == "work-bedrock"
    assert used == whitelist
    controller = config["requests"]["controller"]
    assert not controller["allowFallback"]
    assert _expand(config["categories"][controller["category"]]["model"], aliases) == [
        manifest["x-runtime-profiles"]["work"]["models"]["default"]
    ]


def test_work_does_not_replace_personal_role_chains():
    config = _config()
    for name in ("standard", "ollama-first", "openai-first", "economy",
                 "ollama", "openai", "claude-agent"):
        overlay = config["profiles"].get(name, {})
        aliases = {**config["modelAliases"], **overlay.get("modelAliases", {})}
        for category in config["categories"].values():
            assert all(not model.startswith("amazon-bedrock/")
                       for model in _expand(category["model"], aliases))


def test_projected_justice_profiles_and_freedom_bindings():
    import runpy
    import sys
    sys.path.insert(0, str(ROOT / "_scripts"))
    from justice_profile import render_justice, ROLE_AGENTS
    from profile_resolver import ProfileError, resolve_profile
    contract = runpy.run_path(str(ROOT / "_scripts/generate-config.py"))
    manifest = contract["load_manifest"](ROOT / "apm.yml")
    source = (ROOT / "opencode/justice.source.jsonc").read_bytes()
    freedom_pin = next(item for item in manifest["plugin"] if item.startswith("@yohi/freedom@"))
    justice_pin = next(item for item in manifest["plugin"] if item.startswith("@yohi/justice@"))
    for name in ("personal", "work"):
        profile = resolve_profile(manifest, name)
        host = contract["render_profile_host_config"](manifest, name)
        data = render_justice(source, profile, host)
        assert data == render_justice(source, profile, host)
        result = json.loads(data)
        assert result["activeProfile"] == ("work" if name == "work" else "standard")
        assert set(result["profiles"]) == {result["activeProfile"]}
        assert set(result["policy"]["models"])
        assert all(model.split("/", 1)[0] in profile.providers for model in result["policy"]["models"])
        assert set(result["requests"]) == set(ROLE_AGENTS)
        for role, agent in ROLE_AGENTS.items():
            req = result["requests"][role]
            assert req["agent"] == agent
            category = req["category"]
            assert result["categories"][category]["agent"] == agent
            assert category in result["policy"]["agents"][agent]["categories"]
        assert result["requests"]["controller"]["allowFallback"] is False
        assert result["requests"]["librarian"]["agent"] == "explore"
        assert freedom_pin in host["plugins"]
        justice = next(item for item in host["plugins"] if isinstance(item, dict)
                       and item["package"] == justice_pin)
        delegation = justice["options"]["delegation"]
        assert delegation["enabled"] is True
        expected = {
            "explorer": "freedom/meyrin",
            "implementer": "freedom/kira",
            "task-reviewer": "freedom/andrew",
            "final-reviewer": "freedom/andrew",
        }
        for role, agent in expected.items():
            ids = delegation["roles"].get(role, role)
            ids = [ids] if isinstance(ids, str) else ids
            assert ids
            assert all(result["requests"][request_id]["agent"] == agent for request_id in ids)

        other_plugins = [item for item in host["plugins"] if item != freedom_pin]
        for future in ("@yohi/freedom@99.0.0", {"package": "@yohi/freedom@99.0.1"}):
            assert render_justice(source, profile, {**host, "plugins": [*other_plugins, future]}) == data
        for invalid in ([], ["@yohi/freedom-extra@99.0.0"], ["@other/freedom@99.0.0"],
                        ["@yohi/freedom@"], ["@yohi/freedom"], [{"package": None}]):
            with pytest.raises(ProfileError, match="Freedom is required"):
                render_justice(source, profile, {**host, "plugins": [*other_plugins, *invalid]})


def test_disabled_personal_subscription_routes_absent():
    config = _config()
    excluded = ("custom-opencode-go/", "custom-command-code/")
    assert not {"goto-kimi", "goto-glm", "command-kimi", "command-deepseek"} & config["modelAliases"].keys()
    assert all(not any(part in model for part in excluded) for model in config["policy"]["models"])
    for agent in config["policy"]["agents"].values():
        assert all(not any(part in model for part in excluded) for model in agent["models"])
    for name in ("standard", *config["profiles"]):
        aliases = {**config["modelAliases"], **config["profiles"].get(name, {}).get("modelAliases", {})}
        for category in config["categories"].values():
            assert all(not any(part in model for part in excluded)
                       for model in _expand(category["model"], aliases))
