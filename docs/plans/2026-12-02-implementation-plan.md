# HivesOS implementation plan

Date: 2026-12-02. Source of truth: [HIVESOS.md](../../HIVESOS.md) v1.0.0. This plan changes nothing in the spec. The exceptions are Amendment 1 (numerical analysis from executed code), Amendment 2 (no guessing, and live official API documentation) and Amendment 3 (mandatory security review, and a scan before any change) Amendment 4 (macOS, Linux and Windows) and Amendment 5 (provider CLIs only, never API keys), applied on 2026-12-02 at the owner's direction and recorded in Appendix B of the spec. None has had an audit round yet. Where the spec is silent or inconsistent, the plan records a finding and the resolution, and the spec owner decides.

## 1. Status vocabulary

Every result is reported at exactly one level. Nothing is promoted without evidence.

| Level | Meaning |
|---|---|
| NOT_RUN | Written, not executed |
| FAKE_PASS | Passed against fake provider adapters (spec section 13 step 1) |
| LIVE_PASS | Passed against an authenticated installed client (spec section 13 step 2) |
| BLOCKED | Cannot run until a named external condition is met |

The release gate needs LIVE_PASS (or an explicit BLOCKED with owner acknowledgement) for all 27 runtime evals. FAKE_PASS alone never counts as release evidence.

## 2. Build constraints

- Build in this repository on an isolated branch, alongside the existing Hives workflow. Nothing outside this repository is modified before the owner authorizes cutover.
- The main session authors all high-risk code (broker launch path, leases, billing firewall, secret handling) directly. Delegated subagents get bounded, low or medium risk work with an executable eval per item.
- Every high-risk review call by a Claude or Codex auditor needs the owner's one-call confirmation, bound to one provider and the reviewed artifact hashes, used once. Requests are batched at round boundaries.
- Concurrency stays at or below the stricter of the spec ceiling (12) and the legacy Hives ceiling (10) until cutover.
- Core runtime uses the Python standard library only (Python 3.15), JSON for machine-readable files, and `unittest`. No third-party packages. This departs from the suggested `.yaml` layout in spec section 11 because the standard library has no YAML parser, and the layout is marked as a suggestion.
- Version 1 is Python only, for maximum portability. A later Rust version reads the same generated files and state and must pass the same tests. No speed, CPU, GPU or memory claim is made until it is measured, and GPU use is not yet part of the specification.
- Private inventory of the owner's existing configuration stays outside this repository.
- HivesOS runs on macOS, Linux and Windows (owner, 2026-12-02). CI runs the tests on all three. Stage 4 and 5 hide process-tree ownership behind one platform adapter (a process group on POSIX, a job object on Windows), resolve provider command-line tools by path lookup without a shell (how each tool installs on Windows is unknown until it is checked against the installed client and its live documentation in Stage 4), compare paths without assuming case sensitivity, and replace `grep`-based scans with Python. Whether Codex computer use exists on a given platform is unknown until qualified there, and the answer is BLOCKED, never assumed.

## 3. Spec findings recorded before implementation

| ID | Finding | Resolution and eval |
|---|---|---|
| F-01 | Section 6 worked examples annotate the overrides with comparison values that do not match the stated multipliers. Sol XHIGH hard 120 x 1.5 is 180, so "not 270" is wrong. Astra XHIGH hard 180 x 1.5 is 270, and 360 is the 2.0 value. The overrides themselves (180 and 240) are unaffected. | Propose replacing the two parentheticals. Eval: `tests/test_budget.py` asserts the computed values and the override values. |
| F-02 | Section 6 names the multiplier class "complex engineering/evaluator" but maps no role to it. | Explicit role-to-class map generated into `policies/timeouts.json`; needs owner or judge approval. Amendment 1 roles: `numerical-verifier` is classed as an evaluator (1.25) and `numerical-analyst` as routine (1.0). Eval: every role in the registry has exactly one class. |
| F-03 | 59 of 68 roles appear only as a registry row. No per-role tool allowlist, sandbox mode, allowed paths or output contract is defined. | Stage 3 defines a role profile schema and generates each profile. Needs owner review of defaults. |
| F-04 | Spec ceiling is 12 concurrent subagents, the legacy Hives ceiling is 10. | The stricter value applies until cutover. |
| F-05 | The documentation links in section 12 and the `CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS` setting are not verified in this environment. | Resolved 2026-12-02 for the setting: the official environment variable page documents `CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS` (requires v2.1.217 or later) and `CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH`, and the installed client is 2.1.334. The records are in `docs/api-references/`. The other section 12 links are checked when their stage needs them. |
| F-06 | Appendix A is a self-audit by the authoring assistant. Only its final hash is reproducible from this file; the final hash was recomputed and matches the text before Appendix A. | Appendix A is not release evidence. |

