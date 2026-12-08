# SPDX-License-Identifier: AGPL-3.0-or-later
"""A stand-in for the Claude Code CLI in print mode, for adapter contract tests. It never calls a model.

Launch it as [sys.executable, this file] + hivesos.argv.claude_argv(<options>)[1:], with the task on standard input. The first
line of the task, `scenario: <name>`, picks the behavior; the default is `success`.

Sources, saved copies of the official pages read 2026-12-04 (code.claude.com/docs/en/<page>.md):
  headless   = headless.md       cli-ref = cli-reference.md      ts = agent-sdk/typescript.md
  loop       = agent-sdk/agent-loop.md                             errors = errors.md
  argv       = hivesos/argv.py and docs/api-references/claude-code-headless-call.json
  findings   = docs/plans/2026-12-04-adapter-install-auth-findings.md, section "Claude Code adapter"
Field values are fixed fakes. A field whose real value the sources do not give is left out, or noted where it is kept.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import uuid

VERSION = "2.1.334"  # argv: the installed client the flags were read from
EFFORTS = ("low", "medium", "high", "xhigh", "max")  # argv CLAUDE_EFFORTS, from the installed help
PERMISSION_MODES = ("default", "acceptEdits", "bypassPermissions", "plan", "dontAsk", "auto")  # ts PermissionMode
OUTPUT_FORMATS = ("text", "json", "stream-json")  # headless "Get structured output"
TOOLS = ("Bash", "Read", "Edit")  # headless "Auto-approve tools" example names
SCENARIOS = ("success", "auth-failure", "rate-limit", "max-turns", "hang", "crash", "garbage", "resume")
AUTH_TEXT = "Failed to authenticate: OAuth token revoked. Please log in again or contact your administrator."  # errors: -p wording, code authentication_failed
RATE_TEXT = "API Error: Request rejected (429) · this may be a temporary capacity issue. If it persists, check https://status.claude.com."  # errors "Request rejected (429)"
EXIT_FAILED = 1  # headless: "a non-zero code when the run fails"; the exact value is not documented, 1 is the fake's choice
EXIT_SIGTERM = 143  # headless "Stop a run with SIGTERM"


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # headless: an invalid flag is reported on stderr before the run starts
        sys.stderr.write(f"error: {message}\n")
        sys.exit(1)


def parse(args: list[str]) -> argparse.Namespace:
    p = Parser(prog="claude", add_help=False, allow_abbrev=False)
    p.add_argument("prompt", nargs="?")  # argv puts TASK_ON_STDIN here; the task itself is read from stdin
    p.add_argument("-p", "--print", action="store_true", dest="print_mode")  # cli-ref --print, -p
    p.add_argument("--output-format", choices=OUTPUT_FORMATS, default="text")  # headless: text is the default
    p.add_argument("--verbose", action="store_true")  # cli-ref; argv passes it with stream-json
    p.add_argument("--model")  # cli-ref --model
    p.add_argument("--effort", choices=EFFORTS)  # argv --effort
    p.add_argument("--permission-mode", choices=PERMISSION_MODES, default="default")  # cli-ref --permission-mode
    p.add_argument("--no-session-persistence", action="store_true")  # argv
    p.add_argument("--allowedTools", default="")  # headless "Auto-approve tools"
    p.add_argument("--disallowedTools", default="")  # argv
    p.add_argument("--safe-mode", action="store_true")  # argv record: --safe-mode
    p.add_argument("--session-id", type=uuid.UUID)  # argv record: must be a valid UUID
    p.add_argument("--add-dir", action="append", default=[])  # argv
    p.add_argument("--resume", "-r")  # cli-ref --resume, -r
    ns = p.parse_args(args)
    if not ns.print_mode:
        p.error("the fake supports print mode (-p) only")
    return ns


def emit(line: str) -> None:
    sys.stdout.buffer.write(line.encode("utf-8") + b"\n")  # LF on every platform
    sys.stdout.buffer.flush()


def usage() -> dict:
    # ts Usage: the four token counts; the nested beta types are left out because their shapes are not in the sources
    return {"input_tokens": 0, "output_tokens": 0, "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}


class Run:
    def __init__(self, ns: argparse.Namespace) -> None:
        self.ns = ns
        self.model = ns.model or "default"  # shortcut: the real default model name is unknown; adapters always pass --model
        # cli-ref --resume keeps the session id (--fork-session makes a new one, not supported); --session-id sets it
        self.session_id = ns.resume or (str(ns.session_id) if ns.session_id else str(uuid.uuid4()))
        self.turns = 0

    def event(self, obj: dict) -> None:
        if self.ns.output_format == "stream-json":
            emit(json.dumps(obj))

    def init(self) -> None:
        denied = set(filter(None, self.ns.disallowedTools.split(",")))
        self.event({  # ts SDKSystemMessage; headless "Read session metadata"
            "type": "system", "subtype": "init", "uuid": str(uuid.uuid4()), "session_id": self.session_id,
            "apiKeySource": "none",  # ts ApiKeySource; the value a subscription login reports is not documented
            "claude_code_version": VERSION, "cwd": os.getcwd(), "tools": [t for t in TOOLS if t not in denied],
            "mcp_servers": [], "model": self.model, "permissionMode": self.ns.permission_mode,
            "slash_commands": [], "skills": [], "plugins": []})

    def assistant(self, text: str, error: str | None = None) -> None:
        self.turns += 1
        msg = {"type": "assistant", "uuid": str(uuid.uuid4()), "session_id": self.session_id, "parent_tool_use_id": None,
               # ts SDKAssistantMessage.message is a BetaMessage with id, content, model, stop_reason and usage
               "message": {"id": f"msg_fake_{uuid.uuid4().hex}", "role": "assistant", "model": self.model,
                           "content": [{"type": "text", "text": text}], "stop_reason": "end_turn", "usage": usage()}}
        if error:
            msg["error"] = error  # ts SDKAssistantMessageError
        self.event(msg)

    def result(self, subtype: str, *, is_error: bool, text: str | None = None, **extra) -> dict:
        res = {  # ts SDKResultMessage; loop: every subtype carries total_cost_usd, usage, num_turns and session_id
            "type": "result", "subtype": subtype, "uuid": str(uuid.uuid4()), "session_id": self.session_id,
            "duration_ms": 0, "duration_api_ms": 0, "is_error": is_error, "num_turns": self.turns,
            "stop_reason": "end_turn" if text is not None else None, "total_cost_usd": 0, "usage": usage(),
            "modelUsage": {self.model: {  # ts ModelUsage, required fields only
                "inputTokens": 0, "outputTokens": 0, "cacheReadInputTokens": 0, "cacheCreationInputTokens": 0,
                "webSearchRequests": 0, "costUSD": 0, "contextWindow": 0, "maxOutputTokens": 0}},
            "permission_denials": [], **extra}
        if text is not None:
            res["result"] = text  # loop: result is present only on the success arm
        if self.ns.output_format == "text":
            if text is not None:
                emit(text)
        else:
            emit(json.dumps(res))  # json prints only this object; stream-json prints it as the last event
        return res


def hang(run: Run) -> int:
    if os.name != "nt":  # Windows: the adapter uses TerminateProcess, which runs no handler
        import signal

        def on_term(signum, frame) -> None:
            os._exit(EXIT_SIGTERM)  # headless: exit 143, the unfinished turn records no result

        def on_int(signum, frame) -> None:
            # headless: SIGINT ends the turn; loop error_during_execution "an error interrupted the loop"
            run.result("error_during_execution", is_error=True, errors=["interrupted"])
            os._exit(EXIT_FAILED)  # findings: the real exit code after SIGINT is unknown

        signal.signal(signal.SIGTERM, on_term)
        signal.signal(signal.SIGINT, on_int)
    run.init()
    # A running command the turn is waiting on. On SIGTERM the real client ends that command's process tree (headless);
    # the fake leaves it running, like a client that died on SIGKILL, so the adapter test must end the tree itself.
    code = ("import os, pathlib, time\n"
            "f = os.environ.get('HIVES_FAKE_PIDFILE')\n"
            "if f:\n"
            "    pathlib.Path(f + '.tmp').write_text(str(os.getpid()), encoding='utf-8')\n"
            "    os.replace(f + '.tmp', f)  # whole file or none, so a reader never sees it half written\n"
            "time.sleep(600)\n")
    subprocess.Popen([sys.executable, "-c", code], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    while True:
        time.sleep(1)


def main(args: list[str]) -> int:
    ns = parse(args)
    task = sys.stdin.buffer.read().decode("utf-8")  # headless: print mode reads stdin
    log = os.environ.get("HIVES_FAKE_LOG")
    if log:  # names only, never values, so a test can prove the adapter stripped credentials
        with open(log, "a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps({"argv": args, "env": sorted(os.environ)}) + "\n")
    first = task.splitlines()[0].strip() if task.strip() else ""
    scenario = first.split(":", 1)[1].strip() if first.startswith("scenario:") else "success"
    if scenario not in SCENARIOS:
        sys.stderr.write(f"error: unknown fake scenario {scenario!r}\n")
        return 1
    run = Run(ns)
    if scenario == "crash":
        sys.stderr.write("fake crash\n")
        return 2
    if scenario == "hang":
        return hang(run)
    if scenario == "garbage":
        emit("this line is not JSON")
    run.init()
    if scenario == "auth-failure":
        # headless: a failure inside the run is printed as the result on stdout; errors: authentication_failed, HTTP 401
        run.assistant(AUTH_TEXT, error="authentication_failed")
        run.result("success", is_error=True, text=AUTH_TEXT, api_error_status=401)
        return EXIT_FAILED
    if scenario == "rate-limit":
        # ts SDKRateLimitEvent; resetsAt is a number whose unit the sources do not state
        run.event({"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "resetsAt": 1764892800},
                   "uuid": str(uuid.uuid4()), "session_id": run.session_id})
        run.assistant(RATE_TEXT, error="rate_limit")  # ts: a 429 against your quota is 'rate_limit'
        run.result("success", is_error=True, text=RATE_TEXT, api_error_status=429)
        return EXIT_FAILED
    if scenario == "max-turns":
        # loop: error_max_turns has no result field; findings: non-zero exit; ts terminal_reason max_turns
        run.turns = 1
        run.result("error_max_turns", is_error=True, errors=[], terminal_reason="max_turns")
        return EXIT_FAILED
    run.assistant("Done.")  # success, garbage and resume
    run.result("success", is_error=False, text="Done.", terminal_reason="completed")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
