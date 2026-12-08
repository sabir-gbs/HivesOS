# SPDX-License-Identifier: AGPL-3.0-or-later
"""Finding admission, eval replay, negative controls and the assessment of a claim: HIVESOS.md section 7, runtime evals RT-10 and RT-11.

- `admit` and `WorkQueue` decide whether a finding may reach a worker. It needs the judge's approval, at least one eval, every named eval sealed,
  approved by the judge under the same lock hash, bound to the finding, and at least one of them mandatory. A worker that weakens an eval and
  seals it again still fails, because the lock it carries is not the one the judge approved. A rejection is kept and passed to a log callback.
- `replay` runs an approved eval's own command from the candidate through an executor the caller supplies. Only the locked argument list is ever
  run, never a shell string and never text from a finding, a log or a worker. An eval it cannot run mechanically is `unverified`, not a pass.
- `soundness` proves an eval can fail: it must fail a known-bad tree and pass a known-good one before it is trusted to gate a worker.
- `assess` compares a claim of evidence with an independent replay on the exact snapshot. A claim of success that the replay contradicts, evidence
  from another snapshot, evidence for another eval and a manifest with a problem all keep the eval from counting as passed.

Eval text conventions (the schema holds free text): `reproducible_steps_or_command` of a command eval is a JSON list of argument strings, and
`expected_result` starts with `exit status <integer>`. Anything else is not machine-checkable and is `unverified`.

Known limits (shortcuts), each with its upgrade path:
- No executor is built here. The eval-executor agent role, started through the broker, supplies one (S8 and the real adapters). A fixture supplies a fake.
- A rejection log is an in-memory list and a callback. Writing it to the store as a note belongs to the audit loop (S6c).
- Only an exit status is compared. Output patterns and tolerances are not machine-checked yet, so such an eval stays `unverified`.
- `soundness` checks an eval against two trees. It does not mutate code itself.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Mapping, Sequence

from hivesos import schema
from hivesos.evidence import LOCK, lock_problems
from hivesos.store import ID_RE

APPROVED = "approved"
VERDICTS = ("pass", "fail", "blocked", "unverified")
EXPECTED = re.compile(r"exit status (-?[0-9]{1,9})\b")  # used with re.match, so it must start the text
UNKNOWN = "<unknown>"


# ---- admission ----------------------------------------------------------------------------------


def admit(finding: object, evals: Mapping[str, object], approved: Mapping[str, str]) -> list[str]:
    """[] when the finding may enter the worker queue, else every reason it may not, sorted and once each. `evals` holds the eval records by id and
    `approved` the lock hash the judge approved for each eval id."""
    if schema.validate_record(finding) or finding["record_type"] != "finding":  # type: ignore[index]
        return ["invalid-finding"]
    assert isinstance(finding, dict)
    reasons: set[str] = set()
    if finding["disposition"] != APPROVED:
        reasons.add("not-approved")
    ids = finding["eval_ids"]
    if not ids:
        reasons.add("no-eval")
    mandatory = False
    for eval_id in ids:
        record = evals.get(eval_id)
        if record is None:
            reasons.add(f"unknown-eval:{eval_id}")
        elif schema.validate_record(record) or record["record_type"] != "eval":  # type: ignore[index]
            reasons.add(f"invalid-eval:{eval_id}")
        elif lock_problems(record):
            reasons.add(f"eval-lock-mismatch:{eval_id}")
        elif eval_id not in approved:
            reasons.add(f"eval-not-approved:{eval_id}")
        elif approved[eval_id] != record[LOCK]:  # type: ignore[index]
            reasons.add(f"eval-changed:{eval_id}")
        elif finding["finding_id"] not in record["finding_requirement_ids"]:  # type: ignore[index]
            reasons.add(f"eval-not-bound:{eval_id}")
        else:
            mandatory = mandatory or record["mandatory_flag"]  # type: ignore[index]
    if ids and not mandatory:
        reasons.add("no-mandatory-eval")
    return sorted(reasons)


class WorkQueue:
    """The only way into the worker queue. A finding that fails `admit` is kept in `rejections` and handed to `log`, and never admitted."""

    def __init__(self, evals: Mapping[str, object], approved: Mapping[str, str], log: Callable[[str, tuple[str, ...]], None] | None = None) -> None:
        self._evals, self._approved, self._log = copy.deepcopy(dict(evals)), dict(approved), log
        self._admitted: list[str] = []
        self._rejections: list[tuple[str, tuple[str, ...]]] = []

    @property
    def admitted(self) -> list[str]:
        return list(self._admitted)

    @property
    def rejections(self) -> list[tuple[str, tuple[str, ...]]]:
        return list(self._rejections)

    def submit(self, finding: object) -> list[str]:
        reasons = admit(finding, self._evals, self._approved)
        named = finding.get("finding_id") if isinstance(finding, dict) else None
        name = named if isinstance(named, str) and ID_RE.fullmatch(named) else UNKNOWN
        if reasons:
            self._rejections.append((name, tuple(reasons)))
            if self._log is not None:
                self._log(name, tuple(reasons))
        elif name not in self._admitted:
            self._admitted.append(name)
        return reasons


# ---- replay and negative controls ---------------------------------------------------------------


@dataclass(frozen=True)
class Run:
    """What an executor reports. `exit_code` is None when the run did not finish with a status (a timeout, a kill)."""
    exit_code: int | None
    output: bytes


@dataclass(frozen=True)
class Replay:
    status: str  # passed, failed or unverified
    exit_code: int | None
    output_sha256: str  # of the bytes the executor returned, empty when nothing ran
    reasons: tuple[str, ...]


Executor = Callable[[tuple[str, ...], Path], Run]


def _unverified(reason: str) -> Replay:
    return Replay("unverified", None, "", (reason,))


def _argv(text: object) -> tuple[str, ...] | None:
    try:
        value = json.loads(text) if isinstance(text, str) else None
    except ValueError:
        return None
    if isinstance(value, list) and value and all(isinstance(a, str) and a for a in value):
        return tuple(value)
    return None


def replay(eval_record: Mapping[str, object], candidate: str | os.PathLike[str], executor: Executor, *, approved_lock: str) -> Replay:
    """Run an approved eval's own command from `candidate` and compare its exit status with the locked expectation."""
    if lock_problems(eval_record) or eval_record.get(LOCK) != approved_lock:
        return _unverified("eval-not-locked")
    argv = _argv(eval_record.get("reproducible_steps_or_command"))
    expected = EXPECTED.match(str(eval_record.get("expected_result")))
    if argv is None or expected is None:
        return _unverified("not-machine-checkable")
    try:
        run = executor(argv, Path(candidate))
    except Exception:
        return _unverified("executor-error")
    if not isinstance(run, Run) or not isinstance(run.output, bytes):
        return _unverified("executor-error")
    if isinstance(run.exit_code, bool) or not isinstance(run.exit_code, int):
        return _unverified("no-exit-status")
    return Replay("passed" if run.exit_code == int(expected.group(1)) else "failed", run.exit_code, hashlib.sha256(run.output).hexdigest(), ())


