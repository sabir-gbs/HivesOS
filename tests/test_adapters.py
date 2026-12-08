# SPDX-License-Identifier: AGPL-3.0-or-later
"""The provider CLI adapters against the fake clients in tests/fakecli: plan item H1, HIVESOS.md sections 4.2 and 5.

Every run here starts a fake script, never a provider client, so no model is called and no quota is used. A pass is FAKE_PASS evidence only.
"""
import json
import os
import sys
import tempfile
import time
import types
import inspect
import unittest
from pathlib import Path
from unittest import mock

from hivesos import adapters, argv, proctree
from hivesos.adapters import CLAUDE, CODEX, CliAdapter
from hivesos.auth import AuthReading
from hivesos.broker import Broker, LaunchRefused, LaunchRequest
from hivesos.computeruse import host_platform
from hivesos.store import Store

FAKES = Path(__file__).resolve().parent / "fakecli"
DUMMY = "dummy-0123456789"
POSIX = os.name == "posix"


def request(task: str, wp: str = "wp1", role: str = "general-worker", **kw) -> LaunchRequest:  # type: ignore[no-untyped-def]
    return LaunchRequest(root_id="r", work_package=wp, attempt=1, invocation_id=f"inv-{wp}", role=role, task=task, **kw)


def lease(n: int):  # type: ignore[no-untyped-def]
    return types.SimpleNamespace(lease_id=n)  # the adapter reads only the id


class Base(unittest.TestCase):
    provider = CODEX
    fake = "fake_codex.py"

    def setUp(self) -> None:
        qualified = mock.patch.object(adapters, "TREE_CONTROL_QUALIFIED", frozenset({host_platform()}))  # fakes only: see TreeControlTests
        qualified.start()
        self.addCleanup(qualified.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.work = self.tmp / "work"
        self.work.mkdir()
        self.log = self.tmp / "fake.log"
        self.pidfile = self.tmp / "grandchild.pid"
        self.env = {**os.environ, "ANTHROPIC_API_KEY": DUMMY, "OPENAI_API_KEY": DUMMY, "HIVES_FAKE_LOG": str(self.log),
                    "HIVES_FAKE_PIDFILE": str(self.pidfile)}
        self.adapter = self.make()

    def make(self, command=None):  # type: ignore[no-untyped-def]
        return CliAdapter(self.provider, command or [sys.executable, str(FAKES / self.fake)], env=self.env, run_dir=self.tmp / "runs",
                          choose=lambda r: ("gpt-6.2-sol" if self.provider == CODEX else "claude-opus-5-5", "high"),
                          workdir=lambda r: str(self.work), client_version="2.1.336", grace=2.0, confirm_within=10.0)

    def run_to_end(self, task: str, n: int = 1, timeout: float = 30.0):  # type: ignore[no-untyped-def]
        handle = self.adapter.start(lease(n), request(task, wp=f"wp{n}"))
        end = time.monotonic() + timeout
        while True:
            status = self.adapter.poll(handle)
            if status.state != "running" and self.adapter._runs[handle].tree.poll() is not None:
                return handle, self.adapter.poll(handle)
            if time.monotonic() > end:
                self.adapter.cancel(handle)
                self.fail(f"the fake did not finish within {timeout}s")
            time.sleep(0.05)

    def logged(self) -> list[dict]:  # type: ignore[type-arg]
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines() if line.strip()]


