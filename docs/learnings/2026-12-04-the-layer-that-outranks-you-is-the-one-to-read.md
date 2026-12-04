# The configuration layer that outranks the user is the one the auth check must read

Date: 2026-12-04. Plan item M4. Code: `hivesos/auth.py` (`claude_config_blockers`, `codex_config_blockers`), `hivesos/argv.py`. Tests: `ClaudeManagedTests` and `CodexManagedTests` in `tests/test_auth.py`. Records: five new files in `docs/api-references/`.

## Trap

The auth reader checked the user and project settings files, which is where a person edits things. Managed settings, their drop-in directory, the server-managed cache and the Codex managed and requirements files all outrank those files, and each can set an API key helper or a routing variable. A check that reads only the lower layers passes a machine whose top layer routes every call to an API key. That is fail-open.

## Why the obvious fix was wrong

- Reading only `managed-settings.json` misses the drop-ins, which are merged after it.
- Treating an unset `PROGRAMDATA` on Windows as "cannot locate, block" looked safe but broke every test and fixture that passes a small environment on Windows, without making a real Windows host any safer (it always sets the variable). The existing `APPDATA` rule already skips; consistency won.
- Splitting `"/etc/codex"` into pieces to pass the no-hardcoded-path rule would have hidden the path from the rule. The rule now allows a documented system directory only when its ApiReference record names it.

## Working approach

Read every file layer the official pages document, in their documented locations per platform. Use the same small vocabulary of reasons, so nothing the files contain is ever echoed. An existing file that cannot be read, or a drop-in directory that cannot be listed, blocks. Pass the system directories as parameters so tests use temporary folders.

## Proof

- `python3 -m unittest discover -s tests -t .`: 1268 tests, OK. `python3 -m conformance --require-all`: 27 FAKE_PASS.
- 19 of 19 mutants killed (each layer dropped, the filters loosened, unreadable passed, the platform paths swapped).
- Each new record verified `matches` against a fresh fetch, with the same hash as the recorded one.

## Reusable rules

- List every layer the tool reads, highest first, before writing a check. Start with the one that outranks the user.
- A rule exception needs evidence attached to it, not a workaround that hides the case from the rule.
- When an environment variable locates a file, follow the precedent the module already set for the same situation, and write the limit down.