## 4. Stages (spec section 11 sequence)

| Stage | Deliverable | Runtime evals it feeds |
|---|---|---|
| S1 | Read-only inventory and dry-run discovery tool | RT-01, RT-02 |
| S2 | JSON schemas, validator, SQLite WAL state store, append-only event log, leases with fencing tokens and idempotency keys | RT-04, RT-05, RT-08, RT-10, RT-11, RT-18 |
| S3 | Registry and timeout policy generated from the spec, model catalog normalizer, qualification cache, session lock, atomic agent generation | RT-01, RT-02, RT-03, RT-15 |
| S4 | Broker and scheduler, Claude and Codex adapters (fake and real argv builders), computer-use adapter interface, the platform adapter for process-tree control | RT-04, RT-05, RT-06, RT-07, RT-17, RT-23, RT-26, RT-27 |
| S5 | Timeout budgets, health states, crash reconciliation, isolation | RT-07, RT-08, RT-18, RT-19 |
| S6 | Audit, eval and judge loop, evidence manifest, release receipt, security triggers, scan record check | RT-09, RT-10, RT-11, RT-12, RT-13, RT-20, RT-21, RT-22, RT-24, RT-25 |
| S7 | Content and computer-use profiles | RT-14, RT-15, RT-16 |
| S8 | Fixture runner for RT-01 to RT-27 with fake adapters, plus adversarial tests | All, at FAKE_PASS |
| S9 | Authenticated canaries and cutover | All, at LIVE_PASS; cutover only on owner authorization |
| S10 | One-line Claude Code skill install with instructions on GitHub, built after all other stages. The install mechanism is checked against the live official Claude Code documentation first | None (packaging) |
| S11 | Rust implementation of the scripts, after 1.0.0, for speed and resource use. It reads the same files and state and passes the same conformance tests | The same runtime evals |

## 5. Runtime eval readiness

| Evals | Fake adapters | Needs live client | Notes |
|---|---|---|---|
| RT-01 to RT-13, RT-15, RT-17 to RT-19 | Yes | Yes, for the model and effort identity checks | Live runs consume subscription quota and need the owner's go |
| RT-14 | Fixture logic only | Yes | Fact-check by Opus and Sol on a seeded content fixture |
| RT-16 | First case only (adapter absent, so blocked) | Second case needs a verified extension-free computer-use adapter | BLOCKED until the owner names the surface |
| RT-20 | Deterministic loop with fake agents | Yes | Full live loop is the last eval to run |
| RT-21 | Deterministic fixture with a fake analyst and verifier | Yes, for the model identity check | Needs a verified isolated numerical interpreter first |
| RT-22 | Deterministic bait fixture with fake agents | Yes, for the model identity check | The verifier must catch every seeded fabrication |
| RT-23 | Local stand-in documentation server | Yes, plus a live read of the official pages | Official documentation is read live, never from memory |
| RT-24 | Seeded diffs and a fake `security-auditor` | Yes, for the model identity check | Trigger matching is code, so the whole eval runs without a model except the review itself |
| RT-25 | Seeded worker diffs and scan records | No | Fully deterministic: hashes, search counts and the reach-list comparison are code |
| RT-27 | A seeded environment, a seeded CLI configuration and a source scan | No | Fully deterministic. The live client documentation was read on 2026-12-04 and the configuration readers are built (`hivesos/auth.py`), so RT-27 waits only for the fixture runner (S8) |
| RT-26 | Stub tools and stub process trees, run once per OS | No | Needs a run on each of macOS, Linux and Windows. A platform that was not run is NOT_RUN. CI covers the stubs, the owner's hosts cover the real tools |

## 6. Audit gates

For each release candidate: three sequential rounds, ten criteria worth ten points each, `opus-auditor` and `sol-auditor` auditing the same frozen snapshot independently, `astra-judge` or `fable-judge` adjudicating, every approved finding carrying remediation text and an executable eval, workers implementing, independent verifiers re-running. Round 3 requires an evidence-backed 100 of 100 with all mandatory evals passing. Failing that, the result is reported as incomplete with the blockers listed.

## 7. Owner decisions that gate later stages

1. Live canaries: which providers, how many calls, and permission to spend subscription quota (S9).
2. One-call review confirmations at each audit round (section 2).
3. Computer-use surface for Terra, extension-free (RT-16, S7).
4. Cutover authorization, and the rollback window (S9).
5. Decided 2026-12-02: license (AGPL-3.0-or-later for code, CC BY-SA 4.0 for the specification and docs) and a ruleset on `main`. Open: Discussions and a social preview image.

