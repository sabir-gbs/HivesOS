# SPDX-License-Identifier: AGPL-3.0-or-later
"""Contract tests for tests/fakecli/fake_claude.py, the stand-in Claude Code CLI the adapter tests launch.

Every run uses the exact argument list hivesos.argv.claude_argv builds, with the fake in place of the client.
"""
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

from hivesos import argv

FAKE = Path(__file__).resolve().parent / "fakecli" / "fake_claude.py"
EXE = os.path.abspath(sys.executable)
MODEL = "claude-opus-5-5"


def build(**kw) -> list[str]:
    """The fake's command line: [python, fake] plus everything claude_argv puts after the executable."""
    return [sys.executable, str(FAKE)] + argv.claude_argv(EXE, model=MODEL, effort="high", **kw)[1:]


def run(task: str, cmd: list[str] | None = None, *, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd or build(), input=task.encode("utf-8"), capture_output=True, env=env, timeout=60)


def events(out: bytes) -> list[dict]:
    return [json.loads(line) for line in out.decode("utf-8").splitlines()]


class SuccessTests(unittest.TestCase):
    def test_success_stream_is_init_assistant_result(self) -> None:
        p = run("scenario: success\ndo the thing")
        self.assertEqual(p.returncode, 0, p.stderr)
        ev = events(p.stdout)
        self.assertEqual([e["type"] for e in ev], ["system", "assistant", "result"])
        init, msg, res = ev
        self.assertEqual(init["subtype"], "init")
        self.assertEqual(init["model"], MODEL)
        self.assertEqual(init["permissionMode"], "default")
        self.assertIsInstance(init["tools"], list)
        self.assertEqual(init["cwd"], os.getcwd())
        self.assertEqual(msg["message"]["model"], MODEL)
        self.assertEqual((res["subtype"], res["is_error"]), ("success", False))
        self.assertIsInstance(res["result"], str)
        self.assertIsInstance(res["num_turns"], int)
        self.assertIsInstance(res["usage"], dict)
        ids = {e["session_id"] for e in ev}
        self.assertEqual(len(ids), 1)
        uuid.UUID(ids.pop())

    def test_no_scenario_line_means_success(self) -> None:
        p = run("just a task")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(events(p.stdout)[-1]["subtype"], "success")

    def test_unknown_scenario_is_refused(self) -> None:
        p = run("scenario: nope\n")
        self.assertEqual(p.returncode, 1)
        self.assertEqual(p.stdout, b"")

    def test_every_option_claude_argv_can_produce_is_accepted(self) -> None:
        sid = str(uuid.uuid4())
        with tempfile.TemporaryDirectory() as d:
            cmd = build(permission_mode="plan", allowed_tools=("Read", "Edit"), disallowed_tools=("Bash",), safe_mode=True,
                        session_id=sid, add_dirs=(os.path.abspath(d),))
            p = run("scenario: success\n", cmd)
        self.assertEqual(p.returncode, 0, p.stderr)
        init = events(p.stdout)[0]
        self.assertEqual(init["permissionMode"], "plan")
        self.assertNotIn("Bash", init["tools"])
        self.assertEqual({e["session_id"] for e in events(p.stdout)}, {sid})


class FailureTests(unittest.TestCase):
    def test_auth_failure(self) -> None:
        p = run("scenario: auth-failure\n")
        self.assertNotEqual(p.returncode, 0)
        ev = events(p.stdout)
        self.assertEqual([e["type"] for e in ev], ["system", "assistant", "result"])
        self.assertEqual(ev[1]["error"], "authentication_failed")
        self.assertTrue(ev[2]["is_error"])
        self.assertTrue(ev[2]["result"].startswith("Failed to authenticate"))

    def test_rate_limit(self) -> None:
        p = run("scenario: rate-limit\n")
        self.assertNotEqual(p.returncode, 0)
        ev = events(p.stdout)
        self.assertEqual([e["type"] for e in ev], ["system", "rate_limit_event", "assistant", "result"])
        self.assertEqual(ev[1]["rate_limit_info"]["status"], "rejected")
        self.assertIsInstance(ev[1]["rate_limit_info"]["resetsAt"], int)
        self.assertEqual(ev[2]["error"], "rate_limit")
        self.assertTrue(ev[3]["is_error"])
        self.assertEqual(len({e["session_id"] for e in ev}), 1)

    def test_max_turns(self) -> None:
        p = run("scenario: max-turns\n")
        self.assertNotEqual(p.returncode, 0)
        ev = events(p.stdout)
        self.assertEqual([e["type"] for e in ev], ["system", "result"])
        self.assertEqual(ev[1]["subtype"], "error_max_turns")
        self.assertTrue(ev[1]["is_error"])
        self.assertNotIn("result", ev[1])  # only the success arm carries result

    def test_crash_exits_2_with_no_stdout(self) -> None:
        p = run("scenario: crash\n")
        self.assertEqual(p.returncode, 2)
        self.assertEqual(p.stdout, b"")

    def test_garbage_line_then_valid_result(self) -> None:
        p = run("scenario: garbage\n")
        self.assertEqual(p.returncode, 0, p.stderr)
        lines = p.stdout.decode("utf-8").splitlines()
        with self.assertRaises(json.JSONDecodeError):
            json.loads(lines[0])
        last = json.loads(lines[-1])
        self.assertEqual((last["type"], last["subtype"]), ("result", "success"))

    def test_unknown_flag_exits_1_on_stderr(self) -> None:
        p = run("scenario: success\n", build() + ["--no-such-flag"])
        self.assertEqual(p.returncode, 1)
        self.assertEqual(p.stdout, b"")
        self.assertIn(b"--no-such-flag", p.stderr)

    def test_bad_flag_value_exits_1(self) -> None:
        cmd = build()
        cmd[cmd.index("--effort") + 1] = "turbo"
        p = run("scenario: success\n", cmd)
        self.assertEqual(p.returncode, 1)
        self.assertEqual(p.stdout, b"")