class CodexAdapterTests(Base):
    def test_a_successful_run_exits_zero_and_reports_its_thread(self) -> None:
        handle, status = self.run_to_end("scenario: success\ndo the work")
        self.assertEqual((status.state, status.exit_code, status.failure), ("exited", 0, None))
        self.assertRegex(status.session or "", r"^[0-9a-f-]{36}$")
        self.assertIsNotNone(status.last_event)
        self.assertEqual(self.adapter._runs[handle].seen, ["thread.started", "turn.started", "item.completed", "turn.completed"])

    def test_the_child_gets_the_built_argument_list_and_no_credential(self) -> None:
        self.run_to_end("scenario: success")
        [entry] = self.logged()
        self.assertEqual(entry["argv"][:4], ["exec", "--json", "-m", "gpt-6.2-sol"])
        self.assertIn('model_reasoning_effort="high"', entry["argv"])
        self.assertEqual(entry["argv"][entry["argv"].index("--sandbox") + 1], "read-only")
        self.assertEqual(entry["argv"][-1], "-")
        self.assertNotIn("OPENAI_API_KEY", entry["env"])
        self.assertNotIn("ANTHROPIC_API_KEY", entry["env"])  # the other provider's key too
        self.assertNotIn(DUMMY, self.log.read_text(encoding="utf-8"))

    def test_a_failed_turn_is_a_failure_with_no_kind_because_exec_output_does_not_say_one(self) -> None:
        _, status = self.run_to_end("scenario: failure")
        self.assertEqual((status.state, status.exit_code, status.failure), ("failed", 1, None))
        _, status = self.run_to_end("scenario: usage-limit", n=2)
        self.assertEqual((status.state, status.failure), ("failed", None))

    def test_an_error_event_while_the_service_retries_is_not_a_failure(self) -> None:
        handle, status = self.run_to_end("scenario: retrying-then-ok")
        self.assertEqual((status.state, status.exit_code), ("exited", 0))
        self.assertIn("error", self.adapter._runs[handle].seen)

    def test_a_crash_with_no_output_is_an_exit_with_its_code(self) -> None:
        _, status = self.run_to_end("scenario: crash")
        self.assertEqual((status.state, status.exit_code, status.session), ("exited", 1, None))

    def test_the_task_file_is_private_and_removed_once_the_process_ends(self) -> None:
        handle = self.adapter.start(lease(1), request("scenario: hang\nsecret-ish task text"))
        stdin = self.adapter._runs[handle].folder / "stdin"
        self.assertTrue(stdin.exists())
        if POSIX:
            self.assertEqual(stdin.stat().st_mode & 0o777, 0o600)
        self.assertTrue(self.adapter.cancel(handle).confirmed)
        self.assertFalse(stdin.exists())

    def test_cancel_ends_the_tree_and_locate_then_reads_gone(self) -> None:
        handle = self.adapter.start(lease(1), request("scenario: hang"))
        self.assertEqual(self.adapter.poll(handle).state, "running")
        self.assertEqual(self.adapter.locate(lease(1), handle).state, "alive")
        ended = self.adapter.cancel(handle)
        self.assertTrue(ended.confirmed, ended.detail)
        self.assertEqual(self.adapter.locate(lease(1), handle).state, "gone")
        if POSIX and self.pidfile.exists():  # the fake's grandchild sits in its own session, like Codex's shell tools: still a gap on macOS
            pid = int(self.pidfile.read_text(encoding="utf-8"))
            if proctree.pid_alive(pid):
                os.kill(pid, 9)

    def test_a_handle_from_an_earlier_broker_is_never_called_alive(self) -> None:
        self.assertEqual(self.make().locate(lease(7), f"{self.provider}:7").state, "unverified")
        with self.assertRaises(KeyError):
            self.adapter.poll(f"{self.provider}:7")

    def test_a_client_that_cannot_start_is_a_refused_launch_and_leaves_nothing(self) -> None:
        missing = self.make(command=[str(self.tmp / "no-such-client")])
        with self.assertRaises(LaunchRefused):
            missing.start(lease(1), request("scenario: success"))
        self.assertEqual(list((self.tmp / "runs").iterdir()), [])

    def test_one_lease_starts_one_process(self) -> None:
        handle = self.adapter.start(lease(1), request("scenario: hang"))
        try:
            with self.assertRaises(LaunchRefused):
                self.adapter.start(lease(1), request("scenario: hang"))
        finally:
            self.adapter.cancel(handle)

    def test_bad_construction_is_refused(self) -> None:
        for kw in (dict(provider="other"), dict(command=[]), dict(command=["x", 5]), dict(workdir=None)):
            args = dict(provider=CODEX, command=[sys.executable], workdir=lambda r: str(self.work)) | kw
            with self.subTest(kw), self.assertRaises(ValueError):
                CliAdapter(args.pop("provider"), args.pop("command"), env={}, run_dir=self.tmp, choose=lambda r: ("m", "high"), **args)

    def test_the_broker_runs_a_codex_role_through_the_adapter_to_the_end(self) -> None:
        store = Store(self.tmp / "s.db")
        self.addCleanup(store.close)
        store.create_root("r", max_live=12)
        broker = Broker(store, {CODEX: self.adapter}, env={"PATH": os.environ.get("PATH", "")}, auth=lambda p: AuthReading(p, "chatgpt"))
        out = broker.launch(request("scenario: success", role="backend-worker"))
        self.assertEqual(out.status, "started", out.reasons)
        end = time.monotonic() + 30
        while not broker.pump():
            self.assertLess(time.monotonic(), end, "the lease was not released")
            time.sleep(0.05)
        self.assertEqual(store.get_lease(out.lease.lease_id).final_state, "completed")


