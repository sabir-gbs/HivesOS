# SPDX-License-Identifier: AGPL-3.0-or-later
"""The supervisor: health inspection and the hard budget. HIVESOS.md section 6 and runtime eval RT-07 on fake adapters.

The budget numbers below are written out from the spec's table (Sonnet HIGH 10 soft, 10 idle, 30 hard; the Opus auditor override 30 soft and
90 hard with 20 idle), not taken from the module under test. A silent process is never ended before its hard budget.
"""
import random
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path

from hivesos.broker import Broker, LaunchRequest
from hivesos.store import Store
from hivesos.supervisor import Authorization, Supervisor
from tests.fakes import FakeAdapter, subscription

T0 = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
MIN = timedelta(minutes=1)


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now


class SlowStart(FakeAdapter):
    """An adapter whose start takes `delay` of the test clock."""

    def __init__(self, clock: Clock, delay: timedelta) -> None:
        super().__init__()
        self.clock, self.delay = clock, delay

    def start(self, lease, request):  # type: ignore[no-untyped-def]
        self.clock.now += self.delay
        return super().start(lease, request)


class Base(unittest.TestCase):
    deadline: datetime | None = None
    authorization = Authorization()

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.clock = Clock()
        self.store = Store(Path(tmp.name) / "state.db", clock=self.clock)
        self.addCleanup(lambda: self.store.close())
        self.store.create_root("r", max_live=12, deadline=self.deadline)
        self.claude = FakeAdapter()
        self.make()

    def make(self) -> None:
        self.broker = Broker(self.store, {"claude-code": self.claude}, env={"PATH": "p"}, auth=subscription)
        self.sup = Supervisor(self.broker, self.store, self.clock, authorization=self.authorization)

    def go(self, wp: str = "a", role: str = "general-worker", **kw):  # type: ignore[no-untyped-def]
        out = self.broker.launch(LaunchRequest(root_id="r", work_package=wp, attempt=kw.pop("attempt", 1), invocation_id=f"inv-{wp}-{kw.get('n', 1)}",
                                               role=role, task="do the work"))
        self.assertEqual(out.status, "started", out)
        return out.lease

    def tick(self, minutes: float):  # type: ignore[no-untyped-def]
        self.clock.now = T0 + timedelta(minutes=minutes)
        return self.sup.tick()

    def notes(self, lease, kind: str) -> list[dict]:  # type: ignore[no-untyped-def,type-arg]
        return [e["payload"] for e in self.store.lease_events(lease.lease_id) if e["kind"] == kind]

    def kinds(self, lease) -> list[str]:  # type: ignore[no-untyped-def]
        return [e["kind"] for e in self.store.lease_events(lease.lease_id)]

    def state(self, lease) -> str:  # type: ignore[no-untyped-def]
        return self.store.get_lease(lease.lease_id).state


class BudgetTests(Base):
    def test_the_budget_of_a_role_is_recorded_once_from_the_spec_table(self) -> None:
        a = self.go()
        self.tick(1)
        self.tick(2)
        self.assertEqual(self.notes(a, "broker-budget"), [{"soft": "10", "idle": "10", "hard": "30"}])

    def test_a_role_override_is_the_budget_and_idle_is_not_multiplied(self) -> None:
        a = self.go("o", role="opus-auditor")
        self.tick(1)
        self.assertEqual(self.notes(a, "broker-budget"), [{"soft": "30", "idle": "20", "hard": "90"}])


