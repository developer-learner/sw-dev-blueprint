#!/usr/bin/env bash
# llm-call.sh — D-53: the pipeline speaks to models over bare HTTP.
#
# One completion per call, no harness: the shell owns all procedure, files,
# and state; the model only ever answers one question. This replaces the
# containerized `opencode run` path (D-40/D-52), whose seams — attach
# protocol, agent modes, version pins, config mounts — produced every
# failure of the first three supervised runs and zero of the catches.
#
# Usage: llm-call.sh <role> <system-prompt-file> [--schema <json-schema-file>]
#                    [--max-time <seconds>]
#   - user prompt is read from STDIN
#   - the model's content is printed on STDOUT (markdown fences stripped)
#   - --schema constrains the response to a JSON schema (LM Studio
#     structured output); best-effort — if the server rejects the schema,
#     the call retries unconstrained and the downstream gate still validates.
#
# Exit status (D-299): 0 a usable reply; 65 a reply arrived but is unusable
# (empty, reasoning only), which is the model's fault; anything else means there
# was no reply to judge (server down, dropped, timed out, HTTP error, no model
# mapped), which is not.
#
# Model mapping (D-41, unchanged in spirit): never recorded in this repo.
# The CEO maps roles to models in ~/.config/sw-dev-blueprint/models.env:
#     SWBP_EM_MODEL=<id as served by the local endpoint>
#     SWBP_CODER_MODEL=<id>
# Environment variables of the same names override the file.
# No mapping for the requested role = hard halt (D-52: no silent fallback).
set -euo pipefail

ROLE="${1:?usage: llm-call.sh <role> <system-prompt-file> [--schema f] [--max-time s] [--expect-model id] [--stage s] [--structured-output mode]}"
SYS_FILE="${2:?system prompt file required}"
shift 2
SCHEMA=""
MAX_TIME=1800
EXPECT_MODEL=""
STAGE="${SWBP_LLM_STAGE:-}"
STRUCTURED_MODE=""
while [ $# -gt 0 ]; do
  case "$1" in
    --schema)   SCHEMA="${2:?}"; shift 2 ;;
    --max-time) MAX_TIME="${2:?}"; shift 2 ;;
    --expect-model) EXPECT_MODEL="${2:?}"; shift 2 ;;
    --stage)    STAGE="${2:?}"; shift 2 ;;
    --structured-output) STRUCTURED_MODE="${2:?}"; shift 2 ;;
    *) echo "llm-call: unknown arg $1" >&2; exit 2 ;;
  esac
done
[ -f "$SYS_FILE" ] || { echo "llm-call FAIL: system prompt not found: $SYS_FILE" >&2; exit 1; }
[ -z "$SCHEMA" ] || [ -f "$SCHEMA" ] || { echo "llm-call FAIL: schema not found: $SCHEMA" >&2; exit 1; }

CFG="$HOME/.config/sw-dev-blueprint/models.env"
VAR="SWBP_$(printf '%s' "$ROLE" | tr '[:lower:]' '[:upper:]')_MODEL"
_PRE_HOST="${SANDBOX_LLM_HOST:-}"
_PRE_PORT="${SANDBOX_LLM_PORT:-}"
if [ -z "${!VAR:-}" ] && [ -f "$CFG" ]; then
  # shellcheck disable=SC1090
  . "$CFG"
fi
[ -n "$_PRE_HOST" ] && SANDBOX_LLM_HOST="$_PRE_HOST"
[ -n "$_PRE_PORT" ] && SANDBOX_LLM_PORT="$_PRE_PORT"
MODEL="${!VAR:-}"
[ -n "$MODEL" ] || {
  echo "llm-call FAIL: no model mapped for role '$ROLE' — set $VAR in $CFG (or export it). No silent fallback (D-52/D-53)." >&2
  exit 1
}

: "${SANDBOX_LLM_HOST:=localhost}"
: "${SANDBOX_LLM_PORT:=1234}"
URL="http://$SANDBOX_LLM_HOST:$SANDBOX_LLM_PORT/v1/chat/completions"

# Read user prompt from stdin into a tempfile BEFORE the heredoc — stdin and
# heredoc both compete for fd 0, so the piped content must be captured first.
# Linux caps a single env-var string at ~128 KB; large contexts (all frozen
# tests, a big ERD) would die on E2BIG. Passing via file removes the ceiling.
USER_FILE="$(mktemp -t swbp-user-XXXXXX)"
trap 'rm -f "$USER_FILE"' EXIT
cat > "$USER_FILE"

PROFILES="$HOME/.config/sw-dev-blueprint/model-profiles.toml"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

