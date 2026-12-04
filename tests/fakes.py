# SPDX-License-Identifier: AGPL-3.0-or-later
"""A fake provider adapter: a process table the test controls, with no process and no provider behind it.

It answers the adapter interface the broker calls (start, poll, cancel) and records what the broker did, so a test can
assert that nothing was started without a lease and that a process was ended before its slot was released.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from hivesos.auth import AuthReading
from hivesos.broker import LaunchRefused, LaunchRequest, Presence, RunStatus
from hivesos.proctree import Termination
from hivesos.store import Lease


def pem(label: str, body: str = "AAAA", *, end: bool = True) -> str:
    """A PEM block built at run time, so that no source line holds a literal private-key header for a scanner to flag."""
    return f"-----BEGIN {label}-----\n{body}" + (f"\n-----END {label}-----" if end else "")


def subscription(provider: str) -> AuthReading:
    """The reading of a provider that is signed in with the owner's subscription and has no overriding setting."""
    return AuthReading(provider, "subscription")


@dataclass
class FakeProc:
    state: str = "running"  # what poll() reports: running, exited or failed
    exit_code: int | None = None
    detail: str = ""
    alive: bool = True  # the leader or any child is still running
    stubborn: bool = False  # cancel() cannot confirm that the tree ended
    last_event: datetime | None = None  # what the provider says about its latest activity
    tool_running: bool = False
    rate_limited_until: datetime | None = None


class FakeAdapter:
    def __init__(self, prefix: str = "fake") -> None:
        self.prefix = prefix
        self.procs: dict[str, FakeProc] = {}
        self.started: list[tuple[int, str]] = []  # (lease id, handle), in start order
        self.requests: dict[str, LaunchRequest] = {}
        self.cancelled: list[str] = []
        self.polls = 0
        self.refusals: list[str] = []  # each start consumes one: the adapter reports that nothing was started
        self.explode: BaseException | None = None
        self.poll_error: BaseException | None = None
        self.on_poll: Callable[[str], None] | None = None  # runs at the start of every poll, to make something happen mid-pump
        self.cancel_error: BaseException | None = None
        self.cancel_detail = "processes are still running after the kill"
        self.crash_after_spawn: BaseException | None = None  # the process exists, then the broker dies before it records the handle
        self.located: list[tuple[int, str | None]] = []  # (lease id, recorded handle) of every locate call
        self.locate_error: BaseException | None = None
        self.unverified: str | None = None  # locate cannot tell, and says why
        self.peak = 0

    # ---- the adapter interface ------------------------------------------------------------------

    def start(self, lease: Lease, request: LaunchRequest) -> str:
        if self.refusals:
            raise LaunchRefused(self.refusals.pop(0))
        if self.explode is not None:
            raise self.explode
        handle = f"{self.prefix}:{len(self.procs) + 1}"
        self.procs[handle] = FakeProc()
        self.started.append((lease.lease_id, handle))
        self.requests[handle] = request
        self.peak = max(self.peak, len(self.alive_handles()))
        if self.crash_after_spawn is not None:
            raise self.crash_after_spawn
        return handle

    def poll(self, handle: str) -> RunStatus:
        self.polls += 1
        if self.on_poll is not None:
            self.on_poll(handle)
        if self.poll_error is not None:
            raise self.poll_error
        p = self.procs[handle]
        return RunStatus(p.state, p.exit_code, p.detail, p.last_event, p.tool_running, p.rate_limited_until)

    def cancel(self, handle: str) -> Termination:
        self.cancelled.append(handle)
        if self.cancel_error is not None:
            raise self.cancel_error
        p = self.procs[handle]
        if p.stubborn:
            return Termination(False, self.cancel_detail)
        p.alive = False
        return Termination(True, "killed")

    def locate(self, lease: Lease, handle: str | None) -> Presence:
        self.located.append((lease.lease_id, handle))
        if self.locate_error is not None:
            raise self.locate_error
        if self.unverified is not None:
            return Presence("unverified", detail=self.unverified)
        if handle is None:  # no handle was recorded: look for what this lease started
            handle = next((h for lid, h in self.started if lid == lease.lease_id), None)
            if handle is None:
                return Presence("gone", detail="nothing was started for this lease")
        proc = self.procs.get(handle)
        if proc is None:
            return Presence("unverified", detail="not a handle this adapter issued")
        return Presence("alive", handle) if proc.alive else Presence("gone", detail="the process tree has ended")

    # ---- test controls --------------------------------------------------------------------------

    def alive_handles(self) -> list[str]:
        return [h for h, p in self.procs.items() if p.alive]

    def finish(self, handle: str, code: int = 0, *, children_linger: bool = False) -> None:
        p = self.procs[handle]
        p.state, p.exit_code = "exited", code
        p.alive = children_linger

    def fail(self, handle: str, detail: str = "terminal error") -> None:
        p = self.procs[handle]
        p.state, p.detail = "failed", detail  # the provider reported a terminal error, the process may still run
