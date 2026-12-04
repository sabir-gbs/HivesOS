# SPDX-License-Identifier: AGPL-3.0-or-later
"""The release gate and the immutable release receipt: HIVESOS.md sections 7.1 and 8.1, runtime evals RT-13 and RT-20.

`release_receipt` reads a round ledger and returns one `Receipt`: canonical bytes and their SHA-256. The same inputs always give the same bytes,
so a receipt is reproducible, and a caller gets a fresh copy of the record each time, so it cannot be edited in place.

The status is `blocked` when a mandatory eval failed on the final snapshot, a mandatory or critical finding is unresolved, a security-sensitive change lacks
a completed `security-auditor` review besides both primary auditors on the final snapshot, or a critical or high security finding is open, `incomplete` when anything
needed is missing or unverified (an open round, an eval with no passing result on the final snapshot, no mandatory eval at all, a final score below
100, no judge verdict, a manifest with a problem or no manifest), and `accepted` only when none of that applies. A high rubric score never outweighs a
failing or unverified mandatory eval, and zero mandatory evals is unverified, never a pass. `accepted` is specification acceptance: the receipt always
says that nothing was deployed and that production authorization is the owner's.

Every count is computed here from the ledger. Each unique mandatory eval is counted once on the exact final snapshot, so retries do not inflate it.

Known limits (shortcuts), each with its upgrade path:
- Platforms, auth modes, substitutions, runtime limits, rationales and risks are recorded as the caller gives them. Reading them from the store,
  the auth reader and the model catalog is the audit loop's job.
- The security section (HIVESOS.md section 7.5 item 5) is built from a `Check`, the reviews and the security findings the caller passes. Running
  the check on the snapshot diff and the reviewers is the audit loop's job. With no check the receipt is `incomplete`, never `accepted`.
- The receipt is bytes in memory. Writing it to disk and the store, and signing it, are later work.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from hivesos.evidence import canonical, digest
from hivesos.rounds import CRITERIA, LAST_ROUND, STATUSES, TOP_SCORE, Ledger, total
from hivesos.security import Check, Match, Review, check_reviews, review_gate
from hivesos.store import ID_RE
from hivesos.workspace import SHA256

VERSION = 1
SEVERITIES = ("critical", "high", "medium", "low")
BLOCKING = ("critical", "high")  # an open security finding of these severities blocks acceptance (section 7.5 item 5)
TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")


@dataclass(frozen=True)
class Receipt:
    body: bytes  # the canonical JSON of the record
    digest: str  # SHA-256 of the body

    def record(self) -> dict[str, Any]:
        """A fresh copy of the record on every call."""
        return json.loads(self.body.decode("utf-8"))  # type: ignore[no-any-return]


def verify_receipt(body: object, claimed: object) -> bool:
    return isinstance(body, bytes) and hashlib.sha256(body).hexdigest() == claimed


# ---- inputs -------------------------------------------------------------------------------------


def _text(value: object, what: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{what} must be non-empty text")
    return value


def _texts(values: object, what: str) -> list[str]:
    if not isinstance(values, (list, tuple)):
        raise ValueError(f"{what} must be a list of text")
    return [_text(v, what) for v in values]


def _rows(values: object, what: str, keys: Sequence[str]) -> list[dict[str, str]]:
    if not isinstance(values, (list, tuple)):
        raise ValueError(f"{what} must be a list")
    rows = []
    for row in values:
        if not isinstance(row, dict) or set(row) != set(keys):
            raise ValueError(f"every {what} row needs exactly " + ", ".join(keys))
        rows.append({k: _text(row[k], what) for k in keys})
    return sorted(rows, key=lambda r: tuple(r[k] for k in keys))


def _finding_rows(values: object, what: str) -> list[dict[str, str]]:
    rows = _rows(values, what, ("finding_id", "rationale"))
    for row in rows:
        if not ID_RE.fullmatch(row["finding_id"]):
            raise ValueError(f"{what} needs a valid finding id")
    return rows


def _mapping(values: object, what: str) -> Mapping[Any, Any]:
    if values is None:
        return {}
    if not isinstance(values, Mapping):
        raise ValueError(f"{what} must be a mapping")
    return values


def _security_check(value: object) -> Check | None:
    if value is None:
        return None
    if not isinstance(value, Check):
        raise ValueError("security_check must be a Check")
    hash_ok = value.policy_sha256 is None or (isinstance(value.policy_sha256, str) and SHA256.fullmatch(value.policy_sha256) is not None)
    shape_ok = (isinstance(value.sensitive, bool) and isinstance(value.matches, tuple) and isinstance(value.reasons, tuple)
                and all(isinstance(m, Match) and all(isinstance(x, str) and x for x in (m.trigger, m.category, m.path, m.pattern)) and m.kind in ("path", "content") for m in value.matches)
                and all(isinstance(r, str) and r for r in value.reasons))
    if not (hash_ok and shape_ok) or not (value.sensitive or not (value.matches or value.reasons)):
        raise ValueError("security_check is malformed or contradicts itself")
    return value


def _security_findings(values: object) -> list[dict[str, Any]]:
    if not isinstance(values, (list, tuple)):
        raise ValueError("security findings must be a list")
    rows = []
    for row in values:
        if not isinstance(row, dict) or set(row) != {"finding_id", "severity", "closed"} or not isinstance(row["closed"], bool):
            raise ValueError("every security finding needs finding_id, severity and a boolean closed")
        if not (isinstance(row["finding_id"], str) and ID_RE.fullmatch(row["finding_id"])) or row["severity"] not in SEVERITIES:
            raise ValueError("a security finding needs a valid id and a severity of " + ", ".join(SEVERITIES))
        rows.append(row)
    if len({r["finding_id"] for r in rows}) != len(rows):
        raise ValueError("a security finding id appears once")
    return sorted(rows, key=lambda r: r["finding_id"])


# ---- the receipt --------------------------------------------------------------------------------


def release_receipt(
    ledger: Ledger, *, manifests: Mapping[int, str], created_at: str, manifest_problems: Sequence[str] = (), unresolved: Sequence[Mapping[str, object]] = (),
    rejected: Sequence[Mapping[str, str]] = (), deferred: Sequence[Mapping[str, str]] = (), substitutions: Sequence[Mapping[str, str]] = (),
    platform_results: Mapping[str, Mapping[str, str]] | None = None, auth_modes: Mapping[str, str] | None = None,
    runtime_limits: Mapping[str, int | str] | None = None, risks: Sequence[str] = (),
    security_check: Check | None = None, security_reviews: Sequence[Review] = (), security_findings: Sequence[Mapping[str, object]] = (),
) -> Receipt:
    """The receipt for one root task. `manifests` maps a round to the hash of its evidence manifest and `manifest_problems` are the verifier's reasons
    for the final manifest. `unresolved` rows are {finding_id, severity, mandatory}. `security_check` is the result of the trigger check on the final
    diff, `security_reviews` the reviews of the sensitive change and `security_findings` rows of {finding_id, severity, closed}."""
    if not isinstance(ledger, Ledger):
        raise TypeError("release_receipt takes a Ledger")
    if not (isinstance(created_at, str) and TIMESTAMP.fullmatch(created_at)):
        raise ValueError("created_at must be a UTC time such as 2026-12-05T09:00:00Z")
    if not isinstance(manifests, Mapping):
        raise ValueError("manifests must be a mapping")
    for number, value in manifests.items():
        if isinstance(number, bool) or not isinstance(number, int) or not 1 <= number <= LAST_ROUND or not (isinstance(value, str) and SHA256.fullmatch(value)):
            raise ValueError("manifests map a round (1 to 3) to a SHA-256 hash")
    problems = _texts(manifest_problems, "a manifest problem")
    open_findings = []
    if not isinstance(unresolved, (list, tuple)):
        raise ValueError("unresolved must be a list")
    for row in unresolved:
        if not isinstance(row, dict) or set(row) != {"finding_id", "severity", "mandatory"} or not isinstance(row["mandatory"], bool):
            raise ValueError("every unresolved row needs finding_id, severity and a boolean mandatory")
        if not (isinstance(row["finding_id"], str) and ID_RE.fullmatch(row["finding_id"])):
            raise ValueError("an unresolved finding needs a valid id")
        open_findings.append((row["finding_id"], _text(row["severity"], "a severity"), row["mandatory"]))
    rejected_rows, deferred_rows = _finding_rows(rejected, "a rejected finding"), _finding_rows(deferred, "a deferred finding")
    substitution_rows = _rows(substitutions, "a substitution", ("role", "requested", "actual", "reason"))
    limits = {_text(k, "a limit name"): v for k, v in _mapping(runtime_limits, "runtime limits").items()}
    for value in limits.values():
        if isinstance(value, bool) or not isinstance(value, (int, str)) or value == "":
            raise ValueError("a runtime limit is a whole number or non-empty text")
    modes = {_text(k, "a provider"): _text(v, "an auth mode") for k, v in _mapping(auth_modes, "auth modes").items()}
    platforms_in = {_text(k, "a platform"): {} for k in _mapping(platform_results, "platform results")}
    for platform, results in _mapping(platform_results, "platform results").items():
        for eval_id, status in _mapping(results, "a platform's results").items():
            if not (isinstance(eval_id, str) and ID_RE.fullmatch(eval_id)) or status not in STATUSES:
                raise ValueError("a platform result is an eval id and one of " + ", ".join(STATUSES))
            platforms_in[platform][eval_id] = status
    risk_list = _texts(risks, "a risk")
    sec_check = _security_check(security_check)
    check_reviews(security_reviews)
    sec_findings = _security_findings(security_findings)

    views = [v for v in (ledger.view(n) for n in range(1, LAST_ROUND + 1)) if v is not None]
    final = views[-1] if views else None
    blocked: list[str] = []
    incomplete: list[str] = []
    incomplete += [f"round-open:{n}" for n in range(1, LAST_ROUND + 1) if not ledger.closed(n)]
    incomplete += [f"no-manifest:{v.number}" for v in views if v.number not in manifests]
    incomplete += [f"manifest:{p}" for p in problems]

    evals = sorted({e for v in views for ids in v.findings.values() for e in ids} | {e for v in views for e in v.baseline})
    status_of = {e: (ledger.result(e, final.snapshot) if final else None) for e in evals}
    counts = {"passed": 0, "failed": 0, "blocked": 0, "unverified": 0}
    for e in evals:
        status = status_of[e] or "unverified"
        counts[status] += 1
        if status == "failed":
            blocked.append(f"eval-failed:{e}")
        elif status != "passed":
            incomplete.append(f"eval-{status}:{e}")
    if not evals:
        incomplete.append("no-mandatory-evals")

    if final is not None and final.closed:
        if final.verdict is None:
            incomplete.append("no-judge-verdict")
        if final.final is None or total(dict(final.final)) < CRITERIA * TOP_SCORE:
            incomplete.append("score-below-100")

    approved = sorted({f for v in views for f in v.findings})
    closed_findings = [f for f in approved if all(status_of.get(e) == "passed" for v in views for e in v.findings.get(f, ()))]
    minor = []
    for finding_id, severity, mandatory in open_findings:
        if mandatory or severity == "critical":
            blocked.append(f"unresolved-finding:{finding_id}")
        else:
            minor.append(finding_id)

    gate = review_gate(sec_check, security_reviews, snapshot=final.snapshot) if sec_check is not None and final is not None else None
    if sec_check is None:
        incomplete.append("security-check-missing")
    if gate is not None:
        blocked += [f"security:{r}" for r in gate.reasons]
    for row in sec_findings:
        if row["closed"]:
            continue
        if row["severity"] in BLOCKING:
            blocked.append(f"security-finding-open:{row['finding_id']}")
        else:
            minor.append(row["finding_id"])

    reasons = sorted(set(blocked) | set(incomplete))
    status = "blocked" if blocked else "incomplete" if incomplete else "accepted"
    every = set(evals)
    record = {
        "receipt_version": VERSION, "root_id": ledger.root_id, "created_at": created_at, "status": status, "reasons": reasons,
        "deployment": "not-performed", "production_authorization": "owner-required",
        "final_snapshot": final.snapshot if final else None,
        "manifests": {str(v.number): manifests[v.number] for v in views if v.number in manifests},
        "rounds": [
            {
                "round": v.number, "snapshot": v.snapshot, "closed": v.closed, "findings": sorted(v.findings), "judge_verdict": v.verdict,
                "initial_scores": dict(v.initial) if v.initial else None, "initial_total": total(dict(v.initial)) if v.initial else None,
                "final_scores": dict(v.final) if v.final else None, "final_total": total(dict(v.final)) if v.final else None,
            }
            for v in views
        ],
        "judge_verdicts": sorted({v.verdict for v in views if v.verdict}),
        "findings": {"approved": len(approved), "closed": len(closed_findings), "summary": f"{len(closed_findings)}/{len(approved)} findings"},
        "evals": {"denominator": len(evals), **counts},
        "platforms": sorted(p for p, results in platforms_in.items() if every and all(results.get(e) == "passed" for e in every)),
        "auth_modes": modes, "runtime_limits": limits, "substitutions": substitution_rows,
        "rejected_findings": rejected_rows, "deferred_findings": deferred_rows,
        "unresolved_risks": sorted(set(risk_list) | set(minor)),
        "security": {
            "checked": sec_check is not None, "sensitive": sec_check.sensitive if sec_check else None,
            "policy_sha256": sec_check.policy_sha256 if sec_check else None, "check_reasons": list(sec_check.reasons) if sec_check else [],
            "matches": [{"trigger": m.trigger, "category": m.category, "path": m.path, "kind": m.kind, "pattern": m.pattern} for m in sec_check.matches] if sec_check else [],
            "snapshot": final.snapshot if final else None, "gate": gate.status if gate else None, "gate_reasons": list(gate.reasons) if gate else [],
            "reviews": sorted(({"role": r.role, "invocation": r.invocation, "snapshot": r.snapshot, "status": r.status} for r in security_reviews),
                              key=lambda r: (r["role"], r["invocation"], r["snapshot"], r["status"])),
            "findings": sec_findings,
        },
    }
    return Receipt(canonical(record), digest(record))
