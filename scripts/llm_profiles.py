"""Stage-specific model profile resolution and reasoning telemetry helpers.

Used by scripts/llm-call.sh to support per-stage reasoning configuration
(e.g. coder_routine, coder_repair, em_diagnosis, coder_corrective),
configurable structured output modes (backend vs prompt-enforced JSON),
and verified reasoning token telemetry without persisting private reasoning text.
"""
from __future__ import annotations

import copy
import json
import os
from typing import Any

VALID_STRUCTURED_MODES = ("backend", "prompt", "auto")


def load_profiles(profiles_path: str) -> dict[str, Any]:
    """Load model-profiles.toml if present; return empty dict on missing file."""
    if not profiles_path or not os.path.isfile(profiles_path):
        return {}
    import tomllib

    with open(profiles_path, "rb") as f:
        data = tomllib.load(f)
    return data if isinstance(data, dict) else {}


def _merge_profile(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(base)
    for k, v in override.items():
        if k in ("stages", "roles"):
            continue
        if k == "extra_body" and isinstance(v, dict) and isinstance(merged.get("extra_body"), dict):
            merged["extra_body"] = {**merged["extra_body"], **v}
        else:
            merged[k] = copy.deepcopy(v)
    return merged


def resolve_profile(
    all_profiles: dict[str, Any],
    model: str,
    role: str = "",
    stage: str = "",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Resolve effective profile for (model, role, stage).

    Precedence:
      1. [model] top-level defaults
      2. [model.roles.<role>] if present
      3. [model.stages.<stage>] if present

    Returns (effective_profile, stage_override_dict).
    """
    raw = all_profiles.get(model, {})
    if not isinstance(raw, dict):
        return {}, {}

    effective = {k: copy.deepcopy(v) for k, v in raw.items() if k not in ("stages", "roles")}

    roles = raw.get("roles")
    if role and isinstance(roles, dict) and isinstance(roles.get(role), dict):
        effective = _merge_profile(effective, roles[role])

    stage_override: dict[str, Any] = {}
    stages = raw.get("stages")
    if stage and isinstance(stages, dict) and isinstance(stages.get(stage), dict):
        stage_override = copy.deepcopy(stages[stage])
        effective = _merge_profile(effective, stage_override)

    return effective, stage_override


def reasoning_requested(profile: dict[str, Any]) -> bool:
    """True when the resolved profile requests active reasoning/thinking."""
    if bool(profile.get("enable_thinking", False)):
        return True
    budget = profile.get("thinking_budget")
    if isinstance(budget, int) and not isinstance(budget, bool) and budget > 0:
        return True
    effort = profile.get("reasoning_effort")
    if isinstance(effort, str) and effort.strip().lower() not in ("", "none", "off", "false", "0"):
        return True
    return False


def resolve_structured_output_mode(
    schema_path: str,
    profile: dict[str, Any],
    cli_mode: str = "",
    env_mode: str = "",
) -> str:
    """Return effective structured output mode: 'none', 'backend', or 'prompt'.

    Precedence: cli_mode > env_mode > profile['structured_output'] > 'backend'.
    When mode is 'auto': selects 'prompt' if reasoning is requested, else 'backend'.
    """
    if not schema_path:
        return "none"
    chosen = (cli_mode or env_mode or str(profile.get("structured_output") or "") or "backend").strip().lower()
    if chosen not in VALID_STRUCTURED_MODES:
        raise ValueError(
            f"invalid structured_output mode {chosen!r}; expected one of {', '.join(VALID_STRUCTURED_MODES)}"
        )
    if chosen == "auto":
        return "prompt" if reasoning_requested(profile) else "backend"
    return chosen


def build_request_body(
    *,
    model: str,
    system: str,
    user: str,
    profile: dict[str, Any],
    stage_override: dict[str, Any],
    env_max_output: str = "",
    schema_path: str = "",
    structured_mode: str = "none",
) -> dict[str, Any]:
    """Build OpenAI-compatible chat/completions request payload."""
    stage_max = stage_override.get("max_output_tokens")
    env_max = int(env_max_output) if (env_max_output and env_max_output.isdigit()) else 0
    if isinstance(stage_max, int) and not isinstance(stage_max, bool) and stage_max > 0:
        max_tokens = stage_max
    elif env_max > 0:
        max_tokens = env_max
    else:
        max_tokens = int(profile.get("max_output_tokens", 8192))

    body: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "temperature": profile.get("temperature", 0.2),
        "stream": False,
        "enable_thinking": bool(profile.get("enable_thinking", False)),
        "max_tokens": max_tokens,
    }

    effort = profile.get("reasoning_effort")
    if isinstance(effort, str) and effort.strip():
        body["reasoning_effort"] = effort.strip()

    budget = profile.get("thinking_budget")
    if isinstance(budget, int) and not isinstance(budget, bool) and budget >= 0:
        body["thinking_budget"] = budget

    extra = profile.get("extra_body")
    if isinstance(extra, dict) and extra:
        body.update(extra)

    if schema_path and structured_mode == "backend":
        with open(schema_path) as sf:
            schema = json.load(sf)
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "output", "strict": True, "schema": schema},
        }

    return body


def extract_reasoning_telemetry(resp: dict[str, Any] | None) -> tuple[int | None, bool]:
    """Extract (reasoning_tokens, reasoning_verified) from backend response.

    Never returns reasoning_verified=True without explicit backend token evidence
    (reasoning_tokens > 0). Never inspects or persists private reasoning text.
    """
    if not isinstance(resp, dict):
        return None, False
    usage = resp.get("usage")
    if not isinstance(usage, dict):
        return None, False

    candidates: list[Any] = []
    details = usage.get("completion_tokens_details")
    if isinstance(details, dict):
        candidates.append(details.get("reasoning_tokens"))
    out_details = usage.get("output_tokens_details")
    if isinstance(out_details, dict):
        candidates.append(out_details.get("reasoning_tokens"))
    candidates.append(usage.get("reasoning_tokens"))

    for val in candidates:
        if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
            return val, val > 0
    return None, False
