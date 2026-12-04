# Crash recovery: adopt what runs, release what is gone, hold what cannot be shown

Date: 2026-12-04. Stage S5b, runtime evals RT-08 and RT-18 on fake adapters. Code: `Broker.recover()` in `hivesos/broker.py`. Tests: `RecoveryTests` in `tests/test_broker.py`, `RecoveredLeaseTests` and `RecoveredLaunchTests` in `tests/test_supervisor.py`.

## Trap

After a crash the store holds leases whose broker is gone. Three answers look right and two of them are unsafe:

- Release every old lease so work can continue. That frees a slot while a process may still run, and it starts a duplicate.
- Kill every old process. That can kill a process the broker cannot show it owns (spec section 5: never kill unrelated processes).
- Leave every old lease alone, as the broker did until now. That keeps the slot forever and nothing watches the process.

## Why the obvious fix was wrong

The broker had no way to ask the operating system what became of a handle. `poll` assumes the broker started the process in this session. After a restart the only honest question is "is this tree still running, and is it provably ours".

## Working approach

The adapter gets one more call, `locate(lease, handle)`, answering `alive`, `gone` (the whole tree confirmed ended, never merely not seen) or `unverified`. `Broker.recover()` is an explicit call after construction, never part of the constructor, so building a broker still touches no process.

For each held lease this broker did not start:

1. Fence the old holder with `takeover` before anything else. The old broker can no longer end, release or commit anything for that lease.
2. Ask `locate`. Anything that is not proof counts as `unverified`: no adapter for the provider, an adapter that raises, an answer that is not a `Presence`, a live handle that differs from the recorded one, or a live answer with no usable handle.
3. `alive`: adopt it. The lease goes back to `running` if it was `health-checking` or `checkpointing`, and the supervisor and the normal pump handle it from then on. `gone`: release as `failed` and never retry here. `unverified`: keep the slot, mark `reconciling`, write the store's `operator-required` event, kill nothing.
4. A lease with no handle (`reserved` or `starting` when the broker died, the spawn-before-handle window) is moved to `reconciling` first and then follows the same three branches, with the adapter finding the process by the lease, not by a handle.

## Rules that came out of it

- An unverified lease is asked about again on every `recover()` call, and adopted once the operator makes it provable. Adopted and released leases are not touched twice.
- A lease that is `reserved` in the current session is waiting for its turn to start, not an orphan. A `starting` lease in the current session is an orphan: the exception that killed the launch will not resume it.
- The supervisor counts an adopted lease's budget from the original `handle-recorded` event. A launch recovered without a handle has none, so it counts from the moment it began to start, which is conservative.

## Proof

- Tests: 451 in all, OK on macOS (3.15). RecoveryTests cover adopt, gone, unverified, every non-proof answer, the crash windows (before spawn, after spawn before handle, with the process alive and gone), two concurrent work packages, the queue moving after a release, recover twice, and fencing of the old holder.
- Mutation check in a scratch copy, results in the changelog entry.
- A bug found by a surviving mutant: a launch that crashed after spawning, in the same session, was adopted but left in `starting` with no handle recorded. Fixed by reconciling `reserved` and `starting` leases like any other. A second, found while explaining a survivor: such a lease has no `handle-recorded` event, so the supervisor would have ignored it forever (no budget, no inspection). The supervisor now falls back to the `starting` state event.

## Mistakes worth remembering

- Passing the detail as the second positional argument of `Presence` put it in the handle field. The test on the recorded detail caught it. Use keywords for the third field.
- A test helper that calls `setUp()` again inside a loop leaks the earlier store. Close it first, and set the environment after the reset, not before, or the secret under test is gone.
- A test that launches through an old broker after a newer one was built cannot start anything: the old broker only starts leases of its own epoch.

## Not done here

`locate` has no real implementation: the real adapters (H1) must build it from broker-owned process group or session metadata, with a start time in the handle to survive PID reuse. A Windows job object can be found by name only while it exists, so a job that ended with its last process reads as `gone` (documented limit). Recovering a checkpoint and resuming the work package belong to S5c.