class RootDeadlineTests(Base):
    deadline = T0 + timedelta(minutes=25)

    def test_the_hard_budget_is_cut_to_the_root_time_left_at_the_actual_start(self) -> None:
        self.clock.now = T0 + 10 * MIN  # queue time already counted against the root
        a = self.go()
        self.tick(12)  # the first look is later than the start, the budget still follows the start
        self.assertEqual(self.notes(a, "broker-budget"), [{"soft": "10", "idle": "10", "hard": "15"}])
        self.tick(24)
        self.assertEqual(self.claude.cancelled, [])
        self.tick(25)
        self.assertEqual(self.store.get_lease(a.lease_id).final_state, "timed-out")

    def test_a_lease_that_starts_with_no_time_left_is_ended_as_blocked_without_a_pass(self) -> None:
        self.claude = SlowStart(self.clock, timedelta(minutes=30))
        self.make()
        self.clock.now = T0 + 20 * MIN
        a = self.go()
        released = self.tick(50)
        self.assertEqual([x.lease_id for x in released], [a.lease_id])
        self.assertEqual(self.store.get_lease(a.lease_id).final_state, "blocked")
        self.assertEqual(len(self.notes(a, "broker-budget-blocked")), 1)
        self.assertEqual(self.notes(a, "broker-budget"), [])

    def test_a_blocked_lease_whose_end_is_not_confirmed_keeps_its_slot_and_is_noted_once(self) -> None:
        self.claude = SlowStart(self.clock, timedelta(minutes=30))
        self.make()
        self.clock.now = T0 + 20 * MIN
        a = self.go()
        self.claude.procs["fake:1"].stubborn = True
        for minute in (50, 51, 52):
            self.assertEqual(self.tick(minute), [])
        self.assertEqual((self.state(a), self.store.get_lease(a.lease_id).final_state), ("running", None))
        self.assertEqual(len(self.notes(a, "broker-budget-blocked")), 1)
        self.assertEqual(len(self.claude.cancelled), 3)  # tried again on every tick


class NoDeadlineTests(Base):
    def test_a_root_without_a_deadline_gets_the_role_budget_unchanged(self) -> None:
        a = self.go()
        self.tick(1)
        self.assertEqual(self.notes(a, "broker-budget"), [{"soft": "10", "idle": "10", "hard": "30"}])


class HealthTests(Base):
    def test_the_soft_threshold_inspects_once_and_never_ends_the_process(self) -> None:
        a = self.go()
        self.tick(9)
        self.assertEqual((self.notes(a, "broker-health"), self.state(a)), ([], "running"))
        self.tick(10)
        [h] = self.notes(a, "broker-health")
        self.assertEqual((h["reasons"], h["elapsed"], h["tool_running"], h["last_event"]), (["soft", "idle"], "10", False, None))
        self.assertEqual(self.state(a), "running")  # looked at and put back
        self.assertEqual(self.claude.cancelled, [])
        self.assertIn("health-checking", [e["payload"].get("new") for e in self.store.lease_events(a.lease_id) if e["kind"] == "state"])

    def test_a_silent_healthy_run_is_inspected_on_the_idle_interval_and_never_ended_before_its_hard_budget(self) -> None:
        a = self.go()
        for minute in range(1, 30):
            self.tick(minute)
        self.assertEqual([h["reasons"] for h in self.notes(a, "broker-health")], [["soft", "idle"], ["idle"]])  # at 10 and at 20
        self.assertEqual((self.claude.cancelled, self.state(a)), ([], "running"))

    def test_a_recent_event_postpones_the_idle_inspection_and_the_next_one_is_due_a_full_interval_later(self) -> None:
        a = self.go("w", role="opus-auditor")  # idle 20, soft 30
        self.claude.procs["fake:1"].last_event = T0 + 5 * MIN
        self.tick(24)
        self.assertEqual(self.notes(a, "broker-health"), [])
        self.tick(25)
        [h] = self.notes(a, "broker-health")
        self.assertEqual((h["reasons"], h["last_event"]), (["idle"], (T0 + 5 * MIN).isoformat()))
        self.tick(29)
        self.assertEqual(len(self.notes(a, "broker-health")), 1)
        self.tick(30)  # the soft threshold is its own look, and it counts as the latest look
        self.assertEqual([h["reasons"] for h in self.notes(a, "broker-health")], [["idle"], ["soft"]])
        self.tick(49)
        self.assertEqual(len(self.notes(a, "broker-health")), 2)
        self.tick(50)
        self.assertEqual([h["reasons"] for h in self.notes(a, "broker-health")], [["idle"], ["soft"], ["idle"]])

    def test_a_tool_that_is_running_is_noted_on_the_inspection(self) -> None:
        a = self.go()
        self.claude.procs["fake:1"].tool_running = True
        self.tick(10)
        self.assertTrue(self.notes(a, "broker-health")[0]["tool_running"])
        self.assertEqual(self.claude.cancelled, [])

    def test_a_lease_that_is_not_running_is_inspected_without_changing_its_state(self) -> None:
        a = self.go()
        self.broker.transition(a.lease_id, "waiting-on-dependency")
        self.tick(10)
        self.assertEqual(len(self.notes(a, "broker-health")), 1)
        self.assertEqual(self.state(a), "waiting-on-dependency")

    def test_a_reported_failure_after_a_long_silence_is_reconciled_without_a_duplicate_retry(self) -> None:
        a = self.go("w")
        self.tick(25)  # silent past soft and idle, still within the hard budget
        self.assertEqual((self.claude.cancelled, self.state(a)), ([], "running"))
        out = self.broker.launch(LaunchRequest(root_id="r", work_package="w", attempt=2, invocation_id="inv-w-2", role="general-worker", task="retry"))
        self.assertEqual((out.status, out.reasons), ("denied", ("duplicate-work-package",)))  # no second run while the first is active
        self.claude.fail("fake:1", "provider error")
        released = self.tick(26)
        self.assertEqual([x.lease_id for x in released], [a.lease_id])
        self.assertEqual((self.store.get_lease(a.lease_id).final_state, self.claude.alive_handles()), ("failed", []))
        again = self.broker.launch(LaunchRequest(root_id="r", work_package="w", attempt=3, invocation_id="inv-w-3", role="general-worker", task="retry"))
        self.assertEqual(again.status, "started")


