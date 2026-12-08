# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read how each provider CLI is signed in, and refuse anything but the owner's subscription: HIVESOS.md section 4.2 items 2 and 5, RT-27.

Two readings go into one `AuthReading` per provider:
- The mode, from the client's own status command: `claude auth status` (JSON, field authMethod, a documented list of values) and
  `codex login status` (one line of text). The command runs under the child environment, so it reports what a child would use.
- The configuration that can change the mode without showing in it: an `apiKeyHelper` or a credential or routing variable in a Claude
  Code settings file (user, project, local, managed, managed drop-in and the server-managed cache), a saved Anthropic profile (under
  `ANTHROPIC_CONFIG_DIR` when set), and a custom provider, endpoint or API-key login in a Codex layer (user, Unix system, legacy managed
  defaults) or in its requirements file.

Only fixed words ever leave this module: a documented mode, a variable name from `hivesos.argv`, or a key name from a list below.
Nothing the client printed, no file content and no account detail (email, organization, key text) is kept, returned or logged.
`auth.json`, the credential files and every profile file are never opened.

Sources (read live on 2026-12-04, recorded in docs/api-references/): claude-code-auth-status, claude-code-authentication,
claude-code-api-key-helper, claude-code-settings-files, claude-code-credential-variables, claude-code-managed-settings,
anthropic-config-directory, codex-login-status, codex-auth-credentials, codex-config-routing-keys and codex-managed-configuration.

Known limits, each with its upgrade path:
- shortcut: the wording `Logged in using ChatGPT` is an observation of Codex 0.174.0, because the docs give no output format. Any other wording
  reads as blocked. Upgrade: record each new wording with its client version once a documented form exists.
- shortcut: Claude's authMethod list is the documented one. A value outside it reads as unreadable and blocks.
- shortcut: managed policy delivered through macOS managed preferences or the Windows registry is not read, nor is the Codex cloud config
  bundle. Upgrade: read them through the platform adapter. `--settings`, `-c` and `--profile` are command-line options HivesOS builds itself.
- shortcut: a settings `env` entry that overrides the model or effort is not read. Upgrade: check it against `hivesos.argv.CLAUDE_IDENTITY`.
- shortcut: Codex 0.134.0 and later read neither `profile` nor `profiles` in config.toml, and select a profile file only with `--profile`. Both keys
  still block here, which errs on the safe side. Upgrade: drop them once the oldest supported client is 0.134.0.
- shortcut: a profile directory that cannot be listed reads as a saved profile, which is the safe direction.
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Sequence

from hivesos import argv as cli
from hivesos.proctree import WINDOWS, ProcError, start

CLAUDE = "claude-code"  # provider names are the registry's
CODEX = "codex"
TIMEOUT = 30.0
READING_TTL = 60.0  # seconds a clean auth reading is kept (owner decision 2026-12-04)
MAX_OUTPUT = 65536  # bytes kept from each stream
CLAUDE_METHODS = frozenset({"none", "claude.ai", "oauth_token", "api_key", "api_key_helper", "third_party"})  # documented authMethod values
CLAUDE_SUBSCRIPTION = "claude.ai"
CODEX_SUBSCRIPTION = "chatgpt"
CODEX_LINE = "Logged in using ChatGPT"  # observed, not documented
OPENAI_PROVIDER = "openai"  # the documented default model_provider

# Every reason this module can produce, by provider. `is_reason` accepts nothing else, so no other text can be stored as a reason.
MODE_WORDS = {CLAUDE: (CLAUDE_METHODS - {CLAUDE_SUBSCRIPTION}) | {"unreadable"}, CODEX: frozenset({"unreadable", "unrecognised"})}
CONFIG_WORDS = {CLAUDE: frozenset({"apiKeyHelper", "unreadable-settings", "anthropic-profile"}),
                CODEX: frozenset({"model_provider", "openai_base_url", "chatgpt_base_url", "forced_login_method", "profile", "allowed_login_methods",
                                        "unreadable-config"})}
CODEX_SYSTEM_DIR = Path("/etc/codex")  # Unix system config, legacy managed defaults and requirements