class _Tree:
    """A process that has exited with `code`, for the parser tests."""

    def __init__(self, code):  # type: ignore[no-untyped-def]
        self.code = code

    def poll(self):  # type: ignore[no-untyped-def]
        return self.code


class ParserTests(Base):
    """The events read one by one, each cause on its own (the fakes send several at once)."""

    def feed(self, provider: str, events, code=None, raw: bytes = b""):  # type: ignore[no-untyped-def]
        from hivesos.adapters import _Run
        self.provider = provider
        adapter = self.make()
        folder = self.tmp / f"feed-{len(list(self.tmp.iterdir()))}"
        folder.mkdir()
        (folder / "stdout").write_bytes(raw or b"".join(json.dumps(e).encode() + b"\n" for e in events))
        adapter._runs["h"] = _Run(_Tree(code), folder)  # type: ignore[arg-type]
        return adapter, adapter.poll("h")

    def test_each_claude_cause_alone(self) -> None:
        for events, want in (([{"type": "assistant", "error": "authentication_failed"}], "auth"),
                             ([{"type": "assistant", "error": "oauth_org_not_allowed"}], "auth"),
                             ([{"type": "assistant", "error": "account_on_hold"}], "auth"),
                             ([{"type": "assistant", "error": "rate_limit"}], "rate-limit"),
                             ([{"type": "assistant", "error": "billing_error"}], "quota"),
                             ([{"type": "assistant", "error": "overloaded"}], None),
                             ([{"type": "rate_limit_event", "rate_limit_info": {"status": "rejected"}}], "rate-limit"),
                             ([{"type": "rate_limit_event", "rate_limit_info": {"status": "rejected", "errorCode": "credits_required"}}], "quota"),
                             ([{"type": "rate_limit_event", "rate_limit_info": {"status": "allowed_warning"}}], None),
                             ([{"type": "assistant", "error": "rate_limit"}, {"type": "assistant", "error": "authentication_failed"}], "rate-limit")):
            with self.subTest(events):
                _, status = self.feed(CLAUDE, events + [{"type": "result", "subtype": "success", "is_error": True}], code=1)
                self.assertEqual((status.state, status.failure), ("failed", want))

    def test_an_exit_is_not_final_until_its_output_is_drained_and_a_last_line_without_a_newline_counts(self) -> None:
        raw = b"x" * adapters.MAX_READ + b"\n" + json.dumps({"type": "result", "is_error": True}).encode()  # audit finding M-14
        adapter, status = self.feed(CLAUDE, [], code=0, raw=raw)
        self.assertEqual((status.state, adapter.poll("h").state), ("running", "failed"))

    def test_a_named_cause_and_a_failed_exit_fail_even_without_a_result(self) -> None:
        _, status = self.feed(CLAUDE, [{"type": "rate_limit_event", "rate_limit_info": {"status": "rejected"}}], code=1)
        self.assertEqual((status.state, status.failure), ("failed", "rate-limit"))
        _, status = self.feed(CLAUDE, [{"type": "rate_limit_event", "rate_limit_info": {"status": "rejected"}}], code=None)
        self.assertEqual(status.state, "running")  # a rejection the client is still handling is not yet an end
        _, status = self.feed(CLAUDE, [{"type": "rate_limit_event", "rate_limit_info": {"status": "rejected"}}], code=0)
        self.assertEqual(status.state, "exited")

    def test_a_line_split_across_two_polls_is_read_once_whole(self) -> None:
        line = json.dumps({"type": "system", "subtype": "init", "session_id": "s-1"}).encode()
        adapter, status = self.feed(CLAUDE, [], raw=line[:10])
        self.assertIsNone(status.session)
        with open(adapter._runs["h"].folder / "stdout", "ab") as f:
            f.write(line[10:] + b"\n")
        self.assertEqual(adapter.poll("h").session, "s-1")
        self.assertEqual(adapter._runs["h"].seen, ["system"])

    def test_the_task_file_is_removed_when_the_process_exits_on_its_own(self) -> None:
        handle, _ = self.run_to_end("scenario: success")
        self.assertFalse((self.adapter._runs[handle].folder / "stdin").exists())


