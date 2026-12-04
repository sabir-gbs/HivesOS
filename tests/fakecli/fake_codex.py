# SPDX-License-Identifier: AGPL-3.0-or-later
"""A stand-in for `codex exec --json` (Codex CLI rust-v0.174.0) for adapter contract tests. It calls no model.

Run it as `[sys.executable, fake_codex.py] + codex_exec_argv(...)[1:]`. The first prompt line `scenario: <name>` picks
the behavior (default `success`). Source paths below are the copies saved on 2026-12-04: `exec_events.rs` is
codex-rs/exec/src/exec_events.rs, `jsonl.rs` is exec/src/event_processor_with_jsonl_output.rs, `lib.rs` is exec/src/lib.rs,
`cli.rs` is exec/src/cli.rs, `cli_main.rs` is cli/src/main.rs, all at tag rust-v0.174.0, and `docs` is the
non-interactive-mode page (https://learn.chatgpt.com/docs/non-interactive-mode).
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import uuid

# Flags codex_exec_argv can produce. All are clap flags of `codex exec` (cli.rs:57-104, mark_exec_global_args cli.rs:188-195;
# -m/-c/-s/-C from docs/api-references/codex-exec-call.json "parameters").
VALUE_FLAGS = {"-m": "model", "--model": "model", "-c": "config", "--config": "config", "-s": "sandbox", "--sandbox": "sandbox",
               "-C": "cd", "--cd": "cd", "--output-schema": "output_schema", "-o": "last", "--output-last-message": "last"}
BOOL_FLAGS = {"--json", "--ephemeral", "--skip-git-repo-check", "--ignore-user-config"}
# --sandbox possible values (codex-exec-call.json "enums_and_constraints_read").
SANDBOXES = {"read-only", "workspace-write", "danger-full-access"}
# Fake reroute target and reason. The real reason is a Debug-printed enum (jsonl.rs:503-506) whose variants are not in the saved sources.
REROUTE_TO, REROUTE_REASON = "fake-rerouted-model", "FakeReason"
# Usage-limit text: no usage-limit message is in the saved sources (grep "usage limit" finds none), so this is a generic stand-in.
# In exec output a rate limit, a usage limit and an auth failure all look alike: message text and exit 1 (findings doc, Codex adapter).
USAGE_LIMIT_TEXT = "fake: you have hit your usage limit"


def usage_error(message: str) -> None:
    # The codex binary parses with clap and calls `error.exit()` (cli_main.rs:1077-1078); clap's Error::exit prints to stderr and
    # exits 2 for errors (https://docs.rs/clap/latest/clap/error/struct.Error.html, retrieved 2026-12-04T21:24:06Z).
    print(f"error: {message}", file=sys.stderr)
    sys.exit(2)


def parse(argv: list[str]) -> tuple[dict, list[str]]:
    if not argv or argv[0] != "exec":
        usage_error("the fake supports only the `exec` subcommand")
    opts: dict = {"config": []}
    positional: list[str] = []
    i = 1
    while i < len(argv):
        a = argv[i]
        if a in VALUE_FLAGS:
            if i + 1 >= len(argv):
                usage_error(f"a value is required for '{a}'")
            key, value = VALUE_FLAGS[a], argv[i + 1]
            if key == "config":
                opts["config"].append(value)
            else:
                opts[key] = value
            i += 2
            continue
        if a in BOOL_FLAGS:
            opts[a] = True
        elif a.startswith("-") and a != "-":
            usage_error(f"unexpected argument '{a}' found")
        else:
            positional.append(a)
        i += 1
    if opts.get("sandbox", "read-only") not in SANDBOXES:
        usage_error(f"invalid value '{opts['sandbox']}' for '--sandbox <SANDBOX_MODE>'")
    if positional[:1] == ["resume"] and len(positional) < 2:
        usage_error("the fake needs `resume <SESSION_ID>` (it does not model --last)")
    if len(positional) > (3 if positional[:1] == ["resume"] else 1):
        usage_error(f"unexpected argument '{positional[-1]}' found")
    return opts, positional


class Emitter:
    def __init__(self) -> None:
        self.next_item = 0
        self.final_message: str | None = None

    def emit(self, event: dict) -> None:
        # One JSON object per stdout line (jsonl.rs:107-118). The `type` tag is internally tagged (exec_events.rs:10).
        sys.stdout.write(json.dumps(event) + "\n")
        sys.stdout.flush()

    def item_id(self) -> str:
        # Item ids are "item_<n>" from a counter starting at 0 (jsonl.rs:88, 102-104).
        n, self.next_item = self.next_item, self.next_item + 1
        return f"item_{n}"

    def thread_started(self, thread_id: str) -> None:
        # thread.started carries thread_id (exec_events.rs:13, 40-43; docs sample shows a UUID).
        self.emit({"type": "thread.started", "thread_id": thread_id})

    def turn_started(self) -> None:
        # turn.started has no fields (exec_events.rs:17, 47; jsonl.rs:598-600).
        self.emit({"type": "turn.started"})

    def stream_error(self, message: str) -> None:
        # Top-level error event with `message` (exec_events.rs:35-36, 92-94). Sent while the service retries too: exit status
        # turns non-zero only when will_retry is false (lib.rs:1484-1490).
        self.emit({"type": "error", "message": message})

    def error_item(self, message: str) -> None:
        # Non-fatal error item: item.completed, item {id, type "error", message} (exec_events.rs:32-33, 98-102, 131-132, 310-312).
        self.emit({"type": "item.completed", "item": {"id": self.item_id(), "type": "error", "message": message}})

    def agent_message(self, text: str) -> None:
        # Agent message: item.completed, item {id, type "agent_message", text} (exec_events.rs:110, 138-140; jsonl.rs:487-494).
        self.final_message = text
        self.emit({"type": "item.completed", "item": {"id": self.item_id(), "type": "agent_message", "text": text}})

    def turn_completed(self) -> None:
        # turn.completed with usage; the five token fields of Usage (exec_events.rs:19-21, 50-52, 61-73). The docs sample omits
        # cache_write_input_tokens; the 0.174.0 source always serializes it.
        usage = {"input_tokens": 24, "cached_input_tokens": 0, "cache_write_input_tokens": 0, "output_tokens": 7,
                 "reasoning_output_tokens": 0}
        self.emit({"type": "turn.completed", "usage": usage})

    def turn_failed(self, message: str) -> None:
        # turn.failed with error.message (exec_events.rs:23-24, 55-57, 92-94; jsonl.rs:542-561).
        self.emit({"type": "turn.failed", "error": {"message": message}})


def write_last_message(path: str | None, text: str | None) -> None:
    # -o is written only after a completed turn (jsonl.rs:536, 543-544, 642-648), with the final agent message (event_processor.rs:42).
    if path is not None:
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write(text or "")


def hang(e: Emitter) -> None:
    def on_sigint(signum, frame) -> None:
        # SIGINT interrupts the turn (lib.rs:1273-1277, 1446-1464); an Interrupted turn emits no event (jsonl.rs:563-566) and
        # sets error_seen, so exit 1 (lib.rs:1491-1501, 1554-1556). No SIGTERM handler: the default action ends the process.
        sys.exit(1)

    signal.signal(signal.SIGINT, on_sigint)
    e.thread_started(str(uuid.uuid4()))
    e.turn_started()
    # A shell-tool child: on POSIX in its own session, as Codex calls setsid for shell-tool children (spawn.rs:106-111,
    # process_group.rs:51-52). Its standard streams are closed so it does not hold the fake's stdout pipe open.
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=os.name == "posix")
    pidfile = os.environ.get("HIVES_FAKE_PIDFILE")
    if pidfile:
        tmp = pidfile + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="") as f:
            f.write(str(child.pid))
        os.replace(tmp, pidfile)  # atomic, so a poller never reads a partial pid
    while True:
        time.sleep(3600)


def main(argv: list[str]) -> int:
    log = os.environ.get("HIVES_FAKE_LOG")
    if log:
        with open(log, "a", encoding="utf-8", newline="") as f:
            f.write(json.dumps({"argv": argv, "env": sorted(os.environ)}) + "\n")  # names only, never values
    opts, positional = parse(argv)
    resume_id = positional[1] if positional[:1] == ["resume"] else None
    prompt_arg = positional[-1] if positional and (resume_id is None or len(positional) == 3) else None
    # `-` or no prompt argument: the prompt is read from stdin (cli.rs:106-108, lib.rs:2629-2665).
    prompt = sys.stdin.buffer.read().decode("utf-8") if prompt_arg in (None, "-") else prompt_arg
    first = prompt.splitlines()[0].strip() if prompt.strip() else ""
    scenario = first.split(":", 1)[1].strip() if first.startswith("scenario:") else "success"

    if resume_id is not None and opts.get("--ephemeral"):
        # An ephemeral run persists no session rollout (docs, --ephemeral), so the session cannot be found. The real error text
        # from thread/resume for a missing session is not in the saved sources (lib.rs:1088-1097 only forwards it): this is a
        # stand-in message, and exit 1 matches the error exits in lib.rs.
        print(f"Error: fake: no saved session {resume_id} (the run was --ephemeral)", file=sys.stderr)
        return 1
    if scenario == "crash":
        return 1

    e = Emitter()
    if scenario == "hang":
        hang(e)
    # On resume, thread.started carries the resumed thread id (jsonl.rs:407-411 from the resume response, lib.rs:1101-1105).
    e.thread_started(resume_id or str(uuid.uuid4()))
    e.turn_started()
    if scenario in ("failure", "usage-limit"):
        e.turn_failed(USAGE_LIMIT_TEXT if scenario == "usage-limit" else "fake: turn failed")
        return 1  # a Failed turn sets error_seen (lib.rs:1491-1501) and exits 1 (lib.rs:1554-1556)
    if scenario == "retrying-then-ok":
        e.stream_error("fake: stream error, retrying")
    elif scenario == "reroute":
        # Format "model rerouted: {from} -> {to} ({reason:?})" (jsonl.rs:498-509).
        e.error_item(f"model rerouted: {opts.get('model', 'unknown')} -> {REROUTE_TO} ({REROUTE_REASON})")
    elif scenario not in ("success", "resume"):
        print(f"fake: unknown scenario {scenario!r}", file=sys.stderr)
        return 1
    e.agent_message(f"fake: {scenario} done")
    e.turn_completed()
    write_last_message(opts.get("last"), e.final_message)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
