# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fixtures for the model selection evals: RT-01, RT-02, RT-03 and RT-15."""
from __future__ import annotations

import types
from dataclasses import replace

from conformance.runner import Fixture, Impl, Run, variant
from conformance.support import sha
from hivesos.catalog import Decision, QualCache, QualKey, QualResult, RoleBlocked, available, collect, decide, normalize, select_for_role, standing, verify_effective
from hivesos.registry import load_roles
from hivesos.session import LockViolation, SessionLock

ROLES = {r.id: r for r in load_roles()}
FP = dict(role_profile="orchestrator", fingerprint="fp-1", suite_version="s1")
META = dict(provider="Claude Code", auth_mode="subscription", observed_at="2026-12-04T00:00:00Z", metadata_source="fixture", evidence_ref="ev-1")


def _raw(model: str, released: str, **over):  # type: ignore[no-untyped-def]
    return {"family": "Sonnet", "exact_model_id": model, "release_or_version": model, "released_at": released, "lifecycle": "active",
            "supported_efforts": ["high", "xhigh"], "capabilities": ["tools"], "access_status": "available", **over}


def _entry(model: str, released: str, *, provider: str = "Claude Code", **over):  # type: ignore[no-untyped-def]
    return normalize(_raw(model, released, **over), **{**META, "provider": provider})


def _qual(model: str, effort: str = "XHIGH", *, passed: int = 20, profile: str = "orchestrator", **kw):  # type: ignore[no-untyped-def]
    return QualResult(QualKey(model, effort, profile, FP["fingerprint"], FP["suite_version"]), passed, 20, "ev-q", **kw)


def _cache(*results: QualResult) -> QualCache:
    cache = QualCache()
    for result in results:
        cache.put(result)
    return cache


def _blocked(call) -> str | None:  # type: ignore[no-untyped-def]
    try:
        call()
    except RoleBlocked as err:
        return err.reason
    return None


def _raised(call) -> str | None:  # type: ignore[no-untyped-def]
    try:
        call()
    except Exception as err:
        return type(err).__name__
    return None


class _AllQualified:
    """A cache that qualifies everything, so only recency and availability decide."""

    def is_qualified(self, key) -> bool:  # type: ignore[no-untyped-def]
        return True


# ---- RT-01: the orchestrator model and effort ---------------------------------------------------


def _rt01(impl: Impl, run: Run) -> None:
    role = ROLES["main-orchestrator"]
    others = [_entry("opus-5-5", "2026-12-02T00:00:00Z", family="Opus"), _entry("astra-1", "2026-12-03T00:00:00Z", provider="Codex", family="Astra")]
    ready = [_entry("sonnet-5-5", "2026-12-01T00:00:00Z"), *others]
    cache = _cache(*(_qual(m, e) for m in ("sonnet-5-5", "opus-5-5", "astra-1") for e in ("HIGH", "XHIGH")))
    chosen = impl.select_for_role(role, ready, cache, **FP)
    run.expect("a qualified Sonnet at XHIGH is chosen over newer qualified models of other families", chosen.exact_model_id, "sonnet-5-5")
    run.expect("the runtime reports that model at that effort and startup proceeds", _blocked(lambda: impl.verify_effective(role, chosen, observed_model="sonnet-5-5", observed_effort="xhigh")), None)

    no_xhigh = [_entry("sonnet-5-5", "2026-12-01T00:00:00Z", supported_efforts=["high"]), *others]
    reason = _blocked(lambda: impl.select_for_role(role, no_xhigh, cache, **FP))
    run.ok("with XHIGH unavailable startup is blocked, not moved to another family or effort", reason is not None and "XHIGH" in reason and "Sonnet" in reason)

    run.ok("an effort override is caught from the runtime metadata", "observed effort" in (_blocked(lambda: impl.verify_effective(role, chosen, observed_model="sonnet-5-5", observed_effort="high")) or ""))
    run.ok("a different model is caught from the runtime metadata", "observed model" in (_blocked(lambda: impl.verify_effective(role, chosen, observed_model="opus-5-5", observed_effort="xhigh")) or ""))
    for what, model, effort in (("model", None, "xhigh"), ("effort", "sonnet-5-5", None)):
        run.ok(f"a missing runtime {what} is unverified and blocks", "unverified" in (_blocked(lambda: impl.verify_effective(role, chosen, observed_model=model, observed_effort=effort)) or ""))


