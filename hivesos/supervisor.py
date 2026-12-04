# SPDX-License-Identifier: AGPL-3.0-or-later
"""The supervisor: health inspection and the hard budget of every running lease. HIVESOS.md section 6, runtime eval RT-07.

Call `tick()` on a fixed interval (the spec suggests 30 to 60 seconds). Each tick lets the broker poll and end what finished, then looks at every
lease the broker started in this session:

- Budgets are computed once, at the actual start (the time the handle was recorded), from the role and the root time left, and recorded in
  the store. The root deadline is persisted in UTC, so queue time is already counted against it.
- Soft and idle thresholds only inspect: the lease is put in `health-checking`, a `broker-health` event is written, the lease goes back to
  `running`. A silent process is never ended for silence. While a provider-requested pause is on (`rate-limited`) no idle look is taken, and
  the idle clock starts again when the pause ends. The overall wall clock still applies.
- The hard boundary is a decision point. It writes a `broker-checkpoint` event, then extends the budget in bounded increments if the caller
  authorized that, and otherwise asks the broker to end the lease as `timed-out` (distinct from `failed`). An end that is not confirmed keeps the
  slot and is retried on each tick. An extension never passes the root deadline, and the cumulative grant never passes the authorization.
- Everything the supervisor needs after a restart is in the store's events, so a new supervisor repeats nothing and forgets no extension.

Known limits, each with its upgrade path:
- shortcut: each tick reads the lease's whole event list. Upgrade: cache by the last event number.
- shortcut: the checkpoint is a recorded decision point only. The adapter interface has no checkpoint call, so real checkpointing and resume come
  with the provider adapters (S5 resume, S9).
- shortcut: a lease waiting on a dependency is held to its own budget like any other. Upgrade: pause the clock while it waits, if the owner decides so.
- shortcut: separate bounded timeouts for long-running tools are not enforced. The status only says whether a tool is running.
- A root with no deadline has no root limit, so only the role's own hard budget applies.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from fractions import Fraction
from typing import Any, Callable

from hivesos.broker import Broker
from hivesos.budget import Budget, LaunchBlocked, effective_budget
from hivesos.store import TRANSITIONS, Lease, StaleFence, Store

NO_DEADLINE = Fraction(10**6)  # minutes: far beyond any role budget, so a root without a deadline does not cut a budget
MICROSECOND = timedelta(microseconds=1)


def _minutes(delta: timedelta) -> Fraction:
    return Fraction(delta // MICROSECOND, 60_000_000)


def _delta(minutes: Fraction) -> timedelta:
    return timedelta(microseconds=int(minutes * 60_000_000))


def _aware(value: datetime | None) -> datetime | None:
    """A time from an adapter, or None when it is missing or has no time zone (and so cannot be compared with the clock)."""
    return value if isinstance(value, datetime) and value.tzinfo is not None else None


@dataclass(frozen=True)
class Authorization:
    """Time, in minutes, the owner allows past a lease's hard budget: in total over the lease, and per extension. The default allows none."""
    extension_total: Fraction = Fraction(0)
    extension_increment: Fraction = Fraction(0)

    def __post_init__(self) -> None:
        for name in ("extension_total", "extension_increment"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, (int, Fraction)) or value < 0:
                raise ValueError(f"{name} must be a non-negative whole number or Fraction of minutes")
            object.__setattr__(self, name, Fraction(value))


@dataclass
class _Plan:
    started: datetime
    budget: Budget
    extended: Fraction = Fraction(0)
    soft_done: bool = False
    last_look: datetime | None = None
    paused_until_over: datetime | None = None  # when the last rate-limit pause ended
    checkpoints: tuple[str, ...] = ()

    @property
    def hard(self) -> Fraction:
        return self.budget.hard + self.extended


