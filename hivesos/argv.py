# SPDX-License-Identifier: AGPL-3.0-or-later
"""Argument lists and child environments for the provider CLIs, HIVESOS.md sections 4, 4.1 and 7.4.

Every provider call is a command-line tool run under the owner's own login, as an argument list and never through
a shell. No code here, or anywhere in hivesos/, calls a model API or holds an API key: tests/test_cli_only.py
enforces it, and the child environment is stripped of every credential and routing variable.

Each flag, enum and variable below was read from the installed client's help or from the official documentation
on 2026-12-02 (Claude Code 2.1.334, Codex CLI 0.173.0). The sources are the records in docs/api-references/.
Anything those sources do not show is refused, not guessed.
"""
from __future__ import annotations

import os
import re
import uuid
from dataclasses import dataclass
from typing import Mapping, Sequence

TASK_ON_STDIN = "Follow the task given on standard input."
CLAUDE_EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max"})
CLAUDE_PERMISSION_MODES = frozenset({"default", "acceptEdits", "plan", "dontAsk"})  # never bypassPermissions
CLAUDE_OUTPUT_FORMATS = frozenset({"json", "stream-json"})
CODEX_SANDBOXES = frozenset({"read-only", "workspace-write"})  # never danger-full-access
MODEL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@-]*$")
CODEX_EFFORT = re.compile(r"^[a-z][a-z0-9_-]*$")
MIN_CONCURRENCY_CLIENT = (2, 1, 217)

# Credentials and routing that would bill an API account or send traffic elsewhere. Matched case-insensitively
# because Windows environment names are case-insensitive. Each name is a row of the official environment variable
# reference or the authentication page, read on 2026-12-04 (docs/api-references/claude-code-credential-variables.json
# and claude-code-authentication.json). A variable that only holds a region, a project id or a key file path is not listed.
CLAUDE_BILLING = frozenset({
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_AWS_API_KEY", "ANTHROPIC_BASE_URL",
    "ANTHROPIC_AWS_BASE_URL", "ANTHROPIC_BEDROCK_BASE_URL", "ANTHROPIC_BEDROCK_MANTLE_BASE_URL", "ANTHROPIC_GOOGLE_CLOUD_BASE_URL",
    "ANTHROPIC_VERTEX_BASE_URL", "ANTHROPIC_FOUNDRY_API_KEY", "ANTHROPIC_FOUNDRY_AUTH_TOKEN", "ANTHROPIC_FOUNDRY_BASE_URL",
    "ANTHROPIC_FOUNDRY_RESOURCE", "AWS_BEARER_TOKEN_BEDROCK", "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_CODE_OAUTH_REFRESH_TOKEN",
    "ANTHROPIC_PROFILE", "ANTHROPIC_FEDERATION_RULE_ID", "ANTHROPIC_ORGANIZATION_ID", "ANTHROPIC_IDENTITY_TOKEN_FILE",
    "ANTHROPIC_IDENTITY_TOKEN", "ANTHROPIC_CONFIG_DIR",
    "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY", "CLAUDE_CODE_USE_MANTLE",
    "CLAUDE_CODE_USE_ANTHROPIC_AWS", "CLAUDE_CODE_USE_ANTHROPIC_GOOGLE_CLOUD"})
CODEX_BILLING = frozenset({"OPENAI_API_KEY", "CODEX_API_KEY", "CODEX_ACCESS_TOKEN"})
# Variables that override the model or effort the lock chose (documented precedence over --model and --effort).
CLAUDE_IDENTITY = frozenset({"CLAUDE_CODE_EFFORT_LEVEL", "ANTHROPIC_MODEL", "CLAUDE_CODE_SUBAGENT_MODEL",
                             "CLAUDE_CODE_SUBAGENT_MODEL_FORCE", "CLAUDE_CODE_SUBAGENT_EFFORT"})
PROFILE_DIR_VARIABLE = "ANTHROPIC_CONFIG_DIR"
# Section 4.2 item 1: no child gets any provider's credential, routing or override variable, since a child can run the other CLI through its tools.
CHILD_EXCLUSIONS = CLAUDE_BILLING | CODEX_BILLING | CLAUDE_IDENTITY  # moves the Anthropic profile directory (docs/api-references/anthropic-config-directory.json)

class ArgvError(ValueError):
    """A request the documented command line cannot express safely."""


@dataclass(frozen=True)
class ChildEnv:
    env: dict[str, str]
    removed: tuple[str, ...]
    notes: tuple[str, ...]


def _absolute(path: str, what: str) -> str:
    if not isinstance(path, str) or not path or not os.path.isabs(path):
        raise ArgvError(f"{what} must be an absolute path")
    return path


def _model(model: str) -> str:
    if not isinstance(model, str) or not MODEL_ID.match(model):
        raise ArgvError(f"not an exact model id: {model!r}")
    return model


