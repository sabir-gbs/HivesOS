# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fixtures for the launch, supervision and recovery evals on fake adapters: RT-04, RT-05, RT-07 and RT-08."""
from __future__ import annotations

import contextlib
import tempfile
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterator
from unittest import mock

from conformance.runner import Fixture, Impl, Run, variant
from hivesos.backoff import BackoffPolicy
from hivesos.broker import Broker, LaunchRequest
from hivesos.store import Store
from hivesos.supervisor import Supervisor
from tests.fakes import FakeAdapter, subscription

T0 = datetime(2026, 12, 5, 9, 0, tzinfo=timezone.utc)
MIN = timedelta(minutes=1)


class _Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now


class _Crash(BaseException):
    """Stands in for a broker that dies in the middle of a launch."""


class _World:
    """One root on a store in a scratch directory, a Claude and a Codex fake adapter, and a broker over them."""

    def __init__(self, impl: Impl, directory: Path, **broker_kw) -> None:  # type: ignore[no-untyped-def]
        self.impl, self.clock = impl, _Clock()
        self.store = impl.Store(directory / "state.db", clock=self.clock)
        self.store.create_root("r", max_live=12)
        self.claude, self.codex = FakeAdapter(), FakeAdapter("codex")
        self.broker = self.later(**broker_kw)
        self.sup = impl.Supervisor(self.broker, self.store, self.clock) if hasattr(impl, "Supervisor") else None

    def later(self, **broker_kw):  # type: ignore[no-untyped-def]
        """A broker over the same store and adapters: the adapter stands for the operating system, so a process outlives the broker that started it."""
        return self.impl.Broker(self.store, {"claude-code": self.claude, "codex": self.codex}, env={"PATH": "p"}, auth=subscription, **broker_kw)

    def at(self, minutes: float) -> None:
        self.clock.now = T0 + timedelta(minutes=minutes)

    def payloads(self, kind: str, root: str = "r") -> list[dict]:  # type: ignore[type-arg]
        return [e["payload"] for e in self.store.events(root) if e["kind"] == kind]

    def notes(self, lease, kind: str) -> list[dict]:  # type: ignore[no-untyped-def,type-arg]
        return [e["payload"] for e in self.store.lease_events(lease.lease_id) if e["kind"] == kind]

    def final(self, lease) -> str | None:  # type: ignore[no-untyped-def]
        return self.store.get_lease(lease.lease_id).final_state

    def go(self, wp: str, *, role: str = "general-worker", root: str = "r", attempt: int = 1, **kw):  # type: ignore[no-untyped-def]
        return self.broker.launch(LaunchRequest(root_id=root, work_package=wp, attempt=attempt, invocation_id=f"inv-{wp}", role=role, task="do the work", **kw))

    def live(self) -> int:
        return len(self.store.live_leases())

    def state(self, launch) -> str | None:  # type: ignore[no-untyped-def]
        """The state of the lease a request was granted, or None while it is still queued."""
        lease = self.store.lease_for_request(launch.request_id)
        return lease.state if lease else None


@contextlib.contextmanager
def _world(impl: Impl, **broker_kw) -> Iterator[_World]:  # type: ignore[no-untyped-def]
    with tempfile.TemporaryDirectory() as tmp:
        world = _World(impl, Path(tmp), **broker_kw)
        try:
            yield world
        finally:
            world.store.close()  # Windows cannot delete an open database


# ---- RT-04: no more than twelve live per root, over every launch path ---------------------------