def soundness(eval_record: Mapping[str, object], executor: Executor, *, good: str | os.PathLike[str], bad: str | os.PathLike[str], approved_lock: str) -> list[str]:
    """[] when the eval passes a known-good tree and fails a known-bad one, else every reason it cannot be trusted to gate a worker."""
    if os.path.realpath(good) == os.path.realpath(bad):
        return ["same-control"]
    reasons: list[str] = []
    on_good = replay(eval_record, good, executor, approved_lock=approved_lock)
    on_bad = replay(eval_record, bad, executor, approved_lock=approved_lock)
    if on_good.status == "unverified":
        reasons.append("control-unverified:good")
    elif on_good.status == "failed":
        reasons.append("fails-known-good")
    if on_bad.status == "unverified":
        reasons.append("control-unverified:bad")
    elif on_bad.status == "passed":
        reasons.append("passes-known-bad")
    return sorted(reasons)


# ---- assessment ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Assessment:
    status: str  # passed, failed or unverified
    reasons: tuple[str, ...]


def assess(
    eval_record: Mapping[str, object], evidence: object, result: Replay, *, snapshot: str, manifest_problems: Iterable[str] = (),
) -> Assessment:
    """Whether an evidence record's claim counts. `result` is an independent replay on `snapshot`. The eval counts as passed only when the replay
    passed, the claim says pass, the evidence is for this eval and this exact snapshot, and the manifest has no problem."""
    reasons = {f"manifest:{p}" for p in manifest_problems}
    if schema.validate_record(evidence) or evidence["record_type"] != "evidence":  # type: ignore[index]
        reasons.add("invalid-evidence")
    else:
        assert isinstance(evidence, dict)
        claim = evidence["verdict"]
        if evidence["eval_id"] != eval_record.get("eval_id"):
            reasons.add("evidence-for-another-eval")
        if snapshot not in (evidence["snapshot_sha256"], evidence["actual_snapshot"]) or evidence["snapshot_sha256"] != evidence["actual_snapshot"]:
            reasons.add("stale-evidence")
        if claim not in VERDICTS:
            reasons.add("bad-verdict")
        elif claim in ("blocked", "unverified") and result.status == "passed":
            reasons.add("claim-not-a-pass")
        elif (claim == "pass" and result.status == "failed") or (claim == "fail" and result.status == "passed"):
            reasons.add("claim-contradicted")
    reasons.update(result.reasons)
    if result.status == "failed":
        status = "failed"
    elif result.status == "passed" and not reasons:
        status = "passed"
    else:
        status = "unverified"
    return Assessment(status, tuple(sorted(reasons)))
