## What and why

<!-- One short paragraph. Link the issue or the spec section. -->

## Evidence

<!-- Paste the commands you ran with exit status and the key output. Use NOT_RUN, FAKE_PASS, LIVE_PASS or BLOCKED. Never mark an unrun check as passed. -->

## Checklist

- [ ] Tests were written first and `python3 -m unittest discover -s tests -t .` passes
- [ ] `python3 -m hivesos.specgen --check` exits 0 (generated files were regenerated, not edited by hand)
- [ ] Safety-relevant code has a test per rule and survived a mutation check
- [ ] No secrets, tokens, account identifiers, home-directory paths or private logs in the diff
- [ ] `HIVESOS.md` is untouched, or the change was agreed in an issue first
- [ ] Docs and `CHANGELOG.md` updated
