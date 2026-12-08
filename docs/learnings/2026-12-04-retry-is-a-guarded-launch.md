# A retry is a guarded launch, and the backoff numbers belong to the owner

Date: 2026-12-04. Stage S5c, runtime eval RT-08 on fake adapters. Code: `hivesos/backoff.py`, `Broker.retry()` and the failure and session notes in `hivesos/broker.py`. Tests: `tests/test_backoff.py`, `FailureTests` and `RetryTests` in `tests/test_broker.py`.

## Trap

Three easy designs are wrong.

- Retry inside the supervisor or the pump when a run fails. That can run while the prior execution is still active or unknown (spec section 6: never retry then), and it hides a rate limit from the owner.
- Pick a backoff of, say, one minute doubling to thirty. The specification gives no backoff numbers (section 6 has budgets, section 4.2 item 3 says only that a rate limit is waited out or reported). Any number I chose would be a guess, and a guessed cap could burn a root budget.
- Treat every failed run alike. An auth or quota error is not waited out, it needs the owner, and a retry loop on it spends quota or hammers a login.

## Why the obvious fix was wrong

The store already refuses a second active invocation of a work package, but it knows nothing about why the first one ended, whether a wait is due, or which session could be resumed. Those facts come from the adapter and from time, so they have to be recorded where the retry decision can read them.

## Working approach

- `BackoffPolicy(base, cap, max_waits)` has no defaults. `retry_delay` doubles from the base up to the cap, refuses after `max_waits` waits for one work package, never undercuts a time the provider gave (which may pass the cap), and refuses a wait that would use the whole root budget. All amounts are exact `Fraction` minutes.
- The adapter says why a run failed through `RunStatus.failure` (`rate-limit`, `auth`, `quota`, nothing else counts). A rate limit ends the lease `failed` and the broker records `broker-failure` with the advised `retry_after`, or the reason retries stop (`exhausted`, `no-time`, `no-policy`). Auth and quota end it `blocked` with that reason as the stop. With no policy set, a rate-limited work package is not retried until the owner sets one.
- The adapter exposes a session id through `RunStatus.session`. The broker records it when it first appears and when it changes, only if it is a plain id, so a later retry resumes the exact session.
- `Broker.retry(prior, request)` is the guarded launch. It refuses while the prior execution holds its slot, for another work package or root, after a completed lease, after a stop, and until the advised time. Past those it is an ordinary launch: a slot, preflight, the store's duplicate and cap rules. It resumes the recorded session only when the adapter has `resume` and the request keeps the same role, otherwise it starts a new invocation. A `broker-retry` note records the mode.

## Proof

- `python3 -m unittest tests.test_backoff tests.test_broker`: OK. Full suite 494 tests, OK.
- Mutation check in a scratch copy: backoff 39 of 39, the S5c broker code 70 of 70, the recovery code 57 of 57 again after the broker changed.
- Eleven survivors on the first pass were missing tests, not dead code: waits counted across kinds and roots, a provider time that is not a datetime, a deadline already past (which would have raised inside the pump), the latest failure note deciding, no retry note for a blocked, denied or repeated retry, and refused retries leaving a note. One survivor was shown equivalent in behavior (an unused session entry kept after a start rather than popped), so the pop stays for hygiene.

## Mistakes worth remembering

- `Store.note(root, lease, kind, **payload)` takes `kind` positionally, so a payload field named `kind` collides. The failure note uses `failure`.
- Simplify after the mutants show the redundancy: `cap` needs no positivity check once it must not be below a positive base, and the provider time needs no special case when its absence is a zero wait.
- A negative remaining time must be clamped to zero before it reaches the backoff, or a root whose deadline already passed would raise inside the pump.

## Not done here

No real adapter sets `failure` or `session`, or implements `resume`: each must read the provider's documented events and options (H1, with a live read of the official pages for every flag). `retry` is not called by anything yet: the dependency DAG and scheduler that decide when to retry are planned. Evidence preservation for a new invocation after a failed one belongs to S6.