class Supervisor:
    def __init__(self, broker: Broker, store: Store, clock: Callable[[], datetime], *, authorization: Authorization = Authorization()) -> None:
        self._broker, self._store, self._clock, self._auth = broker, store, clock, authorization

    def tick(self) -> list[Lease]:
        """One round. Returns every lease released in it, whether it finished, failed or timed out."""
        released = self._broker.pump()
        now = self._clock()
        for lease in self._store.live_leases():
            if lease.state == "reconciling" or not self._broker.owns(lease.lease_id):  # an unknown process is the broker's to reconcile; not ours to judge
                continue
            try:
                released += self._watch(lease, now)
            except StaleFence:  # someone else holds a newer fence now: not ours to touch
                continue
        return released

    # ---- one lease ------------------------------------------------------------------------------

    def _watch(self, lease: Lease, now: datetime) -> list[Lease]:
        events = self._store.lease_events(lease.lease_id)
        started = next((datetime.fromisoformat(e["ts"]) for e in events if e["kind"] == "handle-recorded"), None)
        if started is None:  # a launch reconciled after a crash has no recorded handle: count from when the lease was granted
            started = next((datetime.fromisoformat(e["ts"]) for e in events if e["kind"] == "granted"), None)
        if started is None:  # unreachable while owns() implies a recorded handle; a store and broker mismatch is a no-op, not a crash
            return []
        plan = self._plan(lease, events, started)
        if plan is None:
            return self._end(lease, "blocked")
        elapsed = _minutes(now - started)
        if elapsed >= plan.hard:
            return self._hard(lease, plan, now)
        if lease.state == "checkpointing":  # an extension was granted and the move back did not happen
            lease = self._broker.transition(lease.lease_id, "running")
        status = self._broker.last_status(lease.lease_id)
        until = _aware(status.rate_limited_until) if status else None
        if until is not None and until > now and lease.state == "running":
            self._store.note(lease.root_id, lease.lease_id, "broker-rate-limited", until=until.isoformat())
            lease = self._broker.transition(lease.lease_id, "rate-limited")
        elif lease.state == "rate-limited" and (until is None or until <= now):
            self._store.note(lease.root_id, lease.lease_id, "broker-rate-limit-over")
            lease = self._broker.transition(lease.lease_id, "running")
            plan.paused_until_over = now
        last_event = _aware(status.last_event) if status else None
        reasons = []
        if not plan.soft_done and elapsed >= plan.budget.soft:
            reasons.append("soft")
        if lease.state != "rate-limited":
            reference = max(t for t in (plan.started, last_event, plan.last_look, plan.paused_until_over) if t is not None)
            if now - reference >= _delta(plan.budget.idle):
                reasons.append("idle")
        if reasons:
            self._inspect(lease, reasons, elapsed, status.tool_running if status else False, last_event)
        return []

    def _plan(self, lease: Lease, events: list[dict[str, Any]], started: datetime) -> _Plan | None:
        """The lease's budget and what was already done about it, rebuilt from its events. None when no authorized time remained at the start."""
        budget: Budget | None = None
        plan_args: dict[str, Any] = {}
        checkpoints: list[str] = []
        blocked = False
        for e in events:
            p = e["payload"]
            if e["kind"] == "broker-budget":
                budget = Budget(Fraction(p["soft"]), Fraction(p["idle"]), Fraction(p["hard"]))
            elif e["kind"] == "broker-budget-blocked":
                blocked = True
            elif e["kind"] == "broker-health":
                plan_args["soft_done"] = plan_args.get("soft_done", False) or "soft" in p["reasons"]
                plan_args["last_look"] = datetime.fromisoformat(e["ts"])
            elif e["kind"] == "broker-hard-extended":
                plan_args["extended"] = Fraction(p["total"])
            elif e["kind"] == "broker-checkpoint":
                checkpoints.append(p["boundary"])
            elif e["kind"] == "broker-rate-limit-over":
                plan_args["paused_until_over"] = datetime.fromisoformat(e["ts"])
        if budget is None:
            deadline = self._store.root_deadline(lease.root_id)
            try:
                budget = effective_budget(lease.role, NO_DEADLINE if deadline is None else _minutes(deadline - started))
            except LaunchBlocked:
                if not blocked:
                    self._store.note(lease.root_id, lease.lease_id, "broker-budget-blocked", role=lease.role)
                return None
            self._store.note(lease.root_id, lease.lease_id, "broker-budget", soft=str(budget.soft), idle=str(budget.idle), hard=str(budget.hard))
        return _Plan(started, budget, checkpoints=tuple(checkpoints), **plan_args)

    def _inspect(self, lease: Lease, reasons: list[str], elapsed: Fraction, tool_running: bool, last_event: datetime | None) -> None:
        flip = lease.state == "running"
        if flip:
            self._broker.transition(lease.lease_id, "health-checking")
        self._store.note(lease.root_id, lease.lease_id, "broker-health", reasons=reasons, elapsed=str(elapsed), tool_running=bool(tool_running),
                         last_event=last_event.isoformat() if last_event else None)
        if flip:
            self._broker.transition(lease.lease_id, "running")

    def _hard(self, lease: Lease, plan: _Plan, now: datetime) -> list[Lease]:
        boundary = str(plan.hard)
        if boundary not in plan.checkpoints:
            self._store.note(lease.root_id, lease.lease_id, "broker-checkpoint", boundary=boundary)
            if "checkpointing" in TRANSITIONS.get(lease.state, ()):
                lease = self._broker.transition(lease.lease_id, "checkpointing")
        grant = self._grant(lease, plan, now)
        if grant > 0:
            self._store.note(lease.root_id, lease.lease_id, "broker-hard-extended", minutes=str(grant), total=str(plan.extended + grant))
            if lease.state == "checkpointing":
                self._broker.transition(lease.lease_id, "running")
            return []
        return self._end(lease, "timed-out")

    def _grant(self, lease: Lease, plan: _Plan, now: datetime) -> Fraction:
        """The next extension: the increment, or what is left of the authorization, or the root time left, whichever is least. Zero or less means none."""
        limits = [self._auth.extension_increment, self._auth.extension_total - plan.extended]
        deadline = self._store.root_deadline(lease.root_id)
        if deadline is not None:
            limits.append(_minutes(deadline - now))
        return min(limits)

    def _end(self, lease: Lease, final_state: str) -> list[Lease]:
        term = self._broker.cancel(lease.lease_id, final_state)
        return [self._store.get_lease(lease.lease_id)] if term.confirmed else []
