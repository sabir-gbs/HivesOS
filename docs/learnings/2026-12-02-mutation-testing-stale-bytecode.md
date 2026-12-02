# Mutation runs can pass on stale bytecode

Date: 2026-12-02. Context: checking that the registry and budget tests can fail.

## Trap

A mutant that changed `min(limits)` to `max(limits)` appeared to survive: the suite stayed green.

## Why the obvious conclusion was wrong

The edit kept the file size identical and happened in the same second as the previous run. Python validates a cached `.pyc` by source mtime (whole seconds) and size, so it reused the compiled original. The test suite never saw the mutant.

## Working approach

Run mutation checks in a scratch copy with `PYTHONDONTWRITEBYTECODE=1` and delete every `__pycache__` before each run.

## Proof

With the cache cleared the same mutant failed 8 of 30 tests. Two further mutants (soft cap removed, blocked check `<=` weakened to `<`) failed 2 tests each. Two data mutants (auditor multiplier, auditor provider) failed 3 each.

## Reusable rules

- A surviving mutant is a finding about the harness until the harness is ruled out.
- Never mutate the real tree. Copy it, mutate the copy, and rerun the unmutated baseline at the end.
- Same-length edits are the ones most likely to hit the stale-bytecode case.
