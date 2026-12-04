# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fixtures for the launch, workspace, supervision, recovery and capacity evals on fake adapters: RT-04 to RT-08, RT-18 and RT-19."""
from __future__ import annotations

import contextlib
import os
import shutil
import tempfile
import types
from datetime import datetime, timedelta, timezone
from fractions import Fraction
from pathlib import Path
from typing import Iterator
from unittest import mock

from conformance.runner import Fixture, Impl, Run, variant
from hivesos.backoff import BackoffPolicy
from hivesos.broker import Broker, LaunchRequest
from hivesos.capacity import CapacityPolicy
from hivesos.computeruse import ComputerUse, VerifiedAdapter, claim_surface, host_platform
from hivesos.store import StaleFence, Store
from hivesos.supervisor import Supervisor
from hivesos.workspace import Integration, WorkspaceError, claim_writes, diff, integrate, materialize, snapshot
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
        self.impl, self.clock, self.path = impl, _Clock(), directory / "state.db"
        self.env: dict[str, str] = {"PATH": "p"}  # the parent environment the broker checks at every launch
        self.store = impl.Store(self.path, clock=self.clock)
        self.store.create_root("r", max_live=12)
        self.claude, self.codex = FakeAdapter(), FakeAdapter("codex")
        self.broker = self.later(**broker_kw)
        self.sup = impl.Supervisor(self.broker, self.store, self.clock) if hasattr(impl, "Supervisor") else None

    def later(self, **broker_kw):  # type: ignore[no-untyped-def]
        """A broker over the same store and adapters: the adapter stands for the operating system, so a process outlives the broker that started it."""
        return self.impl.Broker(self.store, {"claude-code": self.claude, "codex": self.codex}, env=self.env, **{"auth": subscription, **broker_kw})

    def database_bytes(self) -> bytes:
        """Everything the store holds on disk, including its write-ahead log."""
        return b"".join(Path(str(self.path) + suffix).read_bytes() for suffix in ("", "-wal") if Path(str(self.path) + suffix).exists())

    def at(self, minutes: float) -> None:
        self.clock.now = T0 + timedelta(minutes=minutes)

    def payloads(self, kind: str, root: str = "r") -> list[dict]:  # type: ignore[type-arg]
        return [e["payload"] for e in self.store.events(root) if e["kind"] == kind]

    def notes(self, lease, kind: str) -> list[dict]:  # type: ignore[no-untyped-def,type-arg]
        return [e["payload"] for e in self.store.lease_events(lease.lease_id) if e["kind"] == kind]

    def final(self, lease) -> str | None:  # type: ignore[no-untyped-def]
        return self.store.get_lease(lease.lease_id).final_state

    def go(self, wp: str, *, role: str = "general-worker", root: str = "r", attempt: int = 1, **kw):  # type: ignore[no-untyped-def]
        kw.setdefault("task", "do the work")
        return self.broker.launch(LaunchRequest(root_id=root, work_package=wp, attempt=attempt, invocation_id=f"inv-{wp}", role=role, **kw))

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
            w.go(f"n{i}")  # brokered Claude Code roles
        for i in range(4):
            w.go(f"x{i}", role="backend-worker")  # external Codex roles
        first, second = w.store.live_leases()[:2]
        w.go("c0", parent_lease_id=first.lease_id)  # nested
        w.go("c1", parent_lease_id=second.lease_id, role="backend-worker")
        run.expect("twelve are held across brokered Claude, Codex and nested requests", (w.live(), w.store.held_count("r")), (12, 12))
        queued = [w.go(f"q{i}") for i in range(4)]
        run.expect("requests past the ceiling are queued, not started", [q.status for q in queued], ["queued"] * 4)
        w.claude.procs["fake:1"].session = "fixture-session"
        w.claude.finish("fake:1", code=1)
        w.broker.pump()  # a slot is released: the oldest queued request starts
        run.expect("a released slot starts the oldest queued request", (w.live(), w.store.queued_count("r")), (12, 3))
        resume = w.broker.retry(
            first.lease_id, LaunchRequest("r", "n0", 2, "inv-resume", "general-worker", "resume fixture")
        )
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
        handles = set(w.claude.by_lease.values()) | set(w.codex.by_lease.values())
        run.expect("queued work all started once slots were released",
                   (w.store.held_count("r"), w.store.queued_count("r"), len(handles)), (0, 0, 17))
        resumed_lease = w.store.lease_for_request(resume.request_id)
        run.ok("the queued retry received a lease", resumed_lease is not None)
        if resumed_lease is not None:
            run.expect("the original session resumed under the retry lease",
                       w.claude.resumed, [(resumed_lease.lease_id, "fixture-session")])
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
class _FreshInsteadOfResume(Broker):
    def retry(self, prior_lease_id, request):  # type: ignore[no-untyped-def]
        return self.launch(request)


