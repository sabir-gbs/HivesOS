# Conformance: a fixture that no planted fault can fail proves nothing

Date: 2026-12-04. Stage S8, first part. Code: `conformance/`. Tests: `tests/test_conformance.py`.

## Trap

A runtime acceptance eval written as a scenario that passes is easy to produce and easy to get wrong. Four things go wrong:

- The scenario passes because it checks too little, so the code under test could be broken and it would still pass.
- The scenario checks a copy of the logic instead of the code, so a bug in the code never shows.
- The scenario passes against any implementation, including an obviously wrong one, and nobody tries.
- A pass on fakes is reported as a pass, with no note that nothing live ran.

## Why the obvious fix was wrong

Reviewing each scenario by eye does not scale to 27 evals and does not prove the scenario can fail. Section 8 of the spec asks that tests fail on known incorrect implementations. The runner turns that into a rule it enforces for every eval.

## Working approach

1. A fixture is a scenario plus the functions under test (`impl`) plus a set of named planted faults, each a copy of `impl` with one function made wrong.
2. `execute` runs the scenario on the real `impl`, which must hold and must check something. It then runs it on every planted fault, and each must fail. A fault the scenario does not catch is a failure of the fixture, and so is a fixture with no fault at all.
3. The status is `FAKE_PASS` or `FAIL`. `NOT_RUN` is an eval with no fixture. The summary line says no live provider was called. Nothing here reports `LIVE_PASS`.
4. A scenario that raises counts as a failure on the real code, and as a caught fault on a planted one.
5. Scenarios use the public functions the spec names: a real subprocess for the numerical script, a local stand-in page for the documentation fixture, the shipped trigger policy file for the security fixture.

## Rules that came out of it

- A negative control is part of the eval, not a bonus. No control, no pass.
- Plant faults that a reviewer would call plausible: an always-open gate, a check that never matches, a total that is trusted, a cache served as fresh.
- Run the scenario through `impl` for every function whose fault matters, so a sabotaged function reaches an assertion.
- Compute an expected value by a second route. The date gap in RT-21 is checked against `datetime` in the scenario, not against a number typed by hand, and a typed number was wrong the first time.
- Keep a test that the eval ids in the runner are the spec's, so an eval cannot be renamed or dropped quietly.

## Proof

- 16 tests in `tests/test_conformance.py`, including one that runs every registered fixture and requires `FAKE_PASS` with at least one control and five checks. 1179 tests in all, OK on macOS (3.15).
- Mutation check in a scratch copy: the runner 16 of 16 killed.
- `python3 -m conformance` prints seven `FAKE_PASS` lines (RT-09, RT-13, RT-21 to RT-25) and 20 `NOT_RUN`, with 21 planted faults caught.

## Not done here

- Twenty evals have no fixture yet: RT-01 to RT-08, RT-10 to RT-12, RT-14 to RT-20, RT-26 and RT-27.
- A fixture runs a planted fault by swapping a function, not by editing source, so it proves the scenario can fail. The module-level mutation checks in the per-module tests prove the code's own tests can fail.
- Everything is on fakes. The live canaries (S9) need the owner's go and quota.