SWBP_LLM_URL="$URL" SWBP_LLM_MODEL="$MODEL" SWBP_LLM_SYS="$SYS_FILE" \
SWBP_LLM_SCHEMA="$SCHEMA" SWBP_LLM_MAXTIME="$MAX_TIME" SWBP_LLM_ROLE="$ROLE" \
SWBP_LLM_USER_FILE="$USER_FILE" SWBP_LLM_PROFILES="$PROFILES" \
SWBP_LLM_EXPECT_MODEL="$EXPECT_MODEL" SWBP_LLM_STAGE="$STAGE" \
SWBP_LLM_STRUCTURED_CLI="$STRUCTURED_MODE" SWBP_LLM_SCRIPT_DIR="$SCRIPT_DIR" \
python3 - <<'PYEOF'
from __future__ import annotations
import http.client
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from typing import NoReturn

sys.path.insert(0, os.environ["SWBP_LLM_SCRIPT_DIR"])
import llm_profiles

url = os.environ["SWBP_LLM_URL"]
model = os.environ["SWBP_LLM_MODEL"]
role = os.environ["SWBP_LLM_ROLE"]
stage = (os.environ.get("SWBP_LLM_STAGE") or "").strip()
structured_cli = (os.environ.get("SWBP_LLM_STRUCTURED_CLI") or "").strip()
structured_env = (os.environ.get("SWBP_LLM_STRUCTURED_OUTPUT") or "").strip()
max_time = int(os.environ["SWBP_LLM_MAXTIME"])
system = open(os.environ["SWBP_LLM_SYS"]).read()
schema_path = os.environ.get("SWBP_LLM_SCHEMA") or ""
user = open(os.environ["SWBP_LLM_USER_FILE"]).read()
profiles_path = os.environ.get("SWBP_LLM_PROFILES") or ""
meta_out = os.environ.get("SWBP_LLM_META_OUT") or ""
telemetry_out = os.environ.get("SWBP_LLM_TELEMETRY_OUT") or ""
call_start_ns = time.monotonic_ns()
call_ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _extract_tokens(resp: dict | None) -> tuple[str, str, str]:
    if not isinstance(resp, dict):
        return "", "", ""
    usage = resp.get("usage")
    if not isinstance(usage, dict):
        return "", "", ""
    def _val(key: str) -> str:
        v = usage.get(key)
        return str(v) if isinstance(v, int) and not isinstance(v, bool) else ""
    return _val("prompt_tokens"), _val("completion_tokens"), _val("total_tokens")


def _extract_prompt_ms(resp: dict | None) -> str:
    """Return server-reported prompt-processing time in ms when available."""
    if not isinstance(resp, dict):
        return ""
    timings = resp.get("timings")
    if isinstance(timings, dict):
        v = timings.get("prompt_ms")
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0:
            return f"{v:.1f}"
    return ""


def _extract_ttft_ms(resp: dict | None) -> str:
    """Return actual TTFT in ms only when explicitly reported; never alias prompt_ms."""
    if not isinstance(resp, dict):
        return ""
    for container in (resp, resp.get("timings"), resp.get("usage")):
        if isinstance(container, dict):
            v = container.get("ttft_ms")
            if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0:
                return f"{v:.1f}"
    return ""


# Load model profile (settings from model-profiles.toml override defaults,
# with optional per-role and per-stage overrides).
profile: dict = {}
stage_override: dict = {}
if profiles_path and os.path.isfile(profiles_path):
    try:
        all_profiles = llm_profiles.load_profiles(profiles_path)
        profile, stage_override = llm_profiles.resolve_profile(
            all_profiles, model, role=role, stage=stage
        )
        if profile:
            suffix = f" stage='{stage}'" if stage_override else ""
            print(f"llm-call: loaded profile for '{model}'{suffix}", file=sys.stderr)
    except Exception as e:
        print(f"llm-call: warning: could not read {profiles_path}: {e}",
              file=sys.stderr)

try:
    structured_mode = llm_profiles.resolve_structured_output_mode(
        schema_path, profile, cli_mode=structured_cli, env_mode=structured_env
    )
except ValueError as e:
    sys.exit(f"llm-call FAIL: {e}")

req_enable_thinking = bool(profile.get("enable_thinking", False))
req_reasoning_effort = (
    profile["reasoning_effort"].strip()
    if isinstance(profile.get("reasoning_effort"), str) and profile["reasoning_effort"].strip()
    else ""
)
req_thinking_budget = (
    profile["thinking_budget"]
    if isinstance(profile.get("thinking_budget"), int)
    and not isinstance(profile.get("thinking_budget"), bool)
    and profile["thinking_budget"] >= 0
    else None
)