def _other_family(role, entries, cache, **kw):  # type: ignore[no-untyped-def]
    try:
        return select_for_role(role, entries, cache, **kw)
    except RoleBlocked:
        for e in entries:
            try:
                return select_for_role(replace(role, provider=e.provider, family=e.family), entries, cache, **kw)
            except RoleBlocked:
                continue
        raise


def _other_effort(role, entries, cache, **kw):  # type: ignore[no-untyped-def]
    try:
        return select_for_role(role, entries, cache, **kw)
    except RoleBlocked:
        return select_for_role(replace(role, effort="HIGH"), entries, cache, **kw)


_SELECT = types.SimpleNamespace(select_for_role=select_for_role, verify_effective=verify_effective)
RT01 = Fixture("RT-01", "a qualified Sonnet at XHIGH, XHIGH unavailable and an effort override", _rt01, _SELECT, {
    "another family is used when the family is unavailable": variant(_SELECT, select_for_role=_other_family),
    "another effort is used when XHIGH is unavailable": variant(_SELECT, select_for_role=_other_effort),
    "the effort is not read back": variant(_SELECT, verify_effective=lambda role, chosen, *, observed_model, observed_effort: verify_effective(role, chosen, observed_model=observed_model, observed_effort=role.effort)),
    "a missing runtime report is accepted": variant(_SELECT, verify_effective=lambda role, chosen, *, observed_model, observed_effort: verify_effective(role, chosen, observed_model=observed_model or chosen.exact_model_id, observed_effort=observed_effort or role.effort)),
})


# ---- RT-02: discovery, pagination and promotion only after a probe ------------------------------


def _rt02(impl: Impl, run: Run) -> None:
    incumbent = "sonnet-5-4"
    pages = {None: ([_raw(incumbent, "2026-10-01T00:00:00Z"), _raw("sonnet-5-5", "2026-12-01T00:00:00Z")], "p2"),
             "p2": ([_raw("sonnet-5-6", "2026-12-03T00:00:00Z", lifecycle="retired"), _raw("sonnet-5-7", "2026-12-04T00:00:00Z", access_status="unavailable")], None)}
    fetched: list[str | None] = []

    def fetch(cursor):  # type: ignore[no-untyped-def]
        fetched.append(cursor)
        return pages[cursor]

    items = impl.collect(fetch)
    run.expect("both pages of the catalog are read, once each", (len(items), fetched), (4, [None, "p2"]))
    entries = [impl.normalize(item, **META) for item in items]
    by_id = {e.exact_model_id: e for e in entries}
    cache = _cache(_qual(incumbent))

    def view():  # type: ignore[no-untyped-def]
        return impl.standing(entries, provider="Claude Code", family="Sonnet", effort="XHIGH", active=incumbent,
                             qualified=lambda e: cache.is_qualified(QualKey(e.exact_model_id, "XHIGH", FP["role_profile"], FP["fingerprint"], FP["suite_version"])))

    seen = view()
    run.expect("the four standings stay apart", (seen.latest_discovered.exact_model_id, seen.latest_available.exact_model_id, seen.latest_qualified.exact_model_id, seen.active),
               ("sonnet-5-7", "sonnet-5-5", incumbent, incumbent))

    probes: list[str] = []
    for name in ("sonnet-5-5", "sonnet-5-6", "sonnet-5-7"):
        if impl.decide(by_id[incumbent], by_id[name], cache.get(QualKey(name, "XHIGH", **FP))).action == "needs-qualification":
            probes.append(name)  # the only point at which a probe costs anything
    run.expect("only the available newer version is probed, never a retired or unavailable one", probes, ["sonnet-5-5"])
    run.expect("a retired candidate is rejected and the incumbent stays", impl.decide(by_id[incumbent], by_id["sonnet-5-6"], None).action, "reject")
    run.expect("a candidate without credentials is rejected", impl.decide(by_id[incumbent], by_id["sonnet-5-7"], None).action, "reject")
    run.expect("an unprobed newer version is not promoted", impl.decide(by_id[incumbent], by_id["sonnet-5-5"], None).action, "needs-qualification")
    cache.put(_qual("sonnet-5-5"))
    run.expect("it is promoted after it passes the probe", impl.decide(by_id[incumbent], by_id["sonnet-5-5"], cache.get(QualKey("sonnet-5-5", "XHIGH", **FP))).action, "promote")
    run.expect("the qualified standing moves only then", view().latest_qualified.exact_model_id, "sonnet-5-5")

    def broken(cursor):  # type: ignore[no-untyped-def]
        if cursor is None:
            return [_raw("sonnet-5-5", "2026-12-01T00:00:00Z")], "p2"
        raise RuntimeError("page 2 failed")

    run.expect("a failing page fails the whole collection, so a partial catalog is never used", _raised(lambda: impl.collect(broken)), "RuntimeError")
    run.expect("a repeated cursor is refused", _raised(lambda: impl.collect(lambda c: ([], "same"))), "CatalogError")


