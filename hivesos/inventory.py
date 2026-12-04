# SPDX-License-Identifier: AGPL-3.0-or-later
"""A read-only inventory of the host, the project and the two provider clients: HIVESOS.md section 3 items 1 and 7, stage S1.

It reports what is there and never changes anything: no file is written, git is called with `--no-optional-locks`, and the clients are
asked only for their version and their login mode (hivesos.auth). The report holds no path, no file name, no account detail and no value.
Usage figures are never made up: quota is `unknown`. The owner's own configuration under the home directory is not read at all.

Run it: `python3 -m hivesos.inventory [--project DIR] [--json]`. It exits 1 when a blocker is found.

Sources: docs/api-references/ (claude-code-version-flag, codex-version-flag, git-rev-parse-show-toplevel, git-status-porcelain,
git-global-options, python-platform-info, python-shutil-which), plus the auth records that hivesos.auth cites.

Known limits, each with its upgrade path:
- shortcut: the Codex version comes from `codex --version`, which only the installed client's help describes, so it is listed as unverified.
  Upgrade: take it from a documented source such as the App Server initialize result.
- shortcut: there is no model discovery here. Listing models needs the Codex App Server or a live Claude probe, which spend quota and the owner's go (S9).
- shortcut: the project check reads the known file names only (HIVESOS.md, AGENTS.md, CLAUDE.md, the count of files in .claude/agents). Upgrade: read
  the owner's configuration only when the owner passes a flag for it, in the session that needs it.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence, TextIO

from hivesos import argv as cli
from hivesos import auth
from hivesos.store import HARD_CEILING

LEGACY_CEILING = 10  # the existing Hives workflow's limit, which stays in force until the owner authorizes cutover (plan section 2)
VERSION = re.compile(r"\d+\.\d+\.\d+")
PROJECT_FILES = ("HIVESOS.md", "AGENTS.md", "CLAUDE.md")
CLIENTS = (("claude-code", "claude"), ("codex", "codex"))


def parse_version(text: str) -> str | None:
    """The first major.minor.patch number in the text, and nothing else of it."""
    m = VERSION.search(text)
    return m.group(0) if m else None


def _host() -> dict[str, str]:
    return {"system": platform.system() or "unknown", "release": platform.release() or "unknown", "machine": platform.machine() or "unknown",
            "python": ".".join(str(n) for n in sys.version_info[:3])}


def _client(provider: str, name: str, *, env: Mapping[str, str], child: Mapping[str, str], home: Path, project_dir: Path, path: str | None,
            run: auth.Runner, which: Callable[..., str | None]) -> dict[str, Any]:
    found = which(name, path=path)
    if not found:
        return {"found": False, "version": None, "auth": None, "blockers": [f"no-client:{provider}"]}
    exe = os.path.abspath(found)
    code, out, _ = auth._call(run, cli.version_argv(exe), child, auth.TIMEOUT)
    version = parse_version(out) if code == 0 else None
    reading = (auth.read_claude(exe, env=env, home=home, project_dir=project_dir, run=run) if provider == "claude-code"
               else auth.read_codex(exe, env=env, home=home, run=run))
    return {"found": True, "version": version, "auth": reading.mode, "blockers": list(reading.blockers)}


def _entries(status: str) -> tuple[int, int]:
    """(changed, untracked) from `git status --porcelain=v1 -z` output. A rename or copy entry is followed by a second name that is not an entry."""
    changed = untracked = 0
    tokens = iter(status.split("\0"))
    for token in tokens:
        if not token:
            continue
        if token.startswith("??"):
            untracked += 1
        else:
            changed += 1
            if "R" in token[:2] or "C" in token[:2]:
                next(tokens, None)
    return changed, untracked


def _git(project_dir: Path, *, child: Mapping[str, str], path: str | None, run: auth.Runner, which: Callable[..., str | None],
         unverified: list[str]) -> dict[str, Any]:
    unknown = {"repository": None, "changed": None, "untracked": None}
    git = which("git", path=path)
    if not git:
        unverified.append("git")
        return unknown
    git = os.path.abspath(git)
    code, out, _ = auth._call(run, [git, "--no-optional-locks", "-C", str(project_dir), "rev-parse", "--show-toplevel"], child, auth.TIMEOUT)
    if code != 0:
        return {"repository": False, "changed": None, "untracked": None}
    code, out, _ = auth._call(run, [git, "--no-optional-locks", "-C", out.strip(), "status", "--porcelain=v1", "-z"], child, auth.TIMEOUT)
    if code != 0:
        unverified.append("git-status")
        return {"repository": True, "changed": None, "untracked": None}
    changed, untracked = _entries(out)
    return {"repository": True, "changed": changed, "untracked": untracked}


def _project_files(project_dir: Path) -> dict[str, Any]:
    files: dict[str, Any] = {name: (project_dir / name).is_file() for name in PROJECT_FILES}
    agents = project_dir / ".claude" / "agents"
    files["claude_agents"] = sum(1 for p in agents.iterdir() if p.is_file()) if agents.is_dir() else 0
    return files


def collect(env: Mapping[str, str], *, home: str | Path, project_dir: str | Path, run: auth.Runner = auth.run_cli,
            which: Callable[..., str | None] = shutil.which) -> dict[str, Any]:
    """The inventory as plain data. env is the parent environment and is not changed. Commands run under the stripped child environment."""
    home, project_dir = Path(home), Path(project_dir)
    child = auth.child_env(env)
    path = auth.env_value(env, "PATH")
    unverified: list[str] = []
    clients = {provider: _client(provider, name, env=env, child=child, home=home, project_dir=project_dir, path=path, run=run, which=which)
               for provider, name in CLIENTS}
    for provider, info in clients.items():
        if info["found"] and info["version"] is None:
            unverified.append(f"version:{provider}")
    if clients["codex"]["found"]:
        unverified.append("version-source:codex")
    git = _git(project_dir, child=child, path=path, run=run, which=which, unverified=unverified)
    claude_version = clients["claude-code"]["version"]
    return {
        "host": _host(),
        "project": {"git": git, "files": _project_files(project_dir)},
        "clients": clients,
        "concurrency": {"spec_ceiling": HARD_CEILING, "legacy_ceiling": LEGACY_CEILING, "effective": min(HARD_CEILING, LEGACY_CEILING),
                        "claude_safeguards": cli.version_at_least(claude_version)},
        "quota": "unknown",
        "owner_config": "not read",
        "unverified": unverified,
        "blockers": [b for info in clients.values() for b in info["blockers"]],
    }


def report(inv: Mapping[str, Any]) -> str:
    h, p, c = inv["host"], inv["project"], inv["concurrency"]
    g = p["git"]
    repo = ("git unavailable" if g["repository"] is None else "not a git repository" if not g["repository"]
            else f"git repository, {g['changed'] if g['changed'] is not None else 'unknown'} changed, {g['untracked'] if g['untracked'] is not None else 'unknown'} untracked")
    f = p["files"]
    lines = ["HivesOS inventory (read only)",
             f"host: {h['system']} {h['release']} {h['machine']}, python {h['python']}",
             f"project: {repo}",
             "project files: " + ", ".join(f"{n} {'yes' if f[n] else 'no'}" for n in PROJECT_FILES) + f", {f['claude_agents']} files in .claude/agents"]
    for provider, info in inv["clients"].items():
        lines.append(f"{provider}: not found" if not info["found"] else f"{provider}: version {info['version'] or 'unknown'}, login {info['auth']}")
    lines += [f"concurrency: spec {c['spec_ceiling']}, legacy {c['legacy_ceiling']}, effective {c['effective']}, claude safeguards {'yes' if c['claude_safeguards'] else 'no'}",
              f"quota: {inv['quota']}", f"owner configuration: {inv['owner_config']}",
              "unverified: " + (", ".join(inv["unverified"]) or "none"),
              "blockers: " + (", ".join(inv["blockers"]) or "none")]
    return "\n".join(lines)


def main(args: Sequence[str] | None = None, *, env: Mapping[str, str] | None = None, home: str | Path | None = None, run: auth.Runner = auth.run_cli,
         which: Callable[..., str | None] = shutil.which, out: TextIO | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m hivesos.inventory", description="Read-only inventory of the host, the project and the provider clients.")
    parser.add_argument("--project", help="project directory (default: the current directory)")
    parser.add_argument("--json", action="store_true", help="print JSON instead of text")
    ns = parser.parse_args(args)
    project = Path(ns.project) if ns.project else Path.cwd()
    if not project.is_dir():
        parser.error("--project must be an existing directory")
    inv = collect(dict(os.environ) if env is None else env, home=Path.home() if home is None else home, project_dir=project, run=run, which=which)
    print(json.dumps(inv, indent=2, sort_keys=True) if ns.json else report(inv), file=out if out is not None else sys.stdout)
    return 1 if inv["blockers"] else 0


if __name__ == "__main__":
    sys.exit(main())