def write_telemetry(
    outcome: str,
    resp: dict | None = None,
    finish_reason: str = "",
) -> None:
    """Persist call metadata without prompt, reply, or private reasoning contents (#25)."""
    latency_ms = max(0, (time.monotonic_ns() - call_start_ns) // 1_000_000)
    served_model = (resp.get("model") or "") if isinstance(resp, dict) else ""
    call_id = (resp.get("id") or "") if isinstance(resp, dict) else ""
    prompt_tokens, completion_tokens, total_tokens = _extract_tokens(resp)
    reasoning_tokens, reasoning_verified = llm_profiles.extract_reasoning_telemetry(resp)
    prompt_ms = _extract_prompt_ms(resp)
    ttft_ms = _extract_ttft_ms(resp)
    if meta_out:
        try:
            with open(meta_out, "w") as f:
                f.write(f"model={served_model}\n")
                f.write(f"call_id={call_id}\n")
                f.write(f"role={role}\n")
                f.write(f"stage={stage}\n")
                f.write(f"structured_output_mode={structured_mode}\n")
                f.write(f"requested_enable_thinking={'true' if req_enable_thinking else 'false'}\n")
                f.write(f"requested_reasoning_effort={req_reasoning_effort}\n")
                f.write(f"requested_thinking_budget={'' if req_thinking_budget is None else req_thinking_budget}\n")
                f.write(f"reasoning_tokens={'' if reasoning_tokens is None else reasoning_tokens}\n")
                f.write(f"reasoning_verified={'true' if reasoning_verified else 'false'}\n")
                f.write(f"outcome={outcome}\n")
                f.write(f"finish_reason={finish_reason}\n")
                f.write(f"latency_ms={latency_ms}\n")
                f.write(f"prompt_ms={prompt_ms}\n")
                f.write(f"ttft_ms={ttft_ms}\n")
                f.write(f"prompt_tokens={prompt_tokens}\n")
                f.write(f"completion_tokens={completion_tokens}\n")
                f.write(f"total_tokens={total_tokens}\n")
        except OSError as exc:
            print(f"llm-call: warning: could not write meta {meta_out}: {exc}", file=sys.stderr)
    if telemetry_out:
        record = {
            "ts": call_ts,
            "role": role,
            "stage": stage or None,
            "structured_output_mode": structured_mode,
            "requested_model": model,
            "model": served_model or None,
            "call_id": call_id or None,
            "outcome": outcome,
            "finish_reason": finish_reason or None,
            "requested_enable_thinking": req_enable_thinking,
            "requested_reasoning_effort": req_reasoning_effort or None,
            "requested_thinking_budget": req_thinking_budget,
            "reasoning_tokens": reasoning_tokens,
            "reasoning_verified": reasoning_verified,
            "latency_ms": latency_ms,
            "prompt_ms": float(prompt_ms) if prompt_ms else None,
            "ttft_ms": float(ttft_ms) if ttft_ms else None,
            "prompt_tokens": int(prompt_tokens) if prompt_tokens else None,
            "completion_tokens": int(completion_tokens) if completion_tokens else None,
            "total_tokens": int(total_tokens) if total_tokens else None,
        }
        try:
            parent = os.path.dirname(telemetry_out)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(telemetry_out, "a") as f:
                f.write(json.dumps(record, sort_keys=True) + "\n")
        except OSError as exc:
            print(f"llm-call: warning: could not append telemetry {telemetry_out}: {exc}", file=sys.stderr)

def call(body: dict) -> dict:
    req = urllib.request.Request(
        url, json.dumps(body).encode(), {"Content-Type": "application/json"}
    )
    # Just inside the caller's own limit, so that a slow call is recorded here
    # and not cut off without a trace.
    with urllib.request.urlopen(req, timeout=max(1, max_time - 5)) as r:
        reply = json.load(r)
    if not isinstance(reply, dict):
        raise ValueError("the reply is not a JSON object")
    return reply


def error_text(e: urllib.error.HTTPError) -> str:
    """One line: an error page must not push the fault's name out of the log's end."""
    return " ".join(e.read()[:500].decode(errors="replace").split())


def no_reply(outcome: str, why: str) -> NoReturn:
    """The server gave nothing to judge: record it and say which fault it was."""
    write_telemetry(outcome)
    sys.exit(f"llm-call FAIL: {why}")


def unusable(outcome: str, why: str) -> NoReturn:
    """A reply arrived, and the model's part of it cannot be used."""
    write_telemetry(outcome, resp, finish_reason)
    print(f"llm-call FAIL: {why}", file=sys.stderr)
    sys.exit(65)

body = llm_profiles.build_request_body(
    model=model,
    system=system,
    user=user,
    profile=profile,
    stage_override=stage_override,
    env_max_output=os.environ.get("SWBP_MAX_OUTPUT") or "",
    schema_path=schema_path,
    structured_mode=structured_mode,
)

try:
    try:
        resp = call(body)
    except urllib.error.HTTPError as e:
        err_body = error_text(e)
        if "response_format" in body:
            print(f"llm-call: schema-constrained request rejected by server "
                  f"({e.code}: {err_body}); retrying unconstrained — downstream "
                  f"gate still validates", file=sys.stderr)
            body.pop("response_format", None)
            try:
                resp = call(body)
            except urllib.error.HTTPError as e2:
                no_reply("http_error", f"unconstrained retry also rejected — HTTP {e2.code} from {url}: {error_text(e2)}")
        else:
            no_reply("http_error", f"HTTP {e.code} from {url}: {err_body}")
except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
    reason = getattr(e, "reason", None) or e
    if isinstance(reason, TimeoutError):
        no_reply("timeout", f"no answer from {url} within {max_time}s — the model server is hung, overloaded, "
                 f"or still loading the model.")
    if isinstance(e, urllib.error.URLError):
        no_reply("unreachable", f"cannot reach {url} ({reason}) — is the local "
                 f"LLM server running? Halting, not proceeding (Hard Rule 4).")
    no_reply("dropped", f"the model server dropped the connection during the call "
             f"({type(e).__name__}: {e}) — did it crash or unload the model? ({url})")
except ValueError as e:
    no_reply("bad_response", f"the server at {url} did not answer with a chat completion ({e}).")

try:
    msg = resp["choices"][0]["message"]
    finish_reason = resp["choices"][0].get("finish_reason", "unknown")
    if not isinstance(msg.get("content") or "", str):
        raise TypeError("content is not text")
except (KeyError, IndexError, TypeError, AttributeError):
    no_reply("bad_response", f"the server at {url} did not answer with a chat completion: "
             f"{json.dumps(resp)[:300]}")
# Surface WHY generation ended on stderr (lands in the caller's log file):
# 'stop' = the model finished naturally, 'length' = cut off by the token
# budget. Downstream parsers use this to distinguish "complete reply that
# merely forgot a trailing sentinel" from a truncated one (testchat M7 T3).
print(f"llm-call: finish_reason={finish_reason}",
      file=sys.stderr)
content = (msg.get("content") or "").strip()
reasoning = str(msg.get("reasoning_content") or "").strip()
if not content and reasoning:
    unusable("reasoning_only", f"model '{model}' for role '{role}' returned "
             f"reasoning but no content — this model/backend fails Hard Rule 1 (a seat must "
             f"return its artifact as content); fix its profile or run scripts/seat-check.sh.")
if not content:
    unusable("empty_content", f"empty content from model '{model}'.")

# Seat verification (--expect-model): when the caller names the model the
# seat must answer with, the server's own "model" field is the claim to
# check. A mismatch means the mapped seat model is NOT the one serving —
# e.g. the server reloaded a different default (D-62 drift) or the mapping
# points at an id the server aliases. Fail closed: proceeding on the wrong
# seat is how mid-run confusion starts. A server that does not report a
# model id cannot be verified — warn and continue (the reply checks above
# still run).
expect_model = os.environ.get("SWBP_LLM_EXPECT_MODEL")
if expect_model:
    served = resp.get("model")
    if not served:
        print(f"llm-call: warning: cannot verify seat model — server did "
              f"not report 'model'; expected {expect_model}", file=sys.stderr)
    elif served != expect_model:
        write_telemetry("seat_mismatch", resp, finish_reason)
        sys.exit(f"llm-call FAIL: seat mismatch — server answered with model "
                 f"'{served}', expected '{expect_model}' for role '{role}'. "
                 f"The mapped seat model is not the one serving; check the "
                 f"loaded model / model mapping before proceeding.")

if profile.get("strip_think_tags", True):
    # LEADING block only — that is the shape of leaked reasoning. A global
    # strip corrupts replies whose CODE legitimately contains think-tag
    # literals (D-59, found via testchat M7: edit blocks quoting frontend
    # think-handling were eaten mid-anchor).
    content = re.sub(r"\A\s*<think>.*?</think>\s*", "", content, flags=re.DOTALL).strip()
    if not content:
        unusable("think_only", f"content was only a <think> block from model '{model}'.")

# Strip a single wrapping markdown fence if present (local models add them).
# Anchored ^...$ matching missed replies wrapped in prose ("Here is the
# plan:") — but a global strip would corrupt replies whose content
# legitimately contains fence literals (the D-59 think-tag class), so strip
# only when the reply carries exactly one fence pair, anywhere in it.
if content.count("```") == 2:
    m = re.search(r"```[a-zA-Z0-9_-]*\n(.*?)\n```", content, re.DOTALL)
    if m:
        content = m.group(1)

# T7 M1 (D-174) + #25: provenance and usage/latency telemetry sidecar.
# The response envelope's OWN "model", "id", "usage", and optional "timings"
# fields are persisted without prompt or reply contents.
write_telemetry("ok", resp, finish_reason)

sys.stdout.write(content)
PYEOF
