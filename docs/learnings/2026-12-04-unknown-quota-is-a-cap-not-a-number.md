# An unknown quota is a cap, not a number, and headroom is the owner's number

Date: 2026-12-04. Stage S5d, runtime eval RT-19 on fake adapters. Code: `hivesos/capacity.py`, and `set_provider_status`, `capacity_report` and the new preflight reasons in `hivesos/broker.py`. Tests: `tests/test_capacity.py`, `CapacityTests` in `tests/test_broker.py`, one store test.

## Trap

The spec asks for three things and gives no numbers for any of them (section 5, RT-19): report an unknown quota as unknown, adjust the cap and use "conservative waves" while it is unknown, and block further worker launches when audit and verification headroom is inadequate. Three tempting shortcuts:

- Estimate a quota from the plan, or assume `available` once a client answers. The spec says never manufacture a quota figure from plan price.
- Pick a wave size and a headroom, for example "reserve 60 minutes". Any value I chose would be a guess that blocks or allows real work.
- Route an audit to another provider when its own is unavailable. Section 4.2 item 3 and section 7.1 forbid it: the audit is blocked and reported, never silently omitted or replaced.

## Why the obvious fix was wrong

The store caps by scope (`machine`, `provider:<name>`, any resource) and by root. A new cap on `provider:<name>` would overwrite the owner's own limit. And a limit that is raised did not grant the requests queued behind it, so lifting the cap would have left them waiting until some unrelated lease ended.

## Working approach

- `CapacityPolicy(unknown_quota_cap, audit_headroom, audit_roles)` has no defaults for the two numbers. The audit roles default to the ones the audit lifecycle names (`opus-auditor`, `sol-auditor`, `astra-judge`, section 7.1). The spec's budget table gives hard budgets of 90, 180 and 240 minutes for them, which is the grounded basis for the owner's choice of headroom.
- Every provider starts `unknown`. With a policy, each provider gets its own resource scope `quota:<provider>`, set to the cap at start, so the owner's `provider:<name>` limit is untouched. `set_provider_status` moves a provider between `unknown` (the cap), `available` (the spec ceiling of 12) and `unavailable` (no launch at all, a reported block with the reason `provider-unavailable:<provider>`).
- `Store.set_limit` now grants the queued requests a higher limit admits. The broker starts them.
- A work launch is also blocked when an audit role's provider is unavailable (`audit-headroom:provider-unavailable:<provider>`, once per provider) or when the root would not keep `audit_headroom` minutes after the launch's own hard budget (`audit-headroom:no-time`). A root with no deadline has no time to protect. Audit, judge, escalation and verification roles are never held back by headroom, so they can still run when work is stopped. Which roles those are comes from the timeout policy's own classes plus the four verification roles, not from a list of work roles.
- `capacity_report()` shows each provider's status, a quota that is always `unknown`, the cap in force and the leases it holds.

## Proof

- Tests: 524 in all, OK on macOS (3.15) and on Fedora (3.13, 3.14). RT-19 on fakes: an unknown quota caps and queues, available lifts the cap and starts what queued, an unavailable provider blocks an audit with the reason reported and nothing started elsewhere, headroom blocks work and never audits or verification, the time boundary is exact.
- Mutation check in a scratch copy: capacity module 27 of 27, new broker code 55 of 55, store change 2 of 2, and the earlier recovery (57) and retry (70) sets again.
- Survivors found: a missing test for the caller's own resources, for an unknown root, for a root whose time ran out with zero headroom asked, for a non-string provider, and for status without a policy. Two were redundant code and were removed: clamping a negative time before `effective_budget` (which clamps it), and skipping the cap for `unavailable` (a provider that is not known to be available keeps the cap).

## Mistakes worth remembering

- A new attribute named `_status` collided with an existing helper of the same name and broke every launch. Check the class for the name before adding an attribute.
- In a headroom test, the unknown-quota cap queued the audit I expected to start. Give such tests a cap high enough to stay out of the way.
- A note with no root is invisible to a helper that filters events by root. Read all events for those.

## Not done here

Statuses live in memory, so a restart makes every provider unknown again, which is the safe direction. Nothing sets a status from real signals yet: the adapters (H1) must report availability from the installed client, and usage signals only where the client documents them. The time headroom ignores the cost of verification replay and the queue length. Parallel auditors count once, not as a sum, because the spec runs them concurrently.
