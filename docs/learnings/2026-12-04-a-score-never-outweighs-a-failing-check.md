# The release gate: a score never outweighs a failing or unverified check, and zero is not a pass

Date: 2026-12-04. Stage S6d, runtime evals RT-13 and RT-20 on fixtures. Code: `hivesos/receipt.py`, plus `Ledger.view` in `hivesos/rounds.py`. Tests: `tests/test_receipt.py`, `ViewTests` in `tests/test_rounds.py`.

## Trap

A release decision built from the rubric score looks natural: ten criteria, 100 points, ship at 100. Five things go wrong:

- A high score hides a failing mandatory eval. The score is a judgment, the eval is a fact.
- "No failures" is read as a pass when there were no checks at all. A denominator of zero proves nothing.
- A computed closure rate of 0 of 0 reads as 100 percent.
- The count of evals includes retries, so a flaky eval that passed on the fifth try looks like five passes.
- A receipt that says "accepted" is read as "deployed".

## Why the obvious fix was wrong

The spec separates specification acceptance from production authorization. A receipt can therefore say `accepted`, `incomplete` or `blocked`, and never implies deployment. The status is derived from facts on one exact snapshot, and the score is only one of several conditions.

## Working approach

1. `release_receipt` reads the ledger and builds one canonical record. The bytes and their SHA-256 are the receipt, so the same inputs give the same hash (RT-20 reproducibility) and a caller gets a fresh copy of the record each call.
2. Status: `blocked` if a mandatory eval failed on the final snapshot or a mandatory or critical finding is unresolved. `incomplete` if any round is open, any mandatory eval has no passing result on the final snapshot, there is no mandatory eval at all, the final score is below 100, the judge gave no verdict, a manifest has a problem, or a round has no manifest. `accepted` only when none applies. Blocked outranks incomplete, and every reason is listed, sorted and once each.
3. The denominator is the set of unique mandatory evals across all rounds, counted once on the final snapshot. Retries never change it. A result recorded on another snapshot, or no result, counts as `unverified`.
4. A finding is closed only when all of its evals pass on the final snapshot. Zero approved findings is reported as `0/0 findings`, never as a rate, and can still be accepted on baseline evals.
5. Platforms are listed only when every mandatory eval passed there. Auth modes, substitutions, runtime limits, rationales and risks are recorded as given, sorted, with no default invented.
6. Every record says `deployment: not-performed` and `production_authorization: owner-required`, whatever the status.

## Rules that came out of it

- Derive status from facts, then list the reasons. Do not store a status and a score and trust them to agree.
- A guard on an optional input must not make a required input optional. `manifests=None` first passed because the optional helper treated None as empty.
- Compare sets, not lists, for "all evals passed on a platform", and require a non-empty set, or a platform with no results passes every check.
- A read-only view must not follow the ledger and must not be writable: use a copy behind a read-only mapping, then test both.
- A fixture that cannot reach a state through the public API (a closed round with no score) is set through the internals, with a comment, rather than invented behavior.

## Proof

- 41 tests in `tests/test_receipt.py` and 3 view tests in `tests/test_rounds.py`: 881 in all, OK on macOS (3.15).
- Mutation check in a scratch copy: 123 of 124 killed in the final run and the round view 9 of 9. Four equivalent mutants are shown and set aside: `str()` wrapped around a type check on the timestamp, the manifest hash and the claimed digest, and a float limit that the canonical form refuses later anyway. Redundant guards (a `str` check in front of a list check) were deleted.
- RT-13 fixture: a failing mandatory eval blocks at any score; an unverified, blocked or missing one leaves the release incomplete; a zero denominator is incomplete; zero findings is `0/0 findings`.

## Not done here

- Platforms, auth modes, substitutions and limits come from the caller, not from the store, the auth reader or the model catalog. Writing the receipt to disk and the store, signing it and the numerical, grounding and API verifiers come next (S6e).
