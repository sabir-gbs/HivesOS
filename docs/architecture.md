# Architecture

HivesOS is a control plane around two model providers. It does not call provider APIs. It drives the installed `claude` and `codex` clients on existing subscriptions, and it launches every agent through one broker. Section numbers refer to [HIVESOS.md](../HIVESOS.md).

```mermaid
flowchart TB
  user([You]) --> main["main-orchestrator<br/>Claude Code, Sonnet, XHIGH"]
  main --> plan["Task, requirements and<br/>dependency DAG"]
  plan --> broker["Broker<br/>leases, caps, budgets, queues"]
  broker --> cc["Claude Code adapter"]
  broker --> cx["Codex adapter"]
  broker --> cu["Computer-use adapter"]
  cc --> work["Workers"]
  cx --> work
  cu --> work
  work --> ev["Evidence<br/>hashed, bound to a snapshot"]
  ev --> judge["Auditors, verifiers, judges"]
  judge --> rec["Release receipt"]
  broker -.-> store[("State store<br/>leases, fencing, events")]
```

## Components

| Component | Job | Spec | State |
|---|---|---|---|
| Bootstrap and qualification | Detect clients, discover models and efforts, qualify them against fixtures, lock the session | 3 | Planned |
| Registry and policies | Roles, routing, timeouts, concurrency | 2, 6 | Generation and budgets done |
| State store | Durable leases, fencing tokens, append-only events | 5 | Done |
| Broker and scheduler | The single authority that launches agents: leases, caps, dependency DAG, queues | 5 | Launch path, crash recovery (`Broker.recover`: adopt, release or hold for an operator) and a guarded retry or resume (`Broker.retry`, `hivesos/backoff.py`) and capacity rules for an unknown quota and audit headroom (`hivesos/capacity.py`) built on fake adapters (`hivesos/broker.py`). The dependency DAG and scheduling policy are planned |
| Supervisor | Soft and idle health inspection that never ends a process for silence, a rate-limit pause that is not a stall, a hard budget that checkpoints, extends within the owner's bounded authorization and otherwise ends the lease as `timed-out`. State lives only in the store's events | 6 | Built on fake adapters (`hivesos/supervisor.py`). The checkpoint is a recorded decision point until the real adapters can checkpoint and resume. Isolation is planned |
| Isolation | Platform-correct path containment, secret scan that names files and kinds and never values, staging of clean copies for read-only audit, proof that nothing was written | 4.1 | Built (`hivesos/isolation.py`). Nothing calls it yet: the audit runner (S6) will |
| Workspace and integration | Audited base snapshot, worker copy of exactly that base, patches tied to the hash they were made on, one writer per file through store scopes, a merge that stops on any conflict and checks a merged candidate before it writes | 5.1 | Built (`hivesos/workspace.py`). Nothing calls it yet: the audit loop (S6) and the fixture runner (S8) will |
| Provider adapters | One interface (discover, probe, start, poll, collect, cancel) over Claude Code, Codex and computer use | 4 | Argument builders (`hivesos/argv.py`), process-tree control (`hivesos/proctree.py`) and the `start`, `poll` and `cancel` interface with a fake are built. Real adapters are planned |
| Evidence and evals | Hashed manifests, locked evals, independent replay | 7 | Canonical hashing, the eval lock, the manifest verifier (`hivesos/evidence.py`), finding admission, replay, negative controls and claim assessment (`hivesos/evals.py`) are built. The executor that runs a replay is not |
| Audit loop and judges | Three rounds, ten criteria, adjudication, release receipt | 7, 8 | Scoring, the strict round barrier with regression reopening, the release gate and the immutable receipt are built (`hivesos/rounds.py`, `hivesos/receipt.py`), as are the security triggers, their fail-closed check, the security review gate and the receipt's security section (`hivesos/security.py`). Judge reconciliation is planned |
| Profiles | software-engineering, content-writing, research-analysis, strategic-planning, computer-use, hybrid-project | 8, 9 | Planned |

## Decisions that shape the code

1. **One broker owns the cap.** Claude Code's native subagent limits are defense in depth. They cannot see external Codex processes, so the cross-provider broker is the authority and unmanaged launch paths are forbidden. (5)
2. **Stable roles, separate invocation records.** Role names never encode a model version or effort. Each invocation records the actual provider, exact model ID, effective effort and client version. (1, 2)
3. **Leases with fencing.** A launch intent is persisted atomically with its slot under an idempotency key. Every lease has a fencing token that only increases. Only the current holder may change or release it. Leases never expire on elapsed time, and executions of unknown state are quarantined for reconciliation. (5, implemented in `hivesos/store.py`)
4. **Three separate statuses.** Execution, eval and finding status are tracked independently. A task is not complete because an agent exited. (5)
5. **Evidence by hash on an exact snapshot.** A verdict is only valid for the snapshot it was made on. Changed deliverables invalidate stale evidence. (7)
6. **Fail closed.** A missing required model, effort, auditor, adapter or time budget blocks the affected work. There is no silent fallback. (3, 10)

## Repository layout

| Path | Contents |
|---|---|
| `HIVESOS.md` | The canonical specification |
| `conformance/` | The runtime acceptance evals as scenarios on fakes, each with planted faults it must catch (`python3 -m conformance`) |
| `hivesos/` | Code: registry loader, budgets, state store, catalog and session lock, argument builders, process-tree control, broker, supervisor, backoff and capacity rules, isolation, workspace and integration, evidence manifests, eval admission and replay, the round ledger and release receipt, security triggers, scan record verification, judge reconciliation, computed figures, grounding, content remediation checks, the computer-use gate, API documentation checks, auth-mode reading, read-only inventory, secret redaction, spec generator |
| `registry/`, `policies/` | Generated from the specification |
| `docs/` | This document, the audit protocol, the security model, the generated role catalog, plans, learnings |
| `examples/` | Runnable demos |
| `tests/` | Unit tests |

Directories from the specification's suggested layout (`bootstrap/`, `adapters/`, `scheduler/`, `schemas/`, `workflows/`, `qualification/`) appear as each stage is built. See the [build plan](plans/2026-12-02-implementation-plan.md).

## Portability and the Rust path

Version 1 is Python scripts, standard library only, for maximum portability. A Rust version aimed at speed and resource use is planned after 1.0.0. No performance claim is made until it is measured, and GPU use is not yet part of the specification.

To keep that port straightforward, these are the contracts any implementation honors:

| Contract | Where |
|---|---|
| Role registry, timeout policy, role catalog and record schemas, generated from the specification | `registry/`, `policies/`, `docs/roles.md`, `schemas/` |
| Record validator: a strict subset of JSON Schema 2020-12 that refuses floats and any keyword it does not implement | `hivesos/schema.py` |
| State store schema, triggers and fencing semantics | `hivesos/store.py` (`_SCHEMA`) |
| Record schemas (planned) | `schemas/` |
| Conformance tests: runtime evals RT-01 to RT-27 and the store rule tests | `HIVESOS.md` section 13, `tests/` |

A Rust implementation must read the same files and state and pass the same conformance tests.
