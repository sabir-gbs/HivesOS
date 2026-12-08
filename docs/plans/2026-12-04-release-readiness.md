# Release readiness plan for v1.0.0

Date: 2026-12-04. Branch: `impl/hivesos-v1`. Source of the gates: `HIVESOS.md` sections 10 and 13 and `docs/plans/2026-12-02-implementation-plan.md` section 10.

## Bottom line

Version 1.0.0 is not releasable today under the project's own rules. The release sequence needs every stage through S9 complete, every runtime eval at LIVE_PASS or an owner-acknowledged BLOCKED, three audit rounds with an evidence-backed 100 of 100, the skill install (S10), and then the project lead merging, tagging and publishing. S8 recorded FAKE_PASS on fakes for RT-01 through RT-27. This snapshot requires independent replay. The live canaries and release audit remain open.

What can be done today: build and verify everything that does not need the owner, push it on the branch, and open the pull request. What only the owner can do: confirm the audit calls, authorize the live canaries, merge, tag and publish.

## Candidate 1.0.0-rc.1 (2026-12-07)

The branch is prepared as a pre-release candidate for the project lead to review. It claims no live capability: the status table and the list of what is not built are in `CHANGELOG.md`. Merging, tagging `v1.0.0-rc.1` and publishing are the lead's. Version 1.0.0 still needs C4 to C6 below.

## Priority rules

- Critical: a release gate in the sequence above, or a safety rule the specification makes mandatory.
- High: needed by a critical item, or by cutover.
- Medium: a documented limit with an upgrade path. No release gate.
- Low: polish, or work that follows the release.

## Open items

Every item ends with its eval. An item is done only when the eval gives the stated result and the shared checks below also pass.

### Critical

| ID | Item | Owner gate | Eval and expected result |
|---|---|---|---|
| C1 | Done 2026-12-07: `python3 -m hivesos.inventory` read both clients as subscription logins with no blockers (Claude Code 2.1.339, Codex 0.174.0). Land the auth-mode slice: `hivesos/auth.py`, the broker auth gate, the 21 added credential variables, eight ApiReference records | None | `python3 -m unittest discover -s tests -t .` exits 0 on macOS, Fedora and CI. Every non-equivalent mutant killed. `claude auth status` and `codex login status` read through the module on this machine give `ok` with no blockers |
| C2 | The components the evals need and no code yet provides. S1 inventory and dry-run discovery (RT-01, RT-02). S5 health states (S5a done), crash reconciliation (S5b done), rate-limit backoff and resume (S5c done), quota-unknown handling (S5d done), isolation (S5e done) (RT-07, RT-08, RT-18, RT-19). RT-06 workspace and integration (done on temporary directories, `hivesos/workspace.py`). S6 audit, eval and judge loop, evidence manifest, release receipt, security triggers, scan record check, numerical and grounding verifiers, API documentation verifier (RT-09 to RT-13, RT-20 to RT-25). S7 content and computer-use profiles (RT-14 to RT-16) | None for fakes. Live discovery needs the installed clients | One test per rule for each component, written first. Mutation check in a scratch copy with zero survivors. `python3 -m hivesos.specgen --check` exits 0 |
| C3 | Report built 2026-12-07 on fakes (`conformance/report.py`, `--json -`). Open: a passing audit (cycle 2 failed after round 3 on 2026-12-07, and the fixes made after it are not audited), and the run on the audited snapshot, attached to the release receipt. S8 recorded FAKE_PASS on fakes. | None for fake runs | From a fresh clone of the audited commit, whoever runs the release evals runs python3 -B -E -S -m conformance --require-all --json - with stdout captured in a file outside the clone, requires exit 0, and records in the release record the SHA-256 of that file (sha256sum FILE, shasum -a 256 FILE or Get-FileHash FILE), which must equal the file-sha256 value the run printed on stderr, not the report value. A fresh clone with -B has no bytecode cache that could stand in for the hashed source, and -E -S keep inherited Python settings from importing another checkout. This run and the release check below are refused with release-run-needs-B-E-S without those flags or with -X pycache_prefix, and with bytecode-cache-present when the tree holds a compiled file or a __pycache__ entry. On Windows capture with cmd or PowerShell 7.4 or newer: older PowerShell rewrites redirected program output as text. Then python3 -B -E -S -m conformance.report --expected-sha256 DIGEST FILE from the same clone, with DIGEST taken from the record, prints verified and exits 0. Attach that file to the release receipt. Limit (owner-accepted, 2026-12-07): the report shows what the audited commit's own code reported on that run, and the release check is that commit's code too. The run is not sandboxed: the commit's code runs with the evaluator's user rights and environment, so it can read any credential in that environment and write anywhere that user can. The tree hash compares file names and contents before and after the run. It does not see a write outside the clone, under .git, .venv, .hivesos-private, sessions or generated at the top, or to a __pycache__, .pyc or .DS_Store entry, nor a change undone before the run ends. Output printed while the commands import the checkout, before they silence it, still reaches the console. The report is no defense against hostile code in that commit, which review has to catch. A completed failed check gives FAIL. An unrun check gives NOT_RUN or BLOCKED. |
| C4 | Spec freeze, then three audit rounds by `opus-auditor` and `sol-auditor` with `astra-judge` or `fable-judge`, ten criteria each, every approved finding closed with its eval | Owner confirms each high-risk review call. Owner approves the freeze | A release receipt with three rounds, ten scores per round, the judge verdict and the denominator of mandatory evals. Round 3 is an evidence-backed 100 of 100 |
| C5 | S9 authenticated canaries: every eval at LIVE_PASS or an owner-acknowledged BLOCKED | Owner names providers and call counts and permits subscription quota. Owner authorizes any cutover | Each live result carries the command, client versions, exit status, logs and a verifier verdict. The receipt lists the observed auth mode of each provider |
| C6 | Merge, tag `v1.0.0`, publish the GitHub release | Project lead only. No agent merges, tags or releases | The tag points at the audited snapshot hash. The release notes are the `CHANGELOG.md` section. Every shared check below passes on the tagged commit |

