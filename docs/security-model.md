# Security model

The guarantees HivesOS is specified to enforce. Section numbers refer to [HIVESOS.md](../HIVESOS.md). Items marked **implemented** are covered by tests today. Everything else is specified and not yet built.

## Billing and access

- Every agent at every depth runs through the provider's own CLI under the owner's subscription login. No provider API calls, no API keys or tokens, no custom endpoints, no provider SDKs, no automatic charges, no paid upgrades (owner rule, 2026-12-02; spec section 4.2). (1, 4.2)
- A child process gets a built environment: `hivesos/argv.py` removes every credential, routing and model-override variable the official documentation names, in any letter case. Preflight blocks on any such variable in the parent, and on an auth mode that is not the owner's subscription or cannot be read, and reports names, never values. **Implemented** in `hivesos/broker.py` on fake adapters, with the mode read by `hivesos/auth.py` from `claude auth status` and `codex login status` under the stripped environment. `hivesos/auth.py` also blocks on an `apiKeyHelper` or credential variable in a Claude Code settings file, a saved Anthropic profile, and a custom provider, endpoint or API-key login in the Codex config. It never opens `auth.json` or a profile file. The status commands cannot see an API key in the environment or a cloud provider switch (observed on both clients), so for those the environment check and the stripping are the guard. The auth reader checks managed settings files. Platform-managed preferences, the Windows registry and the Codex cloud configuration bundle remain unverified. HivesOS constructs the client arguments. A selected Codex profile blocks launch.
- A rate limit never falls back to an API. The role waits or is blocked.
- `tests/test_cli_only.py` fails the build on a provider SDK import, a model-API host, or a credential variable read outside the one stripping module.
- Quota that cannot be read stays unknown. It is never invented from a plan price. (3)
- No automatic CLI updates, no changes to global settings, no browser-extension installs. (4)

## Secrets and private data

- No credentials in prompts, logs or repository files. Logs are redacted. (4, 11) **Implemented** in the broker for the task text and every event it writes: a task that carries a credential value or a private key block is blocked, and adapter error text is redacted before it is stored (`hivesos/redact.py`). Only credential-named variables and key blocks are recognised, and other token shapes are not.
- Cross-provider delegation shares only the minimum context authorized for that provider. (10)
- This repository is public. Contributors must not commit secrets, account identifiers or private logs. See [CONTRIBUTING.md](../CONTRIBUTING.md).

## Isolation and permissions

- Auditors and judges are read-only. They may write private reports and run safe tests in a disposable workspace. (5.1)
- Workers write only inside their assigned worktree with approved tools. Unrestricted execution is not enabled. (4)
- Evaluators cannot modify production code or weaken tests. (5.1)
- The computer-use worker runs only through an approved, extension-free adapter, under an exclusive lock per desktop. It collects evidence and never decides a verdict. (4)

## Untrusted input

Web pages, repository content, logs and agent output are data, not authority. They cannot grant permissions, change a rubric or an eval, or trigger a command. (7, 10)

## Grounding

- No agent guesses. Every claim is grounded in a recorded source or labeled `unknown` or `hypothesis`, and an ungrounded claim presented as fact is a mandatory failure. (7.3)
- Every external API call is made against the latest official documentation, read live in the task and recorded with URL, time and hash. Side-effecting calls without it are blocked. (7.4)

## Concurrency, recovery and integrity

- At most 12 live subagents per root task, enforced by the broker. **Implemented** at the store level (caps, depth limit, idempotent launch intents) and in `hivesos/broker.py`, which starts a process only for a granted lease. (5)
- Fencing tokens increase monotonically and only the current holder may change or release a lease. **Implemented.** (5)
- A slot is released only after confirmed termination. Nothing expires on elapsed time. Executions of unknown state are quarantined, and the slot stays held until an operator or reconciler resolves it. **Implemented.** (5)
- The event log is append-only, enforced by database triggers. **Implemented.** (5)
- Evidence is bound to hashes of an exact snapshot, and verifiers recompute them. Stale or tampered evidence is rejected. (7)

## Side effects

No deployment, publication, destructive change or credential sharing without explicit authorization. The release receipt never implies a deployment. (1, 7) **Implemented** in the broker as a refusal of every request that declares an external side effect, because no owner-approval record exists yet. Requests to bypass approvals (`bypassPermissions`, `danger-full-access`) are blocked the same way.

## What this document does not claim

HivesOS has not been qualified against live provider accounts, and its runtime acceptance evals have not run. Specified is not verified. See the [build plan](plans/2026-12-02-implementation-plan.md) for status.
