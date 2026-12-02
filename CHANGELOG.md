# Changelog

All notable changes are recorded here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versions follow [Semantic Versioning](https://semver.org/) once 1.0.0 is released.

## [Unreleased]

### Added

- Canonical specification `HIVESOS.md` v1.0.0.
- Role registry (66 roles) and timeout policy generated from the specification, with a drift check: `python3 -m hivesos.specgen --check`.
- Generated role catalog `docs/roles.md`.
- Exact-arithmetic timeout budgets (`hivesos/budget.py`, spec section 6).
- Lease state store (`hivesos/store.py`): root, provider, machine and resource limits, idempotent launch intents, depth limit, fencing tokens, release only on confirmed termination, crash quarantine, append-only event log.
- Runnable quickstart `examples/lease_demo.py`.
- Architecture, audit protocol and security model documents.
- Contribution, security and conduct policies; issue and pull request templates; CI.

### Not yet implemented

Model discovery and qualification, provider adapters, the broker and scheduler, the audit, eval and judge loop, release receipts, and all 20 runtime acceptance evals. See [docs/plans](docs/plans/2026-12-02-implementation-plan.md).