### High

| ID | Item | Owner gate | Eval and expected result |
|---|---|---|---|
| H1 | First slice done 2026-12-04 on fakes (`hivesos/adapters.py`, start, poll, cancel, locate; 22 of 24 mutants killed, one hang, one equivalent). Open: resume, Codex setsid children, reattach after restart, a live canary. Findings: `docs/plans/2026-12-04-adapter-install-auth-findings.md`. Real provider adapters for Claude Code and Codex behind the broker interface (`start`, `poll`, `cancel`), built on `hivesos/argv.py` | None to build. Running them against a client uses quota | A contract suite passes against the fake adapter and against a stub executable on each platform. No API key reaches a child. The ApiReference for each call exists before the call runs |
| H2 | Done 2026-12-04 (`hivesos.auth.session_reader`, `SessionReaderTests`, 12 of 12 mutants killed). Wire a per-session cached auth reader into the broker, so `Broker(auth=...)` is fed by `hivesos.auth` | None | A launch with the reader set to `api_key`, then to `claude.ai`, is blocked, then started, with one status call per session and not per launch |
| H3 | Findings: `docs/plans/2026-12-04-adapter-install-auth-findings.md`. S10 one-line skill install. Check the install mechanism against the live Claude Code documentation first | None | A scratch install on a clean config directory loads the skill. The README shows the one line |
| H4 | Windows real-host run for RT-26 (the laptop was offline on 2026-12-04) | Laptop must be online | The suite passes on the Windows host. CI already covers Windows |
| H5 | Owner decisions: providers and call counts for canaries, the computer-use surface for RT-16, cutover authorization and rollback window | Owner | Each decision is recorded in the plan with its date and the owner's words |
| H6 | Pull request from `impl/hivesos-v1` to `main` with release notes and a list of every NOT_RUN eval | Owner merges | The pull request exists, CI is green on all nine jobs, the description lists each eval status |

### Medium

| ID | Item | Eval and expected result |
|---|---|---|
| M1 | Broker limits: queued task text held only in memory, hand-back with no checkpoint, no owner-approval record for external side effects, one thread | Each limit has a test that fails before the fix and passes after, or stays documented with its reason |
| M2 | Store limits: no hash chain on events, one FIFO queue across roots | A tamper test on the event chain fails on a changed row |
| M3 | Record schemas beyond the typed floor | Each newly typed field has a valid and an invalid fixture |
| M4 | Done 2026-12-04 for the file sources (19 of 19 mutants killed); MDM, registry and the Codex cloud bundle remain. Sources found 2026-12-04, including fail-open gaps (managed settings, Codex managed layers): `docs/plans/2026-12-04-adapter-install-auth-findings.md`. Auth reader gaps: managed settings, identity overrides in a settings `env` block, Codex profile files, the variable that moves the Anthropic profile directory | Each source read has an ApiReference and a test with a seeded hazard |
| M5 | Static typing is not checked (`mypy` is not installed here) | `python3 -m mypy hivesos` exits 0 once installed in a scratch environment |
| M6 | Repository settings still open: Discussions and a social preview image | The owner sets them. Nothing for an agent to do |

### Low

| ID | Item | Eval and expected result |
|---|---|---|
| L1 | Launch package and announcement | Drafts only. Nothing is posted without the owner's authorization |
| L2 | S11 Rust implementation after 1.0.0 | The same conformance tests pass against the Rust build |
| L3 | Documentation polish | `README.md`, `docs/` and `CHANGELOG.md` agree with `HIVESOS.md` |

## Shared checks for every item

1. The test is written first and seen to fail for the right reason.
2. Safety code survives a mutation check in a scratch copy with the bytecode cache cleared. A survivor is either killed by a new test or shown to be equivalent.
3. `python3 -m unittest discover -s tests -t .` exits 0 locally, on Fedora and in CI on Windows, macOS and Linux.
4. `python3 -m hivesos.specgen --check` exits 0.
5. The canonical secret scan returns no match and the private-path grep finds nothing in the changed files.
6. Every API, flag and variable has an ApiReference read live in the same task. Numbers come from executed code.
7. A learnings note is written for every non-trivial solve.
8. Commits carry both co-author trailers and are pushed to `impl/hivesos-v1`. Nothing goes to `main`.

## Today

1. C1, finished and pushed.
2. C2 and C3 in the order the owner approved: S1, then S5 to S7, then the S8 runner. Each slice is pushed when its checks pass, so progress is durable and the CI result is on record.
3. H6, the pull request, once the slices that can be built today are in.
4. Stop at the gates. C4 to C6 and the live parts of H1 and H4 wait for the owner.

## Recommendation for what is published today

Tag nothing as 1.0.0 until the gates pass. If the owner wants something published today, publish the pull request and, after merging, a pre-release such as `v1.0.0-rc.1` whose notes list every eval that is NOT_RUN. The tag name and the merge are the owner's decision.
