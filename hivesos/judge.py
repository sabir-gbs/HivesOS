# SPDX-License-Identifier: AGPL-3.0-or-later
"""Judge reconciliation: HIVESOS.md section 7.1 step 3 and the verdict enum, runtime eval RT-09.

Two independent audits go in, with the judge's decision on every finding, and one `Reconciliation` comes out. The judge's reasoning is a model's work.
What code checks is that the reconciliation is complete and honest:

- Both required audits are present, came from different invocations, and the judge is a third invocation.
- Every submitted finding is a valid Finding record with exactly one decision from the verdict enum and a rationale. A decision that needs more work
  (`needs-evidence`, `needs-eval-revision`, `needs-remediation`, `escalate`, `blocked`) names the next action.
- A duplicate names the approved finding it repeats, directly or through other duplicates, and the merged finding keeps every source, every evidence
  text and every severity, so provenance and dissent are not lost. A rejected finding is kept with its auditor and rationale. Conflicting evidence
  the judge recorded is kept with the auditor that raised it.
- An approved finding has source evidence.

Any problem makes `ok` false and empties every result: no worker may act on a reconciliation that is not complete, so an unapproved change never
reaches one. Only an `approved` decision puts a finding in `approved`; a finding that is `needs-evidence` or any other waiting decision is `pending`.

Known limits (shortcuts), each with its upgrade path:
- Whether a rejection is right, a duplicate really is one, or a finding is a fact or a hypothesis is the judge's call. Code checks the form, not the substance.
- Finding ids are unique across all audits. The harness assigns them, so a clash is a harness error and blocks.
- The judge's provider is not checked against the auditors' providers here. The spec asks for the opposite provider only where practical, and security
  findings already get that check in `hivesos/security.py`.
- The decisions are plain rows, not Judge verdict records. Writing them to the store as records is the audit loop's job.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from hivesos import schema
from hivesos.store import ID_RE

DECISIONS = ("approved", "rejected", "duplicate", "needs-evidence", "needs-eval-revision", "needs-remediation", "escalate", "blocked")
WAITING = ("needs-evidence", "needs-eval-revision", "needs-remediation", "escalate", "blocked")
REQUIRED = ("opus-auditor", "sol-auditor")
KEYS = {"finding_id", "decision", "rationale", "duplicate_of", "conflicting_evidence", "next_action"}


@dataclass(frozen=True)
class Approved:
    finding_id: str
    severity: str  # the surviving finding's severity
    severities: tuple[str, ...]  # every severity the merged findings carried
    sources: tuple[tuple[str, str], ...]  # (auditor, finding id) of the finding and everything merged into it
    evidence: tuple[str, ...]  # every distinct evidence text


@dataclass(frozen=True)
class Rejected:
    finding_id: str
    auditor: str
    rationale: str


@dataclass(frozen=True)
class Pending:
    finding_id: str
    decision: str
    next_action: str


@dataclass(frozen=True)
class Dissent:
    kind: str  # severity or conflicting-evidence
    finding_id: str
    detail: str


@dataclass(frozen=True)
class Reconciliation:
    ok: bool
    problems: tuple[str, ...]  # sorted, once each
    approved: tuple[Approved, ...]
    rejected: tuple[Rejected, ...]
    duplicates: tuple[tuple[str, str], ...]  # (duplicate, the approved finding it merged into)
    pending: tuple[Pending, ...]
    dissent: tuple[Dissent, ...]

    @property
    def rejected_rows(self) -> list[dict[str, str]]:
        """The rows `release_receipt` takes as `rejected`."""
        return [{"finding_id": r.finding_id, "rationale": r.rationale} for r in self.rejected]


def _blocked(problems: set[str]) -> Reconciliation:
    return Reconciliation(False, tuple(sorted(problems)), (), (), (), (), ())


def _decision_ok(row: object) -> bool:
    return (isinstance(row, dict) and set(row) == KEYS and all(isinstance(row[k], str) for k in ("finding_id", "rationale", "conflicting_evidence", "next_action"))
            and (row["duplicate_of"] is None or isinstance(row["duplicate_of"], str)))


def reconcile(audits: Mapping[str, Sequence[Mapping[str, Any]]], decisions: Sequence[Mapping[str, Any]], *, judge_invocation: str,
              required: Sequence[str] = REQUIRED) -> Reconciliation:
    """Check the judge's `decisions` against the findings in `audits` (auditor role -> Finding records) and build the reconciliation. Never raises for bad data."""
    if not (isinstance(judge_invocation, str) and ID_RE.fullmatch(judge_invocation)):
        raise ValueError("judge_invocation must be an id")
    if not (isinstance(required, (list, tuple)) and required and all(isinstance(r, str) and ID_RE.fullmatch(r) for r in required) and len(set(required)) == len(required)):
        raise ValueError("required is a non-empty list of distinct auditor roles")
    problems: set[str] = set()

    if not isinstance(audits, Mapping):
        problems.add("audits-invalid")
        audits = {}
    problems.update(f"audit-missing:{role}" for role in required if role not in audits)
    found: dict[str, tuple[str, dict[str, Any]]] = {}
    invocations: dict[str, set[str]] = {}
    for role in audits:
        rows = audits[role]
        if not (isinstance(role, str) and ID_RE.fullmatch(role) and isinstance(rows, (list, tuple))):
            problems.add(f"audit-invalid:{role}")
            continue
        for number, rec in enumerate(rows, 1):
            fid = rec.get("finding_id") if isinstance(rec, dict) else None
            label = fid if isinstance(fid, str) and ID_RE.fullmatch(fid) else f"{role}#{number}"
            if schema.validate_record(rec) or rec["record_type"] != "finding":
                problems.add(f"finding-invalid:{label}")
            elif fid in found:
                problems.add(f"finding-id-reused:{fid}")
            else:
                found[fid] = (role, rec)
                if rec["producer_invocation"] is None:
                    problems.add(f"invocation-missing:{fid}")
                else:
                    invocations.setdefault(role, set()).add(rec["producer_invocation"])
    roles = sorted(invocations)
    if any(invocations[a] & invocations[b] for i, a in enumerate(roles) for b in roles[i + 1:]):
        problems.add("audit-not-independent")
    if any(judge_invocation in used for used in invocations.values()):
        problems.add("judge-not-independent")

    decided: dict[str, dict[str, Any]] = {}
    if not isinstance(decisions, (list, tuple)):
        problems.add("decisions-invalid")
        decisions = []
    for number, row in enumerate(decisions, 1):
        if not _decision_ok(row):
            problems.add(f"decision-malformed:{number}")
        elif row["finding_id"] not in found:
            problems.add(f"decision-unknown:{row['finding_id']}")
        elif row["finding_id"] in decided:
            problems.add(f"decision-duplicate:{row['finding_id']}")
        else:
            decided[row["finding_id"]] = row
    for fid in sorted(found):
        row = decided.get(fid)
        if row is None:
            problems.add(f"decision-missing:{fid}")
            continue
        kind = row["decision"]
        if kind not in DECISIONS:
            problems.add(f"decision-invalid:{fid}")
            continue
        if not row["rationale"].strip():
            problems.add(f"rationale-missing:{fid}")
        if kind in WAITING and not row["next_action"].strip():
            problems.add(f"next-action-missing:{fid}")
        if kind == "duplicate" and row["duplicate_of"] is None:
            problems.add(f"duplicate-of-missing:{fid}")
        if kind != "duplicate" and row["duplicate_of"] is not None:
            problems.add(f"duplicate-of-unexpected:{fid}")
        if kind == "approved" and not found[fid][1]["evidence"].strip():
            problems.add(f"approved-without-evidence:{fid}")

    root_of: dict[str, str] = {}  # a duplicate -> the approved finding at the end of its chain
    for fid, row in decided.items():
        if row["decision"] != "duplicate" or row["duplicate_of"] is None:
            continue
        target, seen = row["duplicate_of"], {fid}
        while target not in seen and target in decided and decided[target]["decision"] == "duplicate":
            seen.add(target)
            target = decided[target]["duplicate_of"]
        if target in decided and decided[target]["decision"] == "approved":  # a duplicate in a loop never reaches an approved finding
            root_of[fid] = target
        else:
            problems.add(f"duplicate-target-invalid:{fid}")
    if problems:
        return _blocked(problems)

    groups = {fid: [fid] for fid, row in decided.items() if row["decision"] == "approved"}
    for dup, root in root_of.items():
        groups[root].append(dup)
    approved, dissent = [], []
    for root in sorted(groups):
        members = groups[root]
        severities = {(found[m][0], found[m][1]["severity"]) for m in members}
        approved.append(Approved(root, found[root][1]["severity"], tuple(sorted({s for _, s in severities})), tuple(sorted((found[m][0], m) for m in members)),
                                 tuple(sorted({found[m][1]["evidence"] for m in members}))))
        if len({s for _, s in severities}) > 1:
            dissent.append(Dissent("severity", root, ", ".join(f"{role}={severity}" for role, severity in sorted(severities))))
    dissent += [Dissent("conflicting-evidence", fid, f"{found[fid][0]}: {row['conflicting_evidence']}") for fid, row in decided.items() if row["conflicting_evidence"].strip()]
    return Reconciliation(
        True, (), tuple(approved), tuple(Rejected(fid, found[fid][0], row["rationale"]) for fid, row in sorted(decided.items()) if row["decision"] == "rejected"),
        tuple(sorted(root_of.items())), tuple(Pending(fid, row["decision"], row["next_action"]) for fid, row in sorted(decided.items()) if row["decision"] in WAITING),
        tuple(sorted(dissent, key=lambda d: (d.kind, d.finding_id, d.detail))),
    )