Runner = Callable[[Sequence[str], Mapping[str, str], float], "tuple[int | None, str, str]"]


@dataclass(frozen=True)
class AuthReading:
    """provider: a registry provider name. mode: what the client reported (a documented word, `chatgpt`, `unrecognised` or `unreadable`).
    blockers: fixed-shape reasons, empty only when the provider is signed in with the subscription and no setting overrides it."""
    provider: str
    mode: str
    blockers: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.blockers


def is_reason(provider: str, reason: object) -> bool:
    """True only for a reason this module produces for this provider: a documented mode word, a fixed config word, or `env:` and a name from hivesos.argv."""
    if not isinstance(reason, str):
        return False
    for kind, words in (("mode", MODE_WORDS), ("config", CONFIG_WORDS)):
        prefix = f"auth-{kind}:{provider}:"
        if reason.startswith(prefix):
            what = reason[len(prefix):]
            if what in words.get(provider, ()):
                return True
            if kind == "config" and provider == CLAUDE and what.startswith("env:") and what[4:] in cli.CLAUDE_BILLING:
                return True
    return False


# ---- running the status command ---------------------------------------------------------------------


def _text(path: Path) -> str:
    with open(path, "rb") as f:
        return f.read(MAX_OUTPUT).decode("utf-8", errors="replace")


def run_cli(args: Sequence[str], env: Mapping[str, str], timeout: float = TIMEOUT) -> tuple[int | None, str, str]:
    """Run args to the end under exactly this environment. Returns (exit code, stdout, stderr), or (None, "", "") when it outlasts the limit.
    The streams go to private files that are deleted at once, and a process still running at the limit is ended with its children."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        out, err = Path(tmp, "out"), Path(tmp, "err")
        tree = start(args, env=env, stdout_path=str(out), stderr_path=str(err))
        try:
            deadline = time.monotonic() + timeout
            while tree.poll() is None:
                if time.monotonic() >= deadline:
                    tree.terminate(grace=1.0, confirm_within=5.0)
                    return None, "", ""
                time.sleep(0.05)
            code = tree.poll()
            if not tree.terminate(grace=1.0, confirm_within=5.0).confirmed:  # a child the command left behind
                return None, "", ""
        finally:
            tree.close()
        return code, _text(out), _text(err)


def _call(run: Runner, args: Sequence[str], env: Mapping[str, str], timeout: float) -> tuple[int | None, str, str]:
    try:
        return run(args, env, timeout)
    except (ProcError, OSError):
        return None, "", ""


def child_env(env: Mapping[str, str]) -> dict[str, str]:
    """The environment for a command that needs no credential: every provider's credential, routing and override variables removed."""
    return cli.codex_child_env(cli.claude_child_env(env, client_version=None).env).env


# ---- the mode -----------------------------------------------------------------------------------------


def _claude_mode(code: int | None, out: str) -> str:
    """The documented authMethod, or `unreadable`. The command exits 0 when logged in and 1 when not, so an exit code that disagrees with the method is unreadable."""
    if code not in (0, 1):
        return "unreadable"
    try:
        data = json.loads(out)
    except ValueError:
        return "unreadable"
    method = data.get("authMethod") if isinstance(data, dict) else None
    if not isinstance(method, str) or method not in CLAUDE_METHODS or (code == 1) != (method == "none"):
        return "unreadable"
    return method


def _codex_mode(code: int | None, out: str, err: str) -> str:
    if code != 0:
        return "unreadable"
    lines = [line.strip() for line in f"{out}\n{err}".splitlines() if line.strip()]
    return CODEX_SUBSCRIPTION if lines == [CODEX_LINE] else "unrecognised"


# ---- the configuration ----------------------------------------------------------------------------------


def env_value(env: Mapping[str, str], name: str) -> str | None:
    """An environment value by name, ignoring case because Windows names are case-insensitive."""
    return next((v for k, v in env.items() if k.upper() == name and isinstance(v, str) and v), None)


def claude_managed_dir(*, windows: bool = WINDOWS) -> Path:
    """The documented system directory of managed-settings.json and managed-settings.d/."""
    if windows:
        return Path("C:\\Program Files\\ClaudeCode")  # one string: Path(PureWindowsPath(...)) re-splits it on POSIX under Python 3.11
    return Path("/Library/Application Support/ClaudeCode") if sys.platform == "darwin" else Path("/etc/claude-code")


