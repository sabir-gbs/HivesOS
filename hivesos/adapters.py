# SPDX-License-Identifier: AGPL-3.0-or-later
"""Provider CLI adapters behind the broker's `Adapter` interface: HIVESOS.md sections 4.2 and 5, plan item H1.

One `CliAdapter` per provider starts the provider's own command-line tool, never an API, with the argument list from `hivesos.argv` and the
child environment that module builds (credentials, routing and overrides removed). The task goes to standard input through a private file.
Output goes to private files, and `poll` reads the machine-readable events that were added since the last poll.

What each provider says, and how it is read (docs/plans/2026-12-04-adapter-install-auth-findings.md):
- Claude Code `stream-json`: `system`/`init` and every later event carry `session_id`. A `result` with `is_error` true ends the run in error.
  An assistant `error` of `authentication_failed`, `oauth_org_not_allowed` or `account_on_hold` is an auth failure, `rate_limit` is a rate
  limit, and `billing_error` is a quota stop. A `rate_limit_event` whose `rate_limit_info.status` is `rejected` is a rate limit, or a quota stop
  when its `errorCode` is `credits_required`.
- Codex `exec --json`: `thread.started` carries `thread_id`. `turn.failed` ends the run in error. An `error` event alone is not a failure (the
  service also sends it while it retries). The exec output does not tell a rate limit, a usage limit and an auth failure apart, so a Codex
  failure has no kind.

Known limits (shortcuts), each with its upgrade path:
- shortcut: `resetsAt` has no documented unit, so a rate limit never sets `rate_limited_until`; upgrade once the unit is documented.
- shortcut: `tool_running` is always false; upgrade by pairing tool-use and tool-result events.
- shortcut: only processes this adapter started are polled, cancelled or located as alive. A process an earlier broker started reads as
  `unverified` while its group may live (operator-required), and as `gone` only where the empty process group proves it (POSIX). Upgrade:
  a named job (Windows) and a reattach that rebuilds the tree from the recorded group.
- No platform is in TREE_CONTROL_QUALIFIED, so every launch is refused with `process-tree-control-unverified` (audit finding M-12).
  Codex starts its shell-tool children in their own session, and a Windows child could be born before its job was assigned. `proctree`
  now contains the first on Linux (a supervisor that is a child subreaper) and is written to close the second on Windows (a suspended
  start, not yet run on Windows). On macOS
  a descendant in its own session is still not contained and cannot be with the standard library. A platform is added only once
  tests/test_tree_qualification.py has passed on it and the owner has approved it.
- shortcut: no `resume` yet, so the broker treats both providers as unable to resume and every session is ephemeral. Upgrade: add the
  documented resume forms to `hivesos.argv` with their ApiReference records.
"""
from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping, Sequence

from hivesos import argv as cli
from hivesos import proctree
from hivesos.broker import LaunchRefused, LaunchRequest, Presence, RunStatus
from hivesos.computeruse import host_platform
from hivesos.proctree import ProcError, StartUnconfirmed, Termination
from hivesos.store import Lease

CLAUDE = "claude-code"
CODEX = "codex"
MAX_READ = 1 << 20  # bytes read from the output file per poll
CLAUDE_AUTH = frozenset({"authentication_failed", "oauth_org_not_allowed", "account_on_hold"})
# Platforms where proctree's whole-tree control is qualified (immediate Windows children, a separate-session POSIX descendant, a held lease on
# an uncertain end: tests/test_tree_qualification.py). None yet, so every launch is refused (audit finding M-12, owner decision 2026-12-04:
# fail closed). There is deliberately no argument that vouches for a controller: a platform is added here, by a reviewed change, once its
# qualification evals pass and the owner approves.
TREE_CONTROL_QUALIFIED: frozenset[str] = frozenset()

Choose = Callable[[LaunchRequest], "tuple[str, str]"]  # the exact model and effort for a request, from the catalog


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class _Run:
    tree: proctree.Tree
    folder: Path
    offset: int = 0
    partial: bytes = b""
    session: str | None = None
    failed: bool = False
    failure: str | None = None
    last_event: datetime | None = None
    seen: list[str] = field(default_factory=list)  # the event types read, in order, for tests and diagnostics


