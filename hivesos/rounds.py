# SPDX-License-Identifier: AGPL-3.0-or-later
"""Scoring computed in code and the strict round barrier: HIVESOS.md sections 7.1 and 8.1, runtime eval RT-12.

- `total` and `check_total` score ten criteria of 0 to 10 points. The total is computed here, never read from a report, and a reported total that
  differs from its criterion scores is rejected.
- `Plan` is one round's locked plan: the snapshot being closed, the ten-criterion rubric, each approved finding with its mandatory evals, and the
  baseline requirement evals that run whatever the findings.
- `Ledger` holds every round of one root task. A round opens only after the one before it is closed, and closes only when every mandatory eval it
  owns, and every eval of an earlier round, passed on that round's own snapshot, the judge approved and the scores are valid. Round 3 also needs 100.
  A regression of an earlier round's eval reopens that round, voids every later round and invalidates their evidence, and nothing advances until the
  reopened round is rebased on a new candidate and verified again.

Known limits (shortcuts), each with its upgrade path:
- The judge's approval is a verdict id the caller supplies. Checking that the verdict exists and judged this snapshot is the audit loop's job (S6d).
- The ledger lives in memory. Persisting it as store events and rebuilding it after a restart is the audit loop's job (S6d).
- A round with findings may close on the snapshot of the round before. Nothing here knows whether remediation changed anything.
- Only the sum of the ten scores is checked. Whether each score has evidence behind it is the judge's reading, not a rule this module can apply.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Mapping, Sequence

from hivesos.store import ID_RE
from hivesos.workspace import SHA256

CRITERIA = 10
TOP_SCORE = 10
LAST_ROUND = 3
STATUSES = ("passed", "failed", "blocked", "unverified")


# ---- scoring ------------------------------------------------------------------------------------


def total(scores: object) -> int:
    """The sum of ten scores. Raises ValueError unless there are exactly ten criteria, each with a whole number from 0 to 10."""
    if not isinstance(scores, dict) or len(scores) != CRITERIA:
        raise ValueError(f"exactly {CRITERIA} criteria are scored")
    for name, score in scores.items():
        if not (isinstance(name, str) and ID_RE.fullmatch(name)):
            raise ValueError("a criterion needs a valid id")
        if isinstance(score, bool) or not isinstance(score, int) or not 0 <= score <= TOP_SCORE:
            raise ValueError(f"a score is a whole number from 0 to {TOP_SCORE}")
    return sum(scores.values())


def check_total(scores: object, reported: object, *, rubric: Sequence[str] | None = None) -> list[str]:
    """[] when the scores are valid (for the rubric, when given) and the reported total is their sum, else `scores-invalid` or `total-mismatch`."""
    try:
        computed = total(scores)
    except ValueError:
        return ["scores-invalid"]
    if rubric is not None and set(scores) != set(rubric):  # type: ignore[arg-type]
        return ["scores-invalid"]
    return [] if isinstance(reported, int) and not isinstance(reported, bool) and reported == computed else ["total-mismatch"]


# ---- the plan -----------------------------------------------------------------------------------


def _ids(values: object, what: str) -> tuple[str, ...]:
    if isinstance(values, str) or not isinstance(values, (tuple, list)):
        raise ValueError(f"{what} must be a list of ids")
    if not all(isinstance(v, str) and ID_RE.fullmatch(v) for v in values) or len(set(values)) != len(values):
        raise ValueError(f"{what} must be distinct valid ids")
    return tuple(values)


@dataclass(frozen=True)
class Plan:
    number: int
    snapshot: str  # SHA-256 of the candidate this round closes
    rubric: tuple[str, ...]  # the ten criterion ids, locked before auditing
    findings: Mapping[str, tuple[str, ...]]  # approved finding id -> its mandatory eval ids
    baseline: tuple[str, ...] = ()  # requirement evals that run whatever the findings

    def __post_init__(self) -> None:
        if isinstance(self.number, bool) or not isinstance(self.number, int) or not 1 <= self.number <= LAST_ROUND:
            raise ValueError(f"a round is 1 to {LAST_ROUND}")
        if not (isinstance(self.snapshot, str) and SHA256.fullmatch(self.snapshot)):
            raise ValueError("the snapshot must be a SHA-256 hex digest")
        rubric = _ids(self.rubric, "the rubric")
        if len(rubric) != CRITERIA:
            raise ValueError(f"the rubric has exactly {CRITERIA} criteria")
        baseline = _ids(self.baseline, "the baseline")
        findings = {}
        if not isinstance(self.findings, Mapping):
            raise ValueError("findings must map a finding id to its evals")
        for finding, evals in self.findings.items():
            _ids([finding], "a finding id")
            findings[finding] = _ids(evals, "a finding's evals")
            if not findings[finding]:
                raise ValueError("an approved finding needs at least one mandatory eval")
            if set(findings[finding]) & set(baseline):
                raise ValueError("an eval is either a finding's eval or a baseline eval")
        object.__setattr__(self, "rubric", rubric)
        object.__setattr__(self, "baseline", baseline)
        object.__setattr__(self, "findings", MappingProxyType(findings))


@dataclass(frozen=True)
class Reopening:
    round: int  # the round that is open again
    voided: tuple[int, ...]  # later rounds that no longer exist
    invalidated: tuple[str, ...]  # evals whose evidence was thrown away


@dataclass(frozen=True)
class RoundView:
    """A read-only copy of one round for a receipt."""
    number: int
    snapshot: str
    closed: bool
    findings: Mapping[str, tuple[str, ...]]
    baseline: tuple[str, ...]
    initial: Mapping[str, int] | None
    final: Mapping[str, int] | None
    verdict: str | None


@dataclass
class _Round:
    plan: Plan
    findings: dict[str, tuple[str, ...]]
    closed: bool = False
    needs_rebase: bool = False
    initial: dict[str, int] | None = None
    final: dict[str, int] | None = None
    verdict: str | None = None

    def own(self) -> set[str]:
        return {e for evals in self.findings.values() for e in evals} | set(self.plan.baseline)


# ---- the ledger ---------------------------------------------------------------------------------


class Ledger:
    def __init__(self, root_id: str) -> None:
        if not (isinstance(root_id, str) and ID_RE.fullmatch(root_id)):
            raise ValueError("a ledger needs a valid root id")
        self.root_id = root_id
        self._rounds: dict[int, _Round] = {}
        self._results: dict[tuple[str, str], str] = {}  # (eval id, snapshot) -> status
        self._rubric: tuple[str, ...] | None = None

    # reading
    def rounds(self) -> list[int]:
        return sorted(self._rounds)

    def closed(self, number: int) -> bool:
        return number in self._rounds and self._rounds[number].closed

    def initial(self, number: int) -> dict[str, int] | None:
        return dict(self._rounds[number].initial) if number in self._rounds and self._rounds[number].initial else None

    def final(self, number: int) -> dict[str, int] | None:
        return dict(self._rounds[number].final) if number in self._rounds and self._rounds[number].final else None

    def view(self, number: int) -> RoundView | None:
        if number not in self._rounds:
            return None
        r = self._rounds[number]
        return RoundView(number, r.plan.snapshot, r.closed, MappingProxyType({k: tuple(v) for k, v in r.findings.items()}), r.plan.baseline,
                         MappingProxyType(dict(r.initial)) if r.initial else None, MappingProxyType(dict(r.final)) if r.final else None, r.verdict)

    def result(self, eval_id: str, snapshot: str) -> str | None:
        """The status recorded for an eval on a snapshot, or None."""
        return self._results.get((eval_id, snapshot))

    def inherited(self, number: int) -> set[str]:
        """Every eval of the rounds before `number`, which must stay green on this round's snapshot."""
        return {e for n, r in self._rounds.items() if n < number for e in r.own()}

    def _used(self) -> tuple[set[str], set[str]]:
        """(finding eval ids, baseline eval ids) of every round that exists."""
        finding_evals = {e for r in self._rounds.values() for evals in r.findings.values() for e in evals}
        return finding_evals, {e for r in self._rounds.values() for e in r.plan.baseline}

    # opening
    def open_round(self, plan: Plan) -> list[str]:
        if not isinstance(plan, Plan):
            raise TypeError("open_round takes a Plan")
        if plan.number in self._rounds:
            return ["round-exists"]
        if plan.number > 1 and not self.closed(plan.number - 1):
            return ["previous-round-open"]
        reasons: list[str] = []
        if self._rubric is not None and plan.rubric != self._rubric:
            reasons.append("rubric-changed")
        finding_evals, baseline_evals = self._used()
        seen_findings = {f for r in self._rounds.values() for f in r.findings}
        reasons += [f"duplicate-finding:{f}" for f in plan.findings if f in seen_findings]
        reasons += [f"eval-reused:{e}" for evals in plan.findings.values() for e in evals if e in finding_evals | baseline_evals]
        reasons += [f"eval-reused:{e}" for e in plan.baseline if e in finding_evals]
        if reasons:
            return sorted(set(reasons))
        self._rounds[plan.number] = _Round(plan, dict(plan.findings))
        self._rubric = plan.rubric
        return []

    def add_finding(self, number: int, finding_id: str, eval_ids: Sequence[str]) -> list[str]:
        """A finding found while the round is open, such as a regression. It must pass before the round can close."""
        _ids([finding_id], "a finding id")
        evals = _ids(eval_ids, "a finding's evals")
        if not evals:
            raise ValueError("an approved finding needs at least one mandatory eval")
        if number not in self._rounds:
            return ["round-not-open"]
        state = self._rounds[number]
        if state.closed:
            return ["round-closed"]
        finding_evals, baseline_evals = self._used()
        reasons = {f"eval-reused:{e}" for e in evals if e in finding_evals | baseline_evals}
        if any(finding_id in r.findings for r in self._rounds.values()):
            reasons.add(f"duplicate-finding:{finding_id}")
        if reasons:
            return sorted(reasons)
        state.findings[finding_id] = evals
        return []

    # results
    def record(self, eval_id: str, snapshot: str, status: str) -> None:
        """The independent verifier's result for an eval on a snapshot. A later result for the same pair replaces the earlier one."""
        if not (isinstance(eval_id, str) and ID_RE.fullmatch(eval_id)) or not (isinstance(snapshot, str) and SHA256.fullmatch(snapshot)) or status not in STATUSES:
            raise ValueError("a result needs a valid eval id, a SHA-256 snapshot and one of " + ", ".join(STATUSES))
        self._results[(eval_id, snapshot)] = status

    def _eval_problems(self, number: int) -> list[str]:
        state = self._rounds[number]
        problems = []
        for eval_id in state.own() | self.inherited(number):
            status = self._results.get((eval_id, state.plan.snapshot))
            if status is None:
                other = any(e == eval_id for (e, _s) in self._results)
                problems.append(f"eval-{'stale' if other else 'missing'}:{eval_id}")
            elif status != "passed":
                problems.append(f"eval-{status}:{eval_id}")
        return problems

    # scores and closure
    def record_initial(self, number: int, scores: object, reported_total: object) -> list[str]:
        if number not in self._rounds:
            return ["round-not-open"]
        if self._rounds[number].closed:
            return ["round-closed"]
        reasons = check_total(scores, reported_total, rubric=self._rounds[number].plan.rubric)
        if not reasons:
            self._rounds[number].initial = dict(scores)  # type: ignore[call-overload]
        return reasons

    def close(self, number: int, *, scores: object, reported_total: object, judge_verdict: str | None) -> list[str]:
        """[] and the round is closed, or every reason it cannot be, sorted and once each."""
        if number not in self._rounds:
            return ["round-not-open"]
        state = self._rounds[number]
        if state.closed:
            return ["round-closed"]
        if state.needs_rebase:
            return ["needs-rebase"]
        reasons = set(self._eval_problems(number))
        if not (state.own() | self.inherited(number)):
            reasons.add("no-mandatory-evals")
        if not (isinstance(judge_verdict, str) and ID_RE.fullmatch(judge_verdict)):
            reasons.add("no-judge-approval")
        score_problems = check_total(scores, reported_total, rubric=state.plan.rubric)
        reasons.update(score_problems)
        if number == LAST_ROUND and not score_problems and total(scores) < CRITERIA * TOP_SCORE:
            reasons.add("score-below-100")
        if reasons:
            return sorted(reasons)
        state.closed, state.final, state.verdict = True, dict(scores), judge_verdict  # type: ignore[call-overload]
        return []

    # regressions
    def report_regression(self, eval_id: str, snapshot: str) -> Reopening:
        """An eval fails on a newer snapshot. If its round was closed, that round reopens, every later round is voided and the evidence gathered at
        or after it is invalidated. A failure in a round that is still open only fails that round."""
        owners = [n for n, r in sorted(self._rounds.items()) if eval_id in r.own()]
        if not owners:
            raise ValueError(f"no round plans the eval {eval_id!r}")
        owner = owners[0]  # the round that planned it first: later rounds only list it again
        self.record(eval_id, snapshot, "failed")  # validates the snapshot
        if not self._rounds[owner].closed:
            return Reopening(owner, (), ())
        voided = tuple(n for n in sorted(self._rounds) if n > owner)
        snapshots = {self._rounds[n].plan.snapshot for n in self._rounds if n >= owner}
        invalidated = sorted({e for (e, s) in self._results if s in snapshots})
        self._results = {k: v for k, v in self._results.items() if k[1] not in snapshots}
        for n in voided:
            del self._rounds[n]
        state = self._rounds[owner]
        state.closed, state.needs_rebase, state.final, state.verdict = False, True, None, None
        return Reopening(owner, voided, tuple(invalidated))

    def rebase(self, number: int, snapshot: str) -> list[str]:
        """Point a reopened round at the new candidate that fixes the regression. Its evals must pass on it before it can close."""
        if number not in self._rounds:
            return ["round-not-open"]
        state = self._rounds[number]
        if not state.needs_rebase:
            return ["not-reopened"]
        if snapshot == state.plan.snapshot:
            return ["snapshot-unchanged"]
        state.plan, state.needs_rebase = replace(state.plan, snapshot=snapshot), False  # a Plan refuses a snapshot that is not a SHA-256 digest
        return []
