# SPDX-License-Identifier: AGPL-3.0-or-later
"""Contract tests for the fake Codex CLI in tests/fakecli/fake_codex.py.

Each test launches the fake exactly as the adapter will: the argument list from hivesos.argv.codex_exec_argv with the
executable swapped for the fake script, and the prompt on standard input.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path

from hivesos.argv import codex_exec_argv

FAKE = Path(__file__).resolve().parent / "fakecli" / "fake_codex.py"


class FakeCodexTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def argv(self, *, resume: str | None = None, **kw) -> list[str]:
        built = codex_exec_argv(sys.executable, model="gpt-test", effort="high", sandbox="read-only", workdir=str(self.tmp), **kw)
        args = built[1:]
        if resume is not None:
            args = args[:-1] + ["resume", resume, "-"]
        return [sys.executable, str(FAKE)] + args

    def run_fake(self, prompt: str, *, args: list[str] | None = None, env: dict[str, str] | None = None, **kw):
        return subprocess.run(args or self.argv(**kw), input=prompt.encode("utf-8"), capture_output=True, timeout=60,
                              env={**os.environ, **(env or {})})

    def events(self, proc) -> list[dict]:
        lines = proc.stdout.decode("utf-8").splitlines()
        return [json.loads(line) for line in lines]  # every stdout line must be JSON

    def types(self, proc) -> list[str]:
        return [e["type"] for e in self.events(proc)]

    def test_success(self) -> None:
        p = self.run_fake("do it")
        self.assertEqual(p.returncode, 0, p.stderr)
        ev = self.events(p)
        self.assertEqual([e["type"] for e in ev], ["thread.started", "turn.started", "item.completed", "turn.completed"])
        uuid.UUID(ev[0]["thread_id"])
        self.assertEqual(ev[2]["item"]["type"], "agent_message")
        self.assertTrue(ev[2]["item"]["id"].startswith("item_"))
        self.assertIsInstance(ev[2]["item"]["text"], str)
        self.assertEqual(set(ev[3]["usage"]), {"input_tokens", "cached_input_tokens", "cache_write_input_tokens",
                                               "output_tokens", "reasoning_output_tokens"})
        self.assertTrue(all(isinstance(v, int) for v in ev[3]["usage"].values()))

    def test_scenario_line_selects_success_explicitly(self) -> None:
        p = self.run_fake("scenario: success\nrest")
        self.assertEqual(p.returncode, 0)
        self.assertEqual(self.types(p)[-1], "turn.completed")

    def test_output_last_message_file(self) -> None:
        out = self.tmp / "last.txt"
        p = self.run_fake("scenario: success", last_message_file=str(out))
        self.assertEqual(p.returncode, 0, p.stderr)
        msg = [e for e in self.events(p) if e["type"] == "item.completed"][0]["item"]["text"]
        self.assertEqual(out.read_text(encoding="utf-8"), msg)

    def test_failure_does_not_write_last_message_file(self) -> None:
        out = self.tmp / "last.txt"
        p = self.run_fake("scenario: failure", last_message_file=str(out))
        self.assertEqual(p.returncode, 1)
        self.assertFalse(out.exists())

    def test_failure(self) -> None:
        p = self.run_fake("scenario: failure")
        self.assertEqual(p.returncode, 1)
        ev = self.events(p)
        self.assertEqual([e["type"] for e in ev], ["thread.started", "turn.started", "turn.failed"])
        self.assertIsInstance(ev[-1]["error"]["message"], str)

    def test_retrying_then_ok(self) -> None:
        p = self.run_fake("scenario: retrying-then-ok")
        self.assertEqual(p.returncode, 0)
        ev = self.events(p)
        self.assertEqual([e["type"] for e in ev], ["thread.started", "turn.started", "error", "item.completed", "turn.completed"])
        self.assertIsInstance(ev[2]["message"], str)

    def test_usage_limit(self) -> None:
        p = self.run_fake("scenario: usage-limit")
        self.assertEqual(p.returncode, 1)
        ev = self.events(p)
        self.assertEqual(ev[-1]["type"], "turn.failed")
        self.assertIn("usage limit", ev[-1]["error"]["message"])

    def test_reroute(self) -> None:
        p = self.run_fake("scenario: reroute")
        self.assertEqual(p.returncode, 0)
        ev = self.events(p)
        self.assertEqual([e["type"] for e in ev], ["thread.started", "turn.started", "item.completed", "item.completed", "turn.completed"])
        self.assertEqual(ev[2]["item"]["type"], "error")
        self.assertRegex(ev[2]["item"]["message"], r"^model rerouted: gpt-test -> \S+ \(\S+\)$")
        self.assertEqual(ev[3]["item"]["type"], "agent_message")
        self.assertNotEqual(ev[2]["item"]["id"], ev[3]["item"]["id"])

    def test_crash(self) -> None:
        p = self.run_fake("scenario: crash")
        self.assertEqual(p.returncode, 1)
        self.assertEqual(p.stdout, b"")

    def test_resume_keeps_thread_id(self) -> None:
        sid = str(uuid.uuid4())
        p = self.run_fake("scenario: resume", resume=sid, ephemeral=False)
        self.assertEqual(p.returncode, 0, p.stderr)
        ev = self.events(p)
        self.assertEqual(ev[0], {"type": "thread.started", "thread_id": sid})
        self.assertEqual(ev[-1]["type"], "turn.completed")

    def test_resume_with_ephemeral_fails(self) -> None:
        p = self.run_fake("scenario: resume", resume=str(uuid.uuid4()), ephemeral=True)
        self.assertEqual(p.returncode, 1)
        self.assertEqual(p.stdout, b"")
        self.assertNotEqual(p.stderr, b"")

    def test_every_codex_exec_argv_flag_is_accepted(self) -> None:
        schema = self.tmp / "schema.json"
        schema.write_text("{}", encoding="utf-8")
        p = self.run_fake("x", output_schema=str(schema), last_message_file=str(self.tmp / "o.txt"), ephemeral=True,
                          skip_git_repo_check=True, ignore_user_config=True)
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_unknown_flag_is_a_usage_error(self) -> None:
        args = self.argv()
        p = self.run_fake("x", args=args[:-1] + ["--no-such-flag", "-"])
        self.assertEqual(p.returncode, 2)
        self.assertEqual(p.stdout, b"")
        self.assertIn(b"--no-such-flag", p.stderr)

    def test_bad_sandbox_value_is_a_usage_error(self) -> None:
        args = self.argv()
        i = args.index("--sandbox")
        p = self.run_fake("x", args=args[:i + 1] + ["nope"] + args[i + 2:])
        self.assertEqual(p.returncode, 2)

    def test_missing_exec_subcommand_is_a_usage_error(self) -> None:
        p = self.run_fake("x", args=[sys.executable, str(FAKE), "--json", "-"])
        self.assertEqual(p.returncode, 2)

    def test_log_has_argv_and_env_names_not_values(self) -> None:
        log = self.tmp / "log.jsonl"
        secret = "dummy-0123456789"
        env = {"HIVES_FAKE_LOG": str(log), "HIVES_FAKE_DUMMY": secret}
        args = self.argv()
        self.run_fake("x", args=args, env=env)
        self.run_fake("x", args=args, env=env)
        lines = log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2)
        rec = json.loads(lines[0])
        self.assertEqual(rec["argv"], args[2:])
        self.assertIn("HIVES_FAKE_DUMMY", rec["env"])
        self.assertEqual(rec["env"], sorted(rec["env"]))
        self.assertNotIn(secret, log.read_text(encoding="utf-8"))

    @unittest.skipIf(os.name == "nt", "SIGINT to a child process and setsid have no Windows equivalent")
    def test_hang_sigint_ends_turn_and_leaves_grandchild(self) -> None:
        pidfile = self.tmp / "grandchild.pid"
        task = self.tmp / "task.txt"
        task.write_bytes(b"scenario: hang\n")
        with open(task, "rb") as stdin:  # a file, as the adapter gives it: communicate() on 3.11 and 3.12 flushes a closed stdin pipe
            proc = subprocess.Popen(self.argv(), stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    env={**os.environ, "HIVES_FAKE_PIDFILE": str(pidfile)})
        self.addCleanup(proc.kill)
        deadline = time.monotonic() + 30
        while not pidfile.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(pidfile.exists(), "pidfile never appeared")
        grandchild = int(pidfile.read_text(encoding="utf-8"))
        self.addCleanup(self._kill_quietly, grandchild)
        self.assertNotEqual(os.getsid(grandchild), os.getsid(proc.pid))
        proc.send_signal(signal.SIGINT)
        out, _ = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 1)
        types = [json.loads(line)["type"] for line in out.decode("utf-8").splitlines()]
        self.assertEqual(types, ["thread.started", "turn.started"])
        os.kill(grandchild, 0)  # the grandchild outlives the fake, as a setsid child outlives Codex
        os.kill(grandchild, signal.SIGKILL)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                os.kill(grandchild, 0)
            except ProcessLookupError:
                return
            time.sleep(0.05)
        self.fail(f"grandchild {grandchild} is still alive")

    @staticmethod
    def _kill_quietly(pid: int) -> None:
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


if __name__ == "__main__":
    unittest.main()
