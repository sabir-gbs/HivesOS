# An empty process group is not an ended tree

Date: 2026-12-08. Audit finding M-12, on top of the 1.0.0-rc.1 candidate `5eda60e`. Code: `hivesos/proctree.py`. Eval: `tests/test_tree_qualification.py`. Tests: `SupervisorTests` and `JobObjectTests` in `tests/test_proctree.py`.

## Trap

`terminate()` asked the process group whether anything was left. Codex starts its shell tools with `setsid`, so the group read as empty while they still ran, the end was reported as confirmed, and the broker freed a slot under a live process. The obvious fix is to walk parent ids and kill every descendant found. On Windows the matching shortcut said a real client starts too slowly to have a child before the job is assigned.

## Why the obvious fix was wrong

- An orphan is reparented away when its parent exits, so a walk cannot find a double-forked daemon, and a walk that finds nothing proves nothing.
- A race is not closed by the other side usually being slow.

## Working approach

- Linux: one supervisor per tree, a child subreaper. Orphans come back to it, so `waitpid` failing with `ECHILD` is the kernel saying nothing is left. It says so over a private pipe and only that report confirms an end. It kills only its direct children, whose pids cannot be reused before it collects them, layer by layer.
- Windows: create suspended, assign to the job, resume. `Popen` keeps no thread handle, so the thread is found in a toolhelp snapshot. Our job allows no breakaway, which holds even when an inner job does.
- macOS: nothing was changed. The SDK headers show `NOTE_TRACK` unsupported since 10.5 and no subreaper, and launchd kills only a job's process group. Partial containment was not built, because it could not qualify the platform.
- The eval came first. On Windows it holds the assignment back for two seconds, so the window is certainly open and no luck is involved.
- A helper process is a new way to fail. Its death means unconfirmed: the slot stays held and nothing is signalled, because the ids may be someone else's by then (spec section 5).

## What review of the first version caught

- It killed the client's group after losing the supervisor, which is the id reuse hazard of finding M-07.
- It waited with `select.select`, which raises for a descriptor above 1023 and would have orphaned a client that had already started. `select.poll` has no such limit.

## Proof

- Before the change, 5 of the eval's 8 cases failed on macOS and on Fedora: surviving processes, a freed slot, and a confirmed end after the proof was lost. The 3 Windows cases were skipped on both.
- Linux (Fedora, Python 3.13 and 3.14): `python -m unittest discover -s tests -t .` ran 1429 tests, OK, 10 skipped. `python -m conformance --require-all`: 27 FAKE_PASS, exit 0. `specgen --check`: exit 0. The eval with the process-tree tests passed 20 of 20 repeats and left no process behind.
- Mutation check of the supervisor in a scratch copy with the bytecode cache off: 21 of 21 killed. One survivor on the way (an unbounded wait for a silent supervisor) led to a stronger test.
- macOS (Python 3.15): 1429 tests, OK, 23 skipped, 5 expected failures, which are the eval's POSIX cases. Conformance 27 FAKE_PASS.
- Windows: NOT_RUN. A run of the Windows branch against a fake `kernel32` showed the call order and the error paths only.

## Not covered

- Windows: written and not run. The test laptop was offline.
- Neither real client was started. Whether one hands work to an already running service is unknown, and containment covers descendants only.
- Codex on Windows: its `elevated` sandbox starts a command runner with `CreateProcessWithLogonW`, whose documentation says nothing about job membership, and the `mxc` sandbox was not examined.

## Reusable rules

- Confirm an end only from something a process cannot leave: a subreaper's `ECHILD`, or a job's live count.
- Force a race open in the test instead of hoping to hit it.
- Decide what the death of a new helper process means before writing it.

## Sources, read 2026-12-08 UTC

- https://man7.org/linux/man-pages/man2/PR_SET_CHILD_SUBREAPER.2const.html (15:51:07)
- https://man7.org/linux/man-pages/man2/wait.2.html (15:51:08)
- https://learn.microsoft.com/en-us/windows/win32/procthread/process-creation-flags (15:51:09)
- https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects and .../nested-jobs (15:51:11)
- https://learn.microsoft.com/en-us/windows/win32/api/winbase/nf-winbase-createprocesswithlogonw (15:51:12)
- https://raw.githubusercontent.com/openai/codex/rust-v0.174.0/codex-rs/core/src/spawn.rs (15:51:33)
- https://learn.chatgpt.com/docs/windows/windows-sandbox.md (15:51:47)
- macOS 27 SDK `usr/include/sys/event.h`, `man 5 launchd.plist` (local, read in this task)