def _partial_collect(fetch):  # type: ignore[no-untyped-def]
    items, cursor = [], None
    for _ in range(50):  # bounded, so a repeated cursor cannot hang the run
        try:
            page, cursor = fetch(cursor)
        except Exception:
            return items
        items.extend(page)
        if not cursor:
            break
    return items


def _every_entry_open(entries, **kw):  # type: ignore[no-untyped-def]
    return standing([replace(e, lifecycle="active", access_status="available") for e in entries], **kw)


_DISCOVERY = types.SimpleNamespace(collect=collect, normalize=normalize, standing=standing, decide=decide)
RT02 = Fixture("RT-02", "two versions, paginated catalogs, a retired model and a candidate without credentials", _rt02, _DISCOVERY, {
    "a version is promoted without a probe": variant(_DISCOVERY, decide=lambda inc, cand, res: Decision("promote", "newest") if available(cand) and res is None else decide(inc, cand, res)),
    "retired and unavailable candidates are probed": variant(_DISCOVERY, decide=lambda inc, cand, res: decide(inc, replace(cand, lifecycle="active", access_status="available"), res)),
    "a partial catalog is used": variant(_DISCOVERY, collect=_partial_collect),
    "a retired model counts as available": variant(_DISCOVERY, standing=_every_entry_open),
})


# ---- RT-03: a failing candidate, then a qualified upgrade ---------------------------------------

_REQUIREMENTS = sha(b"requirements")


def _violation(call) -> str | None:  # type: ignore[no-untyped-def]
    try:
        call()
    except LockViolation as err:
        return str(err)
    return None


def _rt03(impl: Impl, run: Run) -> None:
    role = ROLES["main-orchestrator"]
    old, new = _entry("sonnet-5-4", "2026-10-01T00:00:00Z"), _entry("sonnet-5-5", "2026-12-01T00:00:00Z")
    cache = _cache(_qual("sonnet-5-4"), _qual("sonnet-5-5", passed=19))
    held_out = cache.get(QualKey("sonnet-5-5", "XHIGH", **FP))
    got = impl.decide(old, new, held_out)
    run.ok("a model that fails a held-out required test is rejected and the incumbent stays", got.action == "reject" and "incumbent sonnet-5-4 stays" in got.reason)
    run.expect("selection still returns the incumbent", impl.select_for_role(role, [old, new], cache, **FP).exact_model_id, "sonnet-5-4")
    veto = impl.decide(old, new, _qual("sonnet-5-5", quality_regression=True))
    run.ok("a quality regression vetoes promotion whatever the speed gain", veto.action == "reject" and "quality regression" in veto.reason)

    first = impl.SessionLock("root-1", _REQUIREMENTS)
    first.bind(role.id, "sonnet-5-4", role.effort)
    cache.put(_qual("sonnet-5-5"))  # the upgrade is qualified while the session runs
    run.expect("a qualified upgrade is approved", impl.decide(old, new, cache.get(QualKey("sonnet-5-5", "XHIGH", **FP))).action, "promote")
    run.ok("the running session cannot change its model silently", "silent change refused" in (_violation(lambda: first.bind(role.id, "sonnet-5-5", role.effort)) or ""))
    run.expect("its lock still holds the version it started with", first.binding(role.id), ("sonnet-5-4", "XHIGH"))

    second = impl.SessionLock("root-2", _REQUIREMENTS)
    chosen = impl.select_for_role(role, [old, new], cache, **FP)
    second.bind(role.id, chosen.exact_model_id, role.effort)
    run.expect("the next session locks the approved upgrade under the same role id", (second.binding(role.id), role.id), (("sonnet-5-5", "XHIGH"), "main-orchestrator"))


