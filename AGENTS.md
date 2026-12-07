# AGENTS.md

Guidance for coding agents (Codex, Claude Code and others) working in this repository.

## What this is

HivesOS: a multi-agent, multi-lab orchestration framework for Claude Code and Codex. The canonical specification is `HIVESOS.md`. The Python implementation is in progress and pre-release. Python 3.11 or newer, standard library only.

## Commands

```bash
python3 -m unittest discover -s tests -t .   # all tests, must pass
python3 -m hivesos.specgen --check           # generated files match the spec, exit 0
python3 -m hivesos.specgen                   # regenerate after a spec change
python3 -m examples.lease_demo               # quickstart demo
python3 -m conformance [RT-nn] [--require-all] [--json PATH]   # runtime evals on fakes: FAKE_PASS, FAIL or NOT_RUN, never LIVE_PASS
```

## Layout

- `HIVESOS.md` canonical spec. `hivesos/` code. `tests/` unit tests. `examples/` demos.
- `registry/roles.json`, `policies/timeouts.json`, `docs/roles.md` and `schemas/*.schema.json` are generated. Never edit them by hand.
- `docs/` architecture, audit protocol, security model, plans, learnings.

## Rules

- `HIVESOS.md` is owner-controlled. Do not edit it. Propose spec changes in an issue.
- Standard library only. Do not add dependencies.
- Provider CLIs only, never API keys, for every agent at every depth (HIVESOS.md section 4.2). Build child environments with `hivesos/argv.py`, which removes credentials and routing variables. Never import a provider SDK or call a model API. `tests/test_cli_only.py` enforces this.
- Portable by default: macOS, Linux and Windows. Name every file encoding, write generated files with `newline="\n"`, pass argument lists and never shell strings, and keep POSIX-only or Windows-only calls behind one platform adapter. Run `python3 -m unittest discover -s tests -t .` on all three through CI before asking for a merge. `tests/test_portability.py` enforces the source rules.
- Test first. Safety code (`hivesos/store.py` and later the broker and adapters) needs one test per rule and must survive a mutation check run in a scratch copy with the bytecode cache cleared.
- Use `Fraction` or `Decimal` for budgets and counts. No floats.
- This repository is public. Never commit secrets, tokens, account identifiers, absolute home-directory paths, session logs or private inventories.
- Report results with the command, exit status and key output. Use `NOT_RUN`, `FAKE_PASS`, `LIVE_PASS` or `BLOCKED`. Never mark an unrun check as passed.
- Version 1 is Python, standard library only, for portability. Keep file formats and the SQLite schema language-neutral so a later Rust version can read the same state.
- Read before you change. Read the files involved, grep the callers, and list every place the change must reach. Make the smallest complete change, and state it before you edit. Add nothing nobody asked for.
- No guessing. Ground every claim in a file you read, a command you ran, a live official document or a user quote, or say `unknown`. Close gaps by reading and running, never by assuming. (HIVESOS.md section 7.3)
- API calls. Before writing or running any API call, read the latest official documentation live in this task (the provider's own docs or machine-readable spec) and cite the URL and retrieval time in the commit or pull request. Memory and cached docs do not count. (HIVESOS.md section 7.4)
- Only the project lead merges (see `GOVERNANCE.md`). Agents propose on a branch or pull request. Never merge, push to `main`, force-push or tag a release. An approved finding means approved to implement on a branch, not to merge.
- Prose is short and direct. No filler and no em or en dashes.

## Delegation boundary

An agent delegated a task works only inside the scope of its work package and reports evidence. A Codex agent never promotes itself to `main-orchestrator`. (HIVESOS.md section 11)
