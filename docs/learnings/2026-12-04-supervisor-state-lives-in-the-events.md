# The supervisor keeps no state of its own

Date: 2026-12-04. Stage S5a, runtime eval RT-07 on fake adapters. Code: `hivesos/supervisor.py`. Tests: `tests/test_supervisor.py`.

## Trap

The first design for health inspection and the hard budget held a plan per lease in memory: when the lease started, its soft, idle and hard budgets, whether the soft look was done, how much extension was granted. That state is lost on a restart. A restarted supervisor then inspects again, forgets an extension it already granted, and ends a lease at the old hard boundary, or extends it a second time past the owner's authorization.

## Why the obvious fix was wrong

Persisting a second copy of the plan in a new table would give two sources of truth. The store already has an append-only event log, so a plan row could disagree with the events it summarizes.

## Working approach

Every decision the supervisor makes is written as a `broker-` note on the lease: `broker-budget`, `broker-health`, `broker-checkpoint`, `broker-hard-extended` (with the running total), `broker-rate-limited`, `broker-rate-limit-over`, `broker-budget-blocked`. Each tick rebuilds the plan from `store.lease_events`. The start time is the `handle-recorded` event, so queue time counts against the root deadline. The budget is computed once from the role and the root time left at that start, then read back, never recomputed. A new supervisor over the same store repeats nothing and keeps every grant.

## Rules that came out of it

- Soft and idle thresholds only inspect. They never end a process. A look puts the lease in `health-checking`, writes the note, and puts it back in `running`.
- Every look restarts the idle clock, and so does the end of a provider rate-limit pause. A pause never counts as a stall, but the hard wall clock still runs through it.
- The hard boundary is a decision point. It writes a checkpoint note, then extends by at most the owner's increment, never past the owner's total and never past the root deadline, and otherwise ends the lease as `timed-out`. An end that is not confirmed keeps the slot and is tried again on the next tick.
- A lease the broker did not start in this session, and a lease in `reconciling`, are left alone. A fence taken over in the middle of a tick skips that lease instead of raising.
- Adapter times without a time zone, or that are not times at all, are ignored. A naive time cannot be compared with the clock.

## Proof

- `python3 -m unittest tests.test_supervisor`: 35 tests, OK. Full suite OK.
- Mutation check in a scratch copy: 90 of 90 mutants killed on the final code (the count grew when S5b added the adopted-lease start fallback). The first run (90 mutants) had 14 survivors and 1 mutant whose anchor was wrong. Ten survivors were missing tests (bool accepted as an amount, junk adapter times, a pause ending exactly now, the idle clock after a pause, a lease left in `checkpointing`, a blocked lease whose end is not confirmed, a fence taken over mid-tick, and the reconciling guard). Three were dead code: the `reserved` and `starting` states cannot be owned, and `max(0, min(limits))` in the grant duplicated the `> 0` check. Dead code was deleted, not tested. One was shown equivalent.
- Shown equivalent: the guard for a lease with no start event in `_watch` cannot be reached, because an owned lease always has a `handle-recorded` event, or a `granted` event for a launch recovered after a crash (S5b). It stays so a store and broker mismatch is a no-op, not a crash.

## Test mistakes worth remembering

- A test that jumps the clock 14 minutes in one tick skips the soft threshold and sees a soft look it did not expect. Real ticks are 30 to 60 seconds, so tests tick through each threshold.
- A fence takeover mid-tick is reachable in a test through the clock callable, which the supervisor calls after the broker poll and before it reads the leases.

## Not done here

The adapter interface has no checkpoint call, so the checkpoint is a recorded decision point only. Real checkpointing and resume come with the provider adapters. Bounded timeouts for long-running tools are not enforced, because the status only says whether a tool is running.
