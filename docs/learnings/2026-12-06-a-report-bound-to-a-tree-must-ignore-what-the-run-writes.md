# Conformance report: a report bound to a tree must ignore what the run writes, and must never write into it

Date: 2026-12-06. Release plan item C3. Code: `conformance/report.py`, `conformance/__main__.py`, `conformance/runner.py`. Tests: `tests/test_conformance.py`.

## Trap

The report has to be bound to the snapshot it ran on, so a later reader can tell the results belong to this code. Six things break that:

- Running the evals imports the code, and Python writes `__pycache__` files as it goes. A hash of the whole tree taken before the run never matches one taken after it.
- The first version let the report be written anywhere and left its path out of the tree hash. `--json HIVESOS.md` then replaced the specification with JSON and still exited 0. The second version compared the path by spelling, so on the case-insensitive macOS file system `HIVESOS.md` under a differently cased repository path still got through.
- A hash over the report is not a signature. Anyone can edit a report and reseal it, so a verifier that only rechecks the hash passes a resealed `live: true`, a `LIVE_PASS`, an empty `--require-all` run or a pass with no checks.
- Failure messages carry values the fixture produced at run time, and those can hold a path that names the account or a credential. A scrub of known paths and environment credentials missed paths in quoted form, credentials not in the environment, and the console.
- A real run that recorded a failed check and then hung was reported `NOT_RUN`, because the timeout path dropped what the run had recorded.
- A stale bytecode cache can make the run execute older code than the files it hashes.

## Why the obvious fix was wrong

`hivesos.workspace.snapshot` already hashes a tree, but it skips top-level names only, so nested `__pycache__` and `.DS_Store` files flip the digest on every run. Using the git commit instead would miss uncommitted files, which are exactly what a local run tests. Excluding the report's own path from the hash, the first fix, is what let the report overwrite a source file unnoticed. Scrubbing run-time values, the second fix, is a list of things to remove, and such a list is never complete.

## Working approach

1. `report.tree` walks with `hivesos.isolation._walk` (no links followed), skips the ignored top-level directories and any `__pycache__`, `*.pyc` or `.DS_Store`, streams each file through `hashlib.file_digest`, and frames the result with `workspace.Snapshot.digest`. A symlink or unreadable file raises, because its content cannot be bound.
2. The report may only be written outside the repository or under its ignored `generated/` directory, so the tree never needs an exclusion. The repository is found by file identity (`os.path.samestat`) on every ancestor of the path, not by spelling. The parent is resolved and the leaf is not, so a link at the leaf is refused instead of followed. It is written through `tempfile.mkstemp` in the target directory and `os.replace`, and a failed write exits 2 naming only the error kind.
3. The tree is hashed before and after the run. A difference, or a tree that cannot be read after the run, is a recorded problem and exits 1.
4. The report and the console carry no run-time value (owner decision): checks and planted faults are numbered, and each problem is one fixed code such as `real: check-failed` or `control-not-detected: control-2`. Rerun an eval locally to see its values.
5. `verify` recomputes the hash and then everything a resealer could fake but not make consistent: the shapes, the version, `live` false, every status one of `FAKE_PASS`, `FAIL` or `NOT_RUN`, rows that are exactly the evals the arguments select, each row consistent and its fixture source in the tree with the same hash, the counts, the exit status, and the tree. It returns any problem the report recorded.
6. The release run uses a fresh clone of the audited commit and `python3 -B`, so no bytecode cache exists that could stand in for the hashed source.

## An incident while building it

The test for refusing `--json HIVESOS.md` was written first, as the project requires, and pointed at the real repository. Its red run executed the old code, which did exactly what the test forbids: it replaced `HIVESOS.md` with a report and created a file named `--require-all` in the repository root. Both were found by the next run (the spec parse failed), the spec was restored from `HEAD` (it had no local edits) and the stray file was deleted. The tests now aim at a scratch tree that stands in for the repository, the command-line tests run in a scratch copy of the repository with `-B`, and a test checks that they do.

## Proof

`python3 -B -m conformance --require-all --json <scratch>/conformance-report.json` exits 0 with 27 `FAKE_PASS`, `verify` on the written file returns `[]`, and the report holds no home directory path. On the final tree the suite passes on macOS (Python 3.15), Fedora (3.13 and 3.14) and Windows 11 (3.13), and the report gives one tree digest and `verify` `[]` on macOS and Fedora. The Windows report step on the final tree is `NOT_RUN` (the laptop went offline mid-run); one revision earlier it gave the shared digest and `verify` `[]`. Mutation check in one harness run, in scratch copies with no bytecode cache, after a passing baseline, counting a kill only on a reported test failure: 62 of 62 killed. Audit rounds 1 and 2 (Opus 69 and 70, Sol 56 and 59 of 100) found the problems above.

## Rules that came out of it

- A test of a "refuses to overwrite" rule must never aim at real files. Its red run executes the very bug it describes.
- Bind to a tree by hashing before and after the run, and write the report somewhere the hash never looks, instead of excluding it.
- Judge whether a path is inside a directory by file identity, not by spelling. Case-insensitive file systems and links make spelling lie.
- A content hash proves integrity, not origin. A verifier also checks every invariant a resealer would have to keep consistent.
- For an artifact that may be shared, export an allowlist of fixed codes, not scrubbed free text.
- A failure recorded before a timeout is a completed failure.