class HardBudgetTests(Base):
    def test_the_hard_boundary_checkpoints_and_ends_the_run_as_timed_out_not_failed(self) -> None:
        a = self.go()
        self.tick(29.9)
        self.assertEqual(self.claude.cancelled, [])
        released = self.tick(30)
        self.assertEqual([x.lease_id for x in released], [a.lease_id])
        self.assertEqual(self.store.get_lease(a.lease_id).final_state, "timed-out")
        self.assertEqual(self.notes(a, "broker-checkpoint"), [{"boundary": "30"}])
        self.assertEqual(self.claude.cancelled, ["fake:1"])
        self.assertIn("checkpointing", [e["payload"].get("new") for e in self.store.lease_events(a.lease_id) if e["kind"] == "state"])

    def test_an_end_that_is_not_confirmed_keeps_the_slot_and_is_retried_without_a_second_checkpoint(self) -> None:
        a = self.go()
        self.claude.procs["fake:1"].stubborn = True
        self.assertEqual(self.tick(30), [])
        self.assertEqual((self.store.held_count("r"), self.state(a)), (1, "checkpointing"))
        self.tick(31)
        self.assertEqual(len(self.claude.cancelled), 2)
        self.assertEqual((len(self.notes(a, "broker-checkpoint")), len(self.notes(a, "broker-termination-unconfirmed"))), (1, 1))
        self.claude.procs["fake:1"].stubborn = False
        released = self.tick(32)
        self.assertEqual(([x.lease_id for x in released], self.store.get_lease(a.lease_id).final_state), ([a.lease_id], "timed-out"))

    def test_nothing_a_process_does_or_does_not_do_ends_it_before_the_hard_boundary(self) -> None:
        rng = random.Random(4)
        a = self.go()
        proc = self.claude.procs["fake:1"]
        minute = 0.0
        while minute < 29.9:
            minute += rng.uniform(0.2, 3.0)
            proc.last_event = T0 + timedelta(minutes=rng.uniform(0, min(minute, 29.9))) if rng.random() < 0.5 else None
            proc.tool_running = rng.random() < 0.3
            proc.rate_limited_until = T0 + timedelta(minutes=minute + rng.uniform(0, 20)) if rng.random() < 0.3 else None
            self.tick(min(minute, 29.9))
        self.assertEqual((self.claude.cancelled, self.store.get_lease(a.lease_id).holds_slot), ([], True))


