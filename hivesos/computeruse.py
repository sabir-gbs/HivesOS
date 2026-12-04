# SPDX-License-Identifier: AGPL-3.0-or-later
"""The computer-use gate: HIVESOS.md section 4 (Terra), section 4.1 item 6 and runtime evals RT-16 and RT-26 (f).

Terra drives a desktop or browser, a capability that exists only where an adapter was verified on that platform. The gate asks for three things and
fails closed on all of them:
- a verified adapter on the platform the broker runs on. Where there is none the role is blocked there, and no other model takes its place;
- the exclusive lock of a verified surface (one desktop or browser context), carried as the `desktop:<surface>` resource with a limit of one, so the
  store queues a second user of the same surface;
- evidence only: a record Terra produces is evidence with no verdict. The verdict is somebody else's.

Known limits (shortcuts), each with its upgrade path:
- An adapter is verified by the owner or by a qualification run, and this module is told so. It cannot call or inspect a GUI. Upgrade: the live
  computer-use adapter (S9) records its own probe result as the evidence reference.
- The gate stops a launch. It does not watch what Terra does on the screen. Upgrade: the adapter reports each action as an event.
"""
from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from typing import Collection, Sequence

from hivesos.store import ID_RE, Store

ROLE = "computer-use-worker"
PLATFORMS = ("linux", "macos", "windows")
PREFIX = "desktop:"
SURFACE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
REFERENCE = re.compile(r"^\S{1,128}$")


def host_platform() -> str:
    """linux, macos or windows, and `unknown` for anything else (which blocks Terra)."""
    if sys.platform == "darwin":
        return "macos"
    if sys.platform == "win32":
        return "windows"
    return "linux" if sys.platform.startswith("linux") else "unknown"


def surface_scope(surface: str) -> str:
    if not (isinstance(surface, str) and SURFACE.fullmatch(surface)):
        raise ValueError("a surface is a short lowercase name")
    return PREFIX + surface


@dataclass(frozen=True)
class VerifiedAdapter:
    """A computer-use adapter that was actually called and approved on one platform, driving one surface."""
    platform: str
    surface: str
    evidence_ref: str

    def __post_init__(self) -> None:
        if self.platform not in PLATFORMS:
            raise ValueError("an adapter is verified on linux, macos or windows")
        surface_scope(self.surface)
        if not (isinstance(self.evidence_ref, str) and REFERENCE.fullmatch(self.evidence_ref)):
            raise ValueError("an adapter needs the reference of the evidence that verified it")


@dataclass(frozen=True)
class ComputerUse:
    platform: str  # where this broker runs
    adapters: tuple[VerifiedAdapter, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.platform, str) or type(self.adapters) is not tuple or not all(isinstance(a, VerifiedAdapter) for a in self.adapters):
            raise ValueError("a gate needs a platform name and a tuple of verified adapters")

    def blockers(self, role_id: str, resources: Sequence[str]) -> list[str]:
        """[] for every role but Terra. For Terra, every reason it may not launch here, in a fixed order."""
        if role_id != ROLE:
            return []
        if self.platform not in PLATFORMS:
            return ["computer-use:unknown-platform"]
        found = []
        verified = {surface_scope(a.surface) for a in self.adapters if a.platform == self.platform}
        if not verified:
            found.append(f"computer-use:no-verified-adapter:{self.platform}")
        held = {r for r in resources if isinstance(r, str) and r.startswith(PREFIX)} if isinstance(resources, (tuple, list)) else set()
        if not held or (verified and not verified & held):
            found.append("computer-use:no-surface-lock")
        return found


def claim_surface(store: Store, surface: str) -> tuple[str, ...]:
    """Limit a surface to one live user in the store, and return the resource to put in `LaunchRequest.resources`."""
    scope = surface_scope(surface)
    store.set_limit(scope, 1)
    return (scope,)


def _word(value: object) -> str:
    return value if isinstance(value, str) and ID_RE.fullmatch(value) else "invalid"


def evidence_only(records: Sequence[object], terra_invocations: Collection[str]) -> list[str]:
    """Every reason a record Terra produced is not evidence only, sorted, each once. A record of any other producer is not judged here."""
    if not isinstance(records, (list, tuple)) or not isinstance(terra_invocations, (set, frozenset, list, tuple)):
        return ["computer-use:malformed-record"]
    found: set[str] = set()
    for record in records:
        if not isinstance(record, dict):
            found.add("computer-use:malformed-record")
        elif isinstance(record.get("producer_invocation"), str) and record["producer_invocation"] in terra_invocations:
            if record.get("record_type") != "evidence":
                found.add(f"computer-use:record-not-evidence:{_word(record.get('record_type'))}")
            elif record.get("verdict") != "unverified":
                found.add(f"computer-use:verdict:{_word(record.get('evidence_id'))}")
    return sorted(found)
