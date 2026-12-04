# SPDX-License-Identifier: AGPL-3.0-or-later
"""Model catalog, qualification and role selection, HIVESOS.md section 3. Pure logic: no network, no provider calls.

An adapter (stage 4) turns a provider's own catalog into the neutral dicts that normalize() takes. Nothing here
guesses a provider's field names, and nothing falls back to another family or effort: a role with no qualified
model is blocked.

released_at is the provider's release time. It is the only ordering key, because section 3 says to use release
metadata and not version text. An entry without one is never "latest": it is listed for manual classification.
A time without an offset is read as UTC.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Iterable

from hivesos.registry import Role

MAX_PAGES = 1000
EXCLUDED_LIFECYCLE = frozenset({"retired", "hidden", "unavailable"})
REQUIRED = ("family", "exact_model_id", "lifecycle", "supported_efforts", "access_status")


class CatalogError(Exception):
    """The catalog data is unusable or ambiguous."""


class RoleBlocked(Exception):
    """No qualified, verified model exists for a role. Report blocked, never substitute."""

    def __init__(self, role_id: str, reason: str) -> None:
        super().__init__(f"{role_id}: {reason}")
        self.role_id, self.reason = role_id, reason


@dataclass(frozen=True)
class Entry:
    provider: str
    auth_mode: str
    family: str
    exact_model_id: str
    release_or_version: str
    released_at: str | None
    lifecycle: str
    supported_efforts: tuple[str, ...]
    capabilities: tuple[str, ...]
    access_status: str
    observed_at: str
    metadata_source: str
    evidence_ref: str


def _when(text: str) -> datetime:
    try:
        t = datetime.fromisoformat(text)
    except ValueError as e:
        raise CatalogError(f"bad release time {text!r}") from e
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def normalize(raw: dict[str, Any], *, provider: str, auth_mode: str, observed_at: str, metadata_source: str,
              evidence_ref: str) -> Entry:
    for key in REQUIRED:
        if key not in raw:
            raise CatalogError(f"missing {key}")
    for key in ("family", "exact_model_id", "lifecycle", "access_status"):
        if not isinstance(raw[key], str) or not raw[key]:
            raise CatalogError(f"{key} must be a non-empty string")
    efforts = raw["supported_efforts"]
    if not isinstance(efforts, list) or not efforts or not all(isinstance(x, str) and x for x in efforts):
        raise CatalogError("supported_efforts must be a non-empty list of strings")
    released = raw.get("released_at")
    if released is not None:
        _when(released)
    return Entry(
        provider=provider, auth_mode=auth_mode, family=raw["family"], exact_model_id=raw["exact_model_id"],
        release_or_version=str(raw.get("release_or_version", "")), released_at=released,
        lifecycle=raw["lifecycle"].lower(), supported_efforts=tuple(dict.fromkeys(x.upper() for x in efforts)),
        capabilities=tuple(raw.get("capabilities", ())), access_status=raw["access_status"].lower(),
        observed_at=observed_at, metadata_source=metadata_source, evidence_ref=evidence_ref,
    )


def collect(fetch_page: Callable[[str | None], tuple[list[Any], str | None]]) -> list[Any]:
    """Follow a paginated catalog. A failing page fails the whole collection: a partial catalog is never returned."""
    items: list[Any] = []
    cursor: str | None = None
    seen: set[str] = set()
    for _ in range(MAX_PAGES):
        page, nxt = fetch_page(cursor)
        items.extend(page)
        if not nxt:
            return items
        if nxt in seen:
            raise CatalogError(f"pagination cursor repeated: {nxt!r}")
        seen.add(nxt)
        cursor = nxt
    raise CatalogError(f"pagination exceeded the limit of {MAX_PAGES} pages")


def available(e: Entry) -> bool:
    """Not retired, hidden or unavailable, and access is confirmed. Unknown access is not access."""
    return e.lifecycle not in EXCLUDED_LIFECYCLE and e.access_status == "available"


def usable(e: Entry, effort: str) -> bool:
    return available(e) and effort.upper() in e.supported_efforts


def _latest(entries: Iterable[Entry]) -> Entry | None:
    ordered = sorted((e for e in entries if e.released_at is not None), key=lambda e: _when(e.released_at), reverse=True)
    if len(ordered) > 1 and _when(ordered[0].released_at) == _when(ordered[1].released_at):
        raise CatalogError(f"ambiguous latest: {ordered[0].exact_model_id} and {ordered[1].exact_model_id} share a release time")
    return ordered[0] if ordered else None


@dataclass(frozen=True)
class Standing:
    latest_discovered: Entry | None
    latest_available: Entry | None
    latest_qualified: Entry | None
    active: str | None
    unordered: tuple[Entry, ...]


def standing(entries: Iterable[Entry], *, provider: str, family: str, effort: str, qualified: Callable[[Entry], bool],
             active: str | None) -> Standing:
    """The four standings section 3 keeps apart: discovered, available, qualified and active."""
    mine = [e for e in entries if e.provider == provider and e.family == family]
    usable_now = [e for e in mine if usable(e, effort)]
    return Standing(
        latest_discovered=_latest(mine),
        latest_available=_latest(usable_now),
        latest_qualified=_latest(e for e in usable_now if qualified(e)),
        active=active,
        unordered=tuple(e for e in mine if e.released_at is None),
    )


@dataclass(frozen=True)
class QualKey:
    exact_model_id: str
    effort: str
    role_profile: str
    fingerprint: str
    suite_version: str


@dataclass(frozen=True)
class QualResult:
    key: QualKey
    required_passed: int
    required_total: int
    evidence_ref: str
    quality_regression: bool = False

    @property
    def passed(self) -> bool:
        return self.required_total > 0 and self.required_passed == self.required_total and not self.quality_regression


class QualCache:
    """Results by exact model, effort, role profile, environment fingerprint and fixture suite version."""

    def __init__(self) -> None:
        self._results: dict[QualKey, QualResult] = {}

    def put(self, result: QualResult) -> None:
        self._results[result.key] = result

    def get(self, key: QualKey) -> QualResult | None:
        return self._results.get(key)

    def is_qualified(self, key: QualKey) -> bool:
        r = self._results.get(key)
        return r is not None and r.passed


@dataclass(frozen=True)
class Decision:
    action: str  # promote, reject or needs-qualification
    reason: str


def decide(incumbent: Entry | None, candidate: Entry, result: QualResult | None) -> Decision:
    """Section 3 item 5. A rejection leaves the incumbent in place. The incumbent argument is for the record only."""
    held = f" (incumbent {incumbent.exact_model_id} stays)" if incumbent else ""
    if not available(candidate):
        return Decision("reject", f"{candidate.exact_model_id} is {candidate.lifecycle} with access {candidate.access_status}{held}")
    if result is None:
        return Decision("needs-qualification", f"no qualification result for {candidate.exact_model_id}")
    if result.key.exact_model_id != candidate.exact_model_id:
        raise CatalogError(f"result is for {result.key.exact_model_id}, not {candidate.exact_model_id}")
    if result.quality_regression:
        return Decision("reject", f"quality regression vetoes promotion, whatever the speed gain{held}")
    if not result.passed:
        return Decision("reject", f"{result.required_passed} of {result.required_total} required evals passed, 100% is required{held}")
    return Decision("promote", f"all {result.required_total} required evals passed (evidence {result.evidence_ref})")


def select_for_role(role: Role, entries: Iterable[Entry], cache: QualCache, *, role_profile: str, fingerprint: str,
                    suite_version: str) -> Entry:
    """The latest qualified model of the role's own provider, family and effort. Never another family or effort."""
    def ok(e: Entry) -> bool:
        return cache.is_qualified(QualKey(e.exact_model_id, role.effort, role_profile, fingerprint, suite_version))

    mine = [e for e in entries if e.provider == role.provider and e.family == role.family and usable(e, role.effort) and ok(e)]
    try:
        best = _latest(mine)
    except CatalogError as e:
        raise RoleBlocked(role.id, str(e)) from e
    if best is None:
        raise RoleBlocked(role.id, f"no qualified {role.provider} {role.family} {role.effort} model with a release time")
    return best


def verify_effective(role: Role, chosen: Entry, *, observed_model: str | None, observed_effort: str | None) -> None:
    """The model and effort must be established from runtime metadata. A model's own description never counts."""
    if observed_model is None or observed_effort is None:
        raise RoleBlocked(role.id, "effective model or effort is unverified: no runtime metadata")
    if observed_model != chosen.exact_model_id:
        raise RoleBlocked(role.id, f"observed model {observed_model!r}, expected {chosen.exact_model_id!r}")
    if observed_effort.upper() != role.effort.upper():
        raise RoleBlocked(role.id, f"observed effort {observed_effort!r}, expected {role.effort!r}")
