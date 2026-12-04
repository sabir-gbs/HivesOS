# Overlapping rules hide each other from mutation tests

Date: 2026-12-02. Context: the lease store (`hivesos/store.py`), 36 tests green on the first run.

## Trap

A green first run proves little for safety code. Mutation testing with 19 mutants left two alive: removing the child capacity reserve, and removing the children-first dispatch order.

## Why the obvious fix was wrong

The existing test (a child and a top-level request compete for one freed slot) was satisfied by either rule alone. Removing one left the other to produce the same outcome, so neither was proven necessary. Adding more tests of the same shape would not help.

## Working approach

For each rule, build a scenario that only that rule can satisfy:

- Reserve rule: the child is blocked by an unrelated limit, so ordering cannot help it, and the only thing keeping the last slot free is the reserve.
- Ordering rule: the child and the top-level request both fit in the root and compete for one exclusive desktop, so the reserve is irrelevant and only the dispatch order decides.

## Proof

Both mutants failed 1 test each afterwards. All 19 mutants killed, the baseline passed before and after, the concurrency test passed 25 of 25 runs.

## Reusable rules

- When two mechanisms protect the same outcome, test each in a scenario where the other cannot act.
- Treat a surviving mutant as a missing test until proven equivalent.
- Mutants whose target text matches twice (a docstring and the code) must be anchored on the full statement, or the harness silently tests the wrong thing.