def _private_file(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)


class CliAdapter:
    """command: how to start the client, normally [absolute path]; a test passes [python, fake script]. env: the parent environment, from
    which the child environment is built. run_dir: a private directory for the stream files. choose: the model and effort per request.
    workdir: the working directory per request (Codex needs one). client_version: the installed Claude Code version text."""

    def __init__(self, provider: str, command: Sequence[str], *, env: Mapping[str, str], run_dir: str | os.PathLike[str], choose: Choose,
                 workdir: Callable[[LaunchRequest], str] | None = None, client_version: str | None = None,
                 clock: Callable[[], datetime] = _utcnow, grace: float = 5.0, confirm_within: float = 10.0) -> None:
        if provider not in (CLAUDE, CODEX):
            raise ValueError("provider is claude-code or codex")
        if not (isinstance(command, (list, tuple)) and command and all(isinstance(c, str) and c for c in command)):
            raise ValueError("command is a non-empty list of strings")
        if provider == CODEX and workdir is None:
            raise ValueError("a Codex adapter needs a working directory per request")
        self.provider, self._command, self._env, self._choose, self._workdir = provider, list(command), dict(env), choose, workdir
        self._run_dir, self._version, self._clock = Path(run_dir), client_version, clock
        self._grace, self._confirm = grace, confirm_within
        self._runs: dict[str, _Run] = {}

    # ---- the argument list and the environment ------------------------------------------------------

    def _argv(self, request: LaunchRequest) -> list[str]:
        model, effort = self._choose(request)
        if self.provider == CLAUDE:
            built = cli.claude_argv(self._command[0], model=model, effort=effort, permission_mode=request.permission_mode or "default")
        else:
            built = cli.codex_exec_argv(self._command[0], model=model, effort=effort, sandbox=request.sandbox or "read-only",
                                        workdir=self._workdir(request))  # type: ignore[misc]
        return self._command + built[1:]

    def _child_env(self) -> dict[str, str]:
        if self.provider == CLAUDE:
            return cli.claude_child_env(self._env, client_version=self._version).env
        return cli.codex_child_env(self._env).env

    # ---- the adapter interface ------------------------------------------------------------------------

    def start(self, lease: Lease, request: LaunchRequest) -> str:
        if host_platform() not in TREE_CONTROL_QUALIFIED:  # nothing has started, so the refusal is certain
            raise LaunchRefused("process-tree-control-unverified")
        handle = f"{self.provider}:{lease.lease_id}"
        try:
            argv = self._argv(request)
        except cli.ArgvError as exc:  # nothing has started, so this is certain: a refused launch, never an unknown one
            raise LaunchRefused("the call cannot be built: ArgvError") from exc
        folder = self._run_dir / f"lease-{lease.lease_id}"
        try:
            folder.mkdir(parents=True, exist_ok=False)  # a lease that already has a folder already has a process
            _private_file(folder / "stdin", request.task.encode("utf-8"))
        except OSError as exc:
            raise LaunchRefused(f"cannot prepare the run folder: {type(exc).__name__}") from exc
        try:
            tree = proctree.start(argv, env=self._child_env(), cwd=self._workdir(request) if self._workdir else None, stdin_path=str(folder / "stdin"),
                                  stdout_path=str(folder / "stdout"), stderr_path=str(folder / "stderr"))
        except StartUnconfirmed:  # a client may be running: no refusal, so the broker holds the slot, and the folder is its evidence
            raise
        except ProcError as exc:
            shutil.rmtree(folder, ignore_errors=True)
            raise LaunchRefused(f"the client did not start: {exc}") from exc
        self._runs[handle] = _Run(tree, folder)
        return handle

    def poll(self, handle: str) -> RunStatus:
        run = self._runs[handle]  # KeyError: not started here
        code = run.tree.poll()  # read the code first, so every line written before the exit is read below
        drained = self._read(run, final=code is not None)
        if code is not None and not drained:  # output is still waiting to be read: the end is not known yet (audit finding M-14)
            return RunStatus("running", last_event=run.last_event, session=run.session)
        if code is not None:
            (run.folder / "stdin").unlink(missing_ok=True)  # the task text is not kept once the process is gone
        if run.failed or (code not in (None, 0) and run.failure is not None):  # a named cause and a failed exit end in error even without a result
            return RunStatus("failed", exit_code=code, last_event=run.last_event, failure=run.failure, session=run.session)
        if code is not None:
            return RunStatus("exited", exit_code=code, last_event=run.last_event, session=run.session)
        return RunStatus("running", last_event=run.last_event, session=run.session)

    def cancel(self, handle: str) -> Termination:
        run = self._runs[handle]
        ended = run.tree.terminate(grace=self._grace, confirm_within=self._confirm)
        if ended.confirmed:
            run.tree.close()
            (run.folder / "stdin").unlink(missing_ok=True)  # the task text is not kept once the process is gone
        return ended

    def locate(self, lease: Lease, handle: str | None) -> Presence:
        mine = self._runs.get(handle or f"{self.provider}:{lease.lease_id}")
        if mine is not None:
            return Presence("alive", handle=handle or f"{self.provider}:{lease.lease_id}") if mine.tree.alive() else Presence("gone", detail="the process tree ended")
        return Presence("unverified", detail="started by an earlier broker; this adapter cannot reattach to it")

    # ---- reading the events -----------------------------------------------------------------------------

    def _read(self, run: _Run, *, final: bool) -> bool:
        """Read the events added since the last poll, at most MAX_READ bytes. True when nothing is left unread. On the final read of
        an ended process, a last line with no newline is read too."""
        try:
            with open(run.folder / "stdout", "rb") as f:
                f.seek(run.offset)
                chunk = f.read(MAX_READ + 1)  # one byte more says whether anything is left
        except FileNotFoundError:
            return True
        drained = len(chunk) <= MAX_READ
        chunk = chunk[:MAX_READ]
        run.offset += len(chunk)
        lines = (run.partial + chunk).split(b"\n")
        run.partial = lines.pop()
        if final and drained and run.partial:
            lines.append(run.partial)
            run.partial = b""
        events = []
        for line in lines:
            try:
                event = json.loads(line.decode("utf-8"))
            except ValueError:
                continue  # a line that is not an event is not evidence of anything
            if isinstance(event, dict) and isinstance(event.get("type"), str):
                events.append(event)
        if events:
            run.last_event = self._clock()
        for event in events:
            run.seen.append(event["type"])
            (self._claude if self.provider == CLAUDE else self._codex)(run, event)
        return drained

    @staticmethod
    def _kind(run: _Run, kind: str) -> None:
        if run.failure is None:  # the first cause named wins
            run.failure = kind

    def _claude(self, run: _Run, event: dict) -> None:  # type: ignore[type-arg]
        if isinstance(event.get("session_id"), str) and event["session_id"]:
            run.session = event["session_id"]
        kind = event["type"]
        if kind == "assistant":
            error = event.get("error")
            if error in CLAUDE_AUTH:
                self._kind(run, "auth")
            elif error == "rate_limit":
                self._kind(run, "rate-limit")
            elif error == "billing_error":
                self._kind(run, "quota")
        elif kind == "rate_limit_event":
            info = event.get("rate_limit_info")
            if isinstance(info, dict) and info.get("status") == "rejected":
                self._kind(run, "quota" if info.get("errorCode") == "credits_required" else "rate-limit")
        elif kind == "result" and event.get("is_error") is True:
            run.failed = True

    def _codex(self, run: _Run, event: dict) -> None:  # type: ignore[type-arg]
        kind = event["type"]
        if kind == "thread.started" and isinstance(event.get("thread_id"), str) and event["thread_id"]:
            run.session = event["thread_id"]
        elif kind == "turn.failed":
            run.failed = True
