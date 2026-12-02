# Contributing

HivesOS is pre-release. Contributions are welcome, and the bar is evidence.

## Ground rules

- [HIVESOS.md](HIVESOS.md) is the canonical specification. Open an issue before changing it. Generated files (`registry/roles.json`, `policies/timeouts.json`, `docs/roles.md`, `schemas/*.schema.json`) come from `python3 -m hivesos.specgen` and are never edited by hand.
- Python standard library only. A new dependency needs a written justification in the issue.
- Tests first. Write the failing test, then the code. Budgets and counts use exact arithmetic (`Fraction`, `Decimal`), never floats.
- Safety code (the lease store, and later the broker and adapters) needs one test per rule and a mutation check: copy the tree to a scratch directory, change one rule at a time, clear `__pycache__` or set `PYTHONDONTWRITEBYTECODE=1`, and confirm a test fails. A surviving mutant is a missing test.
- Report results honestly with the words `NOT_RUN`, `FAKE_PASS`, `LIVE_PASS` and `BLOCKED`. A fake-adapter pass is not a live pass. Never mark an unrun check as passed.
- This is a public repository. Never commit secrets, tokens, account identifiers, absolute home-directory paths, session logs or private inventories of anyone's setup.
- By submitting a contribution you license it under the project's licenses: AGPL-3.0-or-later for code and CC BY-SA 4.0 for the specification and documentation. See [NOTICE](NOTICE).
- Write short, direct sentences. No filler, and no em or en dashes in prose.

## Workflow

1. Fork and branch from `main`.
2. Run the checks:

   ```bash
   python3 -m unittest discover -s tests -t .
   python3 -m hivesos.specgen --check
   python3 -m examples.lease_demo
   ```

3. Update `CHANGELOG.md` and any affected docs.
4. Open a pull request using the template. Paste the commands you ran and their output. The template also asks you to disclose the model, harness version and plugins used, to write the summary yourself, to name the real problem you hit, and to show your search for existing pull requests. Bulk or speculative pull requests are closed.
5. Keep it portable: the tests run on macOS, Linux and Windows in CI. Name every file encoding, write generated files with `newline="\n"`, pass argument lists instead of shell strings, and keep POSIX-only or Windows-only calls out of `hivesos/`.

## Commit messages

Imperative subject under 72 characters. The body says why, not what.

## Decisions

The project lead decides what merges. A pull request is a proposal, and it may be closed without a merge. See [GOVERNANCE.md](GOVERNANCE.md).

## Security

Report vulnerabilities privately. See [SECURITY.md](SECURITY.md).
