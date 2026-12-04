# Judge reconciliation: a reconciliation with a gap approves nothing

Date: 2026-12-04. Stage S6g, runtime eval RT-09 on fixtures. Code: `hivesos/judge.py`. Tests: `tests/test_judge.py`.

## Trap

The judge step is the one place where two audits become one list of work. It is a model's job, so its output looks authoritative. Five things go wrong:

- A finding is dropped with no decision, or decided twice, and nobody notices because the list "looks complete".
- Two auditors report the same defect and the merge keeps one source, so the second audit's independent confirmation is lost.
- A rejection or a disagreement vanishes. Only the approved list survives, and the next round cannot see what was refused or why.
- The judge, or one auditor, ran in the same invocation as another, so "independent" audits share one context.
- A half-reconciled audit is used anyway: a worker starts on a finding whose decision is still `needs-evidence`.

## Why the obvious fix was wrong

Asking the judge to be careful does not help, because the failure is silent. Section 7.1 says no worker acts on an unapproved change and that the judge preserves dissent and provenance. Both are structural properties that code can check, even though whether a rejection is correct is the judge's call.

## Working approach

1. `reconcile(audits, decisions, judge_invocation=...)` checks the form of the judge's decisions against the findings in both audits. It never raises for bad data.
2. Completeness: both required audits are present, every finding is a valid Finding record and has exactly one decision from the verdict enum with a rationale. A decision that needs more work (`needs-evidence`, `needs-eval-revision`, `needs-remediation`, `escalate`, `blocked`) names its next action.
3. Independence: the audits come from different invocations, the judge is a third one, and a finding with no producer invocation cannot prove either.
4. Duplicates: a duplicate names an approved finding, directly or through other duplicates. A loop, a missing target or a rejected target is a problem. The merged finding keeps every source `(auditor, id)`, every evidence text and every severity. A severity disagreement is recorded as dissent.
5. Rejections and conflicting evidence are kept with their auditor and rationale. Rejections come out as the rows `release_receipt` takes.
6. Any problem empties every result. `approved` holds only findings the judge approved, so a worker cannot act on an unreconciled audit, and a pending finding never reaches one.

## Rules that came out of it

- A structural check beats a request for care: make the completeness of a model's output something code verifies.
- Fail closed on the whole result: a partial reconciliation is not a smaller correct one.
- Keep provenance and dissent as data, not prose, so a later round can read it.
- Test results that come out of sets and dicts with an input order that is not the sorted order, and with enough items that a missing sort shows (four severities, not two).
- Assert the exact problem list for a single-fault case. A test that only checks `assertIn` hides a second, spurious problem.
- Mutants found redundant code, now deleted: two `sorted` calls over data that is sorted later, a clause in the chain loop that changed no result, and a `target not in seen` in a final check that the approved-decision test already implies.
- Two mutants hang the chain loop when the seen-set is not kept. A hang counts as detected, and the three-cycle test is what produces it.

## Proof

- 38 tests in `tests/test_judge.py`: 1038 in all, OK on macOS (3.15). `specgen --check` exits 0.
- Mutation check in a scratch copy: 82 of 82 detected, two of them by timeout.
- RT-09 fixture: two audits with a duplicate root cause, real defects and false positives. The duplicate is merged with both sources and both evidence texts, the false positive is rejected with its rationale, an unsupported item waits with its next action, the severity disagreement is kept as dissent, and the approved list holds only approved findings.

## Not done here

- Nothing calls `reconcile` yet. The audit loop passes the audits and the judge's rows.
- The judge's provider is not compared with the auditors' providers here. The spec asks for the opposite provider only where practical, and security findings already get that check in `hivesos/security.py`.
- The decisions are plain rows. Writing them as Judge verdict records in the store is the audit loop's job.
