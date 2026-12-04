## What and why

<!-- One short paragraph. Link the issue or the spec section. -->

## Disclosure

<!-- Required. Agent-assisted pull requests are welcome when this is filled in honestly. -->

- Model and harness version used (or "none, written by hand"):
- Plugins or skills installed in that session:
- The problem you actually hit (not a hypothetical one):
- Search for existing issues and pull requests (query and result):
- I wrote the summary above myself:

## Evidence

<!-- Paste the commands you ran with exit status and the key output. Use NOT_RUN, FAKE_PASS, LIVE_PASS or BLOCKED. Never mark an unrun check as passed. -->

## Checklist

- [ ] Tests were written first and `python3 -m unittest discover -s tests -t .` passes
- [ ] `python3 -m hivesos.specgen --check` exits 0 (generated files were regenerated, not edited by hand)
- [ ] Safety-relevant code has a test per rule and survived a mutation check
- [ ] The change is portable: explicit encodings, `newline="\n"` on generated files, no shell strings, no platform-only calls in `hivesos/` (CI runs macOS, Linux and Windows)
- [ ] No secrets, tokens, account identifiers, home-directory paths or private logs in the diff
- [ ] `HIVESOS.md` is untouched, or the change was agreed in an issue first
- [ ] Docs and `CHANGELOG.md` updated
