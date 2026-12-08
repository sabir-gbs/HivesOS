# SPDX-License-Identifier: AGPL-3.0-or-later
"""The session lock, HIVESOS.md section 3 item 6 and section 11 (sessions/<root-id>/session.lock.json).

It binds each role to an exact model and effort for the whole session, so a newer model never appears mid-session
without a recorded substitution. A substitution needs a reason and evidence, and leaves the role pending until a
judge verdict clears it. The initial requirements are fixed by their SHA-256. The file is written atomically.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timezone
from functools import cache
from pathlib import Path
from typing import Any, Callable

from hivesos.registry import load_roles

SHA256 = re.compile(r"^[0-9a-f]{64}$")


class LockViolation(Exception):
    """A change the lock forbids, or a lock file that cannot be trusted."""


@cache
def _role_ids() -> frozenset[str]:
    return frozenset(r.id for r in load_roles())


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _need(value: str, what: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise LockViolation(f"{what} is required")
    return value


class SessionLock:
    def __init__(self, root_id: str, requirements_sha256: str, *, clock: Callable[[], str] = _now) -> None:
        _need(root_id, "root_id")
        if not isinstance(requirements_sha256, str) or not SHA256.match(requirements_sha256):
            raise LockViolation("requirements_sha256 must be a lowercase SHA-256")
        self.root_id, self.requirements_sha256, self._clock = root_id, requirements_sha256, clock
        self._bindings: dict[str, tuple[str, str]] = {}
        self.substitutions: list[dict[str, Any]] = []
        self._pending: set[str] = set()

    def bind(self, role_id: str, exact_model_id: str, effort: str) -> None:
        if role_id not in _role_ids():
            raise LockViolation(f"{role_id!r} is not a registry role")
        new = (_need(exact_model_id, "exact_model_id"), _need(effort, "effort").upper())
        old = self._bindings.get(role_id)
        if old is None:
            self._bindings[role_id] = new
        elif old != new:
            raise LockViolation(f"silent change refused for {role_id}: bound to {old}, asked for {new}. Use substitute()")

    def binding(self, role_id: str) -> tuple[str, str] | None:
        return self._bindings.get(role_id)

    def substitute(self, role_id: str, exact_model_id: str, effort: str, *, reason: str, evidence_ref: str) -> None:
        old = self._bindings.get(role_id)
        if old is None:
            raise LockViolation(f"{role_id} is not bound, so there is nothing to substitute")
        new = (_need(exact_model_id, "exact_model_id"), _need(effort, "effort").upper())
        self.substitutions.append({"role_id": role_id, "from": list(old), "to": list(new), "reason": _need(reason, "reason"),
                                   "evidence_ref": _need(evidence_ref, "evidence_ref"), "at": self._clock()})
        self._bindings[role_id] = new
        self._pending.add(role_id)

    def pending_verification(self) -> list[str]:
        return sorted(self._pending)

    def clear_verification(self, role_id: str, judge_verdict_ref: str) -> None:
        _need(judge_verdict_ref, "judge_verdict_ref")
        if role_id not in self._pending:
            raise LockViolation(f"{role_id} has no substitution awaiting verification")
        self._pending.discard(role_id)

    def check_requirements(self, requirements_sha256: str) -> None:
        if requirements_sha256 != self.requirements_sha256:
            raise LockViolation("the initial requirements are immutable and these differ")

    def to_doc(self) -> dict[str, Any]:
        return {"schema_version": 1, "root_id": self.root_id, "requirements_sha256": self.requirements_sha256,
                "bindings": {r: list(b) for r, b in sorted(self._bindings.items())},
                "substitutions": self.substitutions, "pending_verification": self.pending_verification()}

    def save(self, path: str | Path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".lock-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(self.to_doc(), indent=2, ensure_ascii=False) + "\n")
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    @classmethod
    def load(cls, path: str | Path, *, clock: Callable[[], str] = _now) -> "SessionLock":
        try:
            doc = json.loads(Path(path).read_text(encoding="utf-8"))
            if doc["schema_version"] != 1:
                raise LockViolation(f"unsupported schema_version {doc['schema_version']!r}")
            lock = cls(doc["root_id"], doc["requirements_sha256"], clock=clock)
            for role, (model, effort) in doc["bindings"].items():
                lock.bind(role, model, effort)
            lock.substitutions = list(doc["substitutions"])
            lock._pending = set(doc["pending_verification"])
        except LockViolation:
            raise
        except (OSError, ValueError, KeyError, TypeError) as e:
            raise LockViolation(f"cannot read the session lock {path}: {e!r}") from e
        return lock
