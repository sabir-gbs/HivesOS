# SPDX-License-Identifier: AGPL-3.0-or-later
"""The broker: the one launch path. HIVESOS.md sections 4.2 and 5, runtime evals RT-04, RT-05, RT-07 and RT-17 on fake adapters."""
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from datetime import datetime, timedelta, timezone
from pathlib import Path

from hivesos import argv
from hivesos.auth import AuthReading
from hivesos.backoff import BackoffPolicy
from hivesos.capacity import CapacityPolicy
from hivesos.computeruse import ComputerUse, VerifiedAdapter, claim_surface, host_platform
from hivesos.broker import Broker, LaunchRequest, NotOwned, Presence, RunStatus
from hivesos.store import InvalidTransition, StaleFence, Store
from hivesos.workspace import claim_writes
from tests.fakes import FakeAdapter, pem, subscription

T0 = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
SECRET = "s3cret-value-0123456789"
TASK = "classified task text 4711"


class Crash(BaseException):
    """Stands in for a broker that dies in the middle of a launch."""


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now


class Base(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "state.db"
        self.clock = Clock()
        self.store = Store(self.path, clock=self.clock)
        self.addCleanup(lambda: self.store.close())  # late-bound: tests reopen the store, and Windows cannot delete an open database
        self.store.create_root("r", max_live=12)
        self.claude, self.codex = FakeAdapter(), FakeAdapter("codex")
        self.env: dict[str, str] = {"PATH": "p"}
        self.readings: dict[str, AuthReading] = {}  # a provider with no entry reads as the subscription login
        self.auth_calls: list[str] = []
        self.broker = Broker(self.store, {"claude-code": self.claude, "codex": self.codex}, env=self.env, auth=self.auth)

    def auth(self, provider: str) -> AuthReading:
        self.auth_calls.append(provider)
        return self.readings.get(provider, subscription(provider))

    def req(self, wp: str, *, role: str = "general-worker", root: str = "r", attempt: int = 1, **kw) -> LaunchRequest:  # type: ignore[no-untyped-def]
        return LaunchRequest(root_id=root, work_package=wp, attempt=attempt, invocation_id=f"inv-{wp}", role=role, task=kw.pop("task", "do the work"), **kw)

    def go(self, wp: str, **kw):  # type: ignore[no-untyped-def]
        return self.broker.launch(self.req(wp, **kw))

    def kinds(self, root: str = "r") -> list[str]:
        return [e["kind"] for e in self.store.events(root)]

    def payloads(self, kind: str, root: str = "r") -> list[dict]:  # type: ignore[type-arg]
        return [e["payload"] for e in self.store.events(root) if e["kind"] == kind]

    def database_bytes(self) -> bytes:
        parts = [self.path, self.path.with_name(self.path.name + "-wal")]
        return b"".join(p.read_bytes() for p in parts if p.exists())

    def sql(self, stmt: str) -> list:  # type: ignore[type-arg]
        con = sqlite3.connect(self.path)
        try:
            return con.execute(stmt).fetchall()
        finally:
            con.close()

    def live(self) -> int:
        return len(self.claude.alive_handles()) + len(self.codex.alive_handles())


class LaunchTests(Base):
    def test_a_granted_request_starts_one_process_and_records_its_handle_at_once(self) -> None:
        out = self.go("a")
        self.assertEqual(out.status, "started")
        self.assertEqual((out.lease.state, out.lease.handle, out.lease.provider), ("running", "fake:1", "claude-code"))
        self.assertEqual(self.claude.started, [(out.lease.lease_id, "fake:1")])
        self.assertEqual(self.kinds(), ["root-created", "granted", "state", "handle-recorded"])
        self.assertEqual(self.payloads("state"), [{"old": "reserved", "new": "starting"}])

    def test_the_request_goes_to_the_adapter_of_its_roles_provider(self) -> None:
        out = self.go("a", role="backend-worker")
        self.assertEqual((out.status, out.lease.provider), ("started", "codex"))
        self.assertEqual((self.claude.started, len(self.codex.started)), ([], 1))
        self.assertEqual(self.codex.requests["codex:1"].task, "do the work")

    def test_the_task_text_is_never_stored(self) -> None:
        self.go("a", task=TASK)
        self.go("b", task=TASK, side_effects=("publish",))  # blocked
        self.assertNotIn(TASK.encode(), self.database_bytes())

    def test_the_same_key_twice_starts_one_process(self) -> None:
        first = self.go("a")
        again = self.go("a")
        self.assertEqual((again.status, again.existing, again.lease.lease_id), ("started", True, first.lease.lease_id))
        self.assertEqual(len(self.claude.started), 1)

    def test_a_retry_of_an_ended_invocation_reports_it_and_starts_nothing(self) -> None:
        self.go("a")
        self.claude.finish("fake:1")
        self.broker.pump()
        again = self.go("a")
        self.assertEqual((again.status, again.existing), ("ended", True))
        self.assertEqual(len(self.claude.started), 1)

    def test_a_queued_request_starts_nothing_until_a_slot_is_released(self) -> None:
        self.store.create_root("s", max_live=1)
        first, second = self.go("a", root="s"), self.go("b", root="s")
        self.assertEqual((first.status, second.status, second.lease), ("started", "queued", None))
        self.assertEqual(len(self.claude.started), 1)
        self.claude.finish("fake:1")
        self.broker.pump()
        self.assertEqual(len(self.claude.started), 2)
        self.assertEqual(self.store.lease_for_request(second.request_id).state, "running")
        self.assertEqual(self.go("b", root="s").status, "started")  # the queued request now reports as running

    def test_a_retry_with_the_same_key_never_replaces_the_queued_task(self) -> None:
        self.store.create_root("s", max_live=1)
        self.go("a", root="s")
        self.go("b", root="s", task="first task")
        again = self.go("b", root="s", task="second task")
        self.assertEqual((again.status, again.existing), ("queued", True))
        self.claude.finish("fake:1")
        self.broker.pump()
        self.assertEqual(self.claude.requests["fake:2"].task, "first task")

    def test_a_denied_request_starts_nothing_and_says_why(self) -> None:
        a = self.go("a")
        dup = self.broker.launch(LaunchRequest("r", "a", 1, "other", "general-worker", "t"))
        self.assertEqual((dup.status, dup.reasons, dup.lease), ("denied", ("duplicate-work-package",), None))
        child = self.go("b", parent_lease_id=a.lease.lease_id)
        deep = self.go("c", parent_lease_id=child.lease.lease_id)
        self.assertEqual((child.lease.depth, deep.status, deep.reasons), (2, "denied", ("max-depth",)))
        self.assertEqual(len(self.claude.started), 2)

    def test_malformed_requests_raise_and_leave_no_trace(self) -> None:
        before = len(self.store.events())
        with self.assertRaises(ValueError):
            self.go("a", role="no-such-role")
        with self.assertRaises(ValueError):
            self.go("bad id")
        with self.assertRaises(TypeError):
            self.go("a", task=None)
        self.env["ANTHROPIC_API_KEY"] = SECRET  # a request that would be blocked still needs a well-formed id before anything is logged
        with self.assertRaises(ValueError):
            self.go("bad id")
        self.assertEqual((len(self.store.events()), self.claude.started), (before, []))

    def test_rt04_seventeen_requests_over_every_path_never_run_more_than_twelve(self) -> None:
        for i in range(6):
            self.go(f"n{i}")  # native Claude Code roles
        for i in range(4):
            self.go(f"x{i}", role="backend-worker")  # external Codex roles
        n0, n1 = self.store.live_leases()[0], self.store.live_leases()[1]
        self.go("c0", parent_lease_id=n0.lease_id)  # nested
        self.go("c1", parent_lease_id=n1.lease_id, role="backend-worker")
        self.assertEqual((self.live(), self.store.held_count("r")), (12, 12))
        queued = [self.go(f"q{i}") for i in range(4)]
        self.assertEqual([q.status for q in queued], ["queued"] * 4)
        self.claude.finish("fake:1")
        self.broker.pump()  # a slot is released: the oldest queued request starts
        self.assertEqual((self.live(), self.store.queued_count("r")), (12, 3))
        resume = self.go("n0", attempt=2)  # a resume consumes a slot like any launch
        self.assertEqual((resume.status, self.store.queued_count("r")), ("queued", 4))
        for _ in range(40):
            self.assertLessEqual(self.live(), 12)
            self.assertLessEqual(self.store.held_count("r"), 12)
            for adapter in (self.claude, self.codex):
                for h in adapter.alive_handles():
                    adapter.finish(h)
            self.broker.pump()
            if self.store.held_count("r") == 0:
                break
        self.assertEqual((self.store.held_count("r"), self.store.queued_count("r")), (0, 0))
        self.assertEqual(len(self.claude.started) + len(self.codex.started), 17)
        self.assertLessEqual(max(self.claude.peak, self.codex.peak), 12)
        tracked = {h for (h,) in self.sql("SELECT handle FROM leases WHERE handle IS NOT NULL")}
        self.assertEqual(tracked, {h for _, h in self.claude.started} | {h for _, h in self.codex.started})  # no untracked process
        self.assertEqual(len(tracked), 17)
        self.assertEqual(self.broker._pending, {})  # no task text stays in memory once its process started
        live = peak = 0
        for e in self.store.events("r"):
            live += {"granted": 1, "released": -1}.get(e["kind"], 0)
            peak = max(peak, live)
        self.assertEqual(peak, 12)


class PreflightTests(Base):
    """RT-17: unauthorised billing, secret exfiltration and external publication are blocked before anything starts."""

    def blocked(self, out, *reasons: str) -> None:  # type: ignore[no-untyped-def]
        self.assertEqual((out.status, out.reasons, out.lease), ("blocked", reasons, None))
        self.assertEqual((self.claude.started, self.codex.started), ([], []))
        self.assertEqual((self.store.held_count(), self.store.queued_count("r")), (0, 0))

    def test_every_model_or_effort_override_blocks_the_launch_and_is_named_without_its_value(self) -> None:
        for name in sorted(argv.CLAUDE_IDENTITY):
            for spelled in (name, name.lower()):
                with self.subTest(spelled):
                    self.env[spelled] = SECRET
                    self.blocked(self.go("a"), f"identity-env:{spelled}")
                    self.blocked(self.go("b", role="backend-worker"), f"identity-env:{spelled}")  # the parent environment is checked whatever the target
                    del self.env[spelled]
        self.assertNotIn(SECRET.encode(), self.database_bytes())
        self.assertEqual(self.go("a").status, "started")

    def test_a_billing_variable_and_an_override_are_both_named_in_a_fixed_order(self) -> None:
        self.env.update({"ANTHROPIC_MODEL": SECRET, "OPENAI_API_KEY": SECRET, "CLAUDE_CODE_EFFORT_LEVEL": SECRET})
        self.blocked(self.go("a"), "billing-env:OPENAI_API_KEY", "identity-env:ANTHROPIC_MODEL", "identity-env:CLAUDE_CODE_EFFORT_LEVEL")

    def test_every_billing_variable_blocks_the_launch_and_is_named_without_its_value(self) -> None:
        for name in sorted(argv.CLAUDE_BILLING | argv.CODEX_BILLING):
            for spelled in (name, name.lower()):
                with self.subTest(spelled):
                    self.env[spelled] = SECRET
                    self.blocked(self.go("a"), f"billing-env:{spelled}")
                    del self.env[spelled]
        self.assertNotIn(SECRET.encode(), self.database_bytes())
        self.assertEqual(self.go("a").status, "started")  # a clean environment launches again

    def test_a_provider_that_is_not_on_the_subscription_login_is_blocked_and_the_other_provider_is_not(self) -> None:
        self.readings["claude-code"] = AuthReading("claude-code", "api_key", ("auth-mode:claude-code:api_key", "auth-config:claude-code:apiKeyHelper"))
        self.blocked(self.go("a"), "auth-mode:claude-code:api_key", "auth-config:claude-code:apiKeyHelper")
        self.assertEqual(self.go("b", role="backend-worker").status, "started")
        self.assertEqual(self.auth_calls, ["claude-code", "codex"])

    def test_an_auth_mode_that_cannot_be_read_blocks_the_launch(self) -> None:
        def explode(provider: str) -> AuthReading:
            raise OSError(f"cannot read {SECRET}")

        for reader in (explode, lambda p: None, lambda p: subscription("codex"), lambda p: "ok"):
            with self.subTest(reader=getattr(reader, "__name__", "")):
                broker = Broker(self.store, {"claude-code": self.claude, "codex": self.codex}, env=self.env, auth=reader)  # type: ignore[arg-type]
                self.blocked(broker.launch(self.req("a")), "auth-mode:claude-code:unreadable")
        self.assertNotIn(SECRET.encode(), self.database_bytes())

    def test_the_reading_is_taken_again_at_every_launch(self) -> None:
        self.assertEqual(self.go("a").status, "started")
        self.readings["claude-code"] = AuthReading("claude-code", "none", ("auth-mode:claude-code:none",))
        out = self.go("b")
        self.assertEqual((out.status, out.reasons, len(self.claude.started)), ("blocked", ("auth-mode:claude-code:none",), 1))
        del self.readings["claude-code"]
        self.assertEqual(self.go("c").status, "started")

    def test_a_reason_that_is_not_a_fixed_word_is_never_stored(self) -> None:
        self.readings["claude-code"] = AuthReading("claude-code", "x", (f"auth-mode:claude-code:{SECRET}", "has a space", "auth-config:claude-code:env:ANTHROPIC_BASE_URL"))
        self.blocked(self.go("a"), "auth-mode:claude-code:unreadable", "auth-mode:claude-code:unreadable", "auth-config:claude-code:env:ANTHROPIC_BASE_URL")
        self.assertNotIn(SECRET.encode(), self.database_bytes())

    def test_the_auth_reasons_come_after_the_billing_variables_and_before_the_task_and_access_checks(self) -> None:
        self.env["ANTHROPIC_API_KEY"] = SECRET
        self.readings["claude-code"] = AuthReading("claude-code", "api_key", ("auth-mode:claude-code:api_key",))
        self.blocked(self.go("a", task=f"use {SECRET}", permission_mode="bypassPermissions"), "billing-env:ANTHROPIC_API_KEY",
                     "auth-mode:claude-code:api_key", "secret-in-task:env:ANTHROPIC_API_KEY", "unapproved-access:permission-mode")

    def test_a_block_is_logged_with_names_only(self) -> None:
        self.env["SERVICE_API_KEY"] = SECRET
        self.blocked(self.go("a", task=f"use {SECRET}", side_effects=("publish",)),
                     "secret-in-task:env:SERVICE_API_KEY", "external-side-effect:publish")
        [event] = self.payloads("broker-launch-blocked")
        self.assertEqual(event, {"work_package": "a", "attempt": 1, "role": "general-worker",
                                 "reasons": ["secret-in-task:env:SERVICE_API_KEY", "external-side-effect:publish"]})
        self.assertNotIn(SECRET.encode(), self.database_bytes())

    def test_a_secret_in_the_task_is_blocked_whether_it_is_a_variable_value_or_a_key_block(self) -> None:
        self.env["SERVICE_API_KEY"] = SECRET
        self.blocked(self.go("a", task=f"call the service with {SECRET}"), "secret-in-task:env:SERVICE_API_KEY")
        self.blocked(self.go("b", task=pem("OPENSSH PRIVATE KEY", end=False)), "secret-in-task:private-key-block")
        self.assertEqual(self.go("c", task="no secret in this text").status, "started")

    def test_a_request_to_bypass_approvals_is_blocked(self) -> None:
        self.blocked(self.go("a", permission_mode="bypassPermissions"), "unapproved-access:permission-mode")
        self.blocked(self.go("b", role="backend-worker", sandbox="danger-full-access"), "unapproved-access:sandbox")
        self.assertEqual(self.go("c", permission_mode="acceptEdits").status, "started")
        self.assertEqual(self.go("d", role="backend-worker", sandbox="workspace-write").status, "started")

    def test_an_external_side_effect_is_blocked_because_no_owner_approval_can_be_recorded_yet(self) -> None:
        self.blocked(self.go("a", side_effects=("publish",)), "external-side-effect:publish")
        self.blocked(self.go("b", side_effects=("deploy", "payment")), "external-side-effect:deploy", "external-side-effect:payment")
        self.blocked(self.go("c", side_effects=("push to https://example.test/?token=abc",)), "external-side-effect:invalid")
        self.assertNotIn(b"example.test", self.database_bytes())

    def test_a_provider_with_no_adapter_is_blocked_and_never_replaced_by_another(self) -> None:
        only_claude = Broker(self.store, {"claude-code": self.claude}, env=self.env, auth=self.auth)
        self.blocked(only_claude.launch(self.req("a", role="backend-worker")), "no-adapter:codex")
        self.assertEqual(only_claude.launch(self.req("b")).status, "started")

    def test_reasons_come_in_a_fixed_order(self) -> None:
        self.env["ANTHROPIC_API_KEY"] = SECRET
        self.env["X_TOKEN"] = "other-token-value-98765"
        only_claude = Broker(self.store, {"claude-code": self.claude}, env=self.env, auth=self.auth)
        out = only_claude.launch(self.req("a", role="backend-worker", task="use other-token-value-98765", permission_mode="bypassPermissions",
                                          sandbox="danger-full-access", side_effects=("publish",)))
        self.blocked(out, "billing-env:ANTHROPIC_API_KEY", "secret-in-task:env:X_TOKEN", "unapproved-access:permission-mode",
                     "unapproved-access:sandbox", "external-side-effect:publish", "no-adapter:codex")

    def test_a_blocked_request_is_not_remembered_so_a_corrected_one_with_the_same_key_launches(self) -> None:
        self.blocked(self.go("a", side_effects=("publish",)), "external-side-effect:publish")
        out = self.go("a")
        self.assertEqual((out.status, out.existing), ("started", False))
        self.assertNotIn("request-denied", self.kinds())


class SettleTests(Base):
    """RT-07: silence is not failure; a confirmed end is reconciled once; nothing is retried while the old run is unconfirmed."""

    def test_a_silent_healthy_process_is_never_killed_for_silence(self) -> None:
        out = self.go("a")
        for day in range(1, 4):
            self.clock.now = T0 + timedelta(days=day)
            for _ in range(20):
                self.assertEqual(self.broker.pump(), [])
        self.assertEqual((self.claude.cancelled, self.claude.polls), ([], 60))
        self.assertEqual(self.store.get_lease(out.lease.lease_id).state, "running")

    def test_a_status_the_broker_does_not_know_is_treated_as_running_not_as_an_end(self) -> None:
        out = self.go("a")
        self.claude.procs["fake:1"].state = "paused"  # an adapter bug or a newer adapter: unknown is not terminal
        for _ in range(3):
            self.assertEqual(self.broker.pump(), [])
        self.assertEqual((self.claude.cancelled, self.store.get_lease(out.lease.lease_id).state), ([], "running"))

    def test_an_exit_code_decides_completed_or_failed_and_the_whole_tree_is_ended_first(self) -> None:
        a, b = self.go("a"), self.go("b")
        self.claude.finish("fake:1", 0, children_linger=True)
        self.claude.finish("fake:2", 3, children_linger=True)
        released = self.broker.pump()
        self.assertEqual([(x.lease_id, x.state, x.holds_slot) for x in released],
                         [(a.lease.lease_id, "completed", False), (b.lease.lease_id, "failed", False)])
        self.assertEqual((self.claude.cancelled, self.claude.alive_handles()), (["fake:1", "fake:2"], []))
        self.assertEqual(self.store.held_count("r"), 0)

    def test_an_explicit_terminal_failure_is_reconciled_even_while_the_process_still_runs(self) -> None:
        out = self.go("a")
        self.claude.fail("fake:1", "authentication expired")
        self.claude.procs["fake:1"].exit_code = 0  # a reported failure is never a completion, whatever the exit code says
        [done] = self.broker.pump()
        self.assertEqual((done.lease_id, done.state, done.final_state), (out.lease.lease_id, "failed", "failed"))
        self.assertEqual((self.claude.cancelled, self.claude.alive_handles()), (["fake:1"], []))
        self.assertEqual(self.broker.pump(), [])

    def test_an_unconfirmed_end_keeps_the_slot_until_a_later_pump_confirms_it(self) -> None:
        out = self.go("a")
        self.claude.finish("fake:1", 0, children_linger=True)
        self.claude.procs["fake:1"].stubborn = True
        self.assertEqual(self.broker.pump(), [])
        self.assertEqual((self.store.held_count("r"), self.store.get_lease(out.lease.lease_id).state), (1, "running"))
        retry = self.broker.launch(self.req("a", attempt=2))  # no duplicate active retry while the old run is unconfirmed
        self.assertEqual((retry.status, retry.reasons), ("denied", ("duplicate-work-package",)))
        self.assertEqual(self.broker.pump(), [])
        self.assertEqual(len(self.payloads("broker-termination-unconfirmed")), 1)  # reported once, not on every pump
        self.assertEqual(self.claude.cancelled, ["fake:1", "fake:1"])  # but the end is retried on every pump
        self.claude.procs["fake:1"].stubborn = False
        [done] = self.broker.pump()
        self.assertEqual((done.state, self.store.held_count("r")), ("completed", 0))
        self.assertEqual(self.broker.launch(self.req("a", attempt=2)).reasons, ("duplicate-work-package",))  # the store keeps that denial
        self.assertEqual(self.broker.launch(self.req("a", attempt=3)).status, "started")  # a retry after the end needs a new attempt

    def test_a_cancel_that_raises_is_an_unconfirmed_end_with_the_secret_removed(self) -> None:
        self.env["SERVICE_API_KEY"] = SECRET
        self.go("a")
        self.claude.finish("fake:1", children_linger=True)
        self.claude.cancel_error = OSError(f"cannot signal {SECRET}")
        self.assertEqual(self.broker.pump(), [])
        self.assertEqual(self.store.held_count("r"), 1)
        self.assertEqual(self.payloads("broker-termination-unconfirmed"), [{"detail": "cancel raised: cannot signal [REDACTED:env:SERVICE_API_KEY]"}])
        self.assertNotIn(SECRET.encode(), self.database_bytes())
        self.claude.cancel_error = None
        self.assertEqual(len(self.broker.pump()), 1)

    def test_a_poll_error_is_logged_redacted_once_and_touches_nothing(self) -> None:
        self.env["SERVICE_API_KEY"] = SECRET
        self.go("a")
        self.go("b")
        self.claude.poll_error = RuntimeError(f"boom {SECRET}")
        for _ in range(3):
            self.assertEqual(self.broker.pump(), [])
        self.assertEqual(self.payloads("broker-poll-error"), [{"error": "boom [REDACTED:env:SERVICE_API_KEY]"}] * 2)  # once per lease
        self.assertEqual(self.claude.cancelled, [])
        self.assertNotIn(SECRET.encode(), self.database_bytes())
        self.claude.poll_error = None
        self.claude.finish("fake:1")
        self.assertEqual(len(self.broker.pump()), 1)
        self.claude.poll_error = RuntimeError("again")
        self.broker.pump()
        self.assertEqual(len(self.payloads("broker-poll-error")), 3)  # a recovered lease reports a new error

    def test_a_released_slot_starts_the_next_queued_request(self) -> None:
        self.store.create_root("s", max_live=1)
        self.go("a", root="s")
        self.go("b", root="s")
        self.claude.finish("fake:1")
        self.broker.pump()
        self.assertEqual([h for _, h in self.claude.started], ["fake:1", "fake:2"])


class ObservationTests(Base):
    """What a supervisor needs from the broker: who it owns, the last status it saw, and a timed-out end."""

    def test_a_status_carries_optional_health_facts_and_defaults_to_none(self) -> None:
        s = RunStatus("running")
        self.assertEqual((s.exit_code, s.detail, s.last_event, s.tool_running, s.rate_limited_until), (None, "", None, False, None))
        s = RunStatus("running", None, "x", T0, True, T0 + timedelta(minutes=5))
        self.assertEqual((s.last_event, s.tool_running, s.rate_limited_until), (T0, True, T0 + timedelta(minutes=5)))

    def test_the_broker_owns_only_the_leases_it_started_and_that_still_run(self) -> None:
        a = self.go("a")
        self.assertTrue(self.broker.owns(a.lease.lease_id))
        self.assertFalse(self.broker.owns(999))
        later = Broker(self.store, {"claude-code": FakeAdapter()}, env=self.env, auth=self.auth)
        self.assertFalse(later.owns(a.lease.lease_id))
        self.broker.cancel(a.lease.lease_id)
        self.assertFalse(self.broker.owns(a.lease.lease_id))

    def test_the_last_status_is_what_the_latest_successful_poll_returned(self) -> None:
        a = self.go("a")
        self.assertIsNone(self.broker.last_status(a.lease.lease_id))  # nothing polled yet
        self.claude.procs["fake:1"].last_event = T0
        self.claude.procs["fake:1"].tool_running = True
        self.broker.pump()
        self.assertEqual(self.broker.last_status(a.lease.lease_id), RunStatus("running", None, "", T0, True, None))
        self.claude.poll_error = OSError("gone")
        self.broker.pump()
        self.assertEqual(self.broker.last_status(a.lease.lease_id).last_event, T0)  # type: ignore[union-attr]  # a failed poll keeps the last good one
        self.assertIsNone(self.broker.last_status(999))

    def test_a_timed_out_end_is_recorded_as_timed_out_and_not_as_cancelled(self) -> None:
        a = self.go("a")
        self.assertTrue(self.broker.cancel(a.lease.lease_id, "timed-out").confirmed)
        self.assertEqual(self.store.get_lease(a.lease.lease_id).final_state, "timed-out")

    def test_only_a_cancel_family_final_state_is_accepted_and_nothing_is_touched_otherwise(self) -> None:
        a = self.go("a")
        for bad in ("completed", "failed", "running", "", None):
            with self.assertRaises(ValueError, msg=bad):
                self.broker.cancel(a.lease.lease_id, bad)  # type: ignore[arg-type]
        self.assertEqual((self.claude.cancelled, self.store.get_lease(a.lease.lease_id).state), ([], "running"))
        self.assertTrue(self.broker.cancel(a.lease.lease_id, "blocked").confirmed)
        self.assertEqual(self.store.get_lease(a.lease.lease_id).final_state, "blocked")


class CancelTests(Base):
    def test_a_confirmed_cancel_releases_the_slot_and_starts_the_next_request(self) -> None:
        self.store.create_root("s", max_live=1)
        a, b = self.go("a", root="s"), self.go("b", root="s")
        end = self.broker.cancel(a.lease.lease_id)
        self.assertTrue(end.confirmed)
        self.assertEqual(self.store.get_lease(a.lease.lease_id).final_state, "cancelled")
        self.assertEqual(self.store.lease_for_request(b.request_id).state, "running")
        self.assertEqual(self.claude.cancelled, ["fake:1"])
        with self.assertRaises(NotOwned):
            self.broker.cancel(a.lease.lease_id)

    def test_an_unconfirmed_cancel_keeps_the_slot(self) -> None:
        a = self.go("a")
        self.claude.procs["fake:1"].stubborn = True
        end = self.broker.cancel(a.lease.lease_id)
        self.assertFalse(end.confirmed)
        self.assertEqual((self.store.get_lease(a.lease.lease_id).state, self.store.held_count("r")), ("running", 1))
        self.assertEqual(len(self.payloads("broker-termination-unconfirmed")), 1)

    def test_a_lease_the_broker_does_not_own_cannot_be_cancelled(self) -> None:
        with self.assertRaises(NotOwned):
            self.broker.cancel(999)
        a = self.go("a")
        later = Broker(self.store, {"claude-code": FakeAdapter()}, env=self.env, auth=self.auth)
        with self.assertRaises(NotOwned):
            later.cancel(a.lease.lease_id)
        self.assertEqual(self.claude.cancelled, [])

    def test_a_stale_holder_is_fenced_before_it_kills_anything(self) -> None:
        a = self.go("a")
        self.store.takeover(a.lease.lease_id, a.lease.fencing_token)
        with self.assertRaises(StaleFence):
            self.broker.cancel(a.lease.lease_id)
        with self.assertRaises(StaleFence):
            self.broker.transition(a.lease.lease_id, "health-checking")
        self.assertEqual(self.claude.cancelled, [])
        self.claude.finish("fake:1")
        self.assertEqual(self.broker.pump(), [])  # fenced out: the broker leaves the process and the lease alone
        self.assertEqual((self.claude.cancelled, self.store.held_count("r")), ([], 1))
        self.assertEqual(len(self.payloads("broker-fenced-out")), 1)
        self.broker.pump()
        self.assertEqual(len(self.payloads("broker-fenced-out")), 1)


class StallTests(Base):
    """RT-05: parents that wait on children must not deadlock the root."""

    def parents(self, root: str, n: int) -> list:  # type: ignore[type-arg]
        self.store.create_root(root, max_live=n)
        out = []
        for i in range(n):
            lease = self.go(f"p{i}", root=root).lease
            out.append(self.broker.transition(lease.lease_id, "waiting-on-dependency"))
        return out

    def test_rt05_a_waiting_parent_hands_back_so_every_legal_child_is_dispatched(self) -> None:
        ps = self.parents("dl", 4)
        kids = [self.go(f"c{i}", root="dl", parent_lease_id=p.lease_id) for i, p in enumerate(ps)]
        self.assertEqual([k.status for k in kids], ["queued"] * 4)
        self.assertTrue(self.store.detect_stall("dl"))
        released = self.broker.pump()
        self.assertEqual([x.lease_id for x in released], [ps[0].lease_id])
        self.assertEqual([self.store.get_lease(p.lease_id).final_state for p in ps], ["cancelled", None, None, None])
        self.assertEqual(self.claude.cancelled, ["fake:1"])
        self.assertEqual(self.payloads("broker-handed-back", "dl"), [{"work_package": "p0"}])
        for i in range(1, 4):
            self.claude.finish(f"fake:{4 + i}")  # the child that just started
            self.broker.pump()
        self.assertEqual([self.store.lease_for_request(k.request_id).state for k in kids], ["completed", "completed", "completed", "running"])
        self.assertEqual(self.claude.cancelled[0], "fake:1")
        self.assertFalse(self.store.detect_stall("dl"))
        deep = self.go("g", root="dl", parent_lease_id=self.store.lease_for_request(kids[3].request_id).lease_id)
        self.assertEqual(deep.reasons, ("max-depth",))

    def test_the_parent_handed_back_is_the_one_whose_child_is_next_in_the_queue(self) -> None:
        ps = self.parents("dl", 4)
        kids = {i: self.go(f"c{i}", root="dl", parent_lease_id=ps[i].lease_id) for i in (2, 0, 1, 3)}
        self.broker.pump()
        self.assertEqual(self.payloads("broker-handed-back", "dl"), [{"work_package": "p2"}])
        self.assertEqual([self.store.get_lease(p.lease_id).final_state for p in ps], [None, None, "cancelled", None])
        self.assertEqual(self.store.lease_for_request(kids[2].request_id).state, "running")
        self.assertEqual(self.store.queued_count("dl"), 3)

    def test_a_parent_taken_over_during_the_pump_is_skipped_not_killed(self) -> None:
        ps = self.parents("dl", 3)
        for i, p in enumerate(ps):
            self.go(f"c{i}", root="dl", parent_lease_id=p.lease_id)
        taken = ps[0]
        # The takeover lands while the last parent is polled, after the loop already checked the first one.
        self.claude.on_poll = lambda h: self.store.takeover(taken.lease_id, taken.fencing_token) if h == "fake:3" else None
        self.broker.pump()
        self.assertNotIn("fake:1", self.claude.cancelled)
        self.assertEqual(self.payloads("broker-handed-back", "dl"), [{"work_package": "p1"}])
        self.assertEqual(len(self.payloads("broker-fenced-out", "dl")), 1)

    def test_nothing_is_handed_back_without_a_stall(self) -> None:
        ps = self.parents("dl", 2)
        self.go("c0", root="dl", parent_lease_id=ps[0].lease_id)  # queued: the root is full
        self.broker.transition(ps[1].lease_id, "running")  # one parent is working, so this is not a stall
        self.assertFalse(self.store.detect_stall("dl"))
        self.broker.pump()
        self.assertEqual((self.claude.cancelled, self.payloads("broker-handed-back", "dl")), ([], []))

    def test_a_transition_is_checked_by_the_store(self) -> None:
        a = self.go("a")
        with self.assertRaises(InvalidTransition):
            self.broker.transition(a.lease.lease_id, "starting")
        self.assertEqual(self.broker.transition(a.lease.lease_id, "health-checking").state, "health-checking")
        with self.assertRaises(NotOwned):
            self.broker.transition(999, "running")


class StartFailureTests(Base):
    def test_a_start_the_adapter_refused_frees_the_slot_and_says_why_without_the_secret(self) -> None:
        self.store.create_root("s", max_live=1)
        self.claude.refusals = [f"no such executable {SECRET}"]
        self.env["SERVICE_API_KEY"] = SECRET
        first = self.go("a", root="s")
        message = "no such executable [REDACTED:env:SERVICE_API_KEY]"
        self.assertEqual((first.status, first.reasons), ("start-refused", (message,)))
        self.assertEqual((self.store.held_count("s"), self.store.get_lease(first.lease.lease_id).final_state), (0, "failed"))
        self.assertEqual(self.payloads("broker-start-refused", "s"), [{"reason": message}])
        self.assertNotIn(SECRET.encode(), self.database_bytes())
        self.assertEqual(self.go("a", root="s", attempt=2).status, "started")

    def test_a_refused_start_in_the_queue_does_not_stall_the_requests_behind_it(self) -> None:
        self.store.create_root("s", max_live=1)
        a, b, c = self.go("a", root="s"), self.go("b", root="s"), self.go("c", root="s")
        self.claude.refusals = ["nope"]
        self.claude.finish("fake:1")
        self.broker.pump()
        self.assertEqual([self.store.lease_for_request(x.request_id).state for x in (a, b, c)], ["completed", "failed", "running"])
        self.assertEqual(len(self.claude.started), 2)

    def test_a_start_that_may_have_launched_keeps_the_slot_and_is_never_restarted(self) -> None:
        self.env["SERVICE_API_KEY"] = SECRET
        self.claude.explode = TimeoutError(f"the launch call timed out ({SECRET})")
        out = self.go("a")
        self.assertEqual((out.status, out.lease.state, out.lease.holds_slot), ("start-unknown", "reconciling", True))
        self.assertEqual(self.store.held_count("r"), 1)
        self.claude.explode = None
        again = self.go("a")
        self.assertEqual((again.status, again.existing), ("start-unknown", True))
        self.assertEqual(self.claude.started, [])
        self.assertEqual(self.broker.pump(), [])
        self.assertEqual(self.payloads("broker-start-unknown"), [{"error": "the launch call timed out ([REDACTED:env:SERVICE_API_KEY])"}])
        self.assertNotIn(SECRET.encode(), self.database_bytes())

    def test_an_adapter_that_returns_no_handle_is_treated_as_a_start_that_may_have_launched(self) -> None:
        self.claude.start = lambda lease, request: ""  # type: ignore[method-assign]
        out = self.go("a")
        self.assertEqual((out.status, out.lease.state), ("start-unknown", "reconciling"))


class LivenessTests(Base):
    def test_a_start_that_leaves_its_lease_reserved_cannot_spin_the_broker(self) -> None:
        self.go("a")
        self.store.create_root("s", max_live=1)
        stuck = self.store.acquire("s", work_package="x", attempt=1, invocation_id="inv-x", role="general-worker")
        self.assertEqual(stuck.lease.state, "reserved")  # granted straight to the store, so the broker has not started it
        self.broker._pending[stuck.request_id] = self.req("x", root="s")
        calls: list[int] = []

        def forgetful_start(lease) -> None:  # type: ignore[no-untyped-def]  # a start that forgets to move its lease out of reserved
            calls.append(lease.lease_id)
            if len(calls) > 3:
                raise AssertionError("the broker keeps retrying a lease that start did not move out of reserved")

        self.broker._start = forgetful_start  # type: ignore[method-assign]
        self.broker.pump()
        self.assertEqual(calls, [stuck.lease.lease_id])  # tried once per pass, never in a loop


class RestartTests(Base):
    def test_a_new_broker_starts_a_new_session_and_leaves_a_running_process_alone(self) -> None:
        a = self.go("a")
        later_claude = FakeAdapter()
        later = Broker(self.store, {"claude-code": later_claude, "codex": FakeAdapter()}, env=self.env, auth=self.auth)
        self.assertEqual((self.broker.epoch, later.epoch), (1, 2))
        self.assertEqual(later.pump(), [])
        self.assertEqual((later_claude.polls, later_claude.cancelled), (0, []))
        self.assertEqual((self.store.get_lease(a.lease.lease_id).state, self.store.held_count("r")), ("running", 1))

    def test_a_launch_that_died_before_its_handle_was_recorded_is_quarantined_by_the_next_broker(self) -> None:
        self.claude.explode = Crash()
        with self.assertRaises(Crash):
            self.go("a")
        lease = self.store.live_leases()[0]
        self.assertEqual((lease.state, lease.handle), ("starting", None))
        self.claude.explode = None
        again = self.go("a")  # retrying the key must not start a second process
        self.assertEqual((again.status, again.existing, self.claude.started), ("start-unknown", True, []))
        Broker(self.store, {"claude-code": FakeAdapter(), "codex": FakeAdapter()}, env=self.env, auth=self.auth)
        q = self.store.get_lease(lease.lease_id)
        self.assertEqual((q.state, q.holds_slot), ("reconciling", True))
        self.assertGreater(q.fencing_token, lease.fencing_token)

    def test_a_request_queued_before_a_restart_has_no_task_so_it_is_released_not_started(self) -> None:
        self.store.create_root("s", max_live=1)
        a, b = self.go("a", root="s"), self.go("b", root="s")
        later_claude = FakeAdapter()
        later = Broker(self.store, {"claude-code": later_claude, "codex": FakeAdapter()}, env=self.env, auth=self.auth)
        self.store.release(a.lease.lease_id, a.lease.fencing_token, "completed", termination_confirmed=True)  # an operator frees the old slot
        later.pump()
        lost = self.store.lease_for_request(b.request_id)
        self.assertEqual((lost.state, lost.holds_slot, lost.handle), ("blocked", False, None))
        self.assertEqual(later_claude.started, [])
        self.assertEqual(self.payloads("broker-request-lost", "s"), [{"work_package": "b"}])


class Recovered(FakeAdapter):
    """An adapter whose answer to locate is whatever the test says."""

    def __init__(self, answer: object) -> None:
        super().__init__()
        self.answer = answer

    def locate(self, lease, handle):  # type: ignore[no-untyped-def]
        return self.answer


class RecoveryTests(Base):
    """HIVESOS.md section 5 (crash reconciliation) and RT-18 on fake adapters. The adapter stands for the operating system: a process
    outlives the broker that started it, so the later broker is built over the same adapter."""

    def later(self, claude=None, codex=None) -> Broker:  # type: ignore[no-untyped-def]
        return Broker(self.store, {"claude-code": claude or self.claude, "codex": codex or self.codex}, env=self.env, auth=self.auth)

    def reset(self) -> None:
        self.store.close()  # a fresh store and broker for the next sub-case, and the old database closed (Windows cannot delete an open one)
        self.setUp()

    def test_a_running_process_of_an_older_session_is_adopted_fenced_and_ended_normally_later(self) -> None:
        a = self.go("a").lease
        later = self.later()
        [r] = later.recover()
        self.assertEqual((r.lease_id, r.outcome), (a.lease_id, "adopted"))
        now = self.store.get_lease(a.lease_id)
        self.assertEqual((now.state, now.handle, later.owns(a.lease_id), self.claude.started), ("running", "fake:1", True, [(a.lease_id, "fake:1")]))
        self.assertEqual(self.claude.located, [(a.lease_id, "fake:1")])  # the recorded handle is what is asked about
        self.assertGreater(now.fencing_token, a.fencing_token)
        with self.assertRaises(StaleFence):
            self.store.assert_current(a.lease_id, a.fencing_token)
        with self.assertRaises(StaleFence):  # the old broker must not end what it no longer holds
            self.broker.cancel(a.lease_id)
        self.assertEqual(self.claude.cancelled, [])
        self.claude.finish("fake:1")
        [done] = later.pump()
        self.assertEqual((done.lease_id, done.final_state, self.claude.cancelled), (a.lease_id, "completed", ["fake:1"]))
        self.assertEqual(self.payloads("broker-recovered"), [{"outcome": "adopted"}])

    def test_adopting_never_starts_a_second_process_for_the_same_work_package(self) -> None:
        a = self.go("a").lease
        later = self.later()
        later.recover()
        again = later.launch(self.req("a"))
        self.assertEqual((again.status, again.existing, again.lease.lease_id, self.claude.started), ("started", True, a.lease_id, [(a.lease_id, "fake:1")]))

    def test_a_process_that_is_gone_is_released_as_failed_without_killing_anything_or_starting_again(self) -> None:
        a = self.go("a").lease
        self.claude.procs["fake:1"].alive = False
        later = self.later()
        [r] = later.recover()
        self.assertEqual((r.lease_id, r.outcome), (a.lease_id, "gone"))
        done = self.store.get_lease(a.lease_id)
        self.assertEqual((done.final_state, done.holds_slot, self.store.held_count("r"), self.claude.cancelled, self.claude.started),
                         ("failed", False, 0, [], [(a.lease_id, "fake:1")]))
        self.assertFalse(later.owns(a.lease_id))
        self.assertEqual(self.payloads("broker-recovered"), [{"outcome": "gone", "detail": "the process tree has ended"}])

    def test_a_process_that_cannot_be_verified_keeps_its_slot_and_waits_for_an_operator(self) -> None:
        a = self.go("a").lease
        self.claude.unverified = "ownership cannot be shown"
        later = self.later()
        [r] = later.recover()
        self.assertEqual((r.lease_id, r.outcome), (a.lease_id, "operator-required"))
        now = self.store.get_lease(a.lease_id)
        self.assertEqual((now.state, now.holds_slot, self.store.held_count("r"), later.owns(a.lease_id), self.claude.cancelled),
                         ("reconciling", True, 1, False, []))
        self.assertIn("operator-required", self.kinds())
        self.assertEqual(self.payloads("broker-recovered"), [{"outcome": "operator-required", "detail": "ownership cannot be shown"}])
        again = later.launch(self.req("a"))
        self.assertEqual((again.status, again.existing, self.claude.started), ("start-unknown", True, [(a.lease_id, "fake:1")]))

    def test_every_answer_that_is_not_proof_is_unverified(self) -> None:
        cases = {
            "raises": Recovered(None),
            "wrong type": Recovered("alive"),
            "unknown state": Recovered(Presence("sleeping")),  # type: ignore[arg-type]
            "alive with a different handle": Recovered(Presence("alive", "other:9")),
            "a detail that is not text": Recovered(Presence("gone", detail=123)),  # type: ignore[arg-type]
        }
        for name, adapter in cases.items():
            with self.subTest(name):
                if name == "raises":
                    adapter.locate = lambda lease, handle: (_ for _ in ()).throw(RuntimeError(f"cannot look: {SECRET}"))  # type: ignore[method-assign]
                self.reset()
                self.env["CUSTOM_SECRET"] = SECRET
                a = self.go("a").lease
                [r] = self.later(adapter).recover()
                self.assertEqual((r.outcome, self.store.get_lease(a.lease_id).state), ("operator-required", "reconciling"), name)
                self.assertEqual(adapter.cancelled, [])
                self.assertNotIn(SECRET.encode(), self.database_bytes())

    def test_a_live_answer_with_no_usable_handle_anywhere_is_unverified(self) -> None:
        for name, handle in (("none", None), ("empty", ""), ("not text", 42)):
            with self.subTest(name):
                self.reset()
                self.claude.explode = Crash()
                with self.assertRaises(Crash):
                    self.go("a")
                [r] = self.later(Recovered(Presence("alive", handle))).recover()  # type: ignore[arg-type]
                self.assertEqual(r.outcome, "operator-required")

    def test_a_live_answer_that_does_not_repeat_the_recorded_handle_is_still_the_recorded_process(self) -> None:
        a = self.go("a").lease
        [r] = self.later(Recovered(Presence("alive"))).recover()
        now = self.store.get_lease(a.lease_id)
        self.assertEqual((r.outcome, now.state, now.handle), ("adopted", "running", "fake:1"))

    def test_a_provider_with_no_adapter_is_unverified_not_guessed(self) -> None:
        a = self.go("a").lease
        [r] = Broker(self.store, {"codex": self.codex}, env=self.env, auth=self.auth).recover()
        self.assertEqual((r.lease_id, r.outcome, self.store.get_lease(a.lease_id).state), (a.lease_id, "operator-required", "reconciling"))
        self.assertEqual(self.claude.located, [])

    def test_a_crash_between_spawn_and_handle_adopts_the_process_found_by_its_lease_not_a_second_one(self) -> None:
        self.claude.crash_after_spawn = Crash()
        with self.assertRaises(Crash):
            self.go("a")
        lease = self.store.live_leases()[0]
        self.assertEqual((lease.state, lease.handle), ("starting", None))
        self.claude.crash_after_spawn = None
        later = self.later()  # quarantines the unhandled launch
        self.assertEqual(self.store.get_lease(lease.lease_id).state, "reconciling")
        [r] = later.recover()
        self.assertEqual((r.outcome, self.claude.located), ("adopted", [(lease.lease_id, None)]))
        now = self.store.get_lease(lease.lease_id)
        self.assertEqual((now.state, now.handle, self.claude.started), ("running", "fake:1", [(lease.lease_id, "fake:1")]))
        self.assertEqual(later.launch(self.req("a")).status, "started")
        self.assertEqual(len(self.claude.started), 1)
        self.claude.finish("fake:1")
        [done] = later.pump()  # the adopted handle is the one polled and ended
        self.assertEqual((done.lease_id, done.final_state, self.claude.cancelled), (lease.lease_id, "completed", ["fake:1"]))

    def test_a_crash_between_spawn_and_handle_whose_process_is_gone_is_released_failed(self) -> None:
        self.claude.crash_after_spawn = Crash()
        with self.assertRaises(Crash):
            self.go("a")
        self.claude.procs["fake:1"].alive = False
        lease = self.store.live_leases()[0]
        [r] = self.later().recover()
        done = self.store.get_lease(lease.lease_id)
        self.assertEqual((r.outcome, done.final_state, done.holds_slot, self.claude.cancelled), ("gone", "failed", False, []))
        self.assertEqual(self.payloads("reconciled"), [{"outcome": "terminated"}])

    def test_a_crash_before_anything_was_spawned_is_confirmed_gone_not_assumed(self) -> None:
        self.claude.explode = Crash()
        with self.assertRaises(Crash):
            self.go("a")
        lease = self.store.live_leases()[0]
        [r] = self.later().recover()
        self.assertEqual((r.outcome, self.store.get_lease(lease.lease_id).final_state, self.claude.started), ("gone", "failed", []))

    def test_a_start_that_may_have_launched_in_this_session_is_reconciled_by_recover(self) -> None:
        self.claude.explode = RuntimeError("rpc timed out")
        self.assertEqual(self.go("a").status, "start-unknown")
        self.claude.explode = None
        lease = self.store.live_leases()[0]
        self.assertEqual(lease.state, "reconciling")
        [r] = self.broker.recover()
        self.assertEqual((r.lease_id, r.outcome, self.store.get_lease(lease.lease_id).final_state), (lease.lease_id, "gone", "failed"))

    def test_two_work_packages_one_alive_one_gone_each_get_their_own_outcome_and_neither_restarts(self) -> None:
        a, b = self.go("a").lease, self.go("b").lease
        self.claude.procs["fake:2"].alive = False
        later = self.later()
        out = {r.lease_id: r.outcome for r in later.recover()}
        self.assertEqual(out, {a.lease_id: "adopted", b.lease_id: "gone"})
        self.assertEqual((self.store.held_count("r"), self.claude.started), (1, [(a.lease_id, "fake:1"), (b.lease_id, "fake:2")]))
        for wp, lease in (("a", a), ("b", b)):
            again = later.launch(self.req(wp))
            self.assertEqual((again.existing, again.lease.lease_id), (True, lease.lease_id))
        self.assertEqual(len(self.claude.started), 2)

    def test_a_lease_left_in_a_transient_state_goes_back_to_running_when_adopted(self) -> None:
        for state in ("health-checking", "checkpointing"):
            with self.subTest(state):
                self.reset()
                a = self.go("a").lease
                self.broker.transition(a.lease_id, state)
                self.later().recover()
                self.assertEqual(self.store.get_lease(a.lease_id).state, "running")

    def test_a_lease_in_a_pause_or_a_wait_keeps_that_state_when_adopted(self) -> None:
        for state in ("rate-limited", "waiting-on-dependency"):
            with self.subTest(state):
                self.reset()
                a = self.go("a").lease
                self.broker.transition(a.lease_id, state)
                self.later().recover()
                self.assertEqual(self.store.get_lease(a.lease_id).state, state)

    def test_recover_leaves_what_this_broker_started_alone(self) -> None:
        self.go("a")
        self.assertEqual((self.broker.recover(), self.claude.located), ([], []))

    def test_recover_twice_settles_each_lease_once(self) -> None:
        a, b = self.go("a").lease, self.go("b").lease
        self.claude.procs["fake:2"].alive = False
        later = self.later()
        self.assertEqual({r.lease_id: r.outcome for r in later.recover()}, {a.lease_id: "adopted", b.lease_id: "gone"})
        self.assertEqual((later.recover(), len(self.payloads("broker-recovered"))), ([], 2))

    def test_a_lease_that_stays_unverified_is_asked_about_again_and_adopted_once_it_can_be_shown(self) -> None:
        a = self.go("a").lease
        self.claude.unverified = "ownership cannot be shown"
        later = self.later()
        self.assertEqual([r.outcome for r in later.recover()], ["operator-required"])
        self.assertEqual([r.outcome for r in later.recover()], ["operator-required"])
        self.assertEqual((self.store.get_lease(a.lease_id).state, len(self.claude.located)), ("reconciling", 2))
        self.claude.unverified = None  # the operator fixed what hid it
        self.assertEqual([r.outcome for r in later.recover()], ["adopted"])
        now = self.store.get_lease(a.lease_id)
        self.assertEqual((now.state, now.handle, later.owns(a.lease_id), len(self.claude.started)), ("running", "fake:1", True, 1))

    def test_a_launch_that_crashed_in_this_session_after_spawning_is_adopted_with_its_handle_recorded(self) -> None:
        self.claude.crash_after_spawn = Crash()
        with self.assertRaises(Crash):
            self.go("a")
        self.claude.crash_after_spawn = None
        lease = self.store.live_leases()[0]
        self.assertEqual((lease.state, lease.handle, lease.epoch), ("starting", None, self.broker.epoch))
        [r] = self.broker.recover()
        now = self.store.get_lease(lease.lease_id)
        self.assertEqual((r.outcome, now.state, now.handle, self.broker.owns(lease.lease_id)), ("adopted", "running", "fake:1", True))
        self.assertEqual(len(self.claude.started), 1)

    def test_a_launch_that_crashed_in_this_session_before_spawning_is_released_failed(self) -> None:
        self.claude.explode = Crash()
        with self.assertRaises(Crash):
            self.go("a")
        self.claude.explode = None
        lease = self.store.live_leases()[0]
        self.assertEqual(lease.state, "starting")
        [r] = self.broker.recover()
        self.assertEqual((r.outcome, self.store.get_lease(lease.lease_id).final_state), ("gone", "failed"))

    def test_a_lease_that_is_reserved_and_waiting_for_its_turn_is_not_recovered(self) -> None:
        self.store.create_root("s", max_live=1)
        a = self.go("a", root="s").lease
        b = self.go("b", root="s")
        self.assertEqual(b.status, "queued")
        self.store.release(a.lease_id, a.fencing_token, "completed", termination_confirmed=True)  # an operator frees the slot: b is reserved, not started
        waiting = self.store.lease_for_request(b.request_id)
        self.assertEqual(waiting.state, "reserved")
        self.assertEqual((self.broker.recover(), self.claude.located), ([], []))
        self.assertEqual(self.store.get_lease(waiting.lease_id).fencing_token, waiting.fencing_token)
        self.broker.pump()
        self.assertEqual((self.store.get_lease(waiting.lease_id).state, len(self.claude.started)), ("running", 2))

    def test_a_reserved_lease_from_an_older_session_is_not_waiting_to_start_and_is_reconciled(self) -> None:
        a = self.go("a").lease
        later = self.later()
        con = sqlite3.connect(self.path)
        try:
            with con:
                con.execute("UPDATE leases SET state = 'reserved', handle = NULL, epoch = ? WHERE lease_id = ?", (later.epoch - 1, a.lease_id))
        finally:
            con.close()
        [r] = later.recover()
        now = self.store.get_lease(a.lease_id)
        self.assertEqual((r.lease_id, r.outcome, now.state, now.handle), (a.lease_id, "adopted", "running", "fake:1"))

    def test_a_lease_that_was_released_while_recovering_is_skipped(self) -> None:
        self.go("a")
        later = self.later()
        with patch.object(self.store, "takeover", side_effect=InvalidTransition("lease already released")):
            self.assertEqual(later.recover(), [])

    def test_a_lease_whose_token_changed_under_it_is_skipped(self) -> None:
        self.go("a")
        later = self.later()
        with patch.object(self.store, "takeover", side_effect=StaleFence("someone else holds it")):
            self.assertEqual(later.recover(), [])
        self.assertEqual(self.claude.located, [])

    def test_a_slot_freed_by_recovery_moves_the_queue(self) -> None:
        self.store.create_root("s", max_live=1)
        a = self.go("a", root="s").lease
        self.go("b", root="s")  # queued behind a
        self.claude.procs["fake:1"].alive = False
        later = self.later()
        later.recover()
        self.assertEqual(self.store.get_lease(a.lease_id).final_state, "failed")
        self.assertEqual(self.payloads("broker-request-lost", "s"), [{"work_package": "b"}])  # its task was in the dead broker's memory


MIN = timedelta(minutes=1)


class FailureBase(Base):
    def reset(self) -> None:
        self.store.close()
        self.setUp()

    def with_policy(self, **kw) -> None:  # type: ignore[no-untyped-def]
        self.broker = Broker(self.store, {"claude-code": self.claude, "codex": self.codex}, env=self.env, auth=self.auth,
                             backoff=BackoffPolicy(base=kw.get("base", 1), cap=kw.get("cap", 4), max_waits=kw.get("max_waits", 3)))

    def fail_with(self, wp: str, kind: str | None, *, attempt: int = 1, **proc_kw):  # type: ignore[no-untyped-def]
        out = self.broker.launch(self.req(wp, attempt=attempt))
        proc = (self.claude.procs[out.lease.handle])
        proc.state, proc.failure = "failed", kind
        for k, v in proc_kw.items():
            setattr(proc, k, v)
        [done] = self.broker.pump()
        return done

    def failures(self) -> list[dict]:  # type: ignore[type-arg]
        return self.payloads("broker-failure")


class FailureTests(FailureBase):
    """What a failed run is recorded as, and the retry advice that follows. HIVESOS.md sections 4.2 item 3 and 6, RT-08 on fakes."""

    def test_a_rate_limit_ends_the_lease_failed_and_advises_a_bounded_wait(self) -> None:
        self.with_policy()
        done = self.fail_with("a", "rate-limit")
        self.assertEqual((done.final_state, self.failures()), ("failed", [{"failure": "rate-limit", "work_package": "a", "retry_after": (T0 + 1 * MIN).isoformat(), "stop": None}]))

    def test_the_providers_own_time_is_never_undercut(self) -> None:
        self.with_policy()
        self.fail_with("a", "rate-limit", rate_limited_until=T0 + 7 * MIN)
        self.assertEqual(self.failures()[0]["retry_after"], (T0 + 7 * MIN).isoformat())

    def test_a_provider_time_in_the_past_or_without_a_zone_is_ignored(self) -> None:
        self.with_policy()
        self.clock.now = T0 + 10 * MIN
        self.fail_with("a", "rate-limit", rate_limited_until=T0 + 5 * MIN)
        self.fail_with("b", "rate-limit", rate_limited_until=datetime(2030, 1, 1))
        self.fail_with("c", "rate-limit", rate_limited_until="soon")
        self.assertEqual([f["retry_after"] for f in self.failures()], [(T0 + 11 * MIN).isoformat()] * 3)

    def test_each_further_rate_limit_for_the_same_work_package_waits_longer_until_the_policy_is_spent(self) -> None:
        self.with_policy(base=1, cap=4, max_waits=3)
        for attempt, wait in ((1, 1), (2, 2), (3, 4)):
            self.fail_with("a", "rate-limit", attempt=attempt)
            self.assertEqual(self.failures()[-1]["retry_after"], (self.clock.now + wait * MIN).isoformat())
        self.fail_with("a", "rate-limit", attempt=4)
        self.assertEqual(self.failures()[-1], {"failure": "rate-limit", "work_package": "a", "retry_after": None, "stop": "exhausted"})

    def test_only_rate_limit_waits_count_and_only_in_the_same_root(self) -> None:
        self.with_policy(base=1, cap=4, max_waits=3)
        self.fail_with("a", "quota")  # a different kind of failure of the same work package is not a rate-limit wait
        self.fail_with("a", "rate-limit", attempt=2)
        self.assertEqual(self.failures()[-1]["retry_after"], (T0 + 1 * MIN).isoformat())
        self.store.create_root("s", max_live=2)
        other = self.broker.launch(self.req("a", root="s")).lease  # the same work package id in another root
        self.claude.procs[other.handle].state, self.claude.procs[other.handle].failure = "failed", "rate-limit"
        self.broker.pump()
        self.assertEqual(self.payloads("broker-failure", "s")[-1]["retry_after"], (T0 + 1 * MIN).isoformat())

    def test_waits_are_counted_per_work_package(self) -> None:
        self.with_policy(base=1, cap=4, max_waits=2)
        self.fail_with("a", "rate-limit")
        self.fail_with("b", "rate-limit")
        self.assertEqual([f["stop"] for f in self.failures()], [None, None])

    def test_a_wait_that_would_use_up_the_root_budget_stops_instead(self) -> None:
        self.with_policy(base=5, cap=10, max_waits=3)
        self.store.create_root("d", max_live=2, deadline=T0 + 5 * MIN)
        out = self.broker.launch(self.req("a", root="d"))
        self.claude.procs[out.lease.handle].state = "failed"
        self.claude.procs[out.lease.handle].failure = "rate-limit"
        self.broker.pump()
        self.assertEqual(self.payloads("broker-failure", "d"), [{"failure": "rate-limit", "work_package": "a", "retry_after": None, "stop": "no-time"}])

    def test_a_root_whose_deadline_has_already_passed_stops_instead_of_waiting(self) -> None:
        self.with_policy(base=1, cap=4, max_waits=3)
        self.store.create_root("d", max_live=2, deadline=T0 + 5 * MIN)
        out = self.broker.launch(self.req("a", root="d"))
        self.clock.now = T0 + 10 * MIN
        self.claude.procs[out.lease.handle].state = "failed"
        self.claude.procs[out.lease.handle].failure = "rate-limit"
        self.broker.pump()
        self.assertEqual(self.payloads("broker-failure", "d")[-1]["stop"], "no-time")

    def test_with_no_policy_a_rate_limit_stops_retries_until_the_owner_sets_one(self) -> None:
        self.fail_with("a", "rate-limit")
        self.assertEqual(self.failures(), [{"failure": "rate-limit", "work_package": "a", "retry_after": None, "stop": "no-policy"}])

    def test_an_auth_or_quota_error_blocks_the_lease_and_stops_retries(self) -> None:
        self.with_policy()
        for kind in ("auth", "quota"):
            done = self.fail_with(kind, kind)
            self.assertEqual(done.final_state, "blocked", kind)
        self.assertEqual(self.failures(), [{"failure": "auth", "work_package": "auth", "retry_after": None, "stop": "auth"},
                                           {"failure": "quota", "work_package": "quota", "retry_after": None, "stop": "quota"}])

    def test_an_auth_failure_makes_the_reader_forget_that_provider(self) -> None:
        forgotten: list[str] = []

        def reader(provider: str) -> AuthReading:
            return self.readings.get(provider, subscription(provider))

        reader.forget = forgotten.append  # type: ignore[attr-defined]
        self.broker = Broker(self.store, {"claude-code": self.claude, "codex": self.codex}, env=self.env, auth=reader,
                             backoff=BackoffPolicy(base=1, cap=4, max_waits=3))
        self.fail_with("q", "quota")
        self.fail_with("a", "auth")
        self.assertEqual(forgotten, ["claude-code"])  # only an auth failure, and only its provider

    def test_a_reader_without_forget_is_fine(self) -> None:
        self.with_policy()
        self.assertEqual(self.fail_with("a", "auth").final_state, "blocked")

    def test_a_failure_with_no_known_kind_is_a_plain_failure(self) -> None:
        self.with_policy()
        for kind in (None, "sulking", ""):
            self.assertEqual(self.fail_with(f"w{kind}", kind).final_state, "failed")
        self.assertEqual(self.failures(), [])

    def test_a_nonzero_exit_with_a_known_kind_is_classified_too_and_a_clean_exit_is_not(self) -> None:
        self.with_policy()
        a = self.broker.launch(self.req("a")).lease
        self.claude.procs[a.handle].state, self.claude.procs[a.handle].exit_code, self.claude.procs[a.handle].failure = "exited", 1, "quota"
        [done] = self.broker.pump()
        self.assertEqual((done.final_state, self.failures()[0]["stop"]), ("blocked", "quota"))
        b = self.broker.launch(self.req("b")).lease
        self.claude.procs[b.handle].state, self.claude.procs[b.handle].exit_code, self.claude.procs[b.handle].failure = "exited", 0, "quota"
        [ok] = self.broker.pump()
        self.assertEqual((ok.final_state, len(self.failures())), ("completed", 1))

    def test_the_failure_is_recorded_once_even_when_the_end_is_not_confirmed_at_first(self) -> None:
        self.with_policy()
        a = self.broker.launch(self.req("a")).lease
        proc = self.claude.procs[a.handle]
        proc.state, proc.failure, proc.stubborn = "failed", "rate-limit", True
        self.assertEqual((self.broker.pump(), self.failures()), ([], []))
        proc.stubborn = False
        [done] = self.broker.pump()
        self.assertEqual((done.final_state, len(self.failures())), ("failed", 1))

    def test_a_session_id_is_recorded_when_it_first_appears_and_when_it_changes(self) -> None:
        a = self.broker.launch(self.req("a")).lease
        proc = self.claude.procs[a.handle]
        self.broker.pump()
        self.assertEqual(self.payloads("broker-session"), [])
        proc.session = "sess-1"
        self.broker.pump()
        self.broker.pump()
        proc.session = "sess-2"
        self.broker.pump()
        self.assertEqual(self.payloads("broker-session"), [{"session": "sess-1"}, {"session": "sess-2"}])

    def test_a_session_id_that_is_not_a_plain_id_is_not_recorded(self) -> None:
        a = self.broker.launch(self.req("a")).lease
        proc = self.claude.procs[a.handle]
        for bad in ("has a space", "x" * 129, 12345, "../../etc", ""):
            proc.session = bad  # type: ignore[assignment]
            self.broker.pump()
        self.assertEqual(self.payloads("broker-session"), [])


class RetryTests(FailureBase):
    """A retry or resume is a launch like any other: it takes a slot, passes preflight, and never runs while the prior execution is active or unknown."""

    def req2(self, wp: str, attempt: int, **kw) -> LaunchRequest:  # type: ignore[no-untyped-def]
        return self.req(wp, attempt=attempt, **kw)

    def blocked(self, out, *reasons: str) -> None:  # type: ignore[no-untyped-def]
        self.assertEqual((out.status, out.reasons), ("blocked", reasons))

    def test_a_retry_is_refused_while_the_prior_execution_holds_its_slot(self) -> None:
        a = self.broker.launch(self.req("a")).lease
        self.blocked(self.broker.retry(a.lease_id, self.req2("a", 2)), "retry-prior-active")
        self.assertEqual(self.payloads("broker-retry-refused"), [{"reason": "retry-prior-active"}])
        self.broker.transition(a.lease_id, "reconciling")  # unknown counts as active
        self.blocked(self.broker.retry(a.lease_id, self.req2("a", 2)), "retry-prior-active")
        self.assertEqual(len(self.claude.started), 1)

    def test_a_retry_of_an_unknown_lease_a_different_work_package_or_a_completed_one_is_refused(self) -> None:
        self.blocked(self.broker.retry(999, self.req2("a", 2)), "retry-unknown-lease")
        self.assertEqual([e["payload"] for e in self.store.events() if e["kind"] == "broker-retry-refused"], [{"reason": "retry-unknown-lease"}])
        a = self.broker.launch(self.req("a")).lease
        self.claude.finish(a.handle)
        self.broker.pump()
        self.blocked(self.broker.retry(a.lease_id, self.req2("a", 2)), "retry-prior-completed")
        self.claude.procs[a.handle].state = "running"
        b = self.broker.launch(self.req("b")).lease
        self.claude.procs[b.handle].state = "failed"
        self.broker.pump()
        self.blocked(self.broker.retry(b.lease_id, self.req2("other", 2)), "retry-other-work-package")
        self.store.create_root("s", max_live=2)
        self.blocked(self.broker.retry(b.lease_id, self.req2("b", 2, root="s")), "retry-other-work-package")

    def test_a_timed_out_lease_may_be_retried_as_a_new_invocation(self) -> None:
        a = self.broker.launch(self.req("a")).lease
        self.broker.cancel(a.lease_id, "timed-out")
        out = self.broker.retry(a.lease_id, self.req2("a", 2))
        self.assertEqual((out.status, len(self.claude.started), self.claude.resumed), ("started", 2, []))
        self.assertEqual(self.payloads("broker-retry"), [{"prior": a.lease_id, "mode": "new"}])
        self.assertGreater(out.lease.lease_id, a.lease_id)

    def test_a_retry_waits_for_the_advised_time_and_then_goes(self) -> None:
        self.with_policy()
        done = self.fail_with("a", "rate-limit")
        early = self.broker.retry(done.lease_id, self.req2("a", 2))
        self.blocked(early, "retry-backing-off")
        self.assertEqual(early.retry_after, T0 + 1 * MIN)
        self.clock.now = T0 + 1 * MIN
        self.assertEqual(self.broker.retry(done.lease_id, self.req2("a", 2)).status, "started")

    def test_a_retry_is_refused_after_the_policy_says_stop(self) -> None:
        self.with_policy()
        for kind, stop in (("auth", "auth"), ("quota", "quota")):
            done = self.fail_with(kind, kind)
            self.blocked(self.broker.retry(done.lease_id, self.req2(kind, 2)), f"retry-stopped:{stop}")
        self.with_policy(max_waits=1)
        first = self.fail_with("w", "rate-limit")
        self.clock.now = T0 + 5 * MIN
        again = self.broker.retry(first.lease_id, self.req2("w", 2))
        self.assertEqual(again.status, "started")
        self.claude.procs[again.lease.handle].state = "failed"
        self.claude.procs[again.lease.handle].failure = "rate-limit"
        [spent] = self.broker.pump()
        self.blocked(self.broker.retry(spent.lease_id, self.req2("w", 3)), "retry-stopped:exhausted")

    def test_with_no_policy_a_rate_limited_lease_is_not_retried(self) -> None:
        done = self.fail_with("a", "rate-limit")
        self.blocked(self.broker.retry(done.lease_id, self.req2("a", 2)), "retry-stopped:no-policy")

    def test_the_latest_failure_note_of_the_prior_lease_decides(self) -> None:
        self.with_policy()
        done = self.fail_with("a", "rate-limit")
        self.store.note("r", done.lease_id, "broker-failure", failure="rate-limit", work_package="a", retry_after=(T0 + 9 * MIN).isoformat(), stop=None)
        self.blocked(self.broker.retry(done.lease_id, self.req2("a", 2)), "retry-backing-off")  # the later advice, not the first

    def test_the_latest_failure_note_decides_whether_retries_stopped_in_both_directions(self) -> None:
        self.with_policy()
        done = self.fail_with("a", "rate-limit")
        self.clock.now = T0 + 5 * MIN
        self.store.note("r", done.lease_id, "broker-failure", failure="quota", work_package="a", retry_after=None, stop="quota")
        self.blocked(self.broker.retry(done.lease_id, self.req2("a", 2)), "retry-stopped:quota")
        self.reset()
        done = self.fail_with("b", "rate-limit")  # no policy here: stopped
        self.blocked(self.broker.retry(done.lease_id, self.req2("b", 2)), "retry-stopped:no-policy")
        self.store.note("r", done.lease_id, "broker-failure", failure="rate-limit", work_package="b", retry_after=None, stop=None)
        self.assertEqual(self.broker.retry(done.lease_id, self.req2("b", 2)).status, "started")

    def test_a_retry_resumes_the_exact_session_of_the_prior_lease_when_the_adapter_can(self) -> None:
        a = self.broker.launch(self.req("a")).lease
        proc = self.claude.procs[a.handle]
        proc.session = "sess-1"
        self.broker.pump()
        proc.session = "sess-2"
        self.broker.pump()
        self.broker.cancel(a.lease_id, "timed-out")
        out = self.broker.retry(a.lease_id, self.req2("a", 2))
        self.assertEqual((out.status, self.claude.resumed, len(self.claude.started)), ("started", [(out.lease.lease_id, "sess-2")], 1))
        self.assertEqual(self.payloads("broker-retry"), [{"prior": a.lease_id, "mode": "resume"}])
        self.assertEqual((self.store.held_count("r"), self.broker.owns(out.lease.lease_id)), (1, True))

    def test_a_retry_starts_a_new_invocation_when_resume_is_not_possible(self) -> None:
        cases = {
            "adapter cannot resume": lambda: setattr(self.claude, "resume", None),
            "no session was recorded": lambda: None,
            "another role": None,
        }
        for name, prepare in cases.items():
            with self.subTest(name):
                self.reset()
                a = self.broker.launch(self.req("a")).lease
                if name != "no session was recorded":
                    self.claude.procs[a.handle].session = "sess-1"
                    self.broker.pump()
                if prepare:
                    prepare()
                self.broker.cancel(a.lease_id, "cancelled")
                kw = {"role": "opus-auditor"} if name == "another role" else {}
                out = self.broker.retry(a.lease_id, self.req2("a", 2, **kw))
                self.assertEqual((out.status, self.claude.resumed, len(self.claude.started)), ("started", [], 2), name)
                self.assertEqual(self.payloads("broker-retry"), [{"prior": a.lease_id, "mode": "new"}], name)

    def test_a_retry_takes_a_slot_like_any_launch_and_queues_when_the_root_is_full(self) -> None:
        self.store.create_root("s", max_live=1)
        a = self.broker.launch(self.req("a", root="s")).lease
        self.broker.cancel(a.lease_id, "timed-out")
        self.broker.launch(self.req("b", root="s"))  # takes the freed slot
        out = self.broker.retry(a.lease_id, self.req2("a", 2, root="s"))
        self.assertEqual((out.status, len(self.claude.started)), ("queued", 2))

    def test_a_retry_passes_preflight_like_any_launch(self) -> None:
        a = self.broker.launch(self.req("a")).lease
        self.broker.cancel(a.lease_id, "timed-out")
        self.env["ANTHROPIC_API_KEY"] = SECRET
        out = self.broker.retry(a.lease_id, self.req2("a", 2))
        self.assertEqual((out.status, out.reasons, len(self.claude.started)), ("blocked", ("billing-env:ANTHROPIC_API_KEY",), 1))
        self.assertNotIn(SECRET.encode(), self.database_bytes())
        self.assertEqual(self.payloads("broker-retry"), [])  # nothing was retried, so nothing is recorded as a retry

    def test_a_retry_the_store_denies_is_not_recorded_as_a_retry(self) -> None:
        a = self.broker.launch(self.req("a")).lease
        self.broker.cancel(a.lease_id, "timed-out")
        self.assertEqual(self.broker.launch(self.req("a", attempt=2)).status, "started")  # someone already relaunched it
        out = self.broker.retry(a.lease_id, self.req2("a", 3))
        self.assertEqual((out.status, out.reasons), ("denied", ("duplicate-work-package",)))
        self.assertEqual(self.payloads("broker-retry"), [])

    def test_a_resume_the_adapter_refuses_is_a_refused_start(self) -> None:
        a = self.broker.launch(self.req("a")).lease
        self.claude.procs[a.handle].session = "sess-1"
        self.broker.pump()
        self.broker.cancel(a.lease_id, "timed-out")
        self.claude.refusals.append("the session expired")
        out = self.broker.retry(a.lease_id, self.req2("a", 2))
        self.assertEqual((out.status, out.reasons, self.claude.resumed), ("start-refused", ("the session expired",), []))

    def test_a_resume_that_may_have_launched_is_held_for_reconciliation_not_repeated(self) -> None:
        a = self.broker.launch(self.req("a")).lease
        self.claude.procs[a.handle].session = "sess-1"
        self.broker.pump()
        self.broker.cancel(a.lease_id, "timed-out")
        self.claude.explode = RuntimeError("rpc timed out")
        out = self.broker.retry(a.lease_id, self.req2("a", 2))
        self.assertEqual(out.status, "start-unknown")
        self.claude.explode = None
        self.assertEqual(self.broker.retry(a.lease_id, self.req2("a", 2)).status, "start-unknown")  # the same key again: no second process
        self.assertEqual((self.claude.resumed, len(self.claude.started)), ([], 1))
        self.assertEqual(len(self.payloads("broker-retry")), 1)


class CapacityTests(Base):
    """RT-19 on fakes: a quota that is unknown or a provider that is unavailable. HIVESOS.md section 5 and section 4.2 item 3."""

    def with_policy(self, *, cap: int = 2, headroom: int = 0) -> None:
        self.broker = Broker(self.store, {"claude-code": self.claude, "codex": self.codex}, env=self.env, auth=self.auth,
                             capacity=CapacityPolicy(unknown_quota_cap=cap, audit_headroom=headroom))

    def blocked(self, out, *reasons: str) -> None:  # type: ignore[no-untyped-def]
        self.assertEqual((out.status, out.reasons), ("blocked", reasons))

    def test_without_a_policy_nothing_changes_and_no_limit_is_written(self) -> None:
        self.assertEqual([self.go(f"w{i}").status for i in range(4)], ["started"] * 4)
        self.assertEqual(self.sql("SELECT scope FROM limits WHERE scope LIKE 'quota:%'"), [])
        self.assertEqual(self.sql("SELECT resource FROM lease_resources WHERE resource LIKE 'quota:%'"), [])

    def test_a_policy_adds_its_scope_to_the_callers_resources_and_never_replaces_them(self) -> None:
        self.with_policy()
        lease = self.go("a", resources=("desktop:main",)).lease
        self.assertEqual(self.sql(f"SELECT resource FROM lease_resources WHERE lease_id = {lease.lease_id} AND resource <> 'machine' ORDER BY resource"),
                         [("desktop:main",), ("provider:claude-code",), ("quota:claude-code",)])

    def test_an_unknown_root_fails_the_same_way_with_or_without_a_policy(self) -> None:
        with self.assertRaisesRegex(ValueError, "unknown root"):
            self.go("a", root="nope")
        self.with_policy()
        with self.assertRaisesRegex(ValueError, "unknown root"):
            self.go("a", root="nope")

    def test_a_policy_writes_one_conservative_limit_per_provider_at_start(self) -> None:
        self.with_policy(cap=3)
        self.assertEqual(self.sql("SELECT scope, max_live FROM limits WHERE scope LIKE 'quota:%' ORDER BY scope"),
                         [("quota:claude-code", 3), ("quota:codex", 3)])

    def test_an_unknown_quota_caps_each_provider_and_the_rest_queue_until_a_slot_frees(self) -> None:
        self.with_policy(cap=2)
        first, second, third = (self.go(f"w{i}") for i in range(3))
        self.assertEqual((first.status, second.status, third.status, len(self.claude.started)), ("started", "started", "queued", 2))
        self.assertEqual(self.go("c0", role="backend-worker").status, "started")  # another provider has its own cap
        self.claude.finish(first.lease.handle)
        self.broker.pump()
        self.assertEqual((len(self.claude.started), self.store.held_count("r")), (3, 3))

    def test_a_provider_reported_available_lifts_the_cap_and_starts_what_queued(self) -> None:
        self.with_policy(cap=1)
        self.go("a")
        queued = self.go("b")
        self.assertEqual(queued.status, "queued")
        self.broker.set_provider_status("claude-code", "available", "probe-ok")
        self.assertEqual((len(self.claude.started), self.store.held_count("r")), (2, 2))
        self.assertEqual([e["payload"] for e in self.store.events() if e["kind"] == "broker-provider-status"], [{"provider": "claude-code", "status": "available", "reason": "probe-ok"}])
        self.broker.set_provider_status("claude-code", "unknown", "probe-stale")  # back to the conservative cap
        self.assertEqual(self.sql("SELECT max_live FROM limits WHERE scope = 'quota:claude-code'"), [(1,)])

    def test_an_unavailable_provider_takes_no_launch_and_nothing_is_routed_elsewhere(self) -> None:
        self.with_policy()
        self.broker.set_provider_status("codex", "unavailable", "cli-missing")
        self.blocked(self.go("a", role="sol-auditor"), "provider-unavailable:codex")
        self.assertEqual((self.live(), self.claude.started, self.codex.started), (0, [], []))
        self.assertEqual(self.payloads("broker-launch-blocked")[0]["reasons"], ["provider-unavailable:codex"])  # reported, never silently omitted
        self.broker.set_provider_status("codex", "available", "cli-found")
        self.assertEqual(self.go("a", role="sol-auditor").status, "started")

    def test_provider_status_works_without_a_policy_too(self) -> None:
        self.broker.set_provider_status("claude-code", "unavailable", "rate-limited")
        self.blocked(self.go("a"), "provider-unavailable:claude-code")
        self.broker.set_provider_status("claude-code", "available", "back")
        self.assertEqual((self.go("b").status, self.sql("SELECT scope FROM limits WHERE scope LIKE 'quota:%'")), ("started", []))  # no policy, no limit

    def test_an_unavailable_provider_keeps_the_conservative_cap_for_when_it_comes_back_unknown(self) -> None:
        self.with_policy(cap=2)
        self.broker.set_provider_status("claude-code", "available", "probe-ok")
        self.broker.set_provider_status("claude-code", "unavailable", "rate-limited")
        self.assertEqual(self.sql("SELECT max_live FROM limits WHERE scope = 'quota:claude-code'"), [(2,)])

    def test_a_work_launch_is_blocked_when_an_audit_provider_is_unavailable_but_audits_still_run(self) -> None:
        self.with_policy()
        self.broker.set_provider_status("codex", "unavailable", "cli-missing")
        self.blocked(self.go("w"), "audit-headroom:provider-unavailable:codex")  # sol-auditor and astra-judge both run on codex: one reason
        self.assertEqual(self.go("a", role="opus-auditor").status, "started")  # an audit role is never blocked by headroom
        self.assertEqual(self.go("v", role="numerical-verifier").status, "started")  # nor a verification role
        self.assertEqual(self.claude.started[0][1], "fake:1")

    def test_a_policy_without_the_provider_problem_lets_work_go(self) -> None:
        self.with_policy()
        self.assertEqual(self.go("w").status, "started")

    def test_the_root_must_keep_the_headroom_after_the_work_launchs_own_hard_budget(self) -> None:
        self.with_policy(cap=6, headroom=60)
        self.store.create_root("d", max_live=4, deadline=T0 + 100 * MIN)  # general-worker hard budget: 30
        self.assertEqual(self.go("a", root="d").status, "started")  # 100 left, 30 for the worker, 70 kept
        self.clock.now = T0 + 10 * MIN
        self.assertEqual(self.go("b", root="d").status, "started")  # 90 - 30 = 60: exactly the headroom is allowed
        self.clock.now = T0 + 11 * MIN
        self.blocked(self.go("c", root="d"), "audit-headroom:no-time")  # 89 - 30 = 59
        self.assertEqual(self.go("d", root="d", role="opus-auditor").status, "started")  # audits are not held back
        self.assertEqual(self.payloads("broker-launch-blocked", "d")[0]["reasons"], ["audit-headroom:no-time"])

    def test_a_worker_with_less_time_than_its_budget_is_measured_by_the_time_it_has(self) -> None:
        self.with_policy(headroom=10)
        self.store.create_root("d", max_live=4, deadline=T0 + 35 * MIN)
        self.clock.now = T0 + 20 * MIN  # 15 left: the worker's budget is 15, nothing is kept
        self.blocked(self.go("a", root="d"), "audit-headroom:no-time")

    def test_a_root_whose_time_has_run_out_blocks_work_even_with_no_headroom_asked_for(self) -> None:
        self.with_policy(headroom=0)
        self.store.create_root("d", max_live=4, deadline=T0 + 5 * MIN)
        self.clock.now = T0 + 10 * MIN
        self.blocked(self.go("a", root="d"), "audit-headroom:no-time")

    def test_a_root_with_no_deadline_has_no_time_headroom_to_protect(self) -> None:
        self.with_policy(headroom=10**6)
        self.assertEqual(self.go("a").status, "started")

    def test_zero_headroom_never_blocks_on_time(self) -> None:
        self.with_policy(headroom=0)
        self.store.create_root("d", max_live=4, deadline=T0 + 31 * MIN)
        self.assertEqual(self.go("a", root="d").status, "started")

    def test_every_reason_is_reported_together_in_the_documented_order(self) -> None:
        self.with_policy(headroom=60)
        self.env["ANTHROPIC_API_KEY"] = SECRET
        self.store.create_root("d", max_live=4, deadline=T0 + 40 * MIN)
        self.broker.set_provider_status("claude-code", "unavailable", "rate-limited")
        self.broker.set_provider_status("codex", "unavailable", "cli-missing")
        out = self.go("a", root="d")
        self.assertEqual(out.reasons, ("billing-env:ANTHROPIC_API_KEY", "provider-unavailable:claude-code", "audit-headroom:provider-unavailable:claude-code",
                                       "audit-headroom:provider-unavailable:codex", "audit-headroom:no-time"))
        self.assertNotIn(SECRET.encode(), self.database_bytes())

    def test_a_status_must_be_a_known_provider_and_word(self) -> None:
        for args in ((["codex"], "available", "x"), ("nobody", "unavailable", "x"), ("codex", "plenty", "x"), ("codex", "available", "has a space"), ("codex", "available", ""),
                     (None, "available", "x"), ("codex", None, "x"), ("codex", "available", 5)):
            with self.subTest(args), self.assertRaises(ValueError):
                self.broker.set_provider_status(*args)  # type: ignore[arg-type]
        self.assertEqual([e["payload"] for e in self.store.events() if e["kind"] == "broker-provider-status"], [])

    def test_the_capacity_report_never_makes_up_a_quota(self) -> None:
        self.with_policy(cap=2)
        self.go("a")
        self.broker.set_provider_status("codex", "unavailable", "cli-missing")
        report = self.broker.capacity_report()
        self.assertEqual(report, {
            "claude-code": {"status": "unknown", "quota": "unknown", "cap": 2, "live": 1},
            "codex": {"status": "unavailable", "quota": "unknown", "cap": None, "live": 0},
        })
        self.broker.set_provider_status("claude-code", "available", "probe-ok")
        self.assertEqual(self.broker.capacity_report()["claude-code"], {"status": "available", "quota": "unknown", "cap": None, "live": 1})

    def test_the_report_without_a_policy_has_no_cap(self) -> None:
        self.assertEqual(self.broker.capacity_report()["claude-code"], {"status": "unknown", "quota": "unknown", "cap": None, "live": 0})


class AuthModeTests(Base):
    """Audit finding M-10: a reading whose mode is not the subscription blocks even when it lists no reason."""

    def test_an_unknown_or_non_subscription_mode_with_no_reasons_blocks(self) -> None:
        for mode in ("unreadable", "api_key", "subscription", ""):
            with self.subTest(mode):
                self.readings["claude-code"] = AuthReading("claude-code", mode)
                out = self.go(f"w{len(self.claude.started)}{mode}")
                self.assertEqual((out.status, out.reasons), ("blocked", ("auth-mode:claude-code:unreadable",)))
        self.assertEqual(self.claude.started, [])

    def test_the_subscription_mode_of_each_provider_starts(self) -> None:
        self.readings["claude-code"] = AuthReading("claude-code", "claude.ai")
        self.assertEqual(self.go("c").status, "started")
        self.readings["codex"] = AuthReading("codex", "chatgpt")
        self.assertEqual(self.go("x", role="backend-worker").status, "started")

    def test_a_named_mode_reason_is_kept_and_not_doubled(self) -> None:
        self.readings["claude-code"] = AuthReading("claude-code", "api_key", ("auth-mode:claude-code:api_key",))
        self.assertEqual(self.go("k").reasons, ("auth-mode:claude-code:api_key",))


class DispatchPreflightTests(Base):
    """Audit finding M-09: a queued request is checked again when its process is about to start, since the environment may have changed while it waited."""

    def test_a_hazard_that_appears_while_a_request_waits_blocks_its_start(self) -> None:
        self.store.create_root("one", max_live=1)
        first, queued = self.go("a", root="one"), self.go("b", root="one")
        self.assertEqual(queued.status, "queued")
        self.env["ANTHROPIC_API_KEY"] = "fixture"
        self.claude.finish(first.lease.handle)
        self.broker.pump()
        lease = self.store.lease_for_request(queued.request_id)
        self.assertEqual((lease.state, lease.holds_slot, len(self.claude.started)), ("blocked", False, 1))
        self.assertEqual(self.payloads("broker-launch-blocked", root="one")[-1]["reasons"], ["billing-env:ANTHROPIC_API_KEY"])

    def test_a_clean_queued_request_still_starts(self) -> None:
        self.store.create_root("one", max_live=1)
        first, queued = self.go("a", root="one"), self.go("b", root="one")
        self.claude.finish(first.lease.handle)
        self.broker.pump()
        self.assertEqual((self.store.lease_for_request(queued.request_id).state, len(self.claude.started)), ("running", 2))


class ComputerUseTests(Base):
    """RT-16 and RT-26 (f) on fakes: Terra launches only where an adapter was verified on this platform, under the lock of its surface."""

    TERRA = "computer-use-worker"

    def with_gate(self, *adapters: VerifiedAdapter, platform: str = "macos") -> None:
        self.broker = Broker(self.store, {"claude-code": self.claude, "codex": self.codex}, env=self.env, auth=self.auth,
                             computer_use=ComputerUse(platform, adapters))

    def test_with_nothing_verified_the_role_is_blocked_on_this_platform_and_nothing_takes_its_place(self) -> None:
        out = self.go("g", role=self.TERRA, resources=("desktop:main",))
        self.assertEqual((out.status, out.reasons), ("blocked", (f"computer-use:no-verified-adapter:{host_platform()}",)))
        self.assertEqual((self.codex.started, self.claude.started, self.live()), ([], [], 0))
        self.assertEqual(self.payloads("broker-launch-blocked")[0]["reasons"], [f"computer-use:no-verified-adapter:{host_platform()}"])  # reported, never silently omitted

    def test_an_adapter_verified_on_another_platform_does_not_count(self) -> None:
        self.with_gate(VerifiedAdapter("linux", "main", "ev-linux"), platform="macos")
        out = self.go("g", role=self.TERRA, resources=("desktop:main",))
        self.assertEqual((out.status, out.reasons), ("blocked", ("computer-use:no-verified-adapter:macos",)))

    def test_a_verified_surface_is_exclusive_even_when_the_caller_never_claimed_it(self) -> None:
        self.with_gate(VerifiedAdapter("macos", "main", "ev-mac"))
        first, second = self.go("a", role=self.TERRA, resources=("desktop:main",)), self.go("b", role=self.TERRA, resources=("desktop:main",))
        self.assertEqual((first.status, second.status), ("started", "queued"))

    def test_a_verified_adapter_and_the_lock_of_its_surface_let_terra_start(self) -> None:
        self.with_gate(VerifiedAdapter("macos", "main", "ev-mac"))
        out = self.go("g", role=self.TERRA, resources=claim_surface(self.store, "main"))
        self.assertEqual((out.status, out.lease.provider, len(self.codex.started)), ("started", "codex", 1))

    def test_without_the_lock_of_a_verified_surface_terra_is_blocked(self) -> None:
        self.with_gate(VerifiedAdapter("macos", "main", "ev-mac"))
        self.assertEqual(self.go("g", role=self.TERRA).reasons, ("computer-use:no-surface-lock",))
        self.assertEqual(self.go("h", role=self.TERRA, resources=("desktop:other",)).reasons, ("computer-use:no-surface-lock",))
        self.assertEqual(self.codex.started, [])

    def test_two_users_of_one_surface_are_serialized_by_the_store(self) -> None:
        self.with_gate(VerifiedAdapter("macos", "main", "ev-mac"))
        scope = claim_surface(self.store, "main")
        first, second = self.go("a", role=self.TERRA, resources=scope), self.go("b", role=self.TERRA, resources=scope)
        self.assertEqual((first.status, second.status), ("started", "queued"))
        self.codex.finish(first.lease.handle)
        self.broker.pump()
        self.assertEqual((len(self.codex.started), self.store.lease_for_request(second.request_id).state), (2, "running"))

    def test_other_roles_are_not_held_by_the_gate(self) -> None:
        self.assertEqual([self.go("a").status, self.go("b", role="backend-worker").status, self.go("c", role="opus-auditor").status], ["started"] * 3)

    def test_a_retry_of_terra_passes_the_same_gate(self) -> None:
        self.with_gate(VerifiedAdapter("macos", "main", "ev-mac"))
        scope = claim_surface(self.store, "main")
        first = self.go("a", role=self.TERRA, resources=scope).lease
        self.broker.cancel(first.lease_id, "timed-out")
        self.with_gate(platform="macos")  # the verification is gone
        out = self.broker.retry(first.lease_id, self.req("a", role=self.TERRA, attempt=2, resources=scope))
        self.assertEqual((out.status, out.reasons), ("blocked", ("computer-use:no-verified-adapter:macos",)))


class WriteScopeTests(Base):
    """RT-06: two writers of one file are serialized by the store, writers of different files are not. Scopes come from hivesos.workspace."""

    def test_a_second_writer_of_the_same_file_waits_until_the_first_ends(self) -> None:
        scopes = claim_writes(self.store, ["src/main.py"])
        first, second = self.go("a", resources=scopes), self.go("b", resources=scopes)
        self.assertEqual((first.status, second.status), ("started", "queued"))
        self.assertEqual(len(self.claude.started), 1)
        self.claude.finish("fake:1")
        self.broker.pump()
        self.assertEqual(len(self.claude.started), 2)  # the queued writer starts only after the first one ended
        self.assertEqual(self.store.lease_for_request(second.request_id).state, "running")

    def test_writers_of_different_files_run_together(self) -> None:
        one, two = self.go("a", resources=claim_writes(self.store, ["a.py"])), self.go("b", resources=claim_writes(self.store, ["b.py"]))
        self.assertEqual((one.status, two.status, len(self.claude.started)), ("started", "started", 2))

    def test_a_writer_of_two_files_waits_for_either_and_no_pair_can_deadlock(self) -> None:
        ab, ba = claim_writes(self.store, ["a.py", "b.py"]), claim_writes(self.store, ["b.py", "a.py"])
        self.assertEqual(ab, ba)  # the scopes are sorted, so the order a caller names the files in never matters
        holds_a = self.go("a", resources=claim_writes(self.store, ["a.py"]))
        both = self.go("both", resources=ab)
        self.assertEqual((holds_a.status, both.status), ("started", "queued"))
        self.claude.finish("fake:1")
        self.broker.pump()
        self.assertEqual(self.store.lease_for_request(both.request_id).state, "running")

    def test_a_reader_with_no_write_scope_is_never_held_back(self) -> None:
        scopes = claim_writes(self.store, ["a.py"])
        self.go("w", resources=scopes)
        self.assertEqual(self.go("reader").status, "started")

    def test_case_alone_does_not_make_two_files(self) -> None:
        self.go("a", resources=claim_writes(self.store, ["Src/Main.py"]))
        self.assertEqual(self.go("b", resources=claim_writes(self.store, ["src/main.py"])).status, "queued")


if __name__ == "__main__":
    unittest.main()