class ClaudeAdapterTests(Base):
    provider = CLAUDE
    fake = "fake_claude.py"

    def test_a_successful_run_exits_zero_and_reports_its_session(self) -> None:
        handle, status = self.run_to_end("scenario: success\ndo the work")
        self.assertEqual((status.state, status.exit_code, status.failure), ("exited", 0, None))
        self.assertRegex(status.session or "", r"^[0-9a-f-]{36}$")
        self.assertEqual(self.adapter._runs[handle].seen, ["system", "assistant", "result"])

    def test_the_child_gets_the_built_argument_list_and_no_credential(self) -> None:
        self.run_to_end("scenario: success")
        [entry] = self.logged()
        self.assertEqual(entry["argv"][:4], ["-p", argv.TASK_ON_STDIN, "--output-format", "stream-json"])
        self.assertEqual(entry["argv"][entry["argv"].index("--model") + 1], "claude-opus-5-5")
        self.assertEqual(entry["argv"][entry["argv"].index("--effort") + 1], "high")
        self.assertEqual(entry["argv"][entry["argv"].index("--permission-mode") + 1], "default")
        self.assertNotIn("ANTHROPIC_API_KEY", entry["env"])
        self.assertNotIn("OPENAI_API_KEY", entry["env"])  # the other provider's key too
        self.assertNotIn(DUMMY, self.log.read_text(encoding="utf-8"))

    def test_each_documented_cause_is_named(self) -> None:
        for n, (scenario, want) in enumerate((("auth-failure", "auth"), ("rate-limit", "rate-limit"), ("max-turns", None)), start=1):
            with self.subTest(scenario):
                _, status = self.run_to_end(f"scenario: {scenario}", n=n)
                self.assertEqual((status.state, status.failure), ("failed", want))
                self.assertNotEqual(status.exit_code, 0)

    def test_a_line_that_is_not_an_event_is_skipped(self) -> None:
        handle, status = self.run_to_end("scenario: garbage")
        self.assertEqual((status.state, status.exit_code), ("exited", 0))
        self.assertEqual(self.adapter._runs[handle].seen[-1], "result")

    def test_a_crash_with_no_output_is_an_exit_with_its_code(self) -> None:
        _, status = self.run_to_end("scenario: crash")
        self.assertEqual((status.state, status.exit_code, status.session), ("exited", 2, None))

    def test_cancel_ends_the_whole_tree(self) -> None:
        handle = self.adapter.start(lease(1), request("scenario: hang"))
        end = time.monotonic() + 15
        while not self.pidfile.exists():
            self.assertLess(time.monotonic(), end, "the fake did not start its child")
            time.sleep(0.05)
        child = int(self.pidfile.read_text(encoding="utf-8").strip())
        ended = self.adapter.cancel(handle)
        self.assertTrue(ended.confirmed, ended.detail)
        self.assertFalse(proctree.pid_alive(child))  # the child stayed in the group, so the group kill reached it

    def test_a_call_that_cannot_be_built_is_a_refused_launch_and_frees_its_slot(self) -> None:
        adapter = CliAdapter(CLAUDE, [sys.executable, str(FAKES / "fake_claude.py")], env=self.env, run_dir=self.tmp / "runs",
                             choose=lambda r: ("claude-opus-5-5", "turbo"), client_version="2.1.336")
        store = Store(self.tmp / "s.db")
        self.addCleanup(store.close)
        store.create_root("r", max_live=12)
        broker = Broker(store, {CLAUDE: adapter}, env={"PATH": os.environ.get("PATH", "")}, auth=lambda p: AuthReading(p, "claude.ai"))
        out = broker.launch(request("scenario: success"))
        self.assertEqual((out.status, out.reasons, store.held_count("r")), ("start-refused", ("the call cannot be built: ArgvError",), 0))
        self.assertFalse((self.tmp / "runs").exists() and any((self.tmp / "runs").iterdir()))

    def test_the_broker_runs_a_claude_role_through_the_adapter_to_the_end(self) -> None:
        store = Store(self.tmp / "s.db")
        self.addCleanup(store.close)
        store.create_root("r", max_live=12)
        broker = Broker(store, {CLAUDE: self.adapter}, env={"PATH": os.environ.get("PATH", "")}, auth=lambda p: AuthReading(p, "claude.ai"))
        out = broker.launch(request("scenario: success"))
        self.assertEqual(out.status, "started", out.reasons)
        end = time.monotonic() + 30
        while not broker.pump():
            self.assertLess(time.monotonic(), end, "the lease was not released")
            time.sleep(0.05)
        self.assertEqual(store.get_lease(out.lease.lease_id).final_state, "completed")
        notes = [e["payload"] for e in store.events("r") if e["kind"] == "broker-session"]
        self.assertEqual(len(notes), 1)