def _claude_settings(env: Mapping[str, str], home: str | Path, project_dir: str | Path | None, managed: Path) -> list[Path] | None:
    """Every settings file that can change the login, or None when the managed drop-in directory cannot be listed."""
    user = env_value(env, "CLAUDE_CONFIG_DIR")
    config = Path(user) if user else Path(home, ".claude")
    paths = [config / "settings.json", config / "remote-settings.json", managed / "managed-settings.json"]
    try:
        paths += sorted(p for p in (managed / "managed-settings.d").iterdir() if p.suffix == ".json")
    except FileNotFoundError:
        pass
    except OSError:
        return None
    if project_dir is not None:
        paths += [Path(project_dir, ".claude", "settings.json"), Path(project_dir, ".claude", "settings.local.json")]
    return paths


def _has_profile(directory: Path) -> bool:
    try:
        return (directory / "active_config").is_file() or any((directory / "configs").iterdir())
    except FileNotFoundError:
        return False
    except OSError:
        return True  # unknown means blocked


def claude_config_blockers(env: Mapping[str, str], *, home: str | Path, project_dir: str | Path | None = None, windows: bool = WINDOWS,
                           managed_dir: str | Path | None = None) -> tuple[str, ...]:
    """What the Claude Code configuration would do to the login: names only, sorted, each once."""
    found: set[str] = set()
    paths = _claude_settings(env, home, project_dir, Path(managed_dir) if managed_dir is not None else claude_managed_dir(windows=windows))
    if paths is None:
        found.add("unreadable-settings")
    for path in paths or ():
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            found.add("unreadable-settings")
            continue
        block = data.get("env") if isinstance(data, dict) else None
        if not isinstance(data, dict) or (block is not None and not isinstance(block, dict)):
            found.add("unreadable-settings")
            continue
        if "apiKeyHelper" in data:
            found.add("apiKeyHelper")
        for name, value in (block or {}).items():
            if name.upper() in cli.CLAUDE_BILLING and value != "":  # an empty string cancels a variable
                found.add(f"env:{name.upper()}")
    moved, appdata = env_value(env, cli.PROFILE_DIR_VARIABLE), env_value(env, "APPDATA")
    if moved:
        profiles: Path | None = Path(moved)
    elif windows:
        profiles = Path(appdata, "Anthropic") if appdata else None
    else:
        profiles = Path(home, ".config", "anthropic")
    if profiles is not None and _has_profile(profiles):
        found.add("anthropic-profile")
    return tuple(f"auth-config:{CLAUDE}:{what}" for what in sorted(found))


def _toml(path: Path) -> dict | None:  # type: ignore[type-arg]
    """The parsed file, {} when it does not exist, None when it cannot be read."""
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        return None


def codex_config_blockers(env: Mapping[str, str], *, home: str | Path, windows: bool = WINDOWS, system_dir: str | Path | None = None) -> tuple[str, ...]:
    """What the Codex configuration layers would do to the login: the user config.toml, the Unix system config, the legacy managed defaults and
    the requirements. Key names only, sorted, each once. A layer that exists but cannot be read blocks.
    shortcut: on Windows the requirements file is found through PROGRAMDATA, and an environment without it skips that file, as APPDATA does for the
    Anthropic profiles; upgrade: ask the platform adapter for the ProgramData known folder."""
    base = env_value(env, "CODEX_HOME")
    system = Path(system_dir) if system_dir is not None else CODEX_SYSTEM_DIR
    configs = [Path(base) / "config.toml" if base else Path(home, ".codex", "config.toml")]
    if windows:
        configs.append(Path(home, ".codex", "managed_config.toml"))
        data_dir = env_value(env, "PROGRAMDATA")
        requirements = Path(data_dir, "OpenAI", "Codex", "requirements.toml") if data_dir else None
    else:
        configs += [system / "config.toml", system / "managed_config.toml"]
        requirements = system / "requirements.toml"
    found: set[str] = set()
    for path in configs:
        data = _toml(path)
        if data is None:
            found.add("unreadable-config")
            continue
        found |= {key for key in ("openai_base_url", "chatgpt_base_url") if key in data}
        if "model_provider" in data and data["model_provider"] != OPENAI_PROVIDER:
            found.add("model_provider")
        if "forced_login_method" in data and data["forced_login_method"] != CODEX_SUBSCRIPTION:
            found.add("forced_login_method")
        if "profile" in data or "profiles" in data:
            found.add("profile")
    rules = _toml(requirements) if requirements is not None else {}
    if rules is None:
        found.add("unreadable-config")
    else:
        if "chatgpt_base_url" in rules:
            found.add("chatgpt_base_url")
        allowed = rules.get("allowed_login_methods", [CODEX_SUBSCRIPTION])
        if not (isinstance(allowed, list) and CODEX_SUBSCRIPTION in allowed):
            found.add("allowed_login_methods")
    return tuple(f"auth-config:{CODEX}:{what}" for what in sorted(found))


