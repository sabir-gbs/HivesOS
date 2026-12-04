# Rounds: close on the round's own snapshot, and let a regression reopen the round that owns it

Date: 2026-12-04. Stage S6c, runtime eval RT-12 on fixtures. Code: `hivesos/rounds.py`. Tests: `tests/test_rounds.py`.

## Trap

A three-round loop is easy to build as a counter: round 1, then 2, then 3, each "closed" once its findings are fixed. Four things go wrong:

- A report's total is trusted. A model that writes "total 100" with scores that sum to 97 moves the gate.
- A round closes on results from an earlier snapshot. An eval that passed on the base candidate says nothing about the candidate after remediation.
- A regression found in round 3 is filed as a new finding in round 3. The earlier round that owned the eval stays "closed", and the evidence gathered after the break still looks valid.
- A round with no findings reads as a pass, or as an automatic 100 percent closure.

## Why the obvious fix was wrong

Closure is a property of evidence on one snapshot, not of a round number. So the ledger keys every result by (eval, snapshot) and a round closes only on results at its own snapshot. Anything recorded on another snapshot is `stale`, which is a different reason from `missing` because the fix is different (re-run, not run).

## Working approach

1. `total` sums ten criteria of 0 to 10 in code. `check_total` rejects a reported total that differs, a boolean, a float, a missing or extra criterion, and criteria that are not the rubric locked for the root.
2. `Plan` is one round: its snapshot, the locked rubric, each approved finding with its mandatory evals, and baseline requirement evals that run whatever the findings. It is frozen.
3. `open_round` refuses a round before the one before it is closed, a repeated round, a changed rubric (even reordered), a reused finding id and an eval reused for another purpose. A baseline eval may be listed again because it is the same eval.
4. `close` returns every reason it cannot close, sorted and once each: a missing, stale, failed, unverified or blocked eval, no judge verdict, invalid scores, a zero mandatory-eval denominator, and for round 3 a score below 100. Every eval of every earlier round counts again on this round's snapshot, so "previous evals remain green" is a rule and not a hope.
5. `report_regression` records the failure. If the owning round was closed it reopens (`needs-rebase`), every later round is deleted and every result at or after it is thrown away. The round that planned an eval first owns it, even if later rounds list it again. A failure in a round that is still open only fails that round.
6. `rebase` points the reopened round at the new candidate, and refuses the same snapshot. Its evals must then pass on it.

## Rules that came out of it

- Zero approved findings is not a pass. A zero mandatory-eval denominator is `no-mandatory-evals`. A round with zero findings and green baseline evals can close, and may keep its snapshot because nothing was changed.
- Store the evidence a decision needs by key, not by the latest value. A later result for the same (eval, snapshot) replaces the earlier one, and a result for another snapshot never stands in.
- Invalidate by snapshot, not by eval id. Evidence of a round that stays closed is kept.
- A guard is redundant when a stronger one already refuses the same input: `Plan` validates the snapshot, so `rebase` does not repeat it, and a round that is open cannot have a later round, so "latest open round" is just "open".
- A set has no stable order. Build reason lists in a fixed order and sort the unique ones, so a test can tell sorted from lucky.

## Proof

- 62 tests in `tests/test_rounds.py`, 837 in all, OK on macOS (3.15).
- Mutation check in a scratch copy: 150 mutants, 147 killed, 3 shown equivalent (a subset test that equals `!=` for ten distinct ids, a `<` that equals `!=` because 100 is the maximum, and a `max` taken after the later rounds were deleted). Code that no test could reach was deleted.
- RT-12 fixture: three rounds closed, an eval of round 1 fails on a newer snapshot, round 1 reopens, rounds 2 and 3 are voided, their evidence is invalidated, and nothing advances until round 1 is rebased and verified again.

## Not done here

- The judge's approval is a verdict id the caller passes, not a record that was looked up. The ledger is in memory, not rebuilt from the store. The release gate and the immutable receipt (RT-13, RT-20) come next (S6d).
