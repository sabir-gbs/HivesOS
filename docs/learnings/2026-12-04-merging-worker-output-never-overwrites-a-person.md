# Merging worker output: stop on a conflict, check on a copy, write once, roll back

Date: 2026-12-04. Stage S4 workspace component, runtime eval RT-06 on temporary directories. Code: `hivesos/workspace.py`, plus a `skip` argument on `isolation._walk`. Tests: `tests/test_workspace.py`, `WriteScopeTests` in `tests/test_broker.py`.

## Trap

Four ways to bring a worker's output into a working tree look fine and each loses work or hides a failure:

- Copy the worker's files over the tree. A file the person edited after the task started is overwritten without a word.
- Let two workers race on one file and merge afterwards. The loser's work is gone, or a textual merge produces code nobody ran.
- Run the regression suite on the worker's copy. That copy does not hold the person's own edits, so the suite proves nothing about the tree that will exist.
- Run the suite in the target and undo on failure. The person's tree is broken while the suite runs, and a check that edits files edits the deliverable.

## Why the obvious fix was wrong

"Dirty" cannot be known from file contents alone. A tree with no version control history cannot tell an uncommitted edit from a committed one. What it can know is whether a file differs from the audited base the worker started on. Any such difference is treated as the person's change, and a patch that touches it stops.

## Working approach

1. The base of a task is a snapshot: one SHA-256 per regular file, plus one digest for the tree. Every worker copy is built from the source only after the source is proven equal to the base (`materialize`), so all workers and auditors see the same bytes.
2. A patch records, per file, the hash it was made on and the new bytes (or a deletion). A change outside the work package's write scope refuses the whole patch.
3. Writers of one file are serialized by the store, not by the merge. Each file becomes a resource scope with a limit of one (`claim_writes`), so a second writer queues. Scopes are sorted and granted together, so a writer of two files cannot deadlock with another.
4. `integrate` plans first and writes nothing on any conflict. It reports every conflict, not the first: `dirty`, `protected`, `stale` (made on another base), `overlap` (two patches on one file that are not stacked), `blocked` (a file would have to be a folder).
5. The merged candidate is built in a scratch directory from what is on disk now, so it includes the person's edits. The caller's regression suite runs there. A check result must be a list or tuple of names, so a bare `True`, `None` or string can never read as a pass. A candidate that a check edited is refused before failures are even read.
6. The target is planned again just before the write, because a person may have typed while the suite ran. Then each file is written through a unique temporary name and one rename. Any failure, including an interrupt, restores every file, its mode and every folder it made.

## Rules that came out of it

- A deletion of a file that was created by an earlier patch in the same merge is a no-op, not a delete of a missing file.
- A name that a failed exclusive create refused is not ours. Track a temporary file only after the create succeeded, or the cleanup deletes someone else's file.
- Compare names case-insensitively for overlap and for twins on disk, even on a case-sensitive disk. It can only refuse more.
- Check the scratch and destination directories by real path, after links are resolved, or a link into the tree defeats the check.
- A test that edits the target before building the worker copy tests the wrong thing: `materialize` correctly refuses. Build the worker first, then edit.

## Proof

- 82 tests in `tests/test_workspace.py` and 5 in `tests/test_broker.py`: 670 in all, OK on macOS (3.15) and Fedora (3.13 and 3.14), `specgen --check` exit 0.
- Mutation check in a scratch copy: 141 mutants, 136 killed. Five survivors are equivalent and are not tested: a Windows-only mode branch on a POSIX host, a copy loop over two sets that are equal by an earlier check, a type check that a hex pattern already makes, a second look with a constant argument, and a line swap.
- Bugs the tests and mutants found: a delete of a file that never existed; a cleanup that would have removed a file whose temporary name was taken; redundant code that no test could reach (a per-patch set, a membership guard, a parent filter, a trailing newline in the digest), which was deleted.

## Not done here

- Links are refused, not carried. File modes are not carried in a patch. The candidate is a full copy. Nothing locks the target between the second look and the write. The real adapters should use a git worktree and a patch file, and pass the version-control dirty list as `protected`.
- RT-06 itself stays NOT_RUN until the fixture runner (S8) drives these pieces through the broker with fake adapters.