# ---- the readings ---------------------------------------------------------------------------------------


def read_claude(claude: str, *, env: Mapping[str, str], home: str | Path, project_dir: str | Path | None = None,
                run: Runner = run_cli, windows: bool = WINDOWS, timeout: float = TIMEOUT, managed_dir: str | Path | None = None) -> AuthReading:
    """env is the parent environment. The status command runs under the environment a child would get."""
    code, out, _ = _call(run, cli.claude_auth_status_argv(claude), child_env(env), timeout)
    mode = _claude_mode(code, out)
    found = [] if mode == CLAUDE_SUBSCRIPTION else [f"auth-mode:{CLAUDE}:{mode}"]
    return AuthReading(CLAUDE, mode, tuple(found) + claude_config_blockers(env, home=home, project_dir=project_dir, windows=windows, managed_dir=managed_dir))


def read_codex(codex: str, *, env: Mapping[str, str], home: str | Path, run: Runner = run_cli, timeout: float = TIMEOUT, windows: bool = WINDOWS,
               system_dir: str | Path | None = None) -> AuthReading:
    code, out, err = _call(run, cli.codex_login_status_argv(codex), child_env(env), timeout)
    mode = _codex_mode(code, out, err)
    found = [] if mode == CODEX_SUBSCRIPTION else [f"auth-mode:{CODEX}:{mode}"]
    return AuthReading(CODEX, mode, tuple(found) + codex_config_blockers(env, home=home, windows=windows, system_dir=system_dir))


def session_reader(*, claude: str | None, codex: str | None, env: Mapping[str, str], home: str | Path, project_dir: str | Path | None = None,
                   run: Runner = run_cli, windows: bool = WINDOWS, timeout: float = TIMEOUT, ttl: float = READING_TTL,
                   clock: Callable[[], float] = time.monotonic) -> Callable[[str], AuthReading]:
    """The `auth` callable for `Broker`. A clean reading is kept for `ttl` seconds; a blocked reading is never kept, so a launch after a block
    reads again; `forget(provider)` drops a kept reading (the broker calls it when a run fails for an auth reason). The owner chose 60 s
    on 2026-12-04 (audit escalation M-11). claude and codex are the absolute paths of the installed clients, or None when one is missing,
    which reads as unreadable and runs nothing. A reader that raises keeps nothing."""
    kept: dict[str, tuple[float, AuthReading]] = {}

    def read(provider: str) -> AuthReading:
        hit = kept.get(provider)
        if hit is not None and clock() - hit[0] < ttl:
            return hit[1]
        kept.pop(provider, None)
        if provider == CLAUDE and claude:
            reading = read_claude(claude, env=env, home=home, project_dir=project_dir, run=run, windows=windows, timeout=timeout)
        elif provider == CODEX and codex:
            reading = read_codex(codex, env=env, home=home, run=run, timeout=timeout, windows=windows)
        else:
            return AuthReading(provider, "unreadable", (f"auth-mode:{provider}:unreadable",))
        if reading.ok:
            kept[provider] = (clock(), reading)
        return reading

    read.forget = lambda provider: kept.pop(provider, None)  # type: ignore[attr-defined]
    return read
