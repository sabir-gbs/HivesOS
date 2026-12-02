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
- Amendment 3 to the specification: a mandatory `security-auditor` review for security-sensitive changes with deterministic triggers (section 7.5), a scan record and reach list before any change (section 7.6), the `Scan record` and runtime evals RT-24 and RT-25.
- Cross-platform support: CI runs the tests on Ubuntu, macOS and Windows (Python 3.11 to 3.15), `specgen` writes LF on every platform, and `tests/test_portability.py` guards encodings, shell use, platform-only imports and hardcoded POSIX paths.
- Record schemas (`schemas/*.schema.json`) for the 11 records in spec section 7, generated from the spec table with a drift check, and `hivesos/schema.py`, a strict standard-library validator (no floats, no unsupported keywords, no references outside `schemas/`). 27 of 27 mutants killed.
- Model catalog and qualification (`hivesos/catalog.py`): normalizer, pagination with loop and page guards, latest by release time and never by version text, four separate standings (discovered, available, qualified, active), the 100% required-eval gate with a quality-regression veto, and role selection that blocks instead of falling back to another family or effort. Session lock (`hivesos/session.py`): bound models and efforts, refused silent changes, substitutions that need a reason and a judge verdict, immutable requirements hash, atomic file. Inputs to RT-01 to RT-03.
- One version source (`VERSION`) with `tests/test_version.py` checking the spec header, `CITATION.cff` and the changelog heading.
- Pull request disclosure of model, harness, plugins and the real problem hit, and a search for existing pull requests.
- Amendment 4 to the specification: HivesOS runs on macOS, Linux and Windows (section 4.1): argument lists and never a shell, one platform adapter for process-tree control, UTF-8 with LF, platform case rules, per-platform qualification with `BLOCKED` where unverified, and a receipt that claims only the platforms that passed. Runtime eval RT-26.
- Amendment 5 to the specification: provider CLIs only, never API keys, for every agent at every depth (section 4.2). The optional Anthropic Models API catalog is removed. Preflight blocks on any credential, routing setting or unknown auth mode, and a rate limit never falls back to an API. Runtime eval RT-27.
- `hivesos/argv.py`: exact argument lists and clean child environments for the Claude Code and Codex CLIs, built only from flags and values read from the installed clients and the official documentation. API keys, tokens, endpoints and model overrides never reach a child. `tests/test_cli_only.py` fails the build on a provider SDK, a model-API host or a credential read.
- `docs/api-references/`: ApiReference records (Claude Code headless call, environment variables and subagent frontmatter, Codex exec, Codex API-key variables, Codex app-server model list) with official URL, retrieval time, content hash and the enums read. Resolves plan finding F-05. Every flag and variable in `hivesos/argv.py` must be named in a record: `tests/test_api_references.py`.
- `hivesos/proctree.py`: the platform adapter of spec section 4.1 item 3. It starts an argument list with no shell and exactly the environment it is given, in its own process group (POSIX) or job object (Windows, through `ctypes`), ends the whole tree including children that outlive their parent, and reports whether the end was confirmed. A group that is gone is never signalled, a handle that is still needed is never closed, and an unconfirmed end is reported as unconfirmed. Logs are created private (mode 0600 on POSIX). 15 more ApiReference records cover the Python, POSIX and Windows calls it makes, and `tests/test_api_references.py` fails the build if a call, constant or structure field drifts from them.
- Governance: a benevolent-dictator model in `GOVERNANCE.md`. Only the project lead merges, and agents propose.
- License: code under AGPL-3.0-or-later and the specification and documentation under CC BY-SA 4.0, with sharing-back and attribution terms in `NOTICE`. Every Python file carries an SPDX header.
- Runnable quickstart `examples/lease_demo.py`.
- Architecture, audit protocol and security model documents.
- Contribution, security and conduct policies; issue and pull request templates; CI.

### Not yet implemented

Model discovery and qualification, provider adapters, the broker and scheduler, the audit, eval and judge loop, release receipts, and all 27 runtime acceptance evals. See [docs/plans](docs/plans/2026-12-02-implementation-plan.md).