class SessionTests(unittest.TestCase):
    def test_resume_echoes_the_id_on_every_event(self) -> None:
        sid = str(uuid.uuid4())
        p = run("scenario: resume\n", build(persist_session=True) + ["--resume", sid])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual({e["session_id"] for e in events(p.stdout)}, {sid})

    def test_without_resume_each_run_gets_a_fresh_uuid(self) -> None:
        a = {e["session_id"] for e in events(run("scenario: resume\n").stdout)}
        b = {e["session_id"] for e in events(run("scenario: resume\n").stdout)}
        self.assertEqual((len(a), len(b)), (1, 1))
        self.assertNotEqual(a, b)
        uuid.UUID(a.pop())


class FormatTests(unittest.TestCase):
    def test_json_prints_only_the_result(self) -> None:
        p = run("scenario: success\n", build(output_format="json"))
        self.assertEqual(p.returncode, 0, p.stderr)
        lines = p.stdout.decode("utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        res = json.loads(lines[0])
        self.assertEqual((res["type"], res["subtype"]), ("result", "success"))

    def test_json_error_result(self) -> None:
        p = run("scenario: max-turns\n", build(output_format="json"))
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(json.loads(p.stdout)["subtype"], "error_max_turns")

    def test_text_prints_the_result_text(self) -> None:
        cmd = build(output_format="json")
        cmd[cmd.index("--output-format") + 1] = "text"  # claude_argv never builds text; the fake still accepts it
        p = run("scenario: success\n", cmd)
        self.assertEqual(p.returncode, 0, p.stderr)
        res = json.loads(run("scenario: success\n", build(output_format="json")).stdout)
        self.assertEqual(p.stdout.decode("utf-8"), res["result"] + "\n")


class EnvLogTests(unittest.TestCase):
    def test_log_has_argv_and_env_names_but_no_values(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "fake.log"
            env = dict(os.environ, HIVES_FAKE_LOG=str(log), HIVES_DUMMY_NAME="dummy-0123456789")
            cmd = build()
            p = run("scenario: success\n", cmd, env=env)
            self.assertEqual(p.returncode, 0, p.stderr)
            text = log.read_text(encoding="utf-8")
        self.assertNotIn("dummy-0123456789", text)
        rec = json.loads(text.splitlines()[0])
        self.assertEqual(rec["argv"], cmd[2:])
        names = {n.upper() for n in rec["env"]}
        self.assertIn("HIVES_DUMMY_NAME", names)
        self.assertEqual(rec["env"], sorted(rec["env"]))


@unittest.skipIf(os.name == "nt", "POSIX signals: on Windows the adapter ends the fake with TerminateProcess and no handler runs")
class HangTests(unittest.TestCase):
    def start(self, d: str):
        pidfile = Path(d) / "grandchild.pid"
        proc = subprocess.Popen(build(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env=dict(os.environ, HIVES_FAKE_PIDFILE=str(pidfile)))
        proc.stdin.write(b"scenario: hang\n")
        proc.stdin.close()
        deadline = time.monotonic() + 30
        while not pidfile.exists():
            self.assertLess(time.monotonic(), deadline, "grandchild never wrote its pid")
            self.assertIsNone(proc.poll(), "fake exited before the grandchild started")
            time.sleep(0.05)
        gpid = int(pidfile.read_text(encoding="utf-8"))
        os.kill(gpid, 0)  # alive
        init = json.loads(proc.stdout.readline())
        self.assertEqual((init["type"], init["subtype"]), ("system", "init"))
        return proc, gpid

    def finish(self, proc, gpid: int) -> None:
        try:
            os.kill(gpid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=30)
        proc.stdout.close()
        proc.stderr.close()

    def test_sigterm_exits_143_and_records_no_result(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            proc, gpid = self.start(d)
            try:
                os.kill(proc.pid, signal.SIGTERM)
                self.assertEqual(proc.wait(timeout=30), 143)
                self.assertEqual(proc.stdout.read(), b"")  # the unfinished turn records no result
            finally:
                self.finish(proc, gpid)

    def test_sigint_ends_the_turn_with_an_error_result(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            proc, gpid = self.start(d)
            try:
                os.kill(proc.pid, signal.SIGINT)
                rc = proc.wait(timeout=30)
                self.assertNotIn(rc, (0, 143))
                rest = events(proc.stdout.read())
                self.assertEqual([e["type"] for e in rest], ["result"])
                self.assertEqual(rest[0]["subtype"], "error_during_execution")
                self.assertTrue(rest[0]["is_error"])
            finally:
                self.finish(proc, gpid)


if __name__ == "__main__":
    unittest.main()