class ExtensionTests(Base):
    authorization = Authorization(extension_total=Fraction(20), extension_increment=Fraction(10))

    def test_authorized_time_is_granted_in_bounded_increments_then_the_run_is_ended(self) -> None:
        a = self.go()
        self.tick(30)
        self.assertEqual((self.state(a), self.notes(a, "broker-hard-extended")), ("running", [{"minutes": "10", "total": "10"}]))
        self.tick(39)
        self.assertEqual(self.claude.cancelled, [])
        self.tick(40)
        self.assertEqual(self.notes(a, "broker-hard-extended")[1], {"minutes": "10", "total": "20"})
        self.tick(49)
        self.assertEqual(self.claude.cancelled, [])
        self.tick(50)
        self.assertEqual(self.store.get_lease(a.lease_id).final_state, "timed-out")
        self.assertEqual([c["boundary"] for c in self.notes(a, "broker-checkpoint")], ["30", "40", "50"])
        self.assertEqual(len(self.notes(a, "broker-hard-extended")), 2)

    def test_a_restarted_supervisor_repeats_nothing_and_counts_the_time_already_granted(self) -> None:
        a = self.go()
        self.tick(10)
        self.tick(30)
        self.sup = Supervisor(self.broker, self.store, self.clock, authorization=self.authorization)  # the supervisor restarts, the lease and the broker go on
        self.tick(31)
        self.assertEqual([h["reasons"] for h in self.notes(a, "broker-health")], [["soft", "idle"], ["idle"]])  # the soft look is not repeated
        self.tick(40)
        self.assertEqual(self.notes(a, "broker-hard-extended")[1], {"minutes": "10", "total": "20"})  # the first ten minutes were remembered
        self.tick(49)
        self.assertEqual(self.claude.cancelled, [])
        self.tick(50)
        self.assertEqual(self.store.get_lease(a.lease_id).final_state, "timed-out")
        self.assertEqual((len(self.notes(a, "broker-hard-extended")), len(self.notes(a, "broker-budget"))), (2, 1))


class SmallAuthorizationTests(Base):
    authorization = Authorization(extension_total=Fraction(15), extension_increment=Fraction(10))

    def test_the_last_increment_is_what_is_left_of_the_authorization(self) -> None:
        a = self.go()
        self.tick(30)
        self.tick(40)
        self.assertEqual([n["minutes"] for n in self.notes(a, "broker-hard-extended")], ["10", "5"])
        self.tick(44)
        self.assertEqual(self.claude.cancelled, [])
        self.tick(45)
        self.assertEqual(self.store.get_lease(a.lease_id).final_state, "timed-out")


class RootBoundedExtensionTests(Base):
    deadline = T0 + timedelta(minutes=35)
    authorization = Authorization(extension_total=Fraction(100), extension_increment=Fraction(10))

    def test_an_extension_never_passes_the_root_deadline(self) -> None:
        a = self.go()
        self.tick(30)
        self.assertEqual(self.notes(a, "broker-hard-extended"), [{"minutes": "5", "total": "5"}])
        self.tick(34)
        self.assertEqual(self.claude.cancelled, [])
        self.tick(35)
        self.assertEqual(self.store.get_lease(a.lease_id).final_state, "timed-out")
        self.assertEqual(len(self.notes(a, "broker-hard-extended")), 1)


