# A gate that takes an argument is not a gate

Date: 2026-12-04. Audit round 1 fixes on the snapshot frozen at `89a287a`. Code: `hivesos/adapters.py` (`TREE_CONTROL_QUALIFIED`), `hivesos/broker.py` (surface lock, dispatch recheck, auth mode), `hivesos/auth.py` (reading TTL), `hivesos/argv.py` (`CHILD_EXCLUSIONS`), `conformance/safety.py` (RT-16). Tests: `TreeControlTests` in `tests/test_adapters.py` and the round 1 tests in `tests/test_broker.py`, `tests/test_auth.py` and `tests/test_isolation.py`.

## Trap

Finding M-12 (CRITICAL): the process-tree controller does not contain every descendant. Codex starts shell children in their own session, and a Windows child can escape before the job is assigned. The owner chose to fail closed until the controller is qualified. The first design to come to mind is a constructor argument, `tree_control=` or `qualified=True`, that tests pass and production leaves out.

## Why the obvious fix was wrong

The judge had already rejected that shape: "passing the same unqualified controller explicitly can still satisfy the proposed contract." Any caller can pass the argument, so the refusal is a default, not a rule. The same trap hid in RT-16. Its "surface is not locked" control swapped the fixture's own `claim_surface`. Once the broker locked the surface itself (M-03), that sabotage stopped reaching the real lock, and the eval failed for the right reason: its control proved nothing about the code under test.

## Working approach

- The gate reads module state that only a reviewed change can alter. `TREE_CONTROL_QUALIFIED` is an empty frozenset, and `CliAdapter.start` raises `LaunchRefused("process-tree-control-unverified")` before it builds anything. Tests that run the fakes patch the set in `setUp`, which production code never does. A test pins the constructor's parameter names, so a bypass argument cannot be added quietly.
- RT-16 now names the surface and leaves the locking to the broker. Its sabotage is a broker subclass that raises the surface limit after construction, so the control attacks the lock the code actually uses.
- The broker locks every verified surface. A platform check there was dead weight: a mutant that removed it survived, because locking a surface on another platform harms nothing. So the check was deleted rather than tested.

## Proof

- All 14 locked evals exit 0. `python3 -m unittest discover -s tests -t .`: OK. `python3 -m conformance --require-all`: 27 FAKE_PASS, exit 0. `python3 -m hivesos.specgen --check`: exit 0.
- Mutation check in a scratch copy with the bytecode cache cleared: 20 of 20 killed after fixes. The first pass had 5 survivors. One was the dead platform check. Four (M-14 drain, M-15 unreadable addition) were covered only by the locked evals, not the unit suite, so their cases moved into `ParserTests` and `StageTests`.

## Reusable rules

- A safety refusal that a caller can turn off with an argument is a default. Put the qualification where only a reviewed change can reach it, and test the signature.
- When a fix moves a guarantee from the caller into the system, move the eval's sabotage with it. Otherwise the control passes or fails for reasons unrelated to the code.
- A locked eval that lives outside the test suite is not regression coverage. Port its cases into unit tests before the mutation run, or the mutants will say so.
- A survivor that no behavior can tell apart from the original is deleted code, not a missing test.
