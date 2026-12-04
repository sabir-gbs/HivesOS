# SPDX-License-Identifier: AGPL-3.0-or-later
"""The broker: the one path that launches agents. HIVESOS.md sections 4, 4.2 and 5.

A request goes through four gates, in this order:
1. Preflight. A request is blocked, before anything is stored or started, when the environment holds an API credential
   or routing variable, when the provider's auth reading has a blocker or cannot be read, when the task carries a secret,
   when it asks to bypass approvals, when it declares an external side effect, or when its provider has no adapter.
   A block names what was found and never a value (section 4.2). The auth reading comes from the `auth` callable the
   caller supplies and is asked for at every launch, so a cache belongs in the caller: `hivesos.auth.session_reader` keeps a clean
   reading for 60 seconds and reads again after a block or an auth failure.
2. The store. It grants, queues or denies the request atomically under the caps, the depth limit and the idempotency key.
3. The adapter. A process is started only for a granted lease, and its handle is recorded in the store at once.
4. Release. A slot is freed only after the adapter confirms that the whole process tree ended (section 5).

The adapter interface is `start`, `poll`, `cancel` and `locate`. `start` returns a handle, raises LaunchRefused when it is
certain nothing was started, and any other exception means a process may exist, so the lease is held for reconciliation and
the start is never repeated. Silence is not failure: poll never ends a process that reports it is running.

Quota and availability (section 5, RT-19): every provider starts as `unknown`, and a quota is never made up. With a `CapacityPolicy`, at most
`unknown_quota_cap` leases run on a provider while its status is unknown and the rest queue; `set_provider_status` records `available` (the cap
lifts), `unknown` (it returns) or `unavailable` (no launch to it at all, never routed to another provider). A work launch is also blocked when the
provider of a mandatory audit role is unavailable or when the root would not keep `audit_headroom` minutes after the launch's own hard budget.
Audit and verification roles are never held back by headroom. Statuses are in memory, so a restart starts every provider as unknown again.

A failed run is recorded by kind when the adapter says which: `rate-limit` ends the lease `failed` and advises a bounded wait, `auth`
and `quota` end it `blocked` and stop retries (section 4.2 item 3: waited out or reported, never an API). `retry()` is the only way to
relaunch a work package: it refuses while the prior execution holds its slot, active or unknown, honours the advised wait and the stop,
takes a slot and passes preflight like any launch, and resumes the exact recorded session when the adapter can (section 6), otherwise
starts a new invocation. The backoff numbers are the owner's: with no policy, a rate-limited work package is not retried.

Crash recovery (section 5) is `recover()`, called once after the broker is built and before it launches anything. For every
held lease this broker did not start, it fences the old holder, then asks the adapter `locate(lease, handle)`. The adapter
answers `alive` (the tree is ours and runs: the broker adopts it and ends it like any other), `gone` (the whole tree is
confirmed ended: the lease is released as `failed`, never retried here) or `unverified` (ownership or state cannot be shown:
the lease stays `reconciling`, keeps its slot, and waits for an operator). The broker never kills what it cannot show it owns,
and never frees a slot on a guess. Any answer that is not one of those three, a handle that differs from the recorded one, an
adapter that raises, and a provider with no adapter all count as `unverified`.

Known limits (shortcuts), each with its upgrade path:
- One broker, one thread. Concurrent callers need a front end that serialises calls into the broker (S5).
- A queued request's task lives only in broker memory, so a request that was queued before a restart is released as
  `blocked` when its turn comes. Upgrade: store the task by reference in a private file (S5, crash recovery).
- A lease from an older session is left alone until `recover()` is called: constructing a broker touches no process.
  The real adapters (H1) must implement `locate` from broker-owned process group or session metadata. A Windows job object
  is found by name only while the job exists, so a job that ended with its last process reads as `gone` (documented limit).
- Handing back a waiting parent ends it with no checkpoint. Upgrade: checkpoint first, then end it (S5).
- External side effects are always blocked, because the specification defines no record of an owner approval yet.
- The adapter interface omits discover, probe, collect, resume and usage. The first two belong to discovery (S4, next),
  the rest to the evidence and resume work (S5 and S6).
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from fractions import Fraction
from functools import cache
from typing import Callable, Literal, Mapping, Protocol

from hivesos import argv, redact
from hivesos.auth import CLAUDE_SUBSCRIPTION, CODEX_SUBSCRIPTION, AuthReading, is_reason
from hivesos.backoff import BackoffExhausted, BackoffPolicy, NoTimeToWait, retry_delay
from hivesos.budget import LaunchBlocked, effective_budget
from hivesos.capacity import CapacityPolicy, is_work_role
from hivesos.computeruse import ComputerUse, claim_surface, host_platform
from hivesos.proctree import Termination
from hivesos.registry import load_roles
from hivesos.store import HARD_CEILING, ID_RE, PROVIDER_SCOPE, InvalidTransition, Lease, StaleFence, Store, UnknownLease

ACTION = re.compile(r"^[a-z][a-z-]{0,31}$")
CANCEL_STATES = ("cancelled", "timed-out", "blocked")  # the final states of a lease the broker ends on purpose
FAILURE_KINDS = ("rate-limit", "auth", "quota")  # what an adapter may say went wrong; anything else is a plain failure
MICROSECOND = timedelta(microseconds=1)
PROVIDER_STATUSES = ("available", "unknown", "unavailable")


def _minutes(delta: timedelta) -> Fraction:
    return Fraction(delta // MICROSECOND, 60_000_000)


class LaunchRefused(Exception):
    """The adapter is certain that nothing was started."""


class NotOwned(KeyError):
    """This broker did not start that lease in this session, so it may not act on it."""


@dataclass(frozen=True)
class LaunchRequest:
    root_id: str
    work_package: str
    attempt: int
    invocation_id: str
    role: str
    task: str
    parent_lease_id: int | None = None
    purpose: str = "work"
    resources: tuple[str, ...] = ()
    permission_mode: str | None = None
    sandbox: str | None = None
    side_effects: tuple[str, ...] = ()


@dataclass(frozen=True)
class Presence:
    """What an adapter can show about the process tree of a lease it started, after the broker that started it is gone."""
    state: Literal["alive", "gone", "unverified"]  # gone means the whole tree is confirmed ended, never merely not seen
    handle: str | None = None  # the handle of the live tree, needed when the lease recorded none
    detail: str = ""


@dataclass(frozen=True)
class Recovery:
    lease_id: int
    outcome: Literal["adopted", "gone", "operator-required"]


@dataclass(frozen=True)
class RunStatus:
    state: Literal["running", "exited", "failed"]  # failed: the provider reported a terminal error, the process may still run
    exit_code: int | None = None
    detail: str = ""
    last_event: datetime | None = None  # when the provider last showed activity, if it says
    tool_running: bool = False
    rate_limited_until: datetime | None = None  # the provider asked for a pause until then, if it says
    failure: str | None = None  # when the run ended in error and the provider says why: one of FAILURE_KINDS
    session: str | None = None  # the provider's session or thread id, if it exposes one


class Adapter(Protocol):
    def start(self, lease: Lease, request: LaunchRequest) -> str: ...
    def poll(self, handle: str) -> RunStatus: ...
    def cancel(self, handle: str) -> Termination: ...
    def locate(self, lease: Lease, handle: str | None) -> Presence: ...
    # Optional: resume(lease, request, session) -> handle. It must check that the session belongs to this work package and that its
    # execution has ended, then continue that exact session. An adapter without it is treated as unable to resume.


@dataclass(frozen=True)
class Launch:
    status: Literal["started", "queued", "denied", "blocked", "start-refused", "start-unknown", "ended"]
    lease: Lease | None = None
    reasons: tuple[str, ...] = ()
    request_id: int = 0
    existing: bool = False
    retry_after: datetime | None = None  # set when a retry was refused because the advised wait has not passed


@dataclass
class _Run:
    token: int
    adapter: Adapter
    handle: str
    status: RunStatus | None = None  # what the latest successful poll returned
    unconfirmed: bool = False  # the end was reported as unconfirmed; say so once
    poll_failed: bool = False  # the last poll raised; say so once
    session: str | None = None  # the last session id recorded for this lease


@cache
def _providers() -> dict[str, str]:
    return {r.id: PROVIDER_SCOPE[r.provider] for r in load_roles()}


class Broker:
    """env is the live mapping the broker checks at every launch, normally os.environ. It is never copied or logged."""

    def __init__(self, store: Store, adapters: Mapping[str, Adapter], *, env: Mapping[str, str], auth: Callable[[str], AuthReading],
                 backoff: BackoffPolicy | None = None, capacity: CapacityPolicy | None = None, computer_use: ComputerUse | None = None) -> None:
        self._store, self._adapters, self._env, self._auth, self._backoff, self._capacity = store, dict(adapters), env, auth, backoff, capacity
        self._computer_use = computer_use if computer_use is not None else ComputerUse(host_platform(), ())  # nothing verified: Terra stays blocked
        self._provider_status: dict[str, str] = {provider: "unknown" for provider in self._adapters}  # a quota is unknown until something says otherwise
        self._pending: dict[int, LaunchRequest] = {}  # request id -> request, held until its process starts
        self._resumes: dict[int, str] = {}  # request id -> the session to resume instead of starting a new one
        self._runs: dict[int, _Run] = {}  # lease id -> what this broker needs to act on the lease
        self._refusals: dict[int, str] = {}
        self.epoch = store.begin_session()
        store.quarantine_unhandled()
        if capacity is not None:
            for provider in self._adapters:
                store.set_limit(f"quota:{provider}", capacity.unknown_quota_cap)
        for verified in self._computer_use.adapters:  # one live user per verified surface, whoever builds the request (section 4)
            claim_surface(store, verified.surface)

    # ---- launching ------------------------------------------------------------------------------

    def launch(self, request: LaunchRequest) -> Launch:
        return self._launch(request, None)

    def _launch(self, request: LaunchRequest, resume: str | None) -> Launch:
        provider = _providers().get(request.role)
        if provider is None:
            raise ValueError(f"unknown role: {request.role!r}")
        for value, what in ((request.root_id, "root id"), (request.work_package, "work package"), (request.invocation_id, "invocation id")):
            if not isinstance(value, str) or not ID_RE.fullmatch(value):
                raise ValueError(f"invalid {what}: {value!r}")
        reasons = self._blockers(request, provider)
        if reasons:
            self._store.note(request.root_id, None, "broker-launch-blocked", work_package=request.work_package, attempt=request.attempt,
                             role=request.role, reasons=reasons)
            return Launch("blocked", reasons=tuple(reasons))
        out = self._store.acquire(
            request.root_id, work_package=request.work_package, attempt=request.attempt, invocation_id=request.invocation_id,
            role=request.role, parent_lease_id=request.parent_lease_id, purpose=request.purpose,
            resources=(*request.resources, f"quota:{provider}") if self._capacity is not None else request.resources)
        if out.status == "denied":
            return Launch("denied", reasons=(out.reason or "",), request_id=out.request_id, existing=out.existing)
        if not out.existing:
            self._pending[out.request_id] = request
            if resume is not None:
                self._resumes[out.request_id] = resume
        self._start_reserved(checked_request_id=out.request_id if out.status == "granted" and not out.existing else None)
        lease = self._store.lease_for_request(out.request_id)
        if lease is None:
            return Launch("queued", request_id=out.request_id, existing=out.existing)
        reason = self._refusals.pop(lease.lease_id, None)
        return Launch(self._status(lease), lease, (reason,) if reason else (), out.request_id, out.existing)

    def _blockers(self, request: LaunchRequest, provider: str) -> list[str]:
        found = [f"billing-env:{name}" for name in argv.billing_hazards(self._env)]
        found += [f"identity-env:{name}" for name in argv.identity_overrides(self._env)]  # a model or effort override: stripped from the child, but named (RT-27)
        found += self._auth_blockers(provider)
        found += [f"secret-in-task:{d}" for d in redact.find_secrets(request.task, self._env)]
        if request.permission_mode is not None and (not isinstance(request.permission_mode, str)
                                                    or request.permission_mode not in argv.CLAUDE_PERMISSION_MODES):
            found.append("unapproved-access:permission-mode")
        if request.sandbox is not None and (not isinstance(request.sandbox, str) or request.sandbox not in argv.CODEX_SANDBOXES):
            found.append("unapproved-access:sandbox")
        for action in request.side_effects:
            found.append(f"external-side-effect:{action if isinstance(action, str) and ACTION.fullmatch(action) else 'invalid'}")
        if provider not in self._adapters:
            found.append(f"no-adapter:{provider}")
        if self._provider_status.get(provider) == "unavailable":
            found.append(f"provider-unavailable:{provider}")
        found += self._computer_use.blockers(request.role, request.resources)
        return found + self._headroom_blockers(request)

    def _headroom_blockers(self, request: LaunchRequest) -> list[str]:
        """Why a work launch would leave too little for the audits and verification that must follow it (section 5). Audit and verification roles have none."""
        policy = self._capacity
        if policy is None or not is_work_role(request.role):
            return []
        found: list[str] = []
        for role in policy.audit_roles:
            reason = f"audit-headroom:provider-unavailable:{_providers()[role]}"
            if self._provider_status.get(_providers()[role]) == "unavailable" and reason not in found:
                found.append(reason)
        try:
            deadline = self._store.root_deadline(request.root_id)
        except KeyError:  # an unknown root is the store's to report
            deadline = None
        if deadline is not None:
            left = _minutes(deadline - self._store.now())  # effective_budget clamps a negative time to none
            try:
                kept = left - effective_budget(request.role, left).hard
            except LaunchBlocked:
                kept = Fraction(-1)
            if kept < policy.audit_headroom:
                found.append("audit-headroom:no-time")
        return found

    # ---- provider status ------------------------------------------------------------------------

    def set_provider_status(self, provider: str, status: str, reason: str) -> None:
        """Record that a provider is `available`, `unknown` or `unavailable`, and why (a plain word such as `cli-missing`). With a policy, `available`
        lifts the unknown-quota cap and `unknown` restores it, and anything that queued behind the cap starts."""
        if not isinstance(provider, str) or provider not in self._provider_status or status not in PROVIDER_STATUSES or not isinstance(reason, str) or not ID_RE.fullmatch(reason):
            raise ValueError("a known provider, a status of available, unknown or unavailable, and a plain-word reason are required")
        self._provider_status[provider] = status
        if self._capacity is not None:  # a provider that is not known to be available keeps the conservative cap
            self._store.set_limit(f"quota:{provider}", HARD_CEILING if status == "available" else self._capacity.unknown_quota_cap)
        self._store.note(None, None, "broker-provider-status", provider=provider, status=status, reason=reason)
        self._start_reserved()

    def capacity_report(self) -> dict[str, dict[str, object]]:
        """Per provider: its status, its quota (always `unknown` until an adapter exposes a usage signal), the cap in force and the leases it holds."""
        live = Counter(lease.provider for lease in self._store.live_leases())
        return {provider: {"status": status, "quota": "unknown",
                           "cap": self._capacity.unknown_quota_cap if self._capacity is not None and status == "unknown" else None,
                           "live": live.get(provider, 0)} for provider, status in self._provider_status.items()}

    def _auth_blockers(self, provider: str) -> list[str]:
        """The reasons the provider's login is not the owner's subscription. Whatever cannot be read, or is not a reason `hivesos.auth` can produce, reads as unreadable."""
        unreadable = f"auth-mode:{provider}:unreadable"
        try:
            reading = self._auth(provider)
        except Exception:  # a reader that fails is an unknown mode, and unknown means blocked
            return [unreadable]
        if not isinstance(reading, AuthReading) or reading.provider != provider or not isinstance(reading.blockers, tuple):
            return [unreadable]
        reasons = [r if is_reason(provider, r) else unreadable for r in reading.blockers]
        expected = {"claude-code": CLAUDE_SUBSCRIPTION, "codex": CODEX_SUBSCRIPTION}.get(provider)
        if reading.mode != expected and not any(r.startswith(f"auth-mode:{provider}:") for r in reasons):
            reasons.insert(0, unreadable)  # a mode that is not the subscription is never admitted on an empty list (audit finding M-10)
        return reasons

    @staticmethod
    def _status(lease: Lease) -> Literal["started", "start-refused", "start-unknown", "ended"]:
        if not lease.holds_slot:
            return "start-refused" if lease.handle is None else "ended"
        return "start-unknown" if lease.state in ("reserved", "starting", "reconciling") else "started"

    def _start_reserved(self, *, checked_request_id: int | None = None) -> None:
        """Start a process for every lease that was granted and has none. Each lease is tried once per call, so a start that
        fails to move its lease out of `reserved` cannot spin the broker. Every reservation is checked again just before its start
        (audit finding M-09), except the one request `launch` checked a moment ago, and that exemption is used at most once."""
        tried: set[int] = set()
        again = True
        while again:
            again = False
            for lease in self._store.live_leases():
                if lease.state == "reserved" and lease.epoch == self.epoch and lease.lease_id not in tried:
                    tried.add(lease.lease_id)
                    fresh, checked_request_id = lease.request_id == checked_request_id, None
                    if fresh or not self._blocked_at_dispatch(lease):
                        self._start(lease)
                    again = True
                    break

    def _blocked_at_dispatch(self, lease: Lease) -> bool:
        """Preflight again for a reservation about to start. A hazard found now ends the reservation as blocked, and nothing starts."""
        request = self._pending.get(lease.request_id)
        if request is None:
            return False  # _start reports the lost request
        reasons = self._blockers(request, lease.provider)
        if not reasons:
            return False
        self._pending.pop(lease.request_id, None)
        self._resumes.pop(lease.request_id, None)
        self._store.note(lease.root_id, lease.lease_id, "broker-launch-blocked", work_package=lease.work_package, attempt=request.attempt,
                         role=lease.role, reasons=reasons)
        self._store.release(lease.lease_id, lease.fencing_token, "blocked", termination_confirmed=True)  # nothing was started
        return True

    def _start(self, lease: Lease) -> None:
        request = self._pending.pop(lease.request_id, None)
        session = self._resumes.pop(lease.request_id, None)
        if request is None:
            self._store.note(lease.root_id, lease.lease_id, "broker-request-lost", work_package=lease.work_package)
            self._store.release(lease.lease_id, lease.fencing_token, "blocked", termination_confirmed=True)  # nothing was started
            return
        adapter, token = self._adapters[lease.provider], lease.fencing_token
        self._store.transition(lease.lease_id, token, "starting")
        try:
            handle = adapter.resume(lease, request, session) if session is not None else adapter.start(lease, request)  # type: ignore[attr-defined]
            if not isinstance(handle, str) or not handle:
                raise ValueError("the adapter returned no handle")
        except LaunchRefused as exc:
            reason = self._refusals[lease.lease_id] = redact.redact(str(exc), self._env)
            self._store.note(lease.root_id, lease.lease_id, "broker-start-refused", reason=reason)
            self._store.release(lease.lease_id, token, "failed", termination_confirmed=True)
        except Exception as exc:  # a process may exist: keep the slot and never start again
            self._store.transition(lease.lease_id, token, "reconciling")
            self._store.note(lease.root_id, lease.lease_id, "broker-start-unknown", error=redact.redact(str(exc), self._env))
        else:
            self._store.record_handle(lease.lease_id, token, handle)
            self._runs[lease.lease_id] = _Run(token, adapter, handle)

    # ---- crash recovery -------------------------------------------------------------------------

    def recover(self) -> list[Recovery]:
        """Reconcile every held lease this broker did not start: adopt what runs, release what is gone, hold what cannot be verified.
        Call it after the broker is built and before it launches. It may be called again: adopted leases are this broker's by then,
        and a lease that is still unverified is asked about again."""
        out: list[Recovery] = []
        for lease in self._store.live_leases():
            if lease.lease_id in self._runs or (lease.state == "reserved" and lease.epoch == self.epoch):  # started here, or waiting to start
                continue
            try:
                out.append(self._recover_one(lease))
            except (StaleFence, InvalidTransition):  # another holder got there first, or the lease ended meanwhile: not ours to settle
                continue
        self._start_reserved()
        return out

    def _recover_one(self, lease: Lease) -> Recovery:
        token = self._store.takeover(lease.lease_id, lease.fencing_token).fencing_token  # fences the old holder before anything else
        if lease.state in ("reserved", "starting"):  # no handle was recorded: the launch was under way, so it is reconciled like any other
            self._store.transition(lease.lease_id, token, "reconciling")
        reconciling = lease.state in ("reserved", "starting", "reconciling")
        adapter = self._adapters.get(lease.provider)
        presence = self._locate(adapter, lease)
        detail = redact.redact(presence.detail, self._env)
        if presence.state == "alive":
            if reconciling:
                self._store.resolve_reconciling(lease.lease_id, token, "alive", handle=presence.handle)
            elif lease.state in ("health-checking", "checkpointing"):
                self._store.transition(lease.lease_id, token, "running")
            self._runs[lease.lease_id] = _Run(token, adapter, str(presence.handle))
            self._store.note(lease.root_id, lease.lease_id, "broker-recovered", outcome="adopted")
            return Recovery(lease.lease_id, "adopted")
        if presence.state == "gone":
            if reconciling:
                self._store.resolve_reconciling(lease.lease_id, token, "terminated")
            else:
                self._store.release(lease.lease_id, token, "failed", termination_confirmed=True)
            self._store.note(lease.root_id, lease.lease_id, "broker-recovered", outcome="gone", detail=detail)
            return Recovery(lease.lease_id, "gone")
        if not reconciling:
            self._store.transition(lease.lease_id, token, "reconciling")
        self._store.resolve_reconciling(lease.lease_id, token, "unknown")
        self._store.note(lease.root_id, lease.lease_id, "broker-recovered", outcome="operator-required", detail=detail)
        return Recovery(lease.lease_id, "operator-required")

    def _locate(self, adapter: Adapter | None, lease: Lease) -> Presence:
        """The adapter's answer, or `unverified` for anything that is not proof: no adapter, an error, a malformed answer, a handle that differs."""
        if adapter is None:
            return Presence("unverified", detail="no adapter for this provider")
        try:
            found = adapter.locate(lease, lease.handle)
        except Exception as exc:
            return Presence("unverified", detail=f"locate raised: {exc}")
        if not isinstance(found, Presence) or not isinstance(found.detail, str):
            return Presence("unverified", detail="the adapter's answer was not understood")
        if found.state == "alive":
            if lease.handle is not None and found.handle not in (None, lease.handle):
                return Presence("unverified", detail="the live process is not the recorded handle")
            handle = lease.handle or found.handle
            if not isinstance(handle, str) or not handle:
                return Presence("unverified", detail="a live process was found with no handle")
            return Presence("alive", handle)
        return found  # gone, or anything that is not alive: _recover_one treats a state other than alive and gone as unverified

    # ---- running leases -------------------------------------------------------------------------

    def pump(self) -> list[Lease]:
        """Poll every lease this broker started, end the ones that finished, resolve stalls. Returns the leases released."""
        done: list[Lease] = []
        self._start_reserved()
        for lease in self._store.live_leases():
            run = self._runs.get(lease.lease_id)
            if run is None or not self._holds(lease, run):
                continue
            try:
                status = run.adapter.poll(run.handle)
            except Exception as exc:  # a failing poll proves nothing about the process
                if not run.poll_failed:
                    run.poll_failed = True
                    self._store.note(lease.root_id, lease.lease_id, "broker-poll-error", error=redact.redact(str(exc), self._env))
                continue
            run.poll_failed = False
            run.status = status
            self._note_session(lease, run, status)
            if status.state in ("exited", "failed"):  # any other status, including one this broker does not know, is not an end
                final = "completed" if status.state == "exited" and status.exit_code == 0 else "failed"
                kind = status.failure if final != "completed" and status.failure in FAILURE_KINDS else None
                _, released = self._end(lease, run, "blocked" if kind in ("auth", "quota") else final)  # not retried: the owner must act first
                if kind == "auth" and callable(getattr(self._auth, "forget", None)):
                    self._auth.forget(lease.provider)  # type: ignore[attr-defined]  # the next launch reads the login again
                if released:
                    if kind is not None:
                        self._note_failure(lease, kind, status)
                    done.append(released)
        return done + self._hand_back_stalled()

    def _note_session(self, lease: Lease, run: _Run, status: RunStatus) -> None:
        """Record the provider's session id when it first appears and when it changes, so a later retry can resume that exact session."""
        session = status.session
        if isinstance(session, str) and ID_RE.fullmatch(session) and session != run.session:
            run.session = session
            self._store.note(lease.root_id, lease.lease_id, "broker-session", session=session)

    def _note_failure(self, lease: Lease, kind: str, status: RunStatus) -> None:
        """Record why a run failed and what a retry may do: the advised time to wait, or the reason retries stop."""
        retry_after: datetime | None = None
        stop: str | None = kind if kind in ("auth", "quota") else None
        if stop is None and self._backoff is None:
            stop = "no-policy"
        elif stop is None:
            now = self._store.now()
            waits = sum(1 for e in self._store.events(lease.root_id) if e["kind"] == "broker-failure"
                        and e["payload"].get("failure") == "rate-limit" and e["payload"].get("work_package") == lease.work_package)
            until = status.rate_limited_until
            asked = _minutes(until - now) if isinstance(until, datetime) and until.tzinfo is not None and until > now else None
            deadline = self._store.root_deadline(lease.root_id)
            left = None if deadline is None else max(Fraction(0), _minutes(deadline - now))
            try:
                delay = retry_delay(self._backoff, waits, provider_wait=asked, remaining_root=left)
            except BackoffExhausted:
                stop = "exhausted"
            except NoTimeToWait:
                stop = "no-time"
            else:
                retry_after = now + timedelta(microseconds=int(delay * 60_000_000))
        self._store.note(lease.root_id, lease.lease_id, "broker-failure", failure=kind, work_package=lease.work_package,
                         retry_after=retry_after.isoformat() if retry_after else None, stop=stop)

    # ---- retry and resume -----------------------------------------------------------------------

    def retry(self, prior_lease_id: int, request: LaunchRequest) -> Launch:
        """Relaunch the work package of a lease that ended without completing (failed, timed out, cancelled or blocked). It takes a slot and
        passes preflight like any launch. It is refused while the prior execution holds its slot (active or unknown), for another work
        package, after a completed lease, after the policy said stop, and until the advised wait has passed. When the adapter can resume and
        the prior lease recorded a session, the same role continues that exact session; otherwise a new invocation starts."""
        try:
            prior = self._store.get_lease(prior_lease_id)
        except UnknownLease:
            return self._retry_refused(None, "retry-unknown-lease")
        if prior.holds_slot:
            return self._retry_refused(prior, "retry-prior-active")
        if (prior.root_id, prior.work_package) != (request.root_id, request.work_package):
            return self._retry_refused(prior, "retry-other-work-package")
        if prior.final_state == "completed":
            return self._retry_refused(prior, "retry-prior-completed")
        events = self._store.lease_events(prior.lease_id)
        failures = [e["payload"] for e in events if e["kind"] == "broker-failure"]
        if failures and failures[-1].get("stop"):
            return self._retry_refused(prior, f"retry-stopped:{failures[-1]['stop']}")
        if failures and failures[-1].get("retry_after"):
            after = datetime.fromisoformat(failures[-1]["retry_after"])
            if after > self._store.now():
                return self._retry_refused(prior, "retry-backing-off", after)
        sessions = [e["payload"]["session"] for e in events if e["kind"] == "broker-session"]
        resume = sessions[-1] if sessions and request.role == prior.role and callable(getattr(self._adapters.get(prior.provider), "resume", None)) else None
        out = self._launch(request, resume)
        if not out.existing and out.status not in ("blocked", "denied"):
            self._store.note(prior.root_id, out.lease.lease_id if out.lease else None, "broker-retry", prior=prior.lease_id,
                             mode="resume" if resume is not None else "new")
        return out

    def _retry_refused(self, prior: Lease | None, reason: str, retry_after: datetime | None = None) -> Launch:
        self._store.note(prior.root_id if prior else None, prior.lease_id if prior else None, "broker-retry-refused", reason=reason)
        return Launch("blocked", reasons=(reason,), retry_after=retry_after)

    def _holds(self, lease: Lease, run: _Run) -> bool:
        """False, and the lease is dropped, when someone else holds a newer fencing token: this broker must not touch it."""
        try:
            self._store.assert_current(lease.lease_id, run.token)
        except StaleFence:
            del self._runs[lease.lease_id]
            self._store.note(lease.root_id, lease.lease_id, "broker-fenced-out")
            return False
        return True

    def _end(self, lease: Lease, run: _Run, final_state: str) -> tuple[Termination, Lease | None]:
        """End the whole process tree. The slot is released only when the adapter confirms it, then the queue moves."""
        try:
            term = run.adapter.cancel(run.handle)
        except Exception as exc:
            term = Termination(False, f"cancel raised: {exc}")
        if not term.confirmed:
            if not run.unconfirmed:
                run.unconfirmed = True
                self._store.note(lease.root_id, lease.lease_id, "broker-termination-unconfirmed", detail=redact.redact(term.detail, self._env))
            return term, None
        self._store.release(lease.lease_id, run.token, final_state, termination_confirmed=True)
        del self._runs[lease.lease_id]
        self._start_reserved()
        return term, self._store.get_lease(lease.lease_id)

    def _owned(self, lease_id: int) -> _Run:
        run = self._runs.get(lease_id)
        if run is None:
            raise NotOwned(lease_id)
        return run

    def owns(self, lease_id: int) -> bool:
        """True while this broker started the lease in this session and still holds its slot."""
        return lease_id in self._runs

    def last_status(self, lease_id: int) -> RunStatus | None:
        """What the latest successful poll of this lease returned, or None if it was never polled or is not owned."""
        run = self._runs.get(lease_id)
        return run.status if run else None

    def cancel(self, lease_id: int, final_state: str = "cancelled") -> Termination:
        if final_state not in CANCEL_STATES:
            raise ValueError(f"final_state must be one of {CANCEL_STATES}")
        run = self._owned(lease_id)
        self._store.assert_current(lease_id, run.token)  # a fenced-out holder must not kill anything
        return self._end(self._store.get_lease(lease_id), run, final_state)[0]

    def transition(self, lease_id: int, new_state: str) -> Lease:
        return self._store.transition(lease_id, self._owned(lease_id).token, new_state)

    def _hand_back_stalled(self) -> list[Lease]:
        """When every held slot waits on a dependency and children are queued, end the parent of the next queued child.
        Its work request goes back to the scheduler and its slot goes to the child, so a root never deadlocks (section 5)."""
        out: list[Lease] = []
        for root in sorted({lease.root_id for lease in self._store.live_leases()}):
            if not self._store.detect_stall(root):
                continue
            live = {lease.lease_id: lease for lease in self._store.live_leases(root)}
            for parent_id in self._store.queued_parent_ids(root):
                lease, run = live.get(parent_id), self._runs.get(parent_id)
                if lease is None or run is None or lease.state != "waiting-on-dependency" or not self._holds(lease, run):
                    continue
                _, released = self._end(lease, run, "cancelled")
                if released:
                    self._store.note(root, lease.lease_id, "broker-handed-back", work_package=lease.work_package)
                    out.append(released)
                break
        return out