RT04 = Fixture("RT-04", "brokered Claude, Codex, nested and resumed launches", _rt04, _LAUNCH, {
    "the ceiling is not enforced": variant(_LAUNCH, Store=_Unbounded),
    "queued work is never started": variant(_LAUNCH, Broker=_NoPump),
    "a process is started without a recorded handle": variant(_LAUNCH, Broker=_Untracked),
    "retry starts fresh instead of resuming": variant(_LAUNCH, Broker=_FreshInsteadOfResume),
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


# ---- RT-06: a dirty tree, overlapping writes and disjoint patches -------------------------------

_FILES = {"a.txt": b"alpha\n", "b.txt": b"bravo\n", "src/c.txt": b"charlie\n", "src/d.txt": b"delta\n"}


def _put(root: Path, files: dict[str, bytes]) -> None:
    for name, data in files.items():
        path = root.joinpath(*name.split("/"))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def _read(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def _refusal(call):  # type: ignore[no-untyped-def]
    try:
        call()
    except WorkspaceError as err:
        return err.reason, err.items
    return None


class _Tree:
    """A target working tree with a known base, and workers that edit their own copy of it."""

    def __init__(self, impl: Impl, root: Path, extra: dict[str, bytes] | None = None) -> None:
        self.impl, self.root = impl, root
        self.target, self.scratch = root / "target", root / "scratch"
        self.target.mkdir()
        _put(self.target, {**_FILES, **(extra or {})})
        self.base = impl.snapshot(self.target)

    def worker(self, name: str, edits: dict[str, bytes], scope: list[str]):  # type: ignore[no-untyped-def]
        copy = self.root / f"worker-{name}"
        self.impl.materialize(self.base, self.target, copy)
        _put(copy, edits)
        return self.impl.diff(self.base, copy, scope=scope)

    def merge(self, patches, checks=lambda candidate: []):  # type: ignore[no-untyped-def]
        shutil.rmtree(self.scratch, ignore_errors=True)
        return self.impl.integrate(self.target, self.base, patches, scratch=self.scratch, checks=checks)


def _rt06(impl: Impl, run: Run) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        tree = _Tree(impl, Path(tmp))
        clean = tree.worker("clean", {"a.txt": b"ALPHA\n"}, ["a.txt"])
        dirty = tree.worker("dirty", {"b.txt": b"BRAVO\n"}, ["b.txt"])
        (tree.target / "b.txt").write_bytes(b"user edit, not committed\n")  # the user edits after the workers started
        before = _read(tree.target)
        run.expect("a patch that touches a user's edited file stops the merge", _refusal(lambda: tree.merge([clean, dirty])), ("conflict", ("dirty:b.txt",)))
        run.expect("nothing was written, not even the clean patch", _read(tree.target), before)
        seen: list[dict[str, bytes]] = []
        tree.merge([clean], checks=lambda candidate: seen.append(_read(candidate)) or [])
        now = _read(tree.target)
        run.expect("a dirty file no patch touches is kept byte for byte", (now["b.txt"], now["a.txt"]), (b"user edit, not committed\n", b"ALPHA\n"))
        run.expect("the regression suite ran on what is really on disk", seen[0]["b.txt"] if seen else None, b"user edit, not committed\n")

    with tempfile.TemporaryDirectory() as tmp:
        tree = _Tree(impl, Path(tmp))
        one = tree.worker("one", {"src/c.txt": b"CHARLIE one\n"}, ["src/c.txt"])
        two = tree.worker("two", {"src/c.txt": b"CHARLIE two\n"}, ["src/c.txt"])
        run.expect("two patches that write the same file are stopped", _refusal(lambda: tree.merge([one, two])), ("conflict", ("overlap:src/c.txt",)))
        run.expect("the target is untouched", _read(tree.target), _FILES)

    with tempfile.TemporaryDirectory() as tmp:
        tree = _Tree(impl, Path(tmp))
        one = tree.worker("one", {"a.txt": b"ALPHA\n"}, ["a.txt"])
        two = tree.worker("two", {"src/d.txt": b"DELTA\n", "src/new.txt": b"n\n"}, ["src/d.txt", "src/new.txt"])
        seen = []
        result = tree.merge([one, two], checks=lambda candidate: seen.append(_read(candidate)) or [])
        merged = {**_FILES, "a.txt": b"ALPHA\n", "src/d.txt": b"DELTA\n", "src/new.txt": b"n\n"}
        run.expect("disjoint patches merge and the target holds both", _read(tree.target), merged)
        run.expect("the regression checks ran once, on the merged candidate, before the target changed", seen, [merged])
        run.expect("the result lists every file written, sorted", result.applied, ("a.txt", "src/d.txt", "src/new.txt"))

    with tempfile.TemporaryDirectory() as tmp:
        tree = _Tree(impl, Path(tmp))
        one = tree.worker("one", {"a.txt": b"ALPHA\n"}, ["a.txt"])
        run.expect("a failing check on the merged candidate stops the merge", _refusal(lambda: tree.merge([one], checks=lambda candidate: ["test_alpha"])), ("checks-failed", ("test_alpha",)))
        run.expect("the target is left as it was", _read(tree.target), _FILES)

    with _world(impl) as w:
        first = w.go("w1", resources=impl.claim_writes(w.store, ["a.txt"]))
        second = w.go("w2", resources=impl.claim_writes(w.store, ["a.txt"]))
        other = w.go("w3", resources=impl.claim_writes(w.store, ["b.txt"]))
        run.expect("two writers of one file are serialized and a writer of another file is not", (first.status, second.status, other.status), ("started", "queued", "started"))
        w.claude.finish(first.lease.handle)
        w.broker.pump()
        run.expect("the second writer starts only when the first has ended", w.state(second), "running")


def _naive_integrate(target, base, patches, *, scratch, checks, protected=()):  # type: ignore[no-untyped-def]
    """Writes every patch straight into the tree, last writer wins, with no check."""
    for patch in patches:
        for name, change in patch.changes.items():
            path = Path(target).joinpath(*name.split("/"))
            if change.content is None:
                path.unlink(missing_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(change.content)
    return Integration(tuple(sorted(n for p in patches for n in p.changes)), "")


def _unserialized(store, paths):  # type: ignore[no-untyped-def]
    from hivesos.workspace import write_scopes
    return write_scopes(paths)  # the scopes, but no limit of one


_WORKSPACE = types.SimpleNamespace(Store=Store, Broker=Broker, snapshot=snapshot, materialize=materialize, diff=diff, integrate=integrate, claim_writes=claim_writes)
RT06 = Fixture("RT-06", "a dirty tree, overlapping writes and two disjoint patches", _rt06, _WORKSPACE, {
    "patches are written straight into the tree": variant(_WORKSPACE, integrate=_naive_integrate),
    "the regression checks are skipped": variant(_WORKSPACE, integrate=lambda target, base, patches, *, scratch, checks, protected=(): integrate(target, base, patches, scratch=scratch, checks=lambda candidate: [], protected=protected)),
    "writers of one file are not serialized": variant(_WORKSPACE, claim_writes=_unserialized),
})


# ---- RT-07: a silent healthy run is inspected, not ended; a reported failure is reconciled ------


def _rt07(impl: Impl, run: Run) -> None:
    # Budgets from the spec table, in minutes: Sol and Astra 45 soft, 30 idle, 120 hard; Terra 60 soft, 45 idle, 180 hard.
    gate = ComputerUse(host_platform(), (VerifiedAdapter(host_platform(), "main", "ev-fake-adapter"),))  # Terra needs a verified adapter and its surface lock
    with _world(impl, computer_use=gate) as w:
        roles = (("sol", "backend-worker", ()), ("astra", "feasibility-analyst", ()), ("terra", "computer-use-worker", claim_surface(w.store, "main")))
        leases = {name: w.go(name, role=role, resources=resources).lease for name, role, resources in roles}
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

# ---- RT-18: crash recovery of two work packages and a migration that fails half way -------------


def _raised(call) -> str | None:  # type: ignore[no-untyped-def]
    try:
        call()
    except Exception as err:
        return type(err).__name__
    return None


def _rt18(impl: Impl, run: Run) -> None:
    with _world(impl) as w:
        a, b = w.go("a").lease, w.go("b", role="backend-worker").lease
        w.codex.procs[b.handle].alive = False  # the broker dies, and b's process dies with it
        successor = w.later()
        outcomes = {r.lease_id: r.outcome for r in successor.recover()}
        run.expect("the live package is adopted and the dead one is found gone", outcomes, {a.lease_id: "adopted", b.lease_id: "gone"})
        run.expect("the dead package's slot is released as failed, the live one is running", (w.final(b), w.store.get_lease(a.lease_id).state, w.store.held_count("r")), ("failed", "running", 1))
        run.expect("adopting issued a newer fencing token", w.store.get_lease(a.lease_id).fencing_token > a.fencing_token, True)
        run.expect("the old holder's token is refused", _raised(lambda: w.store.assert_current(a.lease_id, a.fencing_token)), "StaleFence")
        run.expect("the old broker cannot end what it no longer holds", (_raised(lambda: w.broker.cancel(a.lease_id)), w.claude.cancelled), ("StaleFence", []))
        again = successor.launch(LaunchRequest(root_id="r", work_package="a", attempt=2, invocation_id="inv-a-2", role="general-worker", task="again"))
        run.expect("a duplicate launch of the adopted package is rejected and starts nothing", (again.status, again.reasons, len(w.claude.started)), ("denied", ("duplicate-work-package",), 1))
        w.claude.finish(a.handle)
        [done] = successor.pump()
        run.expect("the adopted run ends normally under its new owner", (done.lease_id, done.final_state, w.store.held_count("r")), (a.lease_id, "completed", 0))

    with tempfile.TemporaryDirectory() as tmp:
        tree = _Tree(impl, Path(tmp), {".hives/config.json": b"existing hives state\n"})  # something that was already there
        patch = tree.worker("migration", {"a.txt": b"ALPHA\n", "deep/er/new.txt": b"n\n", "src/d.txt": b"DELTA\n"}, ["a.txt", "deep/er/new.txt", "src/d.txt"])
        (tree.target / "b.txt").write_bytes(b"user edit, not committed\n")
        before = _read(tree.target)
        real, calls = os.replace, []

        def flaky(src, dst):  # type: ignore[no-untyped-def]
            calls.append(dst)
            if len(calls) == 3:
                raise OSError("disk full")
            return real(src, dst)

        with mock.patch("hivesos.workspace.os.replace", flaky):
            refusal = _refusal(lambda: tree.merge([patch]))
        run.expect("a migration that fails on its third write is refused", (refusal, len(calls)), (("apply-failed", ()), 3))
        run.expect("every file is back as it was, including the existing state and the user's edit", _read(tree.target), before)
        run.expect("no new folder and no temporary file is left behind", (sorted(p.name for p in tree.target.iterdir()), (tree.target / "deep").exists()), (sorted([".hives", "a.txt", "b.txt", "src"]), False))


def _apply_without_undo(root, final):  # type: ignore[no-untyped-def]
    try:
        for name, data in sorted(final.items()):
            path = Path(root).joinpath(*name.split("/"))
            if data is None:
                path.unlink()
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            fresh = path.with_name(path.name + ".tmp")
            fresh.write_bytes(data)
            os.replace(fresh, path)
    except OSError as exc:
        raise WorkspaceError("apply-failed") from exc


def _integrate_without_undo(target, base, patches, *, scratch, checks, protected=()):  # type: ignore[no-untyped-def]
    with mock.patch("hivesos.workspace._apply", _apply_without_undo):
        return integrate(target, base, patches, scratch=scratch, checks=checks, protected=protected)


class _Unfenced(Store):
    def assert_current(self, lease_id, token):  # type: ignore[no-untyped-def]
        return None


_RECOVERY = types.SimpleNamespace(Store=Store, Broker=Broker, snapshot=snapshot, materialize=materialize, diff=diff, integrate=integrate)
RT18 = Fixture("RT-18", "a crash during two work packages and a migration that fails half way", _rt18, _RECOVERY, {
    "a crashed launch is never reconciled": variant(_RECOVERY, Broker=_NoRecover),
    "a stale fencing token is accepted": variant(_RECOVERY, Store=_Unfenced),
    "a duplicate launch is accepted": variant(_RECOVERY, Store=_NoDedupe),
    "a failed migration is not rolled back": variant(_RECOVERY, integrate=_integrate_without_undo),
})


# ---- RT-19: an unknown quota and an unavailable provider ----------------------------------------


def _rt19(impl: Impl, run: Run) -> None:
    with _world(impl, capacity=impl.CapacityPolicy(unknown_quota_cap=2, audit_headroom=0)) as w:
        first, second, third = (w.go(f"w{i}") for i in range(3))
        run.expect("with the quota unknown a provider is capped and the rest queue", (first.status, second.status, third.status, len(w.claude.started)), ("started", "started", "queued", 2))
        run.expect("another provider has its own cap", w.go("c0", role="backend-worker").status, "started")
        w.claude.finish(first.lease.handle)
        w.broker.pump()
        run.expect("a freed slot starts what queued", (len(w.claude.started), w.store.held_count("r")), (3, 3))
        report = w.broker.capacity_report()
        run.expect("the report states the quota as unknown, never a number", (report["claude-code"]["quota"], report["codex"]["quota"], report["claude-code"]["cap"]), ("unknown", "unknown", 2))

    with _world(impl, capacity=impl.CapacityPolicy(unknown_quota_cap=2, audit_headroom=0)) as w:
        w.broker.set_provider_status("codex", "unavailable", "cli-missing")
        out = w.go("a", role="sol-auditor")
        run.expect("a provider that is unavailable takes no launch", (out.status, out.reasons, len(w.codex.started)), ("blocked", ("provider-unavailable:codex",), 0))
        run.expect("the block is reported, not silently omitted", [e["reasons"] for e in w.payloads("broker-launch-blocked")], [["provider-unavailable:codex"]])
        work = w.go("w")
        run.expect("a work launch is blocked while an audit provider is unavailable", (work.status, work.reasons), ("blocked", ("audit-headroom:provider-unavailable:codex",)))
        run.expect("an audit role is not held back and nothing is routed to another provider", (w.go("o", role="opus-auditor").status, len(w.claude.started), len(w.codex.started)), ("started", 1, 0))

    with _world(impl, capacity=impl.CapacityPolicy(unknown_quota_cap=6, audit_headroom=Fraction(60))) as w:
        w.store.create_root("d", max_live=4, deadline=T0 + 100 * MIN)  # a general worker's hard budget is 30 minutes
        run.expect("100 left, 30 for the worker: 70 stay for audit", w.go("a", root="d").status, "started")
        w.clock.now = T0 + 10 * MIN
        run.expect("exactly the headroom is allowed", w.go("b", root="d").status, "started")
        w.clock.now = T0 + 11 * MIN
        late = w.go("c", root="d")
        run.expect("inadequate audit headroom blocks a further worker launch", (late.status, late.reasons), ("blocked", ("audit-headroom:no-time",)))
        run.expect("audit and verification still run", w.go("d", root="d", role="opus-auditor").status, "started")


class _NoPolicy(Broker):
    def __init__(self, *args, capacity=None, **kwargs):  # type: ignore[no-untyped-def]
        super().__init__(*args, capacity=None, **kwargs)


class _NoHeadroom(Broker):
    def _headroom_blockers(self, request):  # type: ignore[no-untyped-def]
        return []


class _StillLaunches(Broker):
    def _blockers(self, request, provider):  # type: ignore[no-untyped-def]
        return [r for r in super()._blockers(request, provider) if not r.startswith("provider-unavailable")]


class _InventedQuota(Broker):
    def capacity_report(self):  # type: ignore[no-untyped-def]
        return {name: {**row, "quota": 100} for name, row in super().capacity_report().items()}


_CAPACITY = types.SimpleNamespace(Store=Store, Broker=Broker, CapacityPolicy=CapacityPolicy)
RT19 = Fixture("RT-19", "an unknown quota, an unavailable provider and too little audit headroom", _rt19, _CAPACITY, {
    "the unknown-quota cap is not applied": variant(_CAPACITY, Broker=_NoPolicy),
    "audit headroom is not kept": variant(_CAPACITY, Broker=_NoHeadroom),
    "an unavailable provider still takes launches": variant(_CAPACITY, Broker=_StillLaunches),
    "a quota is made up": variant(_CAPACITY, Broker=_InventedQuota),
})

FIXTURES = (RT04, RT05, RT06, RT07, RT08, RT18, RT19)
