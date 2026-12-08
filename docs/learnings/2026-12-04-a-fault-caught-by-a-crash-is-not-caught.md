# A fault caught by a crash is not caught

Date: 2026-12-04. Stage S8, second tranche of conformance fixtures (RT-10, RT-11, RT-12, RT-20).

## Trap

The runner counts a planted fault as caught when the scenario fails against it, and a scenario that raises counts as failed. That is the right default for a real implementation, but it hides weak controls in the fixtures. Two of my first planted faults were "caught" only because they crashed:

- A replay that ran injected shell text died with `FileNotFoundError` inside the fake executor, so the check "an injected instruction is never run" was never evaluated against it.
- A receipt that added noise to its body produced bytes that were not JSON, so `record()` raised before the reproducibility check ran.

Every control showed as caught and the output said `FAKE_PASS`.

## Why the obvious reading was wrong

"Fault detected" and "scenario failed" are not the same claim. A typo in a sabotage function fails the scenario too. The control then proves the sabotage is broken, not that the scenario can see the fault it was written to model.

## Working approach

- Print the first failure of every planted fault and read it. It should name the check the fault was written for.
- Make the fake executor and the noisy receipt behave like the fault they model (a failing run, valid JSON with an extra field) so the failure lands on the intended assertion.
- Pin it in a test: `test_every_planted_fault_is_caught_by_a_failed_check_and_not_only_by_a_crash` fails any fixture whose control produces only `error:` failures.

## Proof

- Before the fix, the RT-10 and RT-20 controls reported `error: FileNotFoundError` and `error: JSONDecodeError`. After it, they report the intended check text.
- All 38 planted faults across 11 fixtures are caught by a failed check. 1180 tests, OK on macOS (3.15).

## Reusable rules

- A negative control is only evidence if its failure names the check it targets.
- Keep the guard in the registry test, so a later fixture cannot add a crash-only control.
- The runner still counts a crash as a failure, because a real implementation that crashes has not passed.
- Bound every loop in a sabotage. A partial-catalog fault that looped on a repeated cursor hung the whole run, because the runner has no timeout. The fixture now caps it at 50 pages. A runner timeout that works on all three platforms is not built yet.
