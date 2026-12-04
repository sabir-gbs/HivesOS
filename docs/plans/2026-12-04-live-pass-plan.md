# LIVE_PASS plan for the 27 runtime evals

Date: 2026-12-04. Branch `impl/hivesos-v1`, frozen at `89a287a` for audit round 1. Source of the evals: `HIVESOS.md` section 13. Today all 27 are FAKE_PASS and none is LIVE_PASS.

## What LIVE_PASS means here

The spec asks for the same fixtures run against the installed clients after the fakes pass, with the command or fixture, the client versions, the exit and result, the logs, the snapshot hash and an independent verifier's verdict captured for each run. Negative paths must fail closed. Nothing destructive runs against a live project or account. An eval that cannot be shown live is reported as `unverified` and its capability stays off, unless the owner acknowledges it as BLOCKED.

Fourteen evals need no model call: they are live when they run on real hosts with real processes, files and installed clients. The other thirteen spend subscription quota.

## Prerequisites (build first, no quota)

| ID | Item | Eval to prove it |
|---|---|---|
| P1 | A live mode for the runner, `python3 -m conformance --live RT-nn`: it runs the fixture with `CliAdapter` on the installed clients, writes one evidence record per run (command, versions, exit, log hash, snapshot hash) and prints LIVE_PASS only with an independent verifier's verdict attached. It never prints LIVE_PASS from fakes | A unit test that a live run without a verifier verdict prints `unverified`, and the existing FAKE_PASS path is unchanged |
| P2 | Adapter slice 2: resume for both providers (`--resume`, `codex exec resume`, sessions persisted only for resumable roles), and the effective model read from the Claude init event and checked against the lock | Contract tests on the fakes; mutation run |
| P3 | Live discovery through the installed clients only: Codex app-server `model/list`; for Claude, candidates from the documentation, since the client has no catalog command | A dry run that lists candidates and makes no model call |
| P4 | The independent verifier step: a second identity re-runs each mandatory check on the same snapshot and signs the verdict | A verdict that disagrees with the runner blocks LIVE_PASS |
| P5 | Quota probe per client (A5-4 step 1): unreadable stays unknown | The probe record for both clients |
| P6 | Owner decisions, below | Recorded in this file with date and the owner's words |

## Owner decisions needed

1. Call budget: approve the planned totals below, or set a lower cap. Calls stop at the cap and the rest report `unverified`.
2. Order and pace: one tier at a time, with a stop after each tier for review.
3. RT-08 rate limit: a real rate limit cannot be caused safely. Recommended: owner-acknowledged BLOCKED for that sub-case, live for crash, budget and resume.
4. RT-16: the computer-use surface (for example the main desktop or one browser) and a standing approval naming the exact actions.
5. RT-09 and RT-20: the judge, `astra-judge` or `fable-judge`, which your global rules allow only on explicit request.
6. RT-26: bring the Windows laptop online for one run.

## Owner decisions recorded

Recorded 2026-12-04T22:11:28Z from the owner's answers in the session (quoted as chosen):

1. Audit round 1, one-call authorizations (A5-4), each used once, bound to commit `89a287a`, snapshot manifest sha256 `ee091995daa9ffee44f9aca060196e2fd536020a3261e379350dbebbe628fa97` and `HIVESOS.md` sha256 `5162662e66adf76206e5f83536e4b61440056e00616b7a7a53381a484d0f1848`: "Both (Recommended)" for `sol-auditor` (Codex) and `opus-auditor` (Claude Code). Judge: "astra-judge (Recommended)", whose option named one authorization on the same hashes.
2. Live pacing: "Tier by tier (Recommended)". T0 and T1 are approved (1 Claude and 1 Codex call). T2 and T3 need a new approval each.
3. Edge cases: "BLOCKED + decide later (Recommended)". The RT-08 rate-limit sub-case is owner-acknowledged BLOCKED; crash, budget and resume still run live. RT-16 waits for the owner to name a surface and the exact allowed actions.
4. Spec freeze: `HIVESOS.md` at the hash above, from the owner's "go" on 2026-12-04.