if __name__ == "__main__":
    unittest.main()


class TreeControlTests(unittest.TestCase):
    """Audit finding M-12, owner decision 2026-12-04: until whole-tree control is qualified on a platform, every client launch there is refused."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.log = self.tmp / "fake.log"

    def test_no_platform_is_qualified_yet(self) -> None:
        self.assertEqual(adapters.TREE_CONTROL_QUALIFIED, frozenset())

    def test_an_unqualified_platform_refuses_the_launch_before_anything_starts(self) -> None:
        adapter = CliAdapter(CLAUDE, [sys.executable, str(FAKES / "fake_claude.py")], env={**os.environ, "HIVES_FAKE_LOG": str(self.log)},
                             run_dir=self.tmp / "runs", choose=lambda r: ("claude-opus-5-5", "high"), client_version="2.1.336")
        store = Store(self.tmp / "s.db")
        self.addCleanup(store.close)
        store.create_root("r", max_live=12)
        broker = Broker(store, {CLAUDE: adapter}, env={"PATH": os.environ.get("PATH", "")}, auth=lambda p: AuthReading(p, "claude.ai"))
        out = broker.launch(request("scenario: success"))
        self.assertEqual((out.status, out.reasons, store.held_count("r")), ("start-refused", ("process-tree-control-unverified",), 0))
        self.assertFalse(self.log.exists())  # the client never ran
        self.assertFalse((self.tmp / "runs").exists())

    def test_no_constructor_argument_can_vouch_for_the_controller(self) -> None:
        names = set(inspect.signature(CliAdapter).parameters)
        self.assertEqual(names, {"provider", "command", "env", "run_dir", "choose", "workdir", "client_version", "clock", "grace", "confirm_within"})