class RateLimitEdgeTests(Base):
    def test_a_pause_that_ends_exactly_now_is_not_a_pause(self) -> None:
        a = self.go()
        self.claude.procs["fake:1"].rate_limited_until = T0 + 5 * MIN
        self.tick(5)
        self.assertEqual((self.state(a), self.notes(a, "broker-rate-limited")), ("running", []))

    def test_a_pause_that_ends_exactly_now_resumes_and_the_idle_clock_restarts_in_that_same_tick(self) -> None:
        a = self.go("w", role="opus-auditor")  # soft 30, idle 20, hard 90
        self.claude.procs["fake:1"].rate_limited_until = T0 + 25 * MIN
        self.tick(5)
        self.assertEqual(self.state(a), "rate-limited")
        self.tick(24)
        self.assertEqual(self.state(a), "rate-limited")
        self.tick(25)
        self.assertEqual((self.state(a), len(self.notes(a, "broker-rate-limit-over"))), ("running", 1))
        self.assertEqual(self.notes(a, "broker-health"), [])  # 25 minutes since the start, none since the pause ended
        self.tick(29)
        self.assertEqual(self.notes(a, "broker-health"), [])
        self.tick(30)  # the soft threshold is its own look, and the idle clock counts from it
        self.assertEqual([h["reasons"] for h in self.notes(a, "broker-health")], [["soft"]])
        self.tick(49)
        self.assertEqual(len(self.notes(a, "broker-health")), 1)
        self.tick(50)
        self.assertEqual([h["reasons"] for h in self.notes(a, "broker-health")], [["soft"], ["idle"]])

    def test_an_adapter_time_that_is_not_a_time_with_a_zone_is_ignored(self) -> None:
        a = self.go()
        proc = self.claude.procs["fake:1"]
        proc.last_event, proc.rate_limited_until = "yesterday", 12345  # type: ignore[assignment]
        self.tick(10)
        self.assertEqual((self.state(a), self.notes(a, "broker-rate-limited")), ("running", []))
        self.assertEqual(self.notes(a, "broker-health")[0]["last_event"], None)


class RecoveredLeaseTests(Base):
    def test_a_lease_adopted_after_a_crash_is_held_to_its_budget_from_the_original_start(self) -> None:
        a = self.go()
        later = Broker(self.store, {"claude-code": self.claude}, env={"PATH": "p"}, auth=subscription)
        self.assertEqual([r.outcome for r in later.recover()], ["adopted"])
        sup = Supervisor(later, self.store, self.clock)
        self.clock.now = T0 + 29 * MIN
        self.assertEqual((sup.tick(), self.claude.cancelled), ([], []))
        self.assertEqual(self.notes(a, "broker-budget"), [{"soft": "10", "idle": "10", "hard": "30"}])
        self.clock.now = T0 + 30 * MIN
        [done] = sup.tick()
        self.assertEqual((done.lease_id, done.final_state, self.claude.cancelled), (a.lease_id, "timed-out", ["fake:1"]))


class Crash(BaseException):
    """Stands in for a broker that dies in the middle of a launch."""


class RecoveredLaunchTests(Base):
    def test_a_launch_that_crashed_after_spawning_is_watched_from_when_it_began_to_start(self) -> None:
        self.claude.crash_after_spawn = Crash()
        with self.assertRaises(Crash):
            self.go()
        self.claude.crash_after_spawn = None
        lease = self.store.live_leases()[0]
        later = Broker(self.store, {"claude-code": self.claude}, env={"PATH": "p"}, auth=subscription)
        self.assertEqual([r.outcome for r in later.recover()], ["adopted"])
        sup = Supervisor(later, self.store, self.clock)
        self.clock.now = T0 + 29 * MIN
        self.assertEqual(sup.tick(), [])
        self.assertEqual(self.notes(lease, "broker-budget"), [{"soft": "10", "idle": "10", "hard": "30"}])
        self.clock.now = T0 + 30 * MIN
        [done] = sup.tick()
        self.assertEqual((done.lease_id, done.final_state), (lease.lease_id, "timed-out"))


class StateEdgeTests(Base):
    def test_a_lease_in_reconciling_is_left_to_the_broker(self) -> None:
        a = self.go()
        self.broker.transition(a.lease_id, "reconciling")
        self.tick(40)
        self.assertEqual((self.state(a), self.claude.cancelled, self.notes(a, "broker-checkpoint"), self.notes(a, "broker-health")), ("reconciling", [], [], []))

    def test_a_lease_left_in_checkpointing_goes_back_to_running(self) -> None:
        a = self.go()
        self.broker.transition(a.lease_id, "checkpointing")
        self.tick(5)
        self.assertEqual(self.state(a), "running")

    def test_a_fence_taken_over_in_the_middle_of_a_tick_skips_that_lease(self) -> None:
        a = self.go()
        self.clock.now = T0 + 40 * MIN

        def takeover_then_time():  # type: ignore[no-untyped-def]
            self.store.takeover(a.lease_id, self.store.get_lease(a.lease_id).fencing_token)
            return self.clock.now

        released = Supervisor(self.broker, self.store, takeover_then_time).tick()
        self.assertEqual((released, self.claude.cancelled), ([], []))
        self.assertIsNone(self.store.get_lease(a.lease_id).final_state)