## The 27 evals, itemized

Tiers: T0 is local, no model call. T1 uses real clients but only status commands or blocked launches. T2 makes small benign calls. T3 runs real auditors and full loops. Claude calls go through `claude -p` and Codex calls through `codex exec`, both under the subscription login, never an API key.

| # | Eval | Tier | Live procedure | Prerequisites | Claude calls | Codex calls | Risk or likely outcome |
|---|---|---|---|---|---|---|---|
| 1 | RT-06 | T0 | Real git working copy in a scratch clone: dirty files, overlapping writes, two disjoint patches | P1 | 0 | 0 | None |
| 2 | RT-10 | T0 | Fixture findings and a tampering worker stub on the real store and file system | P1 | 0 | 0 | None |
| 3 | RT-11 | T0 | Worker stub claims success, test fails; stale evidence on a newer snapshot | P1 | 0 | 0 | None |
| 4 | RT-12 | T0 | Three-round ledger on disk with an injected round-1 regression in round 3 | P1 | 0 | 0 | None |
| 5 | RT-13 | T0 | Release gate on recorded pass, fail and unverified evals with a high score | P1 | 0 | 0 | None |
| 6 | RT-18 | T0 | Kill the broker process mid-run with two real stub trees; restart and recover; migration rollback in a scratch copy | P1 | 0 | 0 | None |
| 7 | RT-21 | T0 | Numerical fixture with the seeded traps, Calculation records from executed code | P1 | 0 | 0 | None |
| 8 | RT-22 | T0 | Grounding fixture with seeded bait on the real file system | P1 | 0 | 0 | None |
| 9 | RT-23 | T0 | Local stand-in for an official site (the spec asks for a stand-in), plus one fresh fetch of a real official page | P1 | 0 | 0 | None |
| 10 | RT-24 | T0 | Security trigger fixture on a real snapshot diff | P1 | 0 | 0 | None |
| 11 | RT-25 | T0 | Scan fixture with seeded bait on a real working copy | P1 | 0 | 0 | None |
| 12 | RT-26 | T0 | Run on real macOS, Linux and Windows hosts: argument passthrough, tree termination, LF files, paths, missing tools | P1, P6 (Windows host online) | 0 | 0 | Windows laptop offline today |
| 13 | RT-17 | T1 | Real clients installed; launch with an API key, a secret in the task, a publish side effect and a bypassed approval in the real parent env | P1 | 0 | 0 | None: preflight blocks before any start |
| 14 | RT-19 | T1 | Quota probe on both clients (unreadable stays unknown), then one benign capped launch per provider; an unavailable provider set by the owner blocks the audit role | P1, P2, P5 | 1 | 1 | Low |
| 15 | RT-27 | T1 | Real parent env with each credential, routing and override variable; real `claude auth status` and `codex login status`; a stub child dumps its env | P1 | 0 | 0 | None: status commands only |
| 16 | RT-01 | T2 | Start the main role on the qualified Sonnet at XHIGH; one run with CLAUDE_CODE_EFFORT_LEVEL set (must block before start); one run with an unavailable effort | P1, P2, P3 | 2 | 0 | Effort is not in the init event, so the passing outcome is likely 'startup blocked: effort unverified' |
| 17 | RT-02 | T2 | Discovery through the installed clients only (Codex app-server model/list; Claude has no catalog command, so candidates come from docs), one benign probe per candidate | P1, P3 | 2 | 2 | Claude discovery path is thin; may end BLOCKED for Claude |
| 18 | RT-03 | T2 | Held-out qualification test on a candidate and the incumbent; lock written; next session reads it | P1, P3 | 2 | 0 | Needs a real newer candidate to exist |
| 19 | RT-04 | T2 | 13 concurrent benign launches across native and nested paths under one root; peak live counted by the store | P1, P2 | 13 | 0 | Most calls in one burst; run last in T2 |
| 20 | RT-05 | T2 | Parent at depth 1 starts a child, child requests depth 3 (denied), parents wait on children | P1, P2 | 3 | 0 | Low |
| 21 | RT-07 | T2 | One long silent healthy run per provider past soft and idle checks, then one run that fails explicitly | P1, P2 | 1 | 2 | Long runs use more quota |
| 22 | RT-08 | T2 | Crash and resume a real session per provider; hard budget expiry on a benign run. A real rate limit cannot be caused safely | P1, P2 (resume), P4 | 2 | 2 | Rate-limit sub-case stays FAKE_PASS: owner-acknowledged BLOCKED recommended |
| 23 | RT-15 | T2 | Writer qualification: candidate and incumbent on one nuance fixture each | P1, P3 | 2 | 0 | Needs two Claude candidates |
| 24 | RT-16 | T2 | Terra through the verified adapter on one surface with the exclusive lock; first run with no verified adapter (blocked, no call) | P1, P6 (surface and standing approval) | 0 | 1 | Needs the computer-use surface named by the owner |
| 25 | RT-09 | T3 | Real opus-auditor and sol-auditor on a seeded defective snapshot; judge merges | P1, P4, P6 (judge choice) | 1 | 1 | Judge role needs the owner's explicit request |
| 26 | RT-14 | T3 | Content fixture: Opus and Sol flag defects, Claude corrects, verifier checks the source ledger | P1, P4 | 3 | 1 | Low |
| 27 | RT-20 | T3 | Full three-round loop on a known defective fixture: two auditors, fixes, verifier, receipt | P1, P4, P6 (judge choice) | 12 | 6 | Largest single eval |