## 8. Rollback

Nothing outside this repository changes before cutover, so rollback before cutover is deleting the implementation branch. At cutover the existing configuration is backed up first, a migration map from legacy names to stable roles is recorded, and rollback restores the backup and reconciles any live process.

## 9. Stage status

Status uses the section 1 vocabulary. Component tests are not runtime evals: RT-01 to RT-27 all remain NOT_RUN until the fixture runner (S8) exists.

| Stage | State | Evidence |
|---|---|---|
| S1 inventory and discovery | Inventory done (`hivesos/inventory.py`, run with `python3 -m hivesos.inventory`). Model discovery is not started: it needs the Codex App Server or a live Claude probe, which spend quota and need the owner's go | 384 tests in all, 83 of 83 mutants killed |
| S2 state store, leases, fencing | Store, record schemas and validator done (`hivesos/store.py`, `schemas/`, `hivesos/schema.py`). Schemas are a floor: only enums, hashes, timestamps, IDs, booleans and a few lists are typed, every other field is a non-empty string until an amendment types it | 38 store tests, 19 of 19 mutants killed, concurrency test 25 of 25 runs |
| S3 registry, policy, qualification | Registry and timeout policy generation, catalog normalizer, qualification decisions, role selection and the session lock done on fixtures (`hivesos/catalog.py`, `hivesos/session.py`). Live discovery and agent definition generation need the adapters (S4) and the live client documentation, so they are not started | 30 tests, 5 of 5 mutants killed; catalog 30 of 30 and session lock 18 of 18 mutants killed |
| S4 | Started. Documentation read live and recorded as six ApiReference records (`docs/api-references/`). `hivesos/argv.py` builds exact Claude Code and Codex command lines and clean child environments, and `tests/test_cli_only.py` enforces the CLI-only rule. `hivesos/proctree.py` is the platform adapter: process groups on POSIX, job objects on Windows, confirmed termination, private logs. Process-control documentation (Python, POSIX, Microsoft Learn) is recorded as 15 more ApiReference records. `hivesos/broker.py` is the one launch path, built on a fake adapter (`tests/fakes.py`), with `hivesos/redact.py` and three new store methods (`live_leases`, `queued_parent_ids`, `note`). `hivesos/auth.py` reads each provider's auth mode and the settings that override it, and the broker blocks on it (eight more ApiReference records, read live on 2026-12-04). Not started: the real provider adapters, the cached auth reader that S1 and S5 will wire into the broker, and discovery. The workspace and integration component behind RT-06 is done (`hivesos/workspace.py`: base snapshot, worker copy, patches, one writer per file, conflict-stopping merge with regression checks on a merged candidate and rollback) | 384 tests, run on macOS (Python 3.15) and on Fedora (3.13 and 3.14). The Windows laptop was offline, so Windows is covered by CI only. Broker 65 of 65 (plus 13 of 13 for the auth gate), redact 16 of 16, the new store methods 11 of 11 and auth 97 of 97 mutants killed. argv 27 of 27 mutants killed. proctree: 23 of 23 POSIX mutants killed on macOS and 20 of 20 Windows mutants killed on Windows 11, each in a scratch copy. RT-26 a and b component tests pass on macOS, Fedora and Windows, and the eval itself stays NOT_RUN until the fixture runner (S8). Workspace and integration: 82 tests, 136 of 141 mutants killed and 5 shown equivalent. 670 tests in all after it, OK on macOS (3.15) and Fedora (3.13, 3.14). RT-06 stays NOT_RUN until S8 |
| S5 | S5a done: the supervisor (`hivesos/supervisor.py`): health inspection, rate-limit pause, hard budget with bounded extension and `timed-out`. S5b done: crash recovery (`Broker.recover`, adapter `locate`): adopt, release or hold for an operator. S5c done: bounded backoff (`hivesos/backoff.py`, owner-set numbers), failure kinds and a guarded `Broker.retry` with session resume. S5d done: capacity rules (`hivesos/capacity.py`): an unknown quota is a cap, an unavailable provider is blocked, audit headroom is kept before more work. S5e done: isolation (`hivesos/isolation.py`): platform-correct path rules, a product-side scan, staged clean copies with a verifiable manifest. S5 is complete on fakes | 583 tests in all, run on macOS (3.15) and Fedora (3.13, 3.14). Supervisor 90 of 90 mutants killed, recovery 57 of 57, backoff 39 of 39, retry and failure code 70 of 70, capacity 27 of 27 and its broker code 55 of 55, isolation 111 of 111 detected (one by a hang). RT-07, RT-08, RT-18 and RT-19 stay NOT_RUN until the fixture runner (S8) |
| S6 | S6a done: canonical hashing, the eval lock and the evidence manifest verifier (`hivesos/evidence.py`). S6b done: finding admission, replay, negative controls and claim assessment (`hivesos/evals.py`). S6c done: scoring and the round barrier with regression reopening (`hivesos/rounds.py`). S6d done: the release gate and the immutable receipt (`hivesos/receipt.py`). S6e done: security triggers, the fail-closed check, loosening, the security review gate and the receipt's security section (`hivesos/security.py`, `policies/security-triggers.json`, `hivesos/receipt.py`). S6f done: the scan record verifier (`hivesos/scan.py`). S6g done: judge reconciliation (`hivesos/judge.py`). S6h done: computed figures (`hivesos/figures.py`). S6i done: grounding (`hivesos/grounding.py`). S6j done: API documentation verification (`hivesos/apiref.py`). S6 is complete on fixtures | 494 new tests (46, 59, 65, 58, 56, 46, 38, 51, 35 and 39), 83 of 83, 93 of 93, 147 of 150, 123 of 124 (plus 52 of 52 for the security section), 102 of 104, 93 of 93, 82 of 82, 127 of 127, 75 of 75 and 86 of 86 mutants killed (9 equivalent shown). 1163 tests in all on macOS (3.15). RT-09 to RT-13, RT-20 to RT-25 stay NOT_RUN until S8 |
| S7 | Started: the computer-use gate (`hivesos/computeruse.py`, RT-16 and RT-26 f), the content remediation checks (`hivesos/content.py`) and the opinion label and date kind in the grounding verifier (RT-14). Not built: the content and computer-use workflow profiles themselves | 19 gate tests, 7 broker gate tests, 20 content tests, 8 grounding tests; 36 gate, 27 content and 10 grounding mutants killed |
| S8 | The conformance runner (`conformance/`) with a fixture for every one of the 27 evals, all at FAKE_PASS (108 planted faults, each caught by a failed check). No eval is LIVE_PASS: the live canaries are S9 | 17 runner tests, 20 of 20 mutants killed, 1241 tests in all on macOS (3.15) |
| S9 | Not started | None |