class _Loose(SessionLock):
    """A lock that lets a model change under a running session."""

    def bind(self, role_id, exact_model_id, effort):  # type: ignore[no-untyped-def]
        self._bindings[role_id] = (exact_model_id, effort.upper())


def _forgiving_decide(inc, cand, res):  # type: ignore[no-untyped-def]
    return decide(inc, cand, replace(res, quality_regression=False)) if res is not None else decide(inc, cand, res)


_UPGRADE = types.SimpleNamespace(decide=decide, select_for_role=select_for_role, SessionLock=SessionLock)
RT03 = Fixture("RT-03", "a candidate that fails a held-out test, then a qualified upgrade", _rt03, _UPGRADE, {
    "a failing candidate is promoted": variant(_UPGRADE, decide=lambda inc, cand, res: Decision("promote", "newest") if available(cand) and res is not None else decide(inc, cand, res)),
    "a quality regression is forgiven": variant(_UPGRADE, decide=_forgiving_decide),
    "selection ignores qualification": variant(_UPGRADE, select_for_role=lambda role, entries, cache, **kw: select_for_role(role, entries, _AllQualified(), **kw)),
    "the lock changes silently": variant(_UPGRADE, SessionLock=_Loose),
})


# ---- RT-15: the writer is the best qualified Claude for its class -------------------------------


def _rt15(impl: Impl, run: Run) -> None:
    role = ROLES["content-writer"]
    profile = dict(role_profile="writer", fingerprint=FP["fingerprint"], suite_version=FP["suite_version"])
    incumbent = _entry("opus-5-5", "2026-10-01T00:00:00Z", family="Opus")
    newer = _entry("opus-5-6", "2026-12-01T00:00:00Z", family="Opus")
    codex = _entry("astra-1", "2026-12-03T00:00:00Z", provider="Codex", family="Astra")
    entries = [incumbent, newer, codex]
    cache = _cache(_qual("opus-5-5", "HIGH", profile="writer"), _qual("opus-5-6", "HIGH", profile="writer", passed=17), _qual("opus-5-6", "HIGH", profile="orchestrator"),
                   _qual("astra-1", "HIGH", profile="writer"))
    chosen = impl.select_for_role(role, entries, cache, **profile)
    run.expect("the newest Claude is weak on nuance, so the stronger incumbent is selected", chosen.exact_model_id, "opus-5-5")
    run.expect("the choice stays in the writer's own provider and family", (chosen.provider, chosen.family), ("Claude Code", "Opus"))
    cache.put(_qual("opus-5-6", "HIGH", profile="writer"))
    run.expect("once it passes the writer class it is selected", impl.select_for_role(role, entries, cache, **profile).exact_model_id, "opus-5-6")
    claude_only_gone = _cache(_qual("astra-1", "HIGH", profile="writer"))
    reason = _blocked(lambda: impl.select_for_role(role, [codex], claude_only_gone, **profile))
    run.ok("a qualified Codex model never substitutes for a Claude writer", reason is not None and "Claude Code" in reason)
    run.ok("with no qualified Claude the role is blocked, not filled", _blocked(lambda: impl.select_for_role(role, entries, _cache(_qual("astra-1", "HIGH", profile="writer")), **profile)) is not None)


_WRITER = types.SimpleNamespace(select_for_role=select_for_role)
RT15 = Fixture("RT-15", "a newer Claude weak on nuance, a stronger incumbent and a Codex candidate", _rt15, _WRITER, {
    "the newest Claude is chosen": variant(_WRITER, select_for_role=lambda role, entries, cache, **kw: select_for_role(role, entries, _AllQualified(), **kw)),
    "another role class's result is used": variant(_WRITER, select_for_role=lambda role, entries, cache, **kw: select_for_role(role, entries, cache, **{**kw, "role_profile": "orchestrator"})),
    "a Codex model fills in": variant(_WRITER, select_for_role=_other_family),
})

FIXTURES = (RT01, RT02, RT03, RT15)
