"""Pure Justice configuration projection for the selected runtime profile."""
from __future__ import annotations

import json
from typing import Any

from profile_resolver import ProfileError, RuntimeProfile

SOURCE = "opencode/justice.source.jsonc"
ACTIVE = "justice.jsonc"
MAX_JUSTICE = 256 * 1024

# Request IDs are shared across environments; Freedom only supplies execution roles.
ANDREW_AGENT = "freedom/andrew"
ROLE_AGENTS = {
    "controller": "general",
    "architect": "freedom/athrun",
    "planner": "freedom/lacus",
    "plan-reviewer": ANDREW_AGENT,
    "implementer": "freedom/kira",
    "complex-implementer": "freedom/kira",
    "debugger": "freedom/mu",
    "reviewer": ANDREW_AGENT,
    "spec-reviewer": ANDREW_AGENT,
    "explorer": "freedom/meyrin",
    "librarian": "explore",
    "mechanical": "freedom/kira",
    "writer": "general",
    "requirements": "freedom/cagalli",
    "final-reviewer": ANDREW_AGENT,
    "evidence-research": "freedom/erica",
}
AGENT_DEFAULTS = {
    "general": "controller",
    "freedom/kira": "implementer",
    ANDREW_AGENT: "reviewer",
    "freedom/meyrin": "explorer",
    "explore": "librarian",
    "freedom/athrun": "architect",
    "freedom/lacus": "planner",
    "freedom/mu": "debugger",
    "freedom/cagalli": "requirements",
    "freedom/erica": "evidence-research",
}


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result or key in {"__proto__", "constructor", "prototype"}:
            raise ProfileError("invalid Justice source key")
        result[key] = value
    return result


def _chain(spec, aliases, trail=()):
    if not isinstance(spec, dict):
        raise ProfileError("invalid Justice model specification")
    if set(spec) == {"model"}:
        refs = [spec["model"]]
    elif set(spec) == {"models"} and isinstance(spec["models"], list):
        refs = spec["models"]
    else:
        raise ProfileError("invalid Justice model specification")
    result = []
    for ref in refs:
        if not isinstance(ref, str) or not ref:
            raise ProfileError("invalid Justice model reference")
        if ref.startswith("@"):
            name = ref[1:]
            if name in trail or name not in aliases or len(trail) >= 16:
                raise ProfileError("invalid Justice alias")
            result.extend(_chain(aliases[name], aliases, (*trail, name)))
        else:
            result.append(ref)
    if not result or len(result) > 16 or len(result) != len(set(result)):
        raise ProfileError("invalid Justice candidate chain")
    return result


def _model_spec(models):
    return {"model": models[0]} if len(models) == 1 else {"models": models}


def _is_freedom_package(entry: object) -> bool:
    """Check the package identity; its selected version belongs to the SSOT."""
    package = entry.get("package") if isinstance(entry, dict) else entry
    if not isinstance(package, str):
        return False
    name, _, version = package.rpartition("@")
    return name == "@yohi/freedom" and bool(version)


def render_justice(source: bytes, profile: RuntimeProfile, host: dict[str, Any]) -> bytes:
    """Render a flat, environment-specific Global policy, without inactive profiles."""
    try:
        if len(source) > MAX_JUSTICE:
            raise ProfileError("Justice source exceeds size limit")
        cfg = json.loads("\n".join(line for line in source.decode("utf-8").splitlines()
                                   if not line.lstrip().startswith("//")),
                         object_pairs_hook=_unique)
        if cfg["schemaVersion"] != 1 or set(cfg["requests"]) != set(ROLE_AGENTS):
            raise ProfileError("Justice request contract changed")
        selected = "work" if profile.name == "work" else "standard"
        aliases = dict(cfg["modelAliases"])
        if selected == "work":
            overlay = cfg["profiles"]["work"]
            if set(overlay) != {"modelAliases"}:
                raise ProfileError("unsupported Work Justice overlay")
            aliases.update(overlay["modelAliases"])
        candidates = {}
        categories = {}
        requests = {}
        agent_categories: dict[str, list[str]] = {agent: [] for agent in AGENT_DEFAULTS}
        agent_models: dict[str, set[str]] = {agent: set() for agent in AGENT_DEFAULTS}
        for role, agent in ROLE_AGENTS.items():
            old = cfg["requests"][role]
            category = old["category"]
            definition = cfg["categories"][category]
            models = _chain({"model": definition["model"]}, aliases)
            original_agent = old["agent"]
            original_policy = cfg["policy"]["agents"][original_agent]
            if (category in categories or definition["agent"] != original_agent
                    or category not in cfg["agents"][original_agent]["categories"]
                    or category not in original_policy["categories"]
                    or not set(models) <= set(original_policy["models"])):
                raise ProfileError("Justice candidate outside source role policy")
            if type(old["allowFallback"]) is not bool or (role == "controller" and old["allowFallback"]):
                raise ProfileError("invalid Justice fallback policy")
            for model in models:
                provider, sep, model_id = model.partition("/")
                if (not sep or provider not in profile.providers
                        or model in profile.disabled_models):
                    raise ProfileError("Justice candidate outside runtime profile")
                # claude-agent is native and not in the rendered static catalog;
                # retain only the existing known identity (availability unverified).
                if provider == "claude-agent":
                    if model != "claude-agent/sonnet":
                        raise ProfileError("unknown native Justice model")
                elif model_id not in host["providers"].get(provider, {}).get("models", {}):
                    raise ProfileError("Justice candidate absent from host catalog")
                policy = cfg["policy"]["models"][model]
                if (set(policy) != {"billingRef", "availability"}
                        or policy["availability"] not in {"UNKNOWN", "AVAILABLE", "UNAVAILABLE"}):
                    raise ProfileError("invalid Justice model policy")
                candidates[model] = policy
            categories[category] = {**_model_spec(models), "agent": agent}
            requests[role] = {"agent": agent, "category": category,
                              "allowFallback": old["allowFallback"]}
            agent_categories[agent].append(category)
            agent_models[agent].update(models)
        agents = {}
        policy_agents = {}
        for agent, default in AGENT_DEFAULTS.items():
            category = requests[default]["category"]
            models = _chain({k: v for k, v in categories[category].items()
                             if k != "agent"}, {})
            agents[agent] = {**_model_spec(models), "categories": agent_categories[agent]}
            policy_agents[agent] = {"models": sorted(agent_models[agent]),
                                    "categories": agent_categories[agent]}
        result = {
            "schemaVersion": 1,
            "activeProfile": selected,
            "profiles": {selected: {}},
            "agents": agents,
            "categories": categories,
            "requests": requests,
            "policy": {"models": candidates, "agents": policy_agents},
        }
        if not any(_is_freedom_package(item) for item in host["plugins"]):
            raise ProfileError("Freedom is required by the managed Justice agent bindings")
        output = (json.dumps(result, indent=2, sort_keys=True) + "\n").encode("utf-8")
        if len(output) > MAX_JUSTICE:
            raise ProfileError("Justice projection exceeds size limit")
        return output
    except (KeyError, ValueError, TypeError, AttributeError) as exc:
        raise ProfileError("invalid Justice source or host catalog") from exc