def claude_argv(claude: str, *, model: str, effort: str, permission_mode: str = "default", output_format: str = "stream-json",
                allowed_tools: Sequence[str] = (), disallowed_tools: Sequence[str] = (), safe_mode: bool = False,
                session_id: str | None = None, persist_session: bool = False, add_dirs: Sequence[str] = ()) -> list[str]:
    """A headless Claude Code call. The task text goes on standard input, never into the argument list."""
    effort = str(effort).lower()
    if effort not in CLAUDE_EFFORTS:
        raise ArgvError(f"effort {effort!r} is not one of {sorted(CLAUDE_EFFORTS)}")
    if permission_mode not in CLAUDE_PERMISSION_MODES:
        raise ArgvError(f"permission mode {permission_mode!r} is not allowed")
    if output_format not in CLAUDE_OUTPUT_FORMATS:
        raise ArgvError(f"output format {output_format!r} is not one of {sorted(CLAUDE_OUTPUT_FORMATS)}")
    out = [_absolute(claude, "the claude executable"), "-p", TASK_ON_STDIN, "--output-format", output_format]
    if output_format == "stream-json":
        out.append("--verbose")  # the documented stream-json example passes it
    out += ["--model", _model(model), "--effort", effort, "--permission-mode", permission_mode]
    if not persist_session:
        out.append("--no-session-persistence")
    for flag, tools in (("--allowedTools", allowed_tools), ("--disallowedTools", disallowed_tools)):
        if tools:
            if any((not isinstance(t, str)) or not t.strip() or "," in t or "\n" in t for t in tools):
                raise ArgvError(f"bad tool name in {flag}")
            out += [flag, ",".join(tools)]
    if safe_mode:
        out.append("--safe-mode")
    if session_id is not None:
        try:
            ok = str(uuid.UUID(session_id)) == session_id.lower()
        except (ValueError, AttributeError):
            ok = False
        if not ok:
            raise ArgvError("session id must be a UUID")
        out += ["--session-id", session_id]
    for d in add_dirs:
        out += ["--add-dir", _absolute(d, "an added directory")]
    return out


def codex_exec_argv(codex: str, *, model: str, effort: str, sandbox: str, workdir: str, output_schema: str | None = None,
                    last_message_file: str | None = None, ephemeral: bool = True, skip_git_repo_check: bool = False,
                    ignore_user_config: bool = False) -> list[str]:
    """A non-interactive Codex call. The prompt is read from standard input (the documented "-" argument)."""
    effort = str(effort).lower()
    if not CODEX_EFFORT.match(effort):
        raise ArgvError(f"effort {effort!r} is not a plain lowercase word")
    if sandbox not in CODEX_SANDBOXES:
        raise ArgvError(f"sandbox {sandbox!r} is not allowed")
    out = [_absolute(codex, "the codex executable"), "exec", "--json", "-m", _model(model),
           "-c", f'model_reasoning_effort="{effort}"', "--sandbox", sandbox, "-C", _absolute(workdir, "the working directory")]
    if output_schema is not None:
        out += ["--output-schema", _absolute(output_schema, "the output schema")]
    if last_message_file is not None:
        out += ["-o", _absolute(last_message_file, "the last-message file")]
    for flag, on in (("--skip-git-repo-check", skip_git_repo_check), ("--ignore-user-config", ignore_user_config), ("--ephemeral", ephemeral)):
        if on:
            out.append(flag)
    return out + ["-"]


def claude_auth_status_argv(claude: str) -> list[str]:
    """`claude auth status`: the login method as JSON. It reads local state and sends no prompt (docs/api-references/claude-code-auth-status.json)."""
    return [_absolute(claude, "the claude executable"), "auth", "status"]


def codex_login_status_argv(codex: str) -> list[str]:
    """`codex login status`: the active authentication mode as one line (docs/api-references/codex-login-status.json)."""
    return [_absolute(codex, "the codex executable"), "login", "status"]


def version_argv(executable: str) -> list[str]:
    """`<tool> --version` for claude (documented) and codex (in the installed help only, so its result is unverified): docs/api-references/*-version-flag.json."""
    return [_absolute(executable, "the executable"), "--version"]


def _strip(base: Mapping[str, str], names: frozenset[str]) -> tuple[dict[str, str], list[str]]:
    kept, removed = {}, []
    for k, v in base.items():
        if k.upper() in names:
            removed.append(k)
        else:
            kept[k] = v
    return kept, removed


def version_at_least(text: str | None, minimum: tuple[int, int, int] = MIN_CONCURRENCY_CLIENT) -> bool:
    m = re.match(r"^\s*(\d+)\.(\d+)\.(\d+)", text or "")
    return bool(m) and tuple(int(x) for x in m.groups()) >= minimum


def claude_child_env(base: Mapping[str, str], *, client_version: str | None) -> ChildEnv:
    """The environment a Claude Code child gets: no credential, routing, model or effort override of either provider."""
    env, removed = _strip(base, CHILD_EXCLUSIONS)
    notes = []
    if version_at_least(client_version):
        env["CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS"] = "12"
        env["CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH"] = "2"
    else:
        notes.append(f"client {client_version!r} is not known to support the concurrency safeguards (needs 2.1.217 or later): the broker cap is the only limit")
    return ChildEnv(env, tuple(removed), tuple(notes))


def codex_child_env(base: Mapping[str, str]) -> ChildEnv:
    env, removed = _strip(base, CHILD_EXCLUSIONS)
    return ChildEnv(env, tuple(removed), ())


def billing_hazards(base: Mapping[str, str]) -> list[str]:
    """Names in the parent environment that could bill an API account. Preflight blocks on a non-empty result."""
    return sorted(k for k in base if k.upper() in CLAUDE_BILLING | CODEX_BILLING)


def identity_overrides(base: Mapping[str, str]) -> list[str]:
    """Names in the parent environment that would override the locked model or effort."""
    return sorted(k for k in base if k.upper() in CLAUDE_IDENTITY)
