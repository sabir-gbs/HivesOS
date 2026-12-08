# Security triggers: a sensitivity check fails closed, and the policy guards itself

Date: 2026-12-04. Stage S6e, runtime eval RT-24 on fixtures. Code: `hivesos/security.py`, `policies/security-triggers.json`. Tests: `tests/test_security.py`.

## Trap

Deciding whether a change needs a security review looks like a simple filter: match the changed paths against a list and review on a hit. Five things go wrong:

- The check cannot read its policy, or the diff, or crashes. The easy code returns "not sensitive", so a broken check lets a risky change skip review.
- A change to the policy file itself is not itself a trigger, so one edit can remove every other trigger and the next change passes.
- A content pattern applied to every file matches a risky word in a document and floods the owner with noise, so people stop reading the gate.
- A narrower regular expression cannot be proved narrower, so a rewritten pattern silently loosens the policy.
- A security review of an older snapshot, or a blocked reviewer, is read as "reviewed", or another role steps in for the missing one.

## Why the obvious fix was wrong

Section 7.5 requires the decision to be made by code, never by a model, and the review to cover the exact final snapshot. A check that returns `False` on error decides in favor of the change. A model that stands in for an unavailable reviewer decides who reviews. Both break the rule that an unavailable required reviewer is `BLOCKED`.

## Working approach

1. The policy is a file of triggers. Each has path globs and content patterns, and each content pattern lists the code-file globs it applies to. A documentation typo that names `shell=True` never matches.
2. `load_policy` refuses anything unclear with a fixed reason (`policy-invalid:<field>`, `policy-missing`, `policy-unreadable`) and requires one trigger that matches `policies/security-triggers.json`, so the policy always guards itself.
3. `check` never raises. A missing, unreadable or invalid policy, an unreadable diff and a crash each return `sensitive=True` with the reason recorded and no policy hash claimed. A mark by the owner, an auditor or a judge also makes a change sensitive.
4. `loosening` compares two policies and reports a removed trigger, path, pattern or narrower scope. A pattern whose text is gone counts as narrowed. `loosening_problems` refuses it unless the new policy's file hash is in the owner's approved set. An approval of the old hash does not carry over.
5. `review_gate` needs a completed `security-auditor` review of the exact snapshot besides completed `opus-auditor` and `sol-auditor` reviews. A review of another snapshot is `stale`, a blocked one is `blocked`, and no other role is accepted.
6. `adjudicator_for` and `check_adjudication` read each role's provider from the registry and refuse a judge of the reviewer's own provider.
7. `release_receipt` takes the check, the reviews and the security findings. It records each match, review, the policy hash, the final snapshot, the gate result and the closure of each finding. A missing or stale review, a blocked reviewer or an open critical or high finding makes the receipt `blocked`. With no check the receipt is `incomplete`: an absent check is never read as "not sensitive".

## Rules that came out of it

- A check that guards a release fails closed. Test each failure path and assert the reason, not only the flag.
- A policy that controls review must be matched by itself, and a loosening needs approval of that exact hash.
- Scope every content pattern to the files where it means something.
- Where regular expressions cannot be compared, treat any change as loosening and ask the owner.
- A blocked reviewer is reported as blocked. A review of an older snapshot is stale, even if the old review was blocked.
- Mutants found real gaps: a non-string pattern would have crashed the loader with a `TypeError` instead of a `PolicyError`, and a diff of non-UTF-8 bytes would have raised. Both now have tests.

## Proof

- 56 tests in `tests/test_security.py` and 17 more in `tests/test_receipt.py`: 954 in all, OK on macOS (3.15). `specgen --check` exits 0.
- Mutation check in a scratch copy: 102 of 104 killed. Two equivalent mutants are set aside: a diff context of one line (context lines are filtered out anyway) and the order of the two judge roles (they have different providers, so the result is the same).
- Receipt security section: 52 of 52 mutants killed. They found weak checks of a hand-built `Check` (a non-boolean flag, a list in place of a tuple, an empty pattern, an unknown kind) and a status field that was never asserted, now covered.
- RT-24 fixtures: a lease or adapter edit matches; a documentation typo does not; a missing policy, a bad diff and a crash fail closed; a loosening without the owner's approval of that hash is refused; a missing, stale or blocked `security-auditor` review blocks release.

## Not done here

- Nothing yet runs the check on a real snapshot diff or launches the reviewers. The audit loop supplies the check, the reviews and the findings.
- `policies/security-triggers.json` is a draft for the owner to review. The spec categories are covered, but the patterns are a starting set.
- Matching is by glob and regular expression on changed lines. It does not parse code, so a risky call built from pieces is not seen. The `security-auditor` review is the second line.
