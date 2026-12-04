# A test that passes on two platforms and fails on the third, and a strip that stopped halfway

Date: 2026-12-04. Context: the read-only inventory (`hivesos/inventory.py`) and the status readers in `hivesos/auth.py`.

## Trap

Two separate slips showed up only because a check ran somewhere the author's machine did not.

- The runner test had a child call `print('out')` and expected `out\n` back. macOS and Linux passed. Both Windows jobs failed with `out\r\n`. A Windows child translates a printed newline to CR LF when its output is a file, and the runner correctly returned exactly what was written.
- The status commands for each client removed only that client's credential variables. The inventory test, which asked that no command ever sees any provider's credential, failed on `OPENAI_API_KEY` reaching `claude auth status`. The earlier test pinned the half-strip as intended, so it never noticed.

## Why the obvious fix was wrong

- Normalizing line endings inside the runner would hide a platform difference the tests should state. The parsers already cope with CR LF, so the fix belongs in the test: the child writes bytes.
- Loosening the new inventory test to match the old behaviour would have kept a credential in the environment of a command that needs none. A status command needs no credential, so every provider's variables are removed. One helper, `hivesos.auth.child_env`, now serves both readers and the inventory.

## Working approach

- Let CI be the third platform. The Windows laptop was offline, and the two failed jobs gave the exact test and the exact byte difference. Download the job log, strip the colour codes, and read the assertion.
- State a safety property across a whole module in one test (no command, of any provider, receives a credential variable) in addition to the per-function tests. It caught what the narrow tests had pinned in place.
- Remove regular-expression guards that mutation shows are redundant. Two lookarounds around a version number could not change any result, so the code lost them.
- Read git with `--no-optional-locks`, keep counts and no names, and never read the owner's own configuration.

## Proof

384 tests pass on macOS and on Fedora (Python 3.13 and 3.14). The Windows failure was one test and is fixed. The inventory mutation run killed 83 of 83 mutants after six survivors were closed with tests.

## Reusable rules

- Anything a child process prints into a file can differ by platform in its line ending. Compare bytes or normalize in the test, never in the code under test.
- Test a safety property at the module boundary as well as inside each function.
- When a mutant is provably equivalent, delete the code it mutates.
