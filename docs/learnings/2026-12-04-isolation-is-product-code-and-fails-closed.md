# Isolation is product code, and it fails closed

Date: 2026-12-04. Stage S5e, spec section 4.1 items 4 and 5, runtime evals RT-17 and RT-26 (d). Code: `hivesos/isolation.py`. Tests: `tests/test_isolation.py`.

## Trap

The owner's own workflow isolates an auditor by running `find`, `grep` and a pattern file around a scratch directory. Copying that into the product would break section 4.1 item 5 (isolation, scans and read-only checks are the product's own code so they behave the same on all three platforms) and would hide behind whichever `grep` the host has. The other easy mistakes:

- Compare paths by string prefix. `/work2` starts with `/work`.
- Fold case everywhere, or nowhere. Windows folds, POSIX does not, and macOS and Linux paths that differ only by case are different names to the product.
- Follow a symlink, or a Windows junction, while scanning. A scan that follows a link reads and reports outside the directory it was told about.
- Scan after copying. A secret that is copied and then found has already been written to disk.

## Working approach

- `judge(root, path, windows=...)` compares whole components with the platform's own rules, and the platform is an argument so both rule sets are tested on any host. A drive or UNC path on POSIX, and a rooted path with no drive on Windows, is another platform's form and is not trusted. A drive-relative `C:x` cannot be shown inside. A Windows name ending in a dot or a space is refused as a precaution (not a verified reading of the rule: it can only refuse more).
- `resolve_inside` resolves symlinks first and then judges, so a link out of the root is refused. A root given through a link is judged by where it really is.
- `scan_directory` walks without following anything, treats a symlink, a Windows reparse point, a file or folder it cannot read and a special file such as a named pipe as findings, and returns names and kinds, never values. It uses the same scanner as the redactor.
- `stage` refuses before it writes: a bad or duplicate name (duplicates compared case-insensitively, because one platform would merge them), a secret in a source or in a name, a source that is a link or not a file, a destination that is not empty, a link, inside a git repository, or below an instruction file. A secret is never written, not even for a moment, and a final scan of what was written is a second gate. Anything created is removed on failure, and a destination that already existed stays, empty.
- `Staged.verify` hashes the tree again and lists what was edited, added, removed or replaced by a link, so a read-only auditor can be shown not to have written.

## Proof

- `python3 -m unittest tests.test_isolation`: 59 tests, OK on macOS (3.15) and Fedora (3.13, 3.14). Windows is covered by CI: symlink, mode and named-pipe tests skip where the account or platform cannot make them.
- Mutation check in a scratch copy: 111 of 111 mutants detected, one of them by a hang (reading a named pipe blocks, which is the failure the finding exists to prevent). Three more were shown equivalent and left out: the order in which created paths are removed on failure, and two `follow_symlinks=False` arguments that the link check before them already makes unreachable.
- 40 of 116 mutants survived the first pass. Most were missing tests: cleanup after a failure that happens after the write, a symlinked destination or root, a destination that is a file, names ending in a dot or a space, an unreadable folder. Eight were redundant code and were deleted, not tested: separators already folded by `normpath`, a `join` that already keeps an absolute path, a strict `realpath` that the next check covered, a sort that `scan_directory` repeats, an `unreadable` marker that an absent digest already reports, and three name rules that one rule covers.

## Mistakes worth remembering

- The first Fedora run failed 13 tests and macOS passed all of them. The Fedora host has an empty `.git` folder in `/tmp` (dated 2026-11-01, not part of this work and left alone), so every staged destination under the system temp folder is "inside a repository". The rule is right to refuse, because it treats any `.git` entry as a repository, which is the safe direction. The tests were wrong to depend on what sits above the host's temp folder. The marker names are now a parameter and the tests pass neutral ones, and only refusals are asserted for the default names. The proof is a local run with the temp folder placed under a stray `.git`, a `CLAUDE.md` and an `AGENTS.md`: 59 of 59 pass. A cross-platform run on a second host is what found it.

- A spy on `Path.write_bytes` also sees the test's own setup writes. Build the fixtures before the patch.
- A test that places the marker in the destination's parent cannot tell a parent check from an ancestor check. Put it two levels up. The same goes for a symlinked destination: the link's own folder must have no marker and the real folder above it must have one, or the follow-the-link check is not exercised.
- A mutant that reads a named pipe hangs the run. The harness counts a hang as detected, which is correct here.

## Not done here

The instruction file names default to the three the owner's global rules name; the real adapters (H1) must pass the names their clients document, read live. Windows reserved device names are not judged. A whole file is read into memory to scan it. Windows behaviour of junctions, trailing-dot names and case folding has no run on a real Windows host today (the laptop was offline): it rests on the injected-platform tests and CI. Nothing calls `stage` yet: the audit runner (S6) will.
