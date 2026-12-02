# Changelog

All notable changes are recorded here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Versions follow [Semantic Versioning](https://semver.org/) once 1.0.0 is released.

## [Unreleased]

### Added

- Canonical specification `HIVESOS.md` v1.0.0.
- Role registry (68 roles) and timeout policy generated from the specification, with a drift check: `python3 -m hivesos.specgen --check`.
- Generated role catalog `docs/roles.md`.
- Exact-arithmetic timeout budgets (`hivesos/budget.py`, spec section 6).
- Lease state store (`hivesos/store.py`): root, provider, machine and resource limits, idempotent launch intents, depth limit, fencing tokens, release only on confirmed termination, crash quarantine, append-only event log.
- Amendment 1 to the specification: `numerical-analyst` and `numerical-verifier` roles, the computed-figures rule (section 7.2), the `Calculation` evidence record and runtime eval RT-21. Every derived number comes from executed, saved code and is independently recomputed.
- Amendment 2 to the specification: the strict no-guessing rule (section 7.3), the live official documentation rule for every API call (section 7.4), the `ApiReference` record and runtime evals RT-22 and RT-23.
- Governance: a benevolent-dictator model in `GOVERNANCE.md`. Only the project lead merges, and agents propose.
- License: code under AGPL-3.0-or-later and the specification and documentation under CC BY-SA 4.0, with sharing-back and attribution terms in `NOTICE`. Every Python file carries an SPDX header.
- Runnable quickstart `examples/lease_demo.py`.
- Architecture, audit protocol and security model documents.
- Contribution, security and conduct policies; issue and pull request templates; CI.

### Not yet implemented

Model discovery and qualification, provider adapters, the broker and scheduler, the audit, eval and judge loop, release receipts, and all 23 runtime acceptance evals. See [docs/plans](docs/plans/2026-12-02-implementation-plan.md).