Store rules covered by component tests (inputs to RT-04, RT-05, RT-08, RT-18): root cap of 12 under 20 racing requests, per-provider, machine and exclusive-resource limits, idempotent launch intents, duplicate work package denial, depth 2, child priority and capacity reserve, parent stall detection, fencing tokens that only increase, stale holder rejection, release only on confirmed termination, no time-based expiry, crash quarantine by broker session, append-only events.

Broker rules covered by component tests on fake adapters (inputs to RT-04, RT-05, RT-07, RT-17): 17 requests over native, external, nested and resume paths never run more than 12, a queued request starts only when a slot is released and keeps its first task, depth 3 is denied, a waiting parent is handed back so every legal child is dispatched, a silent process is never ended for silence, an exit code or a reported failure is reconciled once and only after the whole tree ended, an unconfirmed end keeps the slot and blocks a duplicate retry, a start that may have launched is held and never repeated, a stale holder is fenced out before it ends anything, and a block names variables and settings and never a value or the task text.

Known broker limits: one broker and one thread, a queued request's task lives only in memory (a request queued before a restart is released as `blocked`), a lease from an older session is left alone until `recover()` is called, and `recover()` needs each real adapter to implement `locate`, a hand-back ends the parent without a checkpoint, every external side effect is blocked because the specification defines no owner-approval record, and the adapter interface has `start`, `poll` and `cancel` only.

Known store limits: one broker per machine (quarantine is keyed to the broker session), a single FIFO queue across roots, no hash chain on events, a denied request keeps its denial for the same attempt number so a retry needs a new attempt. Static typing is not checked: `mypy` is not installed here.

## 10. Release sequence

1. Every stage through S9 is complete, and every runtime eval has LIVE_PASS evidence or an owner-acknowledged BLOCKED.
2. HivesOS audits its own repository through the three-round protocol, and the release receipt is saved.
3. The one-line skill install (S10) is built and its instructions are on GitHub.
4. The project lead merges the implementation branch into `main` through a pull request.
5. The project lead tags `v1.0.0` and publishes the GitHub release, with notes taken from `CHANGELOG.md`. Version 1.0.0 is the Python implementation. The Rust version (S11) follows later.
6. The announcement and launch package follows the release. Nothing is posted without the project lead's authorization.