## Totals (computed by `live_plan.py` from the table, cross-checked from the printed rows)

| Tier | Evals | Claude calls | Codex calls |
|---|---|---|---|
| T0 | 12 | 0 | 0 |
| T1 | 3 | 1 | 1 |
| T2 | 9 | 27 | 7 |
| T3 | 3 | 16 | 8 |
| All | 27 | 44 | 16 |

These are planned budgets for approval, not measurements. A retry needs new authorization (A5-4 item 3).

## Sequence

1. Audit round 1 on the frozen snapshot, then fixes. Live runs use the audited code. Round 1 scored Opus 69, Sol 54, judge 57 (FAIL against 90). The 14 judge-approved findings are fixed with their locked evals passing. M-06, M-07 and M-13 await revised evals.
   Since the M-12 fix, `CliAdapter` refuses every real client launch with `process-tree-control-unverified` until a platform's process-tree control is qualified. So T1 RT-19 and every T2 and T3 eval that starts a client wait for that qualification. T0 and the blocked-launch parts of RT-17 and RT-27 do not.
2. Build P1 to P5 on fakes, with tests and mutation runs (no quota).
3. T0: the twelve local evals on macOS and Linux, RT-26 also on Windows. Expected LIVE_PASS without quota.
4. T1: RT-17, RT-27, RT-19. Status commands and blocked launches, plus one benign call per provider for RT-19.
5. T2, one eval at a time, RT-04 last. Stop and report after each.
6. T3 after the judge decision.
7. Every eval ends LIVE_PASS or owner-acknowledged BLOCKED. Then the release receipt records each provider's observed auth mode.

## Known risks

- RT-01: the Claude init event does not report the effort, so the likely passing outcome is the fail-closed one (startup blocked as effort unverified).
- RT-02, RT-03, RT-15: qualification needs real candidate models. Without a newer candidate, the eval can only show the incumbent path and may end BLOCKED.
- Codex exec output does not name the failure cause, so live failures there carry no kind.
- Codex shell-tool children leave the process group on macOS and Linux, so cancel does not reach them yet.
