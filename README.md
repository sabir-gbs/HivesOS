# HivesOS

[![CI](https://github.com/sabir-gbs/HivesOS/actions/workflows/ci.yml/badge.svg)](https://github.com/sabir-gbs/HivesOS/actions/workflows/ci.yml)
![Spec](https://img.shields.io/badge/spec-v1.0.0-blue)
![Status](https://img.shields.io/badge/status-pre--release-orange)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![Dependencies](https://img.shields.io/badge/dependencies-none-brightgreen)
![License](https://img.shields.io/badge/license-AGPL--3.0--or--later-blue)

**A multi-agent, multi-lab orchestration framework for Claude Code and Codex.**

Claude Code is the daily driver. The latest qualified Sonnet at XHIGH effort plans, routes and gates every task. Specialist agents on Claude Code and Codex models do the work, and nothing counts as done until independent auditors, objective evals and a judge say so.

> **Status: pre-release.** The specification is complete. The implementation is in progress and has not been qualified against live provider accounts. [What works today](#what-works-today) lists exactly what is built and tested.

## Why HivesOS

- **One daily driver.** `main-orchestrator` is persistent Claude Code on Sonnet at XHIGH. Codex is a delegated execution environment, never a second master.
- **Stable roles, discovered models.** 68 kebab-case roles. Model and effort are discovered and qualified at startup, never hardcoded in an instruction file.
- **Independent audits across labs.** `opus-auditor` (Claude) and `sol-auditor` (Codex) audit the same frozen snapshot without seeing each other. Judges adjudicate, workers fix, verifiers re-run the evals.
- **Evidence, not assertions.** Every approved finding carries an objective acceptance eval. Verdicts bind to hashed evidence on an exact snapshot, and stale evidence is rejected.
- **Numbers from code.** Every derived figure comes from executed, saved Python and is independently recomputed. Models never do the arithmetic.
- **No guessing.** Every claim is grounded in a recorded source or labeled unknown. Agents close gaps by reading files, running read-only commands or fetching official documentation, never by assuming.
- **Live official docs.** Every API call is checked against the latest official documentation, read live in the task and never from memory.
- **Three rounds, ten criteria.** Substantive work runs three sequential audit rounds, each scored on ten criteria, and ends in a release receipt.
- **A hard concurrency ceiling.** At most 12 live subagents per root task across both providers, enforced by one broker rather than by convention.
- **Subscription-first and fail closed.** No API billing, no secrets in prompts or logs, no publishing without authorization. A missing required model, auditor or budget blocks the work instead of degrading it silently.

## How it works

```mermaid
flowchart TB
  user([You]) --> main["main-orchestrator<br/>Claude Code, Sonnet, XHIGH"]
  main --> plan["Task, requirements and<br/>dependency DAG"]
  plan --> broker["Broker<br/>leases, caps, budgets, queues"]
  broker --> cc["Claude Code agents"]
  broker --> cx["Codex agents"]
  cc --> ev["Evidence<br/>hashed, bound to a snapshot"]
  cx --> ev
  ev --> judge["Auditors, verifiers, judges"]
  judge --> rec["Release receipt"]
```

See [docs/architecture.md](docs/architecture.md) for the components and the decisions behind them.

## Roles

The registry is a catalog of 68 roles, not a deployment of 68 agents. A task instantiates only the roles it needs. A few anchors:

| Role | Provider | Family | Effort |
|---|---|---|---|
| `main-orchestrator` | Claude Code | Sonnet | XHIGH |
| `opus-auditor` | Claude Code | Opus | HIGH |
| `sol-auditor` | Codex | Sol | XHIGH |
| `astra-judge` | Codex | Astra | XHIGH |
| `fable-judge` | Claude Code | Fable | HIGH |
| `computer-use-worker` | Codex | Terra | MAX |

Families and efforts are initial policies resolved at startup, not pinned versions. The full list is in [docs/roles.md](docs/roles.md), generated from the specification.

## The audit loop

Three sequential rounds, ten criteria worth ten points each, a strict barrier between rounds, and a release receipt that records exactly what passed, failed, was blocked or stayed unverified. A score of 100 means coverage of the defined criteria, not proof of defect-free software. Details in [docs/audit-protocol.md](docs/audit-protocol.md).

## What works today

| Component | State | Where |
|---|---|---|
| Role registry (68 roles), generated from the spec with a drift check | Working, tested | `registry/roles.json`, `docs/roles.md` |
| Timeout budgets in exact arithmetic (spec section 6) | Working, tested | `hivesos/budget.py` |
| Lease state store: caps, idempotent launches, fencing tokens, crash quarantine, append-only events | Working, tested | `hivesos/store.py` |
| Model catalog normalizer, qualification decisions (100% of required evals, regression veto), role selection that never falls back to another family or effort, and the session lock | Working, tested on fixtures. Live discovery needs the provider adapters | `hivesos/catalog.py`, `hivesos/session.py` |
| Exact command lines and clean child environments for the Claude Code and Codex CLIs, with every flag traced to a recorded official-documentation read. API keys never reach a child | Working, tested. No live call has been made | `hivesos/argv.py`, `docs/api-references/` |
| Process-tree control on macOS, Linux and Windows: start with no shell and an exact environment, end the whole tree (process group or job object), and say whether the end was confirmed. Logs are created private | Working, tested on all three. No provider has been started through it yet | `hivesos/proctree.py` |
| The launch broker: preflight blocks (API credentials, a login that is not the owner's subscription or cannot be read, secrets in a task, approval bypass, external side effects, a provider with no adapter), one process per granted lease, release only on a confirmed end, parent hand-back on a stalled root, and a secret scanner and redactor, and crash recovery that fences the old holder, adopts a process it can show is running, releases one that is confirmed gone and holds anything else for an operator, plus a guarded retry that waits out a rate limit within an owner-set backoff and resumes the exact session when the adapter can, and capacity rules for an unknown quota (an owner-set cap, a provider that is unavailable is blocked, audit headroom kept before more work) |
| Isolation in the product's own code: platform-correct path containment, a secret scan that never returns a value, and a staged directory that holds only clean copies with a manifest that proves a read-only auditor wrote nothing | Working, tested on a simulated Windows rule set and by CI. No run on a real Windows host yet | `hivesos/isolation.py` | Working on fake adapters, tested. No real provider adapter exists yet, so no provider has been started through it | `hivesos/broker.py`, `hivesos/auth.py`, `hivesos/redact.py` |
| Workspace and integration: an audited base snapshot, a worker copy of exactly that base, patches tied to the hash they were made on, one writer per file through the store, and a merge that stops on any conflict, runs the regression checks on a merged candidate and rolls back on failure | Working, tested on temporary directories. Not yet driven through the broker by a runtime eval | `hivesos/workspace.py` | Working on fake adapters, tested. No real provider adapter exists yet | `hivesos/store.py`, `hivesos/isolation.py` |
| Evidence: one canonical hash form, an eval lock that covers every field, and a manifest verifier that recomputes every hash and names every reason to reject (tampered, missing, stale, unlocked, changed, unrecorded runner, worker-produced) | Working, tested on fixtures. Replay of an eval from the exact candidate is not built yet | `hivesos/evidence.py` | Working on fixtures. Needs the audit loop (S6c) to read the broker's invocations from the store | `hivesos/isolation.py`, `hivesos/workspace.py` |
| Finding admission and replay: a finding reaches a worker only with a judge-approved, sealed, bound and mandatory eval, an eval is replayed from its own locked command, must fail a known-bad tree, and a worker's claim never counts unless an independent replay on the exact snapshot agrees | Working, tested on fixtures. No executor is built: the eval-executor role supplies one | `hivesos/evals.py` | Working on fixtures. Needs the audit loop (S6c) and the fixture runner (S8) | `hivesos/evidence.py` |
| The round barrier: scores computed in code, a round closed only on results at its own snapshot, every earlier eval re-verified, and a regression that reopens the round that owns it and voids the rounds after | Working, tested on fixtures. The ledger is in memory | `hivesos/rounds.py` | Working on fixtures. Needs the release gate and receipt (S6d) and the fixture runner (S8) | `hivesos/evals.py`, `hivesos/evidence.py` |
| The release gate and receipt: a status derived from the ledger (blocked, incomplete or accepted), each unique mandatory eval counted once on the final snapshot, `0/0 findings` for zero findings, and a canonical receipt with a hash that never implies deployment | Working, tested on fixtures. Written nowhere yet: it is bytes in memory | `hivesos/receipt.py` | Working on fixtures. Facts such as platforms and auth modes are passed in, not read from the store | `hivesos/rounds.py`, `hivesos/evidence.py` |
| Security triggers: a policy of path globs and scoped content patterns decides what is security-sensitive, a check that fails closed on any error, loosening that needs the owner's approval of that exact policy hash, and a review gate that needs `security-auditor` besides both primary auditors on the exact snapshot | Working, tested on fixtures. The release receipt lists each trigger match, the reviews, the policy hash and the closure of each security finding, and blocks without the review. The policy file is a draft for owner review | `hivesos/security.py`, `policies/security-triggers.json` | Working on fixtures. Matching is by glob and regular expression on changed lines, not by parsing code, so a risky call built from pieces is not seen. The review is the second line | `hivesos/registry.py`, `hivesos/workspace.py` |
| External API calls: a verifier fetches the cited official page again, recomputes its hash and compares the planned call with it. No reference, a stale or cached page, a changed page, a non-official host and a call that is not the one checked are rejected. A renamed parameter differs, an undocumented call is unverified, and a side effect never runs on an unverified or unreachable reference without the owner's recorded exception | Working, tested on fixtures against a local stand-in for an official site. Not yet called by an audit loop or an adapter | `hivesos/apiref.py` | Working on fixtures. The match is textual, on name boundaries. The 36 records in `docs/api-references/` describe parameters in prose and need the JSON form before this can verify them | `hivesos/grounding.py`, `hivesos/schema.py` |
| Grounding: every factual claim in a deliverable is checked against the file, command output, official page, calculation or user statement it cites, so an invented name, version or quotation is needs-evidence, a flag needs an `ApiReference`, a recalled guess is recorded as a violation, a hypothesis needs an eval and unknown is allowed | Working, tested on fixtures. Not yet called by an audit loop | `hivesos/grounding.py` | Working on fixtures. The check is textual: it proves the text is in the source, not that the source means what the claim says | `hivesos/figures.py` |
| Computed figures: a Calculation record is verified by hashing its inputs and script, running the locked command again through an executor and comparing the exit status and output hash, by a verifier that is not the analyst. A deliverable's figures must match what the code printed, with the right label, and a correction needs a new calculation that reproduces | Working, tested on fixtures, including one real subprocess run. Not yet called by an audit loop | `hivesos/figures.py` | Working on fixtures. The interpreter and library versions are recorded, not compared. A URL input cannot be hashed. A script must print the same bytes every run | `hivesos/evals.py`, `hivesos/evidence.py`, `hivesos/schema.py` |
| Judge reconciliation: the judge's decision on every finding of two independent audits is checked for completeness (one decision each, a rationale, a next action where work is needed), independence of the three invocations, duplicate chains that end at an approved finding, and kept provenance, rejections and dissent. Any gap blocks every result | Working, tested on fixtures. Not yet called by an audit loop | `hivesos/judge.py` | Working on fixtures. Code checks the form, not whether a rejection or a duplicate is right. The judge's provider is not compared with the auditors' here | `hivesos/schema.py`, `hivesos/evals.py` |
| Scan before change: the verifier compares a worker's scan record (files read with hashes, reproducible searches, reach list, minimal change, amendments) with the base tree and the change, and returns rejected, invalid, needs-evidence or accepted, each with its reasons | Working, tested on fixtures. Not yet called by the broker or the audit loop | `hivesos/scan.py` | Working on fixtures. The comparison is by path, so an extra feature inside a reach-listed file is left to the auditors. The base tree is held in memory | `hivesos/workspace.py`, `hivesos/security.py`, `hivesos/evidence.py` |
| The supervisor: soft and idle health inspection that never ends a process for silence, a rate-limit pause that is not a stall, and a hard budget that checkpoints, extends within the owner's bounded authorization and otherwise ends the lease as `timed-out` | Working on fake adapters, tested. Checkpoint is a recorded decision point only until the real adapters exist | `hivesos/supervisor.py` |
| A read-only inventory (`python3 -m hivesos.inventory`): host, git state as counts, client versions and login modes, the concurrency ceiling and quota as unknown, with no path or account detail in the report | Working, tested. Reads the real clients' version and login mode only. No model discovery yet | `hivesos/inventory.py` |
| Record schemas for the 11 section 7 records, generated from the spec, and a strict validator (integers and strings only, unknown keywords refused) | Working, tested | `schemas/`, `hivesos/schema.py` |
| Computer use: the Terra role launches only where an adapter was verified on the host platform and under the exclusive lock of a verified surface, is `BLOCKED` and names the platform otherwise, and its records are evidence with no verdict | Working, tested on fakes. No real adapter exists yet, and the gate stops a launch but cannot see a screen | `hivesos/computeruse.py` |
| Content checks: a fix may change only the sentences flagged and adds at most one per replacement, every changed or new claim is checked again, and an opinion needs no source | Working, tested on fixtures. Not yet called by a content workflow. Voice is whole sentences kept byte for byte | `hivesos/content.py` |
| The runtime evals: all 27 acceptance evals run on fakes (`python3 -m conformance`), each with planted faults it must catch (108 in all) | All 27 FAKE_PASS. None is LIVE_PASS: the live canaries need the owner's go | `conformance/` |
| Model discovery and qualification against the live clients, real provider adapters, audit loop, evidence manifests, release receipts | Planned | [build plan](docs/plans/2026-12-02-implementation-plan.md) |

None of the 27 runtime acceptance evals in the specification has been run against a live provider yet. Component tests are not runtime evals.

## Quickstart

Requires Python 3.11 or newer. No third-party packages. Runs on macOS, Linux and Windows; CI runs the tests on all three. On Windows, use `py -3` or `python` where these commands say `python3`.

```bash
git clone https://github.com/sabir-gbs/HivesOS.git
cd HivesOS
python3 -m unittest discover -s tests -t .   # run the tests
python3 -m examples.lease_demo               # watch the lease store enforce a cap
python3 -m conformance                       # run the runtime evals on fakes, one line each
python3 -B -m conformance --require-all --json generated/conformance-report.json   # also write the sealed JSON report
python3 -m hivesos.specgen --check           # confirm generated files match the spec
```

## Repository map

| Path | Contents |
|---|---|
| [HIVESOS.md](HIVESOS.md) | The canonical specification |
| [docs/](docs) | Architecture, audit protocol, security model, role catalog, build plan, proposals |
| `hivesos/` | Registry loader, budgets, lease store, spec generator |
| `conformance/` | The runtime acceptance evals as scenarios on fakes, each with planted faults it must catch |
| `examples/`, `tests/` | Runnable demos and unit tests |
| [AGENTS.md](AGENTS.md), [CLAUDE.md](CLAUDE.md) | Guidance for coding agents working in this repo |

## Roadmap

Built in the order the specification defines: inventory and discovery, schemas and state store, qualification and generated registry, broker and adapters, timeouts and recovery, the audit loop, content and computer-use profiles, the runtime evals, then authenticated canaries. 1.0.0 ships when HivesOS has audited its own repository and the runtime evals pass. Current status per stage: [docs/plans](docs/plans/2026-12-02-implementation-plan.md). Version 1 is Python scripts, standard library only, for maximum portability. A Rust version aimed at speed and resource use follows later and has to pass the same conformance tests. No performance claim is made until it is measured.

## Contributing, security, conduct

Read [CONTRIBUTING.md](CONTRIBUTING.md) and [GOVERNANCE.md](GOVERNANCE.md): the project lead merges every change. Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md). Participation is governed by the [Code of Conduct](CODE_OF_CONDUCT.md).

## Authors

- Sabir Semerkant (Growth by Sabir)
- Codex GPT 6.2 Astra

To cite this project, see [CITATION.cff](CITATION.cff).

## License

Code is licensed under [AGPL-3.0-or-later](LICENSE). The specification and documentation are licensed under [CC BY-SA 4.0](LICENSE-DOCS). If you convey or host a modified or derived version, you must share it under the same licenses and credit HivesOS as the base. The exact terms are in [NOTICE](NOTICE).
