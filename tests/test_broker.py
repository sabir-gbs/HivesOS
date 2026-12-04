# SPDX-License-Identifier: AGPL-3.0-or-later
"""The broker: the one launch path. HIVESOS.md sections 4.2 and 5, runtime evals RT-04, RT-05, RT-07 and RT-17 on fake adapters."""
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from hivesos import argv
from hivesos.auth import AuthReading
from hivesos.broker import Broker, LaunchRequest, NotOwned, RunStatus
from hivesos.store import InvalidTransition, StaleFence, Store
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


if __name__ == "__main__":
    unittest.main()
