"""Work Justice role routing contract; no network or live model calls."""
from pathlib import Path
import json

import yaml

ROOT = Path(__file__).resolve().parents[1]


def _config():
    text = (ROOT / "opencode/justice.jsonc").read_text(encoding="utf-8")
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
