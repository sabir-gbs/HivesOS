# A mutant that hangs, and tests that pass for the wrong reason

Date: 2026-12-04. Context: the launch broker (`hivesos/broker.py`), 38 tests green on the second run.

## Trap

The first mutation run over the broker did not finish. One test process had used six minutes of CPU, and the harness printed nothing because its output was buffered. A mutant that removed the release of a lost request left its lease in `reserved`, and `_start_reserved` re-scanned the live leases forever because every pass found a lease to start.

Four other weak spots only showed up as surviving mutants:

- Longest-value-first redaction was tested with names where alphabetical order gave the same result, so removing the sort changed nothing.
- Error-path redaction was tested with error text that held no secret, so removing the redaction changed nothing.
- A queued-parents query was tested with only queued children, so dropping its status and top-level filters changed nothing.
- A retry after a crashed launch was never exercised on the same broker.

A fixture problem came from a different place. The canonical secret scan flagged two test files, and only for literal private-key header lines with a dummy body. No key material was present.

## Why the obvious fix was wrong

Raising the test timeout would have hidden a real liveness bug: a broker that spins whenever a start forgets to move its lease on. A thread-based timeout in the test failed for the wrong reason, because a SQLite connection cannot be used from another thread. Allowlisting the scan hit would have taught the scan to ignore a real pattern.

## Working approach

- Make each lease be tried once per call, so a start that fails to move its lease cannot spin the loop. The test replaces `_start` with a stub that raises on the fourth call, so a loop fails fast with no thread.
- Give the mutation harness a per-mutant time limit and unbuffered output. A hang counts as detected and is labelled `HANG`.
- For each surviving mutant, write the scenario only that rule can satisfy: names that put the short value first, a secret inside the error text, granted, denied and queued-top-level requests in one root.
- Build the private-key header at run time from a label (`tests/fakes.py`, `pem()`), so no source line holds the literal header.
- Fix a test that fails for the wrong reason before accepting its failure as the red step.

## Proof

Broker 65 of 65, redact 16 of 16 and the new store methods 11 of 11 mutants killed, 0 hangs, on the final test files. 294 tests pass on macOS and on Fedora with Python 3.13 and 3.14. The canonical scan returns no match on the staged files.

## Reusable rules

- A mutation run needs a time limit per mutant. A mutant that hangs is a finding about the code under test.
- A loop that rescans until nothing is left to do needs an explicit guarantee of progress.
- A redaction test must put a secret in the text it redacts, on every path that redacts.
- Check that a test can tell the rule from its accidental twin, such as sort order that happens to equal the intended order.
- Build scanner-trigger fixtures at run time instead of committing the literal trigger.