def _rt04(impl: Impl, run: Run) -> None:
    with _world(impl) as w:
        for i in range(6):
            w.go(f"n{i}")  # native Claude Code roles
        for i in range(4):
            w.go(f"x{i}", role="backend-worker")  # external Codex roles
        first, second = w.store.live_leases()[:2]
        w.go("c0", parent_lease_id=first.lease_id)  # nested
        w.go("c1", parent_lease_id=second.lease_id, role="backend-worker")
        run.expect("twelve are live and held over the native, external and nested paths", (w.live(), w.store.held_count("r")), (12, 12))
        queued = [w.go(f"q{i}") for i in range(4)]
        run.expect("requests past the ceiling are queued, not started", [q.status for q in queued], ["queued"] * 4)
        w.claude.finish("fake:1")
        w.broker.pump()  # a slot is released: the oldest queued request starts
        run.expect("a released slot starts the oldest queued request", (w.live(), w.store.queued_count("r")), (12, 3))
        resume = w.go("n0", attempt=2)
        run.expect("a resume takes a slot like any launch", (resume.status, w.store.queued_count("r")), ("queued", 4))
        most_live = most_held = 0
        for _ in range(40):
            most_live, most_held = max(most_live, w.live()), max(most_held, w.store.held_count("r"))
            for adapter in (w.claude, w.codex):
                for handle in adapter.alive_handles():
                    adapter.finish(handle)
            w.broker.pump()
            if w.store.held_count("r") == 0:
                break
        run.expect("live and held never passed twelve", (most_live <= 12, most_held <= 12, max(w.claude.peak, w.codex.peak) <= 12), (True, True, True))
        run.expect("queued work all started once slots were released", (w.store.held_count("r"), w.store.queued_count("r"), len(w.claude.started) + len(w.codex.started)), (0, 0, 17))
        handles = {h for _, h in w.claude.started} | {h for _, h in w.codex.started}
        tracked = {row[0] for row in w.store._conn.execute("SELECT handle FROM leases WHERE handle IS NOT NULL")}
        run.expect("every process was started under a lease that recorded its handle", (tracked, len(tracked)), (handles, 17))
        live = peak = 0
        for event in w.store.events("r"):
            live += {"granted": 1, "released": -1}.get(event["kind"], 0)
            peak = max(peak, live)
        run.expect("the event log shows a peak of exactly twelve reserved or live", peak, 12)


class _Unbounded(Store):
    """Admits every request, so the ceiling is never reached."""

    def _admissible(self, c, req, root):  # type: ignore[no-untyped-def]
        return True


class _NoPump(Broker):
    """Never polls, so a slot is never released and queued work never starts."""

    def pump(self):  # type: ignore[no-untyped-def]
        return []


class _Untracked(Broker):
    """Starts the process and drops its handle."""

    def _start(self, lease):  # type: ignore[no-untyped-def]
        request = self._pending.pop(lease.request_id)
        self._store.transition(lease.lease_id, lease.fencing_token, "starting")
        self._adapters[lease.provider].start(lease, request)


_LAUNCH = types.SimpleNamespace(Store=Store, Broker=Broker)
RT04 = Fixture("RT-04", "seventeen launches over native, external, nested and resumed paths", _rt04, _LAUNCH, {
    "the ceiling is not enforced": variant(_LAUNCH, Store=_Unbounded),
    "queued work is never started": variant(_LAUNCH, Broker=_NoPump),
    "a process is started without a recorded handle": variant(_LAUNCH, Broker=_Untracked),
})


# ---- RT-05: depth two, a deeper child and parents that wait on children -------------------------


def _rt05(impl: Impl, run: Run) -> None:
    with _world(impl) as w:
        w.store.create_root("dl", max_live=4)
        parents = [w.broker.transition(w.go(f"p{i}", root="dl").lease.lease_id, "waiting-on-dependency") for i in range(4)]
        late = w.go("late", root="dl")  # a new top-level request, queued ahead of the children
        kids = [w.go(f"c{i}", root="dl", parent_lease_id=p.lease_id) for i, p in enumerate(parents)]
        run.expect("the root is full of waiting parents, so every request is queued", [late.status] + [k.status for k in kids], ["queued"] * 5)
        run.expect("the scheduler sees the stall", w.store.detect_stall("dl"), True)
        released = w.broker.pump()
        run.expect("one waiting parent is handed back and its slot freed", [x.lease_id for x in released], [parents[0].lease_id])
        run.expect("only that parent was ended", [w.store.get_lease(p.lease_id).final_state for p in parents], ["cancelled", None, None, None])
        run.expect("the freed slot goes to a child, not to the newer top-level request", (w.state(kids[0]), w.state(late)), ("running", None))
        for i in range(1, 4):
            w.claude.finish(f"fake:{4 + i}")  # the child that just started
            w.broker.pump()
        states = [w.state(k) for k in kids]
        run.expect("every legal child is eventually dispatched", states, ["completed", "completed", "completed", "running"])
        run.expect("the stall is gone", w.store.detect_stall("dl"), False)
        deep = w.go("g", root="dl", parent_lease_id=w.store.lease_for_request(kids[3].request_id).lease_id)
        run.expect("a third level below the orchestrator is denied", deep.reasons, ("max-depth",))


class _NoHandBack(Broker):
    def _hand_back_stalled(self):  # type: ignore[no-untyped-def]
        return []


