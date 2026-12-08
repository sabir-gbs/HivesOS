# A fake that sends every signal at once hides which one the code reads

Date: 2026-12-04. Plan item H1. Code: `hivesos/adapters.py`. Tests: `tests/test_adapters.py` with the fakes in `tests/fakecli/`.

## Trap

The fake Claude client, built to the documentation, reports a rate limit in two places at once: an assistant `error` of `rate_limit` and a `rate_limit_event` with status `rejected`. Contract tests against it passed, and a mutation run showed that deleting either check in the adapter changed nothing. The contract tests proved the adapter reads one of them, not both.

## Why the obvious fix was wrong

Making the fake send only one of the two signals would make it less faithful, and the adapter would still need both, because a real client can send either alone. More contract scenarios would also make the suite slower without closing the gap.

## Working approach

Keep the fakes faithful for end-to-end contract tests, and add parser tests that feed the event reader one event at a time from a file, with a stand-in process that has already exited. Each documented cause gets its own case, plus the cases where the order or the exit code decides the answer.

## Proof

`python3 -m unittest tests.test_adapters` passes 23 tests. A mutation run kills 22 of 24 mutants. One hangs the run, which counts as caught. One is equivalent: a reused folder is still refused, because the task file is opened with exclusive create.

## Reusable rules

- When a source carries the same fact in two fields, test each field alone, or a mutant that drops one survives.
- A redundant guard shows up as a surviving mutant. Delete the redundant guard rather than writing a test that cannot fail.
- Write code before its tests only when the thing it is tested against does not exist yet, and then close the gap with a mutation run.
