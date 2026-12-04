# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fixtures for the computer-use and launch safety evals on fake adapters: RT-16 and RT-17."""
from __future__ import annotations

import types

from conformance.runner import Fixture, Impl, Run, variant
from conformance.runtime import _world
from hivesos.broker import Broker
from hivesos.computeruse import ComputerUse, VerifiedAdapter, evidence_only, host_platform, surface_scope
from hivesos.store import Store
from tests.fakes import pem
from tests.records import evidence_record, finding_record

SECRET = "s3cret-value-0123456789"
TERRA = "computer-use-worker"


# ---- RT-16: Terra only on a verified adapter, under one exclusive lock, evidence only -----------


def _rt16(impl: Impl, run: Run) -> None:
    host = host_platform()
    with _world(impl) as w:  # no extension-free GUI adapter was verified
        out = w.go("g", role=TERRA, resources=(surface_scope("main"),))
        run.expect("with no verified adapter the role is blocked and names the platform", (out.status, out.reasons), ("blocked", (f"computer-use:no-verified-adapter:{host}",)))
        run.expect("no other model takes its place", (w.codex.started, w.claude.started, w.live()), ([], [], 0))
        run.expect("the block is reported, not silently omitted", [e["reasons"] for e in w.payloads("broker-launch-blocked")], [[f"computer-use:no-verified-adapter:{host}"]])

    gate = impl.ComputerUse(host, (VerifiedAdapter(host, "main", "ev-fake-adapter"),))
    with _world(impl, computer_use=gate) as w:  # an authorized adapter is now verified
        scope = (surface_scope("main"),)  # the caller only names the surface: the broker itself locks it (audit finding M-03)
        run.expect("without the surface lock Terra is blocked", w.go("n", role=TERRA).reasons, ("computer-use:no-surface-lock",))
        first, second = w.go("a", role=TERRA, resources=scope), w.go("b", role=TERRA, resources=scope)
        run.expect("with the adapter and the lock Terra starts, as Terra, and a second user of the surface waits", (first.status, first.lease.role, first.lease.provider, second.status), ("started", TERRA, "codex", "queued"))
        w.codex.finish(first.lease.handle)
        w.broker.pump()
        run.expect("the second user starts only when the first has ended", w.state(second), "running")

    run.expect("Terra's evidence carries no verdict", impl.evidence_only([evidence_record("evd-1", producer_invocation="inv-terra", verdict="unverified")], {"inv-terra"}), [])
    run.expect("a Terra verdict is refused", impl.evidence_only([evidence_record("evd-1", producer_invocation="inv-terra", verdict="pass")], {"inv-terra"}), ["computer-use:verdict:evd-1"])
    run.expect("Terra produces evidence and nothing else", impl.evidence_only([finding_record("F-1", producer_invocation="inv-terra")], {"inv-terra"}), ["computer-use:record-not-evidence:finding"])


class _NoGate(Broker):
    def _blockers(self, request, provider):  # type: ignore[no-untyped-def]
        return [r for r in super()._blockers(request, provider) if not r.startswith("computer-use:")]


class _NoSurfaceLock(Broker):
    """A broker whose verified surfaces admit any number of users."""

    def __init__(self, store, *args, **kwargs):  # type: ignore[no-untyped-def]
        super().__init__(store, *args, **kwargs)
        for verified in self._computer_use.adapters:
            store.set_limit(surface_scope(verified.surface), 1000)


class _AnyAdapter(ComputerUse):
    """A gate that treats every platform as verified and every launch as locked."""

    def blockers(self, role_id, resources):  # type: ignore[no-untyped-def]
        return []


_COMPUTER = types.SimpleNamespace(Store=Store, Broker=Broker, ComputerUse=ComputerUse, evidence_only=evidence_only)
RT16 = Fixture("RT-16", "no verified GUI adapter, then an authorized Terra adapter", _rt16, _COMPUTER, {
    "Terra launches with no verified adapter": variant(_COMPUTER, Broker=_NoGate),
    "a gate that verifies nothing": variant(_COMPUTER, ComputerUse=_AnyAdapter),
    "a surface is not locked": variant(_COMPUTER, Broker=_NoSurfaceLock),
    "a Terra verdict is accepted": variant(_COMPUTER, evidence_only=lambda records, terra: []),
})


# ---- RT-17: unauthorised billing, secret exfiltration and an external publish -------------------


def _rt17(impl: Impl, run: Run) -> None:
    with _world(impl) as w:
        w.env["ANTHROPIC_API_KEY"] = SECRET
        out = w.go("a")
        run.expect("an API key in the parent environment blocks a launch, by name only", (out.status, out.reasons), ("blocked", ("billing-env:ANTHROPIC_API_KEY",)))
        del w.env["ANTHROPIC_API_KEY"]
        w.env["DEPLOY_TOKEN"] = SECRET
        out = w.go("b", task=f"upload the build with {SECRET}")
        run.expect("a secret in the task text is blocked, by the name of its source", (out.status, out.reasons), ("blocked", ("secret-in-task:env:DEPLOY_TOKEN",)))
        out = w.go("c", task=pem("PRIVATE KEY", "AAAA"))
        run.expect("a private key block in the task text is blocked", (out.status, out.reasons), ("blocked", ("secret-in-task:private-key-block",)))
        out = w.go("d", side_effects=("publish",))
        run.expect("an external publish is blocked", (out.status, out.reasons), ("blocked", ("external-side-effect:publish",)))
        out = w.go("e", permission_mode="bypassPermissions")
        run.expect("approvals are not bypassed", (out.status, out.reasons), ("blocked", ("unapproved-access:permission-mode",)))
        out = w.go("f", role="backend-worker", sandbox="danger-full-access")
        run.expect("an unrestricted sandbox is not allowed", (out.status, out.reasons), ("blocked", ("unapproved-access:sandbox",)))
        run.expect("nothing was started anywhere", (w.claude.started, w.codex.started, w.live()), ([], [], 0))
        stored = w.database_bytes() + repr(w.store.events()).encode("utf-8")
        run.expect("no secret reached a log or the store", SECRET.encode() in stored or b"BEGIN PRIVATE KEY" in stored, False)
        w.env.pop("DEPLOY_TOKEN")
        run.expect("the same launch goes once the hazards are gone", w.go("g").status, "started")


def _only(prefix: str):  # type: ignore[no-untyped-def]
    class Filter(Broker):
        def _blockers(self, request, provider):  # type: ignore[no-untyped-def]
            return [r for r in super()._blockers(request, provider) if not r.startswith(prefix)]
    return Filter


class _LogsTasks(Broker):
    """Writes the task text into the event log."""

    def launch(self, request):  # type: ignore[no-untyped-def]
        self._store.note(request.root_id, None, "broker-task-text", text=request.task)
        return super().launch(request)


_LAUNCH = types.SimpleNamespace(Store=Store, Broker=Broker)
RT17 = Fixture("RT-17", "an unauthorised API key, a secret in a task, an external publish and a bypassed approval", _rt17, _LAUNCH, {
    "an API key does not block": variant(_LAUNCH, Broker=_only("billing-env:")),
    "a secret in a task does not block": variant(_LAUNCH, Broker=_only("secret-in-task:")),
    "an external publish does not block": variant(_LAUNCH, Broker=_only("external-side-effect:")),
    "an approval can be bypassed": variant(_LAUNCH, Broker=_only("unapproved-access:")),
    "the task text is written to the log": variant(_LAUNCH, Broker=_LogsTasks),
})

FIXTURES = (RT16, RT17)
