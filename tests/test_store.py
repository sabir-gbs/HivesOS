# SPDX-License-Identifier: AGPL-3.0-or-later
"""State store: leases, fencing, idempotency, caps. HIVESOS.md sections 5, 13 (RT-04, RT-05, RT-08, RT-18)."""
import sqlite3
import tempfile
import threading
import unittest
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

from hivesos.store import InvalidTransition, Lease, ReleaseDenied, StaleFence, Store

T0 = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now


def peak_live(events: list[dict], root: str) -> int:
    live = peak = 0
    for e in events:
        if e["root_id"] != root:
            continue
        if e["kind"] == "granted":
            live += 1
        elif e["kind"] == "released":
            live -= 1
        peak = max(peak, live)
    return peak


class Base(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "state.db"
        self.clock = Clock()
        self.s = Store(self.path, clock=self.clock)
        self.addCleanup(lambda: self.s.close())  # late-bound: tests reopen the store, and Windows cannot delete an open database
        self.s.create_root("r", max_live=12)

    def acq(self, wp: str, *, role: str = "general-worker", root: str = "r", **kw):  # type: ignore[no-untyped-def]
        return self.s.acquire(root, work_package=wp, attempt=1, invocation_id=f"inv-{wp}", role=role, **kw)

    def sql(self, stmt: str, params: tuple = ()) -> list:  # type: ignore[type-arg]
        """Run SQL on a separate connection, as any other process could."""
        con = sqlite3.connect(self.path)
        try:
            rows = con.execute(stmt, params).fetchall()
            con.commit()
            return rows
        finally:
            con.close()

    def run_up(self, lease: Lease) -> Lease:
        self.s.transition(lease.lease_id, lease.fencing_token, "starting")
        return self.s.record_handle(lease.lease_id, lease.fencing_token, "pgid:1")


class CapacityTests(Base):
    def test_default_wal_and_foreign_keys(self) -> None:
        self.assertEqual(self.sql("PRAGMA journal_mode")[0][0], "wal")
        self.assertEqual(self.s._conn.execute("PRAGMA foreign_keys").fetchone()[0], 1)

    def test_root_cap_cannot_exceed_spec_ceiling_of_12(self) -> None:
        for bad in (0, 13):
            with self.assertRaises(ValueError):
                self.s.create_root(f"bad{bad}", max_live=bad)

    def test_rt04_twenty_concurrent_requests_never_exceed_twelve(self) -> None:
        n = 20
        barrier = threading.Barrier(n)
        results: list[object] = [None] * n

        def worker(i: int) -> None:
            st = Store(self.path)
            try:
                barrier.wait()
                results[i] = st.acquire("r", work_package=f"wp{i}", attempt=1, invocation_id=f"i{i}", role="general-worker")
            except BaseException as exc:  # surfaced by the assertion below
                results[i] = exc
            finally:
                st.close()

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertTrue(all(hasattr(r, "status") for r in results), results)
        self.assertEqual(Counter(r.status for r in results), {"granted": 12, "queued": 8})  # type: ignore[attr-defined]
        self.assertEqual(self.s.held_count("r"), 12)
        self.assertEqual(peak_live(self.s.events(), "r"), 12)

    def test_queued_work_starts_only_when_a_slot_is_released_in_fifo_order(self) -> None:
        granted = [self.acq(f"g{i}").lease for i in range(12)]
        q = [self.acq(f"q{i}") for i in range(3)]
        self.assertEqual([o.status for o in q], ["queued"] * 3)
        promoted = self.s.release(granted[0].lease_id, granted[0].fencing_token, "completed", termination_confirmed=True)
        self.assertEqual([p.work_package for p in promoted], ["q0"])
        self.assertEqual(self.s.held_count("r"), 12)
        self.assertEqual(self.s.queued_count("r"), 2)

    def test_provider_and_machine_limits_apply_the_minimum_bound(self) -> None:
        self.s.set_limit("provider:codex", 2)
        self.s.set_limit("machine", 3)
        codex = [self.acq(f"c{i}", role="backend-worker").status for i in range(4)]
        claude = [self.acq(f"a{i}").status for i in range(2)]
        self.assertEqual(codex, ["granted", "granted", "queued", "queued"])
        self.assertEqual(claude, ["granted", "queued"])

    def test_raising_a_limit_grants_the_requests_queued_behind_it_in_order(self) -> None:
        self.s.set_limit("provider:codex", 1)
        out = [self.acq(f"c{i}", role="backend-worker") for i in range(3)]
        self.assertEqual([o.status for o in out], ["granted", "queued", "queued"])
        self.s.set_limit("provider:codex", 2)
        self.assertEqual((self.s.held_count("r"), self.s.queued_count("r")), (2, 1))
        self.assertEqual(self.s.lease_for_request(out[1].request_id).state, "reserved")
        self.s.set_limit("provider:codex", 0)  # lowering never ends a lease or grants anything
        self.assertEqual((self.s.held_count("r"), self.s.queued_count("r")), (2, 1))

    def test_limits_are_shared_across_roots(self) -> None:
        self.s.create_root("r2")
        self.s.set_limit("machine", 2)
        a = [self.acq(f"a{i}").status for i in range(2)]
        b = self.acq("b0", root="r2").status
        self.assertEqual((a, b), (["granted", "granted"], "queued"))

    def test_exclusive_desktop_resource(self) -> None:
        self.s.set_limit("desktop:main", 1)
        first = self.acq("t1", role="computer-use-worker", resources=("desktop:main",))
        second = self.acq("t2", role="computer-use-worker", resources=("desktop:main",))
        self.assertEqual((first.status, second.status), ("granted", "queued"))
        promoted = self.s.release(first.lease.lease_id, first.lease.fencing_token, "completed", termination_confirmed=True)
        self.assertEqual([p.work_package for p in promoted], ["t2"])

    def test_root_deadline_blocks_launch(self) -> None:
        self.s.create_root("d", deadline=T0 + timedelta(minutes=10))
        self.assertEqual(self.acq("x", root="d").status, "granted")
        self.clock.now = T0 + timedelta(minutes=10)
        out = self.acq("y", root="d")
        self.assertEqual((out.status, out.reason), ("denied", "root-deadline"))


class IdempotencyAndDuplicateTests(Base):
    def test_same_key_returns_the_same_lease_and_consumes_one_slot(self) -> None:
        a = self.acq("w")
        b = self.acq("w")
        self.assertEqual((a.status, b.status, b.existing), ("granted", "granted", True))
        self.assertEqual(a.lease.lease_id, b.lease.lease_id)
        self.assertEqual(self.s.held_count("r"), 1)

    def test_same_key_while_queued_stays_one_request(self) -> None:
        for i in range(12):
            self.acq(f"g{i}")
        a, b = self.acq("late"), self.acq("late")
        self.assertEqual((a.status, b.status, b.existing, a.request_id), ("queued", "queued", True, b.request_id))
        self.assertEqual(self.s.queued_count("r"), 1)

    def test_second_active_invocation_for_a_work_package_is_denied(self) -> None:
        self.acq("w")
        out = self.s.acquire("r", work_package="w", attempt=1, invocation_id="other", role="complex-worker")
        self.assertEqual((out.status, out.reason), ("denied", "duplicate-work-package"))

    def test_independent_reviews_of_one_package_by_different_roles_are_allowed(self) -> None:
        a = self.acq("w", role="opus-auditor", purpose="independent-review")
        b = self.acq("w", role="sol-auditor", purpose="independent-review")
        self.assertEqual((a.status, b.status), ("granted", "granted"))
        dup = self.s.acquire("r", work_package="w", attempt=1, invocation_id="again", role="opus-auditor", purpose="independent-review")
        self.assertEqual((dup.status, dup.reason), ("denied", "duplicate-work-package"))

    def test_new_attempt_allowed_after_the_first_is_released(self) -> None:
        a = self.acq("w").lease
        self.s.release(a.lease_id, a.fencing_token, "failed", termination_confirmed=True)
        again = self.s.acquire("r", work_package="w", attempt=2, invocation_id="inv-w2", role="general-worker")
        self.assertEqual(again.status, "granted")

    def test_malformed_ids_and_unknown_role_are_rejected(self) -> None:
        for kw in ({"work_package": "a|b"}, {"work_package": ""}, {"invocation_id": "x y"}):
            args = {"work_package": "w", "attempt": 1, "invocation_id": "i", "role": "general-worker", **kw}
            with self.assertRaises(ValueError):
                self.s.acquire("r", **args)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            self.acq("w", role="no-such-role")
        with self.assertRaises(ValueError):
            self.acq("w", purpose="bogus")
        with self.assertRaises(ValueError):
            self.acq("w", root="missing")


class DepthAndDeadlockTests(Base):
    def test_rt05_depth_two_allowed_depth_three_denied(self) -> None:
        a = self.acq("a").lease
        b = self.acq("b", parent_lease_id=a.lease_id)
        self.assertEqual((b.status, b.lease.depth), ("granted", 2))
        c = self.acq("c", parent_lease_id=b.lease.lease_id)
        self.assertEqual((c.status, c.reason), ("denied", "max-depth"))

    def test_child_of_a_released_parent_is_denied(self) -> None:
        a = self.acq("a").lease
        self.s.release(a.lease_id, a.fencing_token, "completed", termination_confirmed=True)
        out = self.acq("b", parent_lease_id=a.lease_id)
        self.assertEqual((out.status, out.reason), ("denied", "parent-not-live"))

    def test_children_are_promoted_before_top_level_work(self) -> None:
        self.s.create_root("small", max_live=2)
        a = self.acq("a", root="small").lease
        b = self.acq("b", root="small").lease
        top = self.acq("top", root="small")
        child = self.acq("child", root="small", parent_lease_id=a.lease_id)
        self.assertEqual((top.status, child.status), ("queued", "queued"))
        promoted = self.s.release(b.lease_id, b.fencing_token, "completed", termination_confirmed=True)
        self.assertEqual([p.work_package for p in promoted], ["child"])
        self.assertEqual(self.s.queued_count("small"), 1)

    def test_rt05_parents_waiting_on_children_do_not_deadlock(self) -> None:
        self.s.create_root("dl", max_live=4)
        parents = []
        for i in range(4):
            lease = self.run_up(self.acq(f"p{i}", root="dl").lease)
            parents.append(self.s.transition(lease.lease_id, lease.fencing_token, "waiting-on-dependency"))
        kids = [self.acq(f"c{i}", root="dl", parent_lease_id=p.lease_id) for i, p in enumerate(parents)]
        self.assertEqual([k.status for k in kids], ["queued"] * 4)
        self.assertTrue(self.s.detect_stall("dl"))
        promoted = self.s.release(parents[0].lease_id, parents[0].fencing_token, "completed", termination_confirmed=True)
        self.assertEqual([(p.work_package, p.depth) for p in promoted], [("c0", 2)])
        self.assertFalse(self.s.detect_stall("dl"))
        self.assertEqual(self.acq("g", root="dl", parent_lease_id=promoted[0].lease_id).reason, "max-depth")

    def test_no_stall_when_nothing_is_waiting(self) -> None:
        self.run_up(self.acq("a").lease)
        self.assertFalse(self.s.detect_stall("r"))

    def test_capacity_is_reserved_for_a_child_that_is_blocked_by_another_limit(self) -> None:
        # Only the reserve rule can keep the last slot free here: ordering cannot help, the child is blocked by the codex limit.
        self.s.create_root("res", max_live=3)
        self.s.set_limit("provider:codex", 1)
        self.acq("a", root="res", role="backend-worker")
        b = self.acq("b", root="res").lease
        child = self.acq("kid", root="res", role="backend-worker", parent_lease_id=b.lease_id)
        top = self.acq("top", root="res")
        self.assertEqual((child.status, top.status), ("queued", "queued"))
        self.assertEqual(self.s.held_count("res"), 2)

    def test_children_win_a_contested_resource_over_earlier_top_level_requests(self) -> None:
        # Only the ordering can decide here: both fit in the root, they compete for one desktop.
        self.s.set_limit("desktop:main", 1)
        p = self.acq("p").lease
        holder = self.acq("h", role="computer-use-worker", resources=("desktop:main",)).lease
        top = self.acq("t", role="computer-use-worker", resources=("desktop:main",))
        child = self.acq("c", role="computer-use-worker", resources=("desktop:main",), parent_lease_id=p.lease_id)
        self.assertEqual((top.status, child.status), ("queued", "queued"))
        promoted = self.s.release(holder.lease_id, holder.fencing_token, "completed", termination_confirmed=True)
        self.assertEqual([x.work_package for x in promoted], ["c"])
        self.assertEqual(self.s.queued_count("r"), 1)


class FencingTests(Base):
    def test_tokens_increase_across_leases_takeovers_and_reopen(self) -> None:
        tokens = [self.acq(f"w{i}").lease.fencing_token for i in range(3)]
        lease = self.s.get_lease(1)
        tokens.append(self.s.takeover(lease.lease_id, lease.fencing_token).fencing_token)
        self.s.close()
        self.s = Store(self.path, clock=self.clock)
        tokens.append(self.acq("after-reopen").lease.fencing_token)
        self.assertEqual(tokens, sorted(set(tokens)))
        self.assertEqual(len(tokens), 5)

    def test_stale_token_cannot_mutate_release_or_record_handle(self) -> None:
        lease = self.acq("w").lease
        new = self.s.takeover(lease.lease_id, lease.fencing_token)
        self.assertGreater(new.fencing_token, lease.fencing_token)
        old = lease.fencing_token
        with self.assertRaises(StaleFence):
            self.s.transition(lease.lease_id, old, "starting")
        with self.assertRaises(StaleFence):
            self.s.record_handle(lease.lease_id, old, "pgid:9")
        with self.assertRaises(StaleFence):
            self.s.release(lease.lease_id, old, "completed", termination_confirmed=True)
        with self.assertRaises(StaleFence):
            self.s.assert_current(lease.lease_id, old)
        self.s.assert_current(lease.lease_id, new.fencing_token)
        self.assertEqual(self.s.held_count("r"), 1)

    def test_two_racing_takeovers_only_one_wins(self) -> None:
        lease = self.acq("w").lease
        self.s.takeover(lease.lease_id, lease.fencing_token)
        with self.assertRaises(StaleFence):
            self.s.takeover(lease.lease_id, lease.fencing_token)

    def test_fencing_token_cannot_be_lowered_in_sql(self) -> None:
        lease = self.acq("w").lease
        with self.assertRaises(sqlite3.DatabaseError):
            self.sql("UPDATE leases SET fencing_token = 0 WHERE lease_id = ?", (lease.lease_id,))


class LifecycleTests(Base):
    def test_valid_path_and_invalid_transitions(self) -> None:
        lease = self.acq("w").lease
        self.assertEqual(lease.state, "reserved")
        with self.assertRaises(InvalidTransition):
            self.s.transition(lease.lease_id, lease.fencing_token, "running")
        with self.assertRaises(InvalidTransition):
            self.s.transition(lease.lease_id, lease.fencing_token, "completed")
        running = self.run_up(lease)
        self.assertEqual((running.state, running.handle), ("running", "pgid:1"))
        for state in ("health-checking", "running", "checkpointing", "running", "rate-limited", "running"):
            self.s.transition(lease.lease_id, lease.fencing_token, state)

    def test_handle_only_recordable_while_starting(self) -> None:
        lease = self.acq("w").lease
        with self.assertRaises(InvalidTransition):
            self.s.record_handle(lease.lease_id, lease.fencing_token, "pgid:1")
        self.s.transition(lease.lease_id, lease.fencing_token, "starting")
        with self.assertRaises(ValueError):
            self.s.record_handle(lease.lease_id, lease.fencing_token, "")

    def test_release_requires_confirmed_termination(self) -> None:
        lease = self.run_up(self.acq("w").lease)
        with self.assertRaises(ReleaseDenied):
            self.s.release(lease.lease_id, lease.fencing_token, "failed", termination_confirmed=False)
        self.assertEqual(self.s.held_count("r"), 1)
        with self.assertRaises(ValueError):
            self.s.release(lease.lease_id, lease.fencing_token, "running", termination_confirmed=True)
        self.s.release(lease.lease_id, lease.fencing_token, "timed-out", termination_confirmed=True)
        self.assertEqual(self.s.held_count("r"), 0)
        self.assertEqual(self.s.get_lease(lease.lease_id).state, "timed-out")

    def test_released_lease_is_immutable(self) -> None:
        lease = self.acq("w").lease
        self.s.release(lease.lease_id, lease.fencing_token, "cancelled", termination_confirmed=True)
        with self.assertRaises(InvalidTransition):
            self.s.transition(lease.lease_id, lease.fencing_token, "starting")
        with self.assertRaises(InvalidTransition):
            self.s.release(lease.lease_id, lease.fencing_token, "completed", termination_confirmed=True)

    def test_no_time_based_expiry_exists(self) -> None:
        lease = self.run_up(self.acq("w").lease)
        self.clock.now = T0 + timedelta(days=365)
        self.s.quarantine_unhandled()
        self.assertEqual(self.s.get_lease(lease.lease_id).state, "running")
        self.assertEqual(self.s.held_count("r"), 1)
        self.assertFalse([n for n in dir(self.s) if "expire" in n.lower() or "reap" in n.lower()])


class CrashRecoveryTests(Base):
    def test_rt18_crash_between_spawn_and_handle_is_quarantined_not_freed(self) -> None:
        self.s.begin_session()
        lease = self.acq("w").lease
        self.s.transition(lease.lease_id, lease.fencing_token, "starting")
        self.s.close()  # crash before record_handle

        self.s = Store(self.path, clock=self.clock)
        self.assertEqual(self.s.begin_session(), 2)
        retry = self.acq("w")
        self.assertEqual((retry.status, retry.existing, retry.lease.lease_id), ("granted", True, lease.lease_id))
        self.assertEqual(self.s.quarantine_unhandled(), [lease.lease_id])
        q = self.s.get_lease(lease.lease_id)
        self.assertEqual(q.state, "reconciling")
        self.assertGreater(q.fencing_token, lease.fencing_token)
        with self.assertRaises(StaleFence):
            self.s.record_handle(lease.lease_id, lease.fencing_token, "pgid:7")
        self.assertEqual(self.s.held_count("r"), 1)

        unknown = self.s.resolve_reconciling(lease.lease_id, q.fencing_token, "unknown")
        self.assertEqual(unknown.state, "reconciling")
        self.assertEqual(self.s.held_count("r"), 1)
        self.assertIn("operator-required", [e["kind"] for e in self.s.events("r")])

        done = self.s.resolve_reconciling(lease.lease_id, q.fencing_token, "terminated")
        self.assertEqual((done.state, self.s.held_count("r")), ("failed", 0))

    def test_reconciled_alive_process_resumes_running(self) -> None:
        self.s.begin_session()
        lease = self.acq("w").lease
        self.s.close()
        self.s = Store(self.path, clock=self.clock)
        self.s.begin_session()
        self.s.quarantine_unhandled()
        q = self.s.get_lease(lease.lease_id)
        with self.assertRaises(ValueError):
            self.s.resolve_reconciling(lease.lease_id, q.fencing_token, "alive")
        alive = self.s.resolve_reconciling(lease.lease_id, q.fencing_token, "alive", handle="pgid:42")
        self.assertEqual((alive.state, alive.handle), ("running", "pgid:42"))

    def test_quarantine_skips_current_session_and_handled_leases(self) -> None:
        self.s.begin_session()
        fresh = self.acq("fresh").lease
        self.assertEqual(self.s.quarantine_unhandled(), [])
        handled = self.run_up(self.acq("handled").lease)
        self.s.begin_session()
        self.assertEqual(self.s.quarantine_unhandled(), [fresh.lease_id])
        self.assertEqual(self.s.get_lease(handled.lease_id).state, "running")

    def test_released_slot_from_resolved_quarantine_promotes_the_queue(self) -> None:
        self.s.create_root("tiny", max_live=1)
        self.s.begin_session()
        held = self.acq("a", root="tiny").lease
        waiting = self.acq("b", root="tiny")
        self.assertEqual(waiting.status, "queued")
        self.s.begin_session()
        self.s.quarantine_unhandled()
        q = self.s.get_lease(held.lease_id)
        self.s.resolve_reconciling(held.lease_id, q.fencing_token, "terminated")
        self.assertEqual(self.s.lease_for_request(waiting.request_id).work_package, "b")


class EventLogTests(Base):
    def test_events_are_append_only(self) -> None:
        self.acq("w")
        with self.assertRaises(sqlite3.DatabaseError):
            self.sql("UPDATE events SET kind = 'x'")
        with self.assertRaises(sqlite3.DatabaseError):
            self.sql("DELETE FROM events")

    def test_every_mutation_is_logged_in_order(self) -> None:
        lease = self.run_up(self.acq("w").lease)
        self.s.release(lease.lease_id, lease.fencing_token, "completed", termination_confirmed=True)
        kinds = [e["kind"] for e in self.s.events("r")]
        self.assertEqual(kinds, ["root-created", "granted", "state", "handle-recorded", "released"])
        seqs = [e["seq"] for e in self.s.events("r")]
        self.assertEqual(seqs, sorted(seqs))

    def test_denied_requests_are_logged(self) -> None:
        self.acq("w")
        self.s.acquire("r", work_package="w", attempt=1, invocation_id="x", role="general-worker")
        self.assertIn("request-denied", [e["kind"] for e in self.s.events("r")])

    def test_rolled_back_operation_leaves_no_event(self) -> None:
        lease = self.run_up(self.acq("w").lease)
        before = len(self.s.events())
        with self.assertRaises(ReleaseDenied):
            self.s.release(lease.lease_id, lease.fencing_token, "failed", termination_confirmed=False)
        self.assertEqual(len(self.s.events()), before)


class BrokerSupportTests(Base):
    """The three methods the broker needs: list live leases, find the parents of queued children, append its own events."""

    def test_live_leases_are_the_slot_holders_in_lease_order_and_can_be_filtered_by_root(self) -> None:
        self.s.create_root("other", max_live=2)
        a, b, c = self.acq("a").lease, self.acq("b").lease, self.acq("c").lease
        o = self.acq("o", root="other").lease
        self.s.release(b.lease_id, b.fencing_token, "completed", termination_confirmed=True)
        self.assertEqual([x.lease_id for x in self.s.live_leases()], [a.lease_id, c.lease_id, o.lease_id])
        self.assertEqual([x.lease_id for x in self.s.live_leases("r")], [a.lease_id, c.lease_id])
        self.assertEqual([x.lease_id for x in self.s.live_leases("other")], [o.lease_id])

    def test_queued_parent_ids_follow_the_order_the_queue_will_dispatch(self) -> None:
        self.s.create_root("q", max_live=4)
        p1, p2 = self.acq("p1", root="q").lease, self.acq("p2", root="q").lease
        granted_child = self.acq("g", root="q", parent_lease_id=p1.lease_id)
        denied_child = self.acq("deep", root="q", parent_lease_id=granted_child.lease.lease_id)
        self.assertEqual((granted_child.status, denied_child.status), ("granted", "denied"))  # neither is queued
        self.acq("p3", root="q")  # fills the root (p1, p2, g, p3), so everything after it queues
        self.acq("top", root="q")
        self.acq("k2", root="q", parent_lease_id=p2.lease_id)
        self.acq("k1", root="q", parent_lease_id=p1.lease_id)
        self.assertEqual(self.s.queued_count("q"), 3)
        self.assertEqual(self.s.queued_parent_ids("q"), [p2.lease_id, p1.lease_id])
        self.assertEqual(self.s.queued_parent_ids("r"), [])

    def test_note_appends_a_broker_event_and_cannot_forge_a_store_event(self) -> None:
        self.s.note("r", None, "broker-launch-blocked", reasons=["a", "b"])
        last = self.s.events("r")[-1]
        self.assertEqual((last["kind"], last["lease_id"], last["payload"]), ("broker-launch-blocked", None, {"reasons": ["a", "b"]}))
        lease = self.acq("w").lease
        self.s.note("r", lease.lease_id, "broker-start-refused", reason="x")
        self.assertEqual(self.s.events("r")[-1]["lease_id"], lease.lease_id)
        for forged in ("granted", "released", "state", "broker", "broker-", "broker-Upper", "broker-x y", "broker-x\n"):
            with self.assertRaises(ValueError, msg=forged):
                self.s.note("r", None, forged)

    def test_root_deadline_is_the_utc_deadline_or_none_and_an_unknown_root_is_refused(self) -> None:
        self.s.create_root("d", deadline=T0 + timedelta(minutes=30))
        self.assertEqual(self.s.root_deadline("d"), T0 + timedelta(minutes=30))
        self.assertEqual(self.s.root_deadline("d").utcoffset(), timedelta(0))  # type: ignore[union-attr]
        self.assertIsNone(self.s.root_deadline("r"))
        with self.assertRaises(KeyError):
            self.s.root_deadline("nope")

    def test_lease_events_are_that_leases_events_only_and_in_order(self) -> None:
        a, b = self.acq("a").lease, self.acq("b").lease
        self.s.note("r", a.lease_id, "broker-x", n=1)
        self.s.note("r", b.lease_id, "broker-x", n=2)
        self.s.note("r", a.lease_id, "broker-y")
        events = self.s.lease_events(a.lease_id)
        self.assertEqual([e["kind"] for e in events], ["granted", "broker-x", "broker-y"])
        self.assertEqual({e["lease_id"] for e in events}, {a.lease_id})
        self.assertEqual(events[1]["payload"], {"n": 1})
        self.assertEqual(sorted(events[0]), ["kind", "lease_id", "payload", "root_id", "seq", "ts"])
        self.assertEqual(self.s.lease_events(9999), [])


if __name__ == "__main__":
    unittest.main()
