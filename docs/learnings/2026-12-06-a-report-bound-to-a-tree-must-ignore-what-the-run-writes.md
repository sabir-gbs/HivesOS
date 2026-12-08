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
- A resealed row could name a source file that does not exist and leave out its hash: both sides of the comparison were missing, so they matched.
- A fixture whose code under test called `sys.exit(0)` ended the whole `--require-all` run with exit 0, the later evals unrun and no report.
- An exception whose `__str__` raised killed the scenario thread inside its own handler. Only the passed checks were left, so the eval was `FAKE_PASS`.
- Two path checks around a report file still left a gap between the last check and the write.
- A report could be edited, resealed and still print `verified`, and a row relabelled from a failed check to `NOT_RUN` passed.
- Free text survived in the host fields, the time stamp and a repeated JSON key. A `print` in code under test went straight to the console.
- Only the documentation asked for `-B -E -S` and a fresh clone. A run in a used checkout could execute stale bytecode and still verify.
- A failed check was formatted before it was recorded, so a value whose `repr` hung turned a failure into `NOT_RUN`.
- Silencing the run command was not enough: the verify command also imports the checkout, and an error class made at run time can be named anything.
- RT-27 was fixed to build its own child environment while RT-21 still passed the caller's to its child.
- The run printed only the hash of the report body, which looks like the digest the release check wants and is not.
- A crash was named before it was recorded. An error class whose metaclass raises on its name killed the scenario thread, and the eval was `FAKE_PASS`.
- The bytecode guard missed a linked `__pycache__` and `-X pycache_prefix`, and the release check had no guard at all.

## Why the obvious fix was wrong

`hivesos.workspace.snapshot` already hashes a tree, but it skips top-level names only, so nested `__pycache__` and `.DS_Store` files flip the digest on every run. Using the git commit instead would miss uncommitted files, which are exactly what a local run tests. Excluding the report's own path from the hash, the first fix, is what let the report overwrite a source file unnoticed. Scrubbing run-time values, the second fix, is a list of things to remove, and such a list is never complete.

## Working approach

1. `report.tree` walks with `hivesos.isolation._walk` (no links followed), skips the ignored top-level directories and any `__pycache__`, `*.pyc` or `.DS_Store`, streams each file through `hashlib.file_digest`, and frames the result with `workspace.Snapshot.digest`. A symlink or unreadable file raises, because its content cannot be bound.
2. The command writes no report file. `--json -` prints the report to stdout, so there is no output path to judge and nothing in the tree it could replace (owner decision, 2026-12-07). Capture it outside the checkout.
3. The tree is hashed before and after the run. A difference, or a tree that cannot be read after the run, is a recorded problem and exits 1.
4. The report and the console carry no run-time value (owner decision): checks and planted faults are numbered, and each problem is one fixed code such as `real: check-failed` or `control-not-detected: control-2`, and so is each refusal on stderr (`unknown-eval`, `snapshot-unbindable`). Rerun an eval locally to see its values.
5. `verify` (`python3 -m conformance.report PATH`, prints `consistent`) recomputes the hash and then everything a resealer could fake but not make consistent: a closed set of fields, a fixed grammar for the host and time stamp, the version, `live` false, every status one of `FAKE_PASS`, `FAIL` or `NOT_RUN`, rows that are exactly the evals the arguments select, each row one the checkout's own fixture registry can produce with a status that follows from its problems, the counts, the exit status, and the tree. A repeated JSON key makes the file unreadable.
6. A consistent report is not proof of a run. The release check pins the file: `--expected-sha256 DIGEST` with the digest from the record of whoever ran the evals (owner decision, 2026-12-07).
7. The release run uses a fresh clone of the audited commit and `python3 -B -E -S`, so no bytecode cache or inherited Python setting can stand in for the hashed source. On Windows the capture needs cmd or PowerShell 7.4 or newer (https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.core/about/about_redirection, read 2026-12-07).
8. A scenario that raises `SystemExit`, or an error that cannot be formatted, has crashed, and the run goes on. Descriptors 1 and 2 point at the null device in both commands while the code under test runs, and an error prints as its built-in class.
9. The release run and the release check refuse to start without `-B -E -S`, with `-X pycache_prefix`, or with a compiled file or `__pycache__` entry in the tree. The run prints the SHA-256 of the exact bytes it wrote.
10. A failure is recorded first, as a fixed text, and described second. The class name is read through `type.__dict__["__name__"]`, because a metaclass property also answers `type.__getattribute__`. A fixture's child process gets `support.stub_env()`, never the caller's environment.
11. Limit (owner decision, 2026-12-07): the report generator and the release check are part of the code they report on, and the run is not sandboxed: that code runs with the evaluator's user rights and environment, and the tree hash does not see writes outside the hashed files. Output printed at import time, before the commands silence it, reaches the console. The pin proves which bytes the evaluator captured, not that hostile code behaved. Review of the commit covers that.

