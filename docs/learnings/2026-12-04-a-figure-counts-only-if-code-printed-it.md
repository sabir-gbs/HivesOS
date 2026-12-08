# Computed figures: a figure counts only if replayed code printed it

Date: 2026-12-04. Stage S6h, runtime eval RT-21 on fixtures. Code: `hivesos/figures.py`. Tests: `tests/test_figures.py`.

## Trap

"Every number comes from code" is a rule a model can state and not follow. A Calculation record that says so proves nothing by itself. Six things go wrong:

- The record names a script and inputs, but the files on disk are not the ones that ran. The record and the code drift apart.
- The analyst checks its own figures, so a wrong figure is confirmed by the same blind spot.
- A float script prints `0.30000000000000004` where exact decimals give `0.30`, and both look like a number.
- A figure in the deliverable has no calculation at all, or a calculation that printed a different value, or a guess beside a figure the code called unknown.
- A figure is labeled `verified` when its source is only a quoted document.
- A figure is "corrected" by editing the text, with no rerun.

## Why the obvious fix was wrong

Trusting the record trusts the claim. Section 7.2 puts the evidence in a second invocation on a different model identity that recomputes the figures from the source hashes and the saved script. Code can do the deterministic part of that: hash the files, run the locked command again, compare the exit status and the output hash, and compare each figure with what was printed.

## Working approach

1. `verify_calculation` rejects a record from the same invocation, the same model identity, or with no identity. It then hashes every input and the script against the record. A mismatch, a failed assertion, a disagreeing cross-check or a nonzero recorded exit status rejects the record before any code runs, so a script that is not the recorded one is never executed.
2. Only the locked argument list runs, through the caller's executor, in the workspace. The exit status and the SHA-256 of the output must match the record. The figures are the `name=value` lines of that output, plain decimals or `unknown`. `1e3`, `nan`, `01` and `1.` are not figures.
3. `sourced` needs its documents to match their digests and runs nothing. `unknown` needs a stated reason.
4. `check_figures` compares a deliverable's figures with the reproductions. A figure with no calculation cannot pass as a fact. A value must equal what the code printed as an exact decimal, so `3.3` and `3.30` agree and a float tail does not. The label must match what the calculation is. A figure the code printed as `unknown` accepts only `unknown`.
5. `check_correction` allows a corrected figure only from a new calculation that reproduces, for the same figure, with a changed value and a stated reason. `reconcile_figures` compares the analyst's figures with the verifier's second method.

## Rules that came out of it

- Check the record against the files before running anything. Never run code the record does not name.
- Compare numbers as exact decimals and treat `unknown` as its own value, never as zero or a failed parse.
- Keep unknown honest: it needs a reason, and a guess beside it is an error, not a rounding.
- Reject a record that cannot show who made it. An unknown identity cannot be shown independent.
- A script must print the same bytes on every run. A timestamp in the output never reproduces, and that is the analyst's bug, not the verifier's.
- Mutants found crashes a bad record could cause: a JSON list where a dict was expected, a row that is a list of the right names, and a non-UTF-8 byte in the output. Each is a rejection now.
- Mutants found redundant clauses, now deleted: an `isinstance` guard on text the schema already guarantees, and a check on `unknown` that the exact-decimal comparison already makes.

## Proof

- 51 tests in `tests/test_figures.py`: 1089 in all, OK on macOS (3.15). `specgen --check` exits 0.
- Mutation check in a scratch copy: 127 of 127 killed.
- RT-21 fixtures: a money sum with cents and a float drift (a real subprocess run of a Decimal script and a float script, which disagree), a zero denominator and a missing input reported `unknown`, an input or script that changed rejected with no code run, a figure with no calculation rejected, an analyst verifying itself rejected, a corrected figure only after a new reproduced calculation.

## Not done here

- Nothing calls these functions yet. The audit loop and the numerical profile supply the records, the workspace and the executor.
- The auditor-total check from the same eval is `rounds.check_total`, already built.
- A URL input cannot be hashed here. A person marks it `sourced`. Fetching it needs the API-reference rules of section 7.4.
- Interpreter and library versions are recorded, not compared with the executor's.