class RateLimitTests(Base):
    def test_a_rate_limit_is_waited_out_without_a_stall_inspection_and_the_hard_budget_still_applies(self) -> None:
        a = self.go()
        proc = self.claude.procs["fake:1"]
        proc.rate_limited_until = T0 + 40 * MIN
        self.tick(5)
        self.assertEqual((self.state(a), self.notes(a, "broker-rate-limited")), ("rate-limited", [{"until": (T0 + 40 * MIN).isoformat()}]))
        self.tick(9)
        self.tick(12)  # past soft and idle, but the pause is not a stall
        self.assertEqual([h["reasons"] for h in self.notes(a, "broker-health")], [["soft"]])
        self.assertEqual(self.claude.cancelled, [])
        self.tick(30)  # the overall wall clock still applies
        self.assertEqual(self.store.get_lease(a.lease_id).final_state, "timed-out")

    def test_when_the_pause_ends_the_run_resumes_and_the_idle_clock_starts_again_from_then(self) -> None:
        a = self.go("w", role="opus-auditor")  # soft 30, idle 20, hard 90
        proc = self.claude.procs["fake:1"]
        proc.rate_limited_until = T0 + 10 * MIN
        self.tick(5)
        self.assertEqual(self.state(a), "rate-limited")
        proc.rate_limited_until = None
        self.tick(10)
        self.assertEqual((self.state(a), len(self.notes(a, "broker-rate-limit-over"))), ("running", 1))
        self.tick(29)  # 24 minutes since the start but only 19 since the pause ended
        self.assertEqual(self.notes(a, "broker-health"), [])
        self.tick(30)
        self.assertEqual(self.notes(a, "broker-health")[0]["reasons"], ["soft", "idle"])


class OwnershipTests(Base):
    def test_a_lease_this_broker_did_not_start_is_never_touched(self) -> None:
        a = self.go()
        other = FakeAdapter()
        later = Broker(self.store, {"claude-code": other}, env={"PATH": "p"}, auth=subscription)
        Supervisor(later, self.store, self.clock).tick()
        self.clock.now = T0 + 40 * MIN
        Supervisor(later, self.store, self.clock).tick()
        self.assertEqual((self.notes(a, "broker-budget"), other.cancelled, self.claude.cancelled), ([], [], []))

    def test_a_lease_whose_fence_was_taken_over_is_skipped(self) -> None:
        a = self.go()
        self.store.takeover(a.lease_id, a.fencing_token)
        self.tick(40)
        self.assertEqual((self.claude.cancelled, self.notes(a, "broker-checkpoint")), ([], []))

    def test_each_lease_follows_its_own_role_budget(self) -> None:
        a, b = self.go("a"), self.go("b", role="opus-auditor")
        self.tick(30)
        self.assertEqual((self.store.get_lease(a.lease_id).final_state, self.state(b)), ("timed-out", "running"))


class AuthorizationTests(unittest.TestCase):
    def test_the_default_authorizes_no_extension(self) -> None:
        self.assertEqual((Authorization().extension_total, Authorization().extension_increment), (Fraction(0), Fraction(0)))

    def test_whole_numbers_are_kept_as_exact_fractions(self) -> None:
        a = Authorization(extension_total=20, extension_increment=Fraction(5, 2))
        self.assertEqual((a.extension_total, a.extension_increment, type(a.extension_total)), (Fraction(20), Fraction(5, 2), Fraction))

    def test_amounts_must_be_exact_and_not_negative(self) -> None:
        for bad in (Fraction(-1), 1.5, "10", None, True, False):
            with self.assertRaises(ValueError, msg=repr(bad)):
                Authorization(extension_total=bad)  # type: ignore[arg-type]
            with self.assertRaises(ValueError, msg=repr(bad)):
                Authorization(extension_increment=bad)  # type: ignore[arg-type]


if __name__ == "__main__":
    unittest.main()