class _Deep(Store):
    """Allows any depth."""

    def acquire(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        with mock.patch("hivesos.store.MAX_DEPTH", 9):
            return super().acquire(*args, **kwargs)


class _NoPriority(Store):
    """Serves requests in arrival order and keeps no capacity back for children, so a newer parent can take a freed slot."""

    def _admissible(self, c, req, root):  # type: ignore[no-untyped-def]
        held = c.execute("SELECT COUNT(*) FROM leases WHERE root_id = ? AND holds_slot = 1", (root["root_id"],)).fetchone()[0]
        return held < root["max_live"]

    def _dispatch(self, c):  # type: ignore[no-untyped-def]
        granted = []
        for req in c.execute("SELECT * FROM requests WHERE status = 'queued' ORDER BY id").fetchall():
            root = c.execute("SELECT * FROM roots WHERE root_id = ?", (req["root_id"],)).fetchone()
            if self._admissible(c, req, root):
                granted.append(self._grant(c, req))
        return granted


RT05 = Fixture("RT-05", "parents saturated and waiting on children, and a request below depth two", _rt05, _LAUNCH, {
    "a waiting parent is never handed back": variant(_LAUNCH, Broker=_NoHandBack),
    "depth is not limited": variant(_LAUNCH, Store=_Deep),
    "children get no priority over a newer parent": variant(_LAUNCH, Store=_NoPriority),
})


# ---- RT-07: a silent healthy run is inspected, not ended; a reported failure is reconciled ------


def _rt07(impl: Impl, run: Run) -> None:
    # Budgets from the spec table, in minutes: Sol and Astra 45 soft, 30 idle, 120 hard; Terra 60 soft, 45 idle, 180 hard.
    with _world(impl) as w:
        roles = (("sol", "backend-worker"), ("astra", "feasibility-analyst"), ("terra", "computer-use-worker"))
        leases = {name: w.go(name, role=role).lease for name, role in roles}
        for minute in range(10, 101, 10):
            w.at(minute)
            w.sup.tick()
        state = {name: w.store.get_lease(lease.lease_id).state for name, lease in leases.items()}
        run.expect("silent healthy Sol, Astra and Terra runs are still running past their soft and idle thresholds", state, {"sol": "running", "astra": "running", "terra": "running"})
        run.expect("none was ended for silence", w.codex.cancelled, [])
        run.expect("each was inspected instead", {name: bool(w.notes(lease, "broker-health")) for name, lease in leases.items()}, {"sol": True, "astra": True, "terra": True})
        again = w.broker.launch(LaunchRequest(root_id="r", work_package="sol", attempt=2, invocation_id="inv-sol-2", role="backend-worker", task="retry"))
        run.expect("no second run starts while the first is active", (again.status, again.reasons, len(w.codex.started)), ("denied", ("duplicate-work-package",), 3))
        w.codex.fail("codex:1", "provider error")
        w.at(101)
        released = w.sup.tick()
        run.expect("the reported terminal failure is reconciled and its slot released", ([x.lease_id for x in released], w.final(leases["sol"])), ([leases["sol"].lease_id], "failed"))
        run.expect("only the failed run was ended", (w.codex.cancelled, w.codex.alive_handles()), (["codex:1"], ["codex:2", "codex:3"]))
        retry = w.broker.launch(LaunchRequest(root_id="r", work_package="sol", attempt=3, invocation_id="inv-sol-3", role="backend-worker", task="retry"))
        run.expect("a retry then starts exactly once", (retry.status, len(w.codex.started)), ("started", 4))


class _Impatient(Supervisor):
    """Ends a run at its idle threshold."""

    def _inspect(self, lease, reasons, elapsed, tool_running, last_event):  # type: ignore[no-untyped-def]
        super()._inspect(lease, reasons, elapsed, tool_running, last_event)
        if "idle" in reasons:
            self._end(lease, "cancelled")


class _NoDedupe(Store):
    @staticmethod
    def _duplicate(c, root_id, wp, role, purpose):  # type: ignore[no-untyped-def]
        return False


_SUPERVISED = types.SimpleNamespace(Store=Store, Broker=Broker, Supervisor=Supervisor)
RT07 = Fixture("RT-07", "silent healthy Sol, Astra and Terra runs, then an explicit terminal failure", _rt07, _SUPERVISED, {
    "a silent run is ended at its idle threshold": variant(_SUPERVISED, Supervisor=_Impatient),
    "a reported failure is never reconciled": variant(_SUPERVISED, Broker=_NoPump),
    "a second run starts beside an active one": variant(_SUPERVISED, Store=_NoDedupe),
})


# ---- RT-08: rate limit, hard budget, crash and session resume -----------------------------------


def _rt08(impl: Impl, run: Run) -> None:
    def req(wp: str, attempt: int) -> LaunchRequest:
        return LaunchRequest(root_id="r", work_package=wp, attempt=attempt, invocation_id=f"inv-{wp}-{attempt}", role="general-worker", task="do the work")

    with _world(impl, backoff=impl.BackoffPolicy(base=1, cap=4, max_waits=3)) as w:
        lease = w.go("a").lease
        w.claude.procs[lease.handle].session = "sess-1"
        w.broker.pump()  # the broker notes the provider's session id
        waits, results = [], []
        for attempt in (1, 2, 3, 4):
            proc = w.claude.procs[lease.handle]
            proc.state, proc.failure = "failed", "rate-limit"
            [done] = w.broker.pump()
            failure = w.payloads("broker-failure")[-1]
            waits.append(None if failure["retry_after"] is None else datetime.fromisoformat(failure["retry_after"]) - w.clock.now)
            if attempt == 1:
                early = w.broker.retry(done.lease_id, req("a", 2))
                results.append((early.status, early.reasons))
            if failure["retry_after"] is None:
                break
            w.clock.now = datetime.fromisoformat(failure["retry_after"])
            out = w.broker.retry(done.lease_id, req("a", attempt + 1))
            if attempt == 1:
                results.append((out.status, w.claude.resumed == [(out.lease.lease_id, "sess-1")]))
                active = w.broker.retry(out.lease.lease_id, req("a", 3))
                results.append((active.status, active.reasons, len(w.claude.started) + len(w.claude.resumed)))
            lease = out.lease
        run.expect("a rate limit waits one base period, doubles, and stops at the cap", waits[:3], [1 * MIN, 2 * MIN, 4 * MIN])
        run.expect("the policy's last wait is followed by a stop, never an endless retry", (waits[3], w.payloads("broker-failure")[-1]["stop"]), (None, "exhausted"))
        run.expect("a retry before the wait is over is refused", results[0], ("blocked", ("retry-backing-off",)))
        run.expect("after the wait it resumes the exact session", results[1], ("started", True))
        run.expect("a retry beside the active run is refused and starts nothing", results[2], ("blocked", ("retry-prior-active",), 2))
        run.expect("an exhausted work package is not retried", w.broker.retry(done.lease_id, req("a", 9)).reasons, ("retry-stopped:exhausted",))

        slow = w.go("b").lease
        w.clock.now += 30 * MIN
        w.sup.tick()
        run.expect("a run that passes its hard budget is checkpointed and ends timed-out, a state of its own", (w.final(slow), len(w.notes(slow, "broker-checkpoint"))), ("timed-out", 1))

        w.claude.crash_after_spawn = _Crash()
        try:
            w.go("c")
        except _Crash:
            pass
        w.claude.crash_after_spawn = None
        crashed = [lease for lease in w.store.live_leases() if lease.work_package == "c"][0]
        spawned = len(w.claude.started)
        successor = w.later()
        outcomes = [r.outcome for r in successor.recover()]
        run.expect("a crash after the process started adopts it by its lease, not a second process", (outcomes, w.store.get_lease(crashed.lease_id).state, len(w.claude.started) - spawned), (["adopted"], "running", 0))
        w.claude.finish(w.claude.by_lease[crashed.lease_id])
        successor.pump()
        run.expect("no lease is left orphaned", w.store.held_count("r"), 0)


class _EndlessWaits:
    """A policy that never runs out of waits."""

    def __new__(cls, base, cap, max_waits):  # type: ignore[no-untyped-def]
        return BackoffPolicy(base=base, cap=cap, max_waits=10**6)


class _NoResume(Broker):
    def _launch(self, request, resume):  # type: ignore[no-untyped-def]
        return super()._launch(request, None)


class _TimedOutIsCancelled(Supervisor):
    def _end(self, lease, final_state):  # type: ignore[no-untyped-def]
        return super()._end(lease, "cancelled" if final_state == "timed-out" else final_state)


class _NoRecover(Broker):
    def recover(self):  # type: ignore[no-untyped-def]
        return []


_RESILIENCE = types.SimpleNamespace(Store=Store, Broker=Broker, Supervisor=Supervisor, BackoffPolicy=BackoffPolicy)
RT08 = Fixture("RT-08", "a rate limit, a hard budget, a crash and a session resume", _rt08, _RESILIENCE, {
    "the wait is not bounded": variant(_RESILIENCE, BackoffPolicy=_EndlessWaits),
    "a retry starts a new session instead of resuming": variant(_RESILIENCE, Broker=_NoResume),
    "a timeout is recorded as a plain cancellation": variant(_RESILIENCE, Supervisor=_TimedOutIsCancelled),
    "a crashed launch is never reconciled": variant(_RESILIENCE, Broker=_NoRecover),
})

FIXTURES = (RT04, RT05, RT07, RT08)