## An incident while building it

The test for refusing `--json HIVESOS.md` was written first, as the project requires, and pointed at the real repository. Its red run executed the old code, which did exactly what the test forbids: it replaced `HIVESOS.md` with a report and created a file named `--require-all` in the repository root. Both were found by the next run (the spec parse failed), the spec was restored from `HEAD` (it had no local edits) and the stray file was deleted. The tests now aim at a scratch tree that stands in for the repository, the command-line tests run in a scratch copy of the repository with `-B`, and a test checks that they do.

## Proof

`python3 -B -E -S -m conformance --require-all --json - > <outside>/conformance-report.json` exits 0 with 27 `FAKE_PASS`, `python3 -B -E -S -m conformance.report --expected-sha256 DIGEST` on that file prints `verified` and exits 0, and the report holds no home directory path. On 2026-12-07 the suite passed on macOS (Python 3.12, 3.13 and 3.15) and Fedora (3.13 and 3.14), where a release run in the tree the suite had just used was refused with `bytecode-cache-present`, and the report gave one tree digest on macOS and Fedora. No run on a real Windows host: the test laptop was offline, so Windows is covered by CI. Mutation check in one harness run, in scratch copies with no bytecode cache and `-E -S`, after a passing baseline, counting a kill only on a reported test failure: 138 of 138 killed. Earlier runs left survivors, each killed by one more case: a loosely written time stamp, a traceback escaping the scenario thread, a stray `.pyc` outside `__pycache__`, and a missing `-B` that the new pycache-prefix check had hidden. Audit rounds 1 to 3 of the first cycle (Opus 69, 70 and 79, Sol 56, 59 and 60 of 100) and the three rounds of the second (Opus 79 and 85, then a report that did not count because its stated total differed from its scores; Sol 54, 60 and 65) found the problems above. Neither cycle passed. The fixes made after the last round are not audited.

## Rules that came out of it

- A test of a "refuses to overwrite" rule must never aim at real files. Its red run executes the very bug it describes.
- Bind to a tree by hashing before and after the run, and capture the report outside the tree instead of excluding it.
- Judge whether a path is inside a directory by file identity, not by spelling. Case-insensitive file systems and links make spelling lie.
- A content hash proves integrity, not origin. A verifier also checks every invariant a resealer would have to keep consistent.
- For an artifact that may be shared, export an allowlist of fixed codes, not scrubbed free text.
- A failure recorded before a timeout is a completed failure.
- A verifier judges each claim against what it holds itself (the registry, the tree), never against another field of the same report. Two missing values compare equal.
- A command that only prints cannot overwrite anything. Removing a write beats guarding it.
- An error handler must record the failure even when formatting the error fails.
- Where a hash cannot prove origin, pin it from outside the artifact.
- Code under test that exits is a crash of its scenario, not the end of the harness.
- A condition a release depends on is checked by the command, not only written in the procedure.
- Record the failure, then format it: formatting runs the code under test.
- When one entry point is hardened, grep for the others that import the same code.
- In an error handler, the first statement records a literal. Anything read from the error, its class name included, runs code that can raise.
