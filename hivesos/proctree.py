# SPDX-License-Identifier: AGPL-3.0-or-later
"""Process-tree control for macOS, Linux and Windows: the one platform adapter of HIVESOS.md section 4.1 item 3.

start() runs an argument list with no shell, under the platform's containment. terminate() ends the whole tree, including children that
outlive their parent, and says whether the end was confirmed. A slot is released only on a confirmed end (section 5), so an unconfirmed
end is reported as unconfirmed and never rounded up. What contains the tree differs:

- Linux: a supervisor process per tree (this file run as a script) that is a child subreaper. Every orphaned descendant is reparented to
  it, whatever session or group it moved to, so "the supervisor has no child left" means the whole tree ended. Only that report,
  followed by the supervisor's own clean exit, confirms.
- Windows: a job object. The process is created suspended, placed in the job and then resumed, so its first child is born inside.
- macOS: a process group only. A descendant that starts its own session leaves it, and macOS has no subreaper and no fork tracking, so
  the end of a tree cannot be confirmed there (tests/test_tree_qualification.py marks those cases as expected failures).

Sources, read on 2026-12-02 and 2026-12-08 and recorded in docs/api-references/:
- POSIX: subprocess start_new_session calls setsid() in the child, so the child leads a new group whose id is its pid.
  os.killpg(pgid, sig) signals the group, and signal 0 only tests that it exists.
- Linux: prctl(PR_SET_CHILD_SUBREAPER), waitid with WNOWAIT to tell a child of ours from any other pid, and waitpid, which fails with
  ECHILD once no child is left.
- Windows: CreateJobObjectW, OpenProcess, AssignProcessToJobObject, TerminateJobObject, QueryInformationJobObject
  (class 1, JOBOBJECT_BASIC_ACCOUNTING_INFORMATION, whose ActiveProcesses counts live members), GetExitCodeProcess
  and CloseHandle. The CREATE_SUSPENDED creation flag, with CreateToolhelp32Snapshot, Thread32First, Thread32Next, OpenThread,
  GetProcessIdOfThread and ResumeThread to resume it. Windows 8 and later accept a process that is already in another job, because jobs nest.

A start that may have left a process running raises StartUnconfirmed, never a plain ProcError: its slot stays held (section 5).

Known limits, each with its upgrade path:
- Containment covers descendants. Work a tree asks an already running service or daemon to do for it (cron, systemd, a container engine,
  Win32_Process.Create, a task scheduler) is not part of the tree on any platform.
- The Linux supervisor is not a security boundary: a process of the same user that sets out to attack it can. One that is killed or
  stopped (the out-of-memory killer, say) leaves the end unconfirmed: the slot stays held and the tree keeps running until an operator
  ends it. Upgrade: PR_SET_PDEATHSIG, so the client at least dies with its supervisor.
- On Linux the supervisor is started with the client's environment, so a dynamic loader variable in it acts on the supervisor too.
- A descendant in its own session whose parent still runs gets no polite signal on Linux: it is killed after the grace period.
- shortcut: the Windows job has no kill-on-close flag and is unnamed, so a broker that crashes leaves its trees
  running and unreachable. That matches POSIX, where a new session survives its launcher, and the crash-recovery
  stage (S5) adds a named job so a new broker can reattach.
- shortcut: pid_alive trusts a pid until it is reused, and on Windows a process it may not open reads as gone.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Mapping, Sequence

WINDOWS = sys.platform == "win32"
LINUX = sys.platform.startswith("linux")
POLL = 0.05
READY_WAIT = 30.0  # the Linux supervisor is a bare interpreter: this is far more than it needs to start the client
REAP_WAIT = 5.0  # an empty group means the leader is gone, so reaping it takes moments


class ProcError(Exception):
    """A process could not be started or placed under control."""


class StartUnconfirmed(ProcError):
    """A start that may have left a process running. Never a refusal: the broker holds the lease."""


@dataclass(frozen=True)
class Termination:
    confirmed: bool
    detail: str


if LINUX:
    import ctypes
    import select

    PR_SET_CHILD_SUBREAPER = 36  # linux/prctl.h

if WINDOWS:
    import ctypes
    from ctypes import wintypes

    PROCESS_TERMINATE = 0x0001
    PROCESS_SET_QUOTA = 0x0100
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    JOB_OBJECT_BASIC_ACCOUNTING = 1
    CREATE_SUSPENDED = 0x00000004
    TH32CS_SNAPTHREAD = 0x00000004
    THREAD_SUSPEND_RESUME = 0x0002
    THREAD_QUERY_LIMITED_INFORMATION = 0x0800
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    class _ThreadEntry(ctypes.Structure):  # THREADENTRY32
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ThreadID", wintypes.DWORD),
                    ("th32OwnerProcessID", wintypes.DWORD), ("tpBasePri", wintypes.LONG), ("tpDeltaPri", wintypes.LONG),
                    ("dwFlags", wintypes.DWORD)]

    class _Accounting(ctypes.Structure):  # JOBOBJECT_BASIC_ACCOUNTING_INFORMATION
        _fields_ = [("TotalUserTime", ctypes.c_longlong), ("TotalKernelTime", ctypes.c_longlong),
                    ("ThisPeriodTotalUserTime", ctypes.c_longlong), ("ThisPeriodTotalKernelTime", ctypes.c_longlong),
                    ("TotalPageFaultCount", wintypes.DWORD), ("TotalProcesses", wintypes.DWORD),
                    ("ActiveProcesses", wintypes.DWORD), ("TotalTerminatedProcesses", wintypes.DWORD)]

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _k32.CreateJobObjectW.argtypes, _k32.CreateJobObjectW.restype = [ctypes.c_void_p, wintypes.LPCWSTR], wintypes.HANDLE
    _k32.OpenProcess.argtypes, _k32.OpenProcess.restype = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE
    _k32.AssignProcessToJobObject.argtypes, _k32.AssignProcessToJobObject.restype = [wintypes.HANDLE, wintypes.HANDLE], wintypes.BOOL
    _k32.TerminateJobObject.argtypes, _k32.TerminateJobObject.restype = [wintypes.HANDLE, wintypes.UINT], wintypes.BOOL
    _k32.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    _k32.QueryInformationJobObject.restype = wintypes.BOOL
    _k32.GetExitCodeProcess.argtypes, _k32.GetExitCodeProcess.restype = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)], wintypes.BOOL
    _k32.CloseHandle.argtypes, _k32.CloseHandle.restype = [wintypes.HANDLE], wintypes.BOOL
    _k32.CreateToolhelp32Snapshot.argtypes, _k32.CreateToolhelp32Snapshot.restype = [wintypes.DWORD, wintypes.DWORD], wintypes.HANDLE
    _k32.Thread32First.argtypes, _k32.Thread32First.restype = [wintypes.HANDLE, ctypes.POINTER(_ThreadEntry)], wintypes.BOOL
    _k32.Thread32Next.argtypes, _k32.Thread32Next.restype = [wintypes.HANDLE, ctypes.POINTER(_ThreadEntry)], wintypes.BOOL
    _k32.OpenThread.argtypes, _k32.OpenThread.restype = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE
    _k32.GetProcessIdOfThread.argtypes, _k32.GetProcessIdOfThread.restype = [wintypes.HANDLE], wintypes.DWORD
    _k32.ResumeThread.argtypes, _k32.ResumeThread.restype = [wintypes.HANDLE], wintypes.DWORD

    def _resume(pid: int) -> bool:
        """Resume the threads of a process created suspended. True when a thread was suspended and now runs. Popen keeps no thread
        handle, so the thread is found in a snapshot."""
        snapshot = _k32.CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0)
        if snapshot == INVALID_HANDLE_VALUE:
            return False
        resumed = False
        try:
            entry = _ThreadEntry(dwSize=ctypes.sizeof(_ThreadEntry))
            more = _k32.Thread32First(snapshot, ctypes.byref(entry))
            while more:
                if entry.th32OwnerProcessID == pid:
                    thread = _k32.OpenThread(THREAD_SUSPEND_RESUME | THREAD_QUERY_LIMITED_INFORMATION, False, entry.th32ThreadID)
                    if thread:
                        try:
                            if _k32.GetProcessIdOfThread(thread) == pid:  # the id may have passed to another thread since the snapshot
                                before = _k32.ResumeThread(thread)
                                if before > 1:  # still suspended, or the call failed: (DWORD) -1
                                    return False
                                resumed = resumed or before == 1
                        finally:
                            _k32.CloseHandle(thread)
                more = _k32.Thread32Next(snapshot, ctypes.byref(entry))
        finally:
            _k32.CloseHandle(snapshot)
        return resumed


def pid_alive(pid: int) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    if WINDOWS:
        h = _k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h:
            return False
        try:
            code = wintypes.DWORD()
            return bool(_k32.GetExitCodeProcess(h, ctypes.byref(code))) and code.value == STILL_ACTIVE
        finally:
            _k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class Tree:
    """A started process and everything it starts."""

    def __init__(self, proc: subprocess.Popen) -> None:
        self._proc = proc
        self.pid = proc.pid

    def poll(self) -> int | None:
        return self._proc.poll()

    def alive(self) -> bool:
        self._proc.poll()  # reaps the leader so a finished leader is never counted
        return self._members_alive()

    def terminate(self, *, grace: float = 5.0, confirm_within: float = 10.0) -> Termination:
        self._proc.poll()
        if not self._members_alive():
            return Termination(True, "already ended")
        if self._polite() and self._wait_gone(grace):
            return self._reaped("ended after the polite signal")
        self._force()
        if self._wait_gone(confirm_within):
            return self._reaped("killed")
        return Termination(False, f"processes are still running {confirm_within}s after the kill")

    def _reaped(self, detail: str) -> Termination:
        """Confirm only once the leader itself can be collected, so poll() agrees with the group being empty."""
        try:
            self._proc.wait(timeout=REAP_WAIT)
        except subprocess.TimeoutExpired:
            return Termination(False, f"the group is empty but its leader was not collected within {REAP_WAIT}s")
        return Termination(True, detail)

    def _wait_gone(self, seconds: float) -> bool:
        end = time.monotonic() + seconds
        while True:
            self._proc.poll()
            if not self._members_alive():
                return True
            if time.monotonic() >= end:
                return False
            time.sleep(POLL)

    def close(self) -> None:
        pass

    def _members_alive(self) -> bool:
        raise NotImplementedError

    def _polite(self) -> bool:
        return False

    def _force(self) -> None:
        raise NotImplementedError


class _PosixTree(Tree):
    def __init__(self, proc: subprocess.Popen) -> None:
        super().__init__(proc)
        self._pgid = proc.pid  # start_new_session made the child its own group leader

    def _members_alive(self) -> bool:
        try:
            os.killpg(self._pgid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    def _signal(self, sig: int) -> None:
        try:
            os.killpg(self._pgid, sig)
        except ProcessLookupError:
            pass

    def _polite(self) -> bool:
        self._signal(signal.SIGTERM)
        return True

    def _force(self) -> None:
        self._signal(signal.SIGKILL)


class _LinuxTree(Tree):
    """A tree under its own supervisor (_supervise). An end is confirmed by the supervisor's `e` and its clean exit, never by either alone:
    a process of the tree can write into the report pipe, and a supervisor can die."""

    def __init__(self, proc: subprocess.Popen, report: int) -> None:
        super().__init__(proc)
        self._report: int | None = report
        self._buffer = b""
        self._client = 0  # the client's pid, which is also its group id
        self._code: int | None = None
        self._empty = False
        os.set_blocking(report, False)
        waiting = select.poll()  # not select(), which cannot take a descriptor above 1023
        waiting.register(report, select.POLLIN)
        end = time.monotonic() + READY_WAIT
        while not self._client:
            if self._report is None or not waiting.poll(max(0.0, end - time.monotonic()) * 1000):
                self._hang_up()
                raise StartUnconfirmed("the supervisor did not say it started the client")
            self._read()

    def _hang_up(self) -> None:
        if self._report is not None:
            os.close(self._report)
            self._report = None

    def _read(self) -> None:
        """Take in what the supervisor has said. The pipe is closed once nothing more can be learned."""
        while self._report is not None:
            try:
                data = os.read(self._report, 4096)
            except BlockingIOError:
                return
            *lines, self._buffer = (self._buffer + data).split(b"\n")
            for line in lines:
                kind, _, rest = line.partition(b" ")
                if kind == b"r":
                    self._client = int(rest)
                elif kind == b"x":
                    self._code = int(rest)
                elif kind == b"e":
                    self._empty = True
                elif kind == b"f" and not self._client:
                    self._hang_up()
                    raise ProcError(rest.decode("utf-8", errors="replace"))
            if not data:
                self._hang_up()

    def close(self) -> None:
        self._read()  # picks up a final report not yet read; the pipe of a tree that still runs stays open

    def poll(self) -> int | None:
        self._read()
        if self._code is None and self._proc.poll() is not None:
            self._read()  # it may have said so just before it ended
            if self._code is None:
                return self._proc.returncode or 1  # the supervisor was lost: never a success, and terminate() will not confirm
        return self._code

    def terminate(self, *, grace: float = 5.0, confirm_within: float = 10.0) -> Termination:
        lost = self._proc.poll() is not None  # asked first, so everything it wrote before it ended is read next
        if lost and self._members_alive():  # nothing says what is left or whose those ids are now, so nothing is signalled (section 5)
            return Termination(False, "the supervisor ended without saying the tree is empty")
        return super().terminate(grace=grace, confirm_within=confirm_within)

    def _members_alive(self) -> bool:
        ended = self._proc.poll() == 0  # asked first, so everything it wrote before it ended is read next
        self._read()
        return not (ended and self._empty)

    def _polite(self) -> bool:
        self._proc.send_signal(signal.SIGTERM)  # does nothing once the supervisor is collected, so a reused pid is never signalled
        return True

    def _force(self) -> None:
        self._proc.send_signal(signal.SIGUSR1)


def _send(send, target: int, sig: int) -> None:  # type: ignore[no-untyped-def]
    try:
        send(target, sig)
    except (ProcessLookupError, PermissionError):  # gone, or not ours to signal: the tree stays unconfirmed while it lives
        pass


def _children() -> list[int]:
    """The direct children of this process. The kernel is asked about each pid, so no other process is ever listed, whatever /proc says,
    and a child's pid cannot be reused until its parent collects it.

    The waitid check is all that stands between the kill loop and every process of this user. Change or mutate it only where signals
    cannot leave a sandbox (a PID namespace or a container), never on a machine anyone uses."""
    found = []
    for name in os.listdir("/proc"):
        if name.isdigit():
            try:
                os.waitid(os.P_PID, int(name), os.WEXITED | os.WNOHANG | os.WNOWAIT)
            except ChildProcessError:
                continue
            found.append(int(name))
    return found


def _supervise(report: int, argv: Sequence[str]) -> None:
    """The Linux supervisor, run by start() as its own process, one per tree.

    As a child subreaper it inherits every orphaned descendant, so having no child left means the whole tree ended. Over `report` it says
    `r <pid>` (the client started) or `f <why>`, then `x <code>` (the client's exit code) and `e` (nothing is left). SIGTERM asks the
    client to end and SIGUSR1 kills. Only direct children are killed: a deeper one becomes direct when its parent dies.
    """
    asked: set[int] = set()

    def say(line: str) -> None:
        try:
            os.write(report, (line + "\n").encode("utf-8", errors="replace"))
        except OSError:
            pass  # the launcher is gone: the tree is still supervised

    try:
        if ctypes.CDLL(None, use_errno=True).prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), "PR_SET_CHILD_SUBREAPER was refused")
        signal.signal(signal.SIGCHLD, signal.SIG_DFL)  # an ignored SIGCHLD is inherited, and the kernel then drops exit statuses
        for sig in (signal.SIGTERM, signal.SIGUSR1):
            signal.signal(sig, lambda number, frame: asked.add(number))
        with open("/proc/self/environ", "rb") as f:  # exactly what start() passed: the interpreter may have changed its own copy
            env = dict(item.split(b"=", 1) for item in f.read().split(b"\0") if b"=" in item)
        client = subprocess.Popen(list(argv), env=env, start_new_session=True)
    except (OSError, ValueError) as e:
        say("f " + str(e).replace("\n", " "))
        return
    say(f"r {client.pid}")
    while True:
        try:
            while True:
                pid, status = os.waitpid(-1, os.WNOHANG)
                if pid == 0:
                    break
                if client.returncode is None and pid == client.pid:  # a later child may be given the same pid
                    client.returncode = os.waitstatus_to_exitcode(status)
                    say(f"x {client.returncode}")
        except ChildProcessError:
            say("e")
            return
        if signal.SIGUSR1 in asked:
            for child in _children():
                _send(os.kill, child, signal.SIGKILL)
        elif signal.SIGTERM in asked:
            asked.discard(signal.SIGTERM)  # asked once
            if client.returncode is None:
                _send(os.killpg, client.pid, signal.SIGTERM)
            else:
                for child in _children():
                    _send(os.kill, child, signal.SIGTERM)
        time.sleep(POLL)


class _WindowsTree(Tree):
    def __init__(self, proc: subprocess.Popen) -> None:
        super().__init__(proc)
        self._job = _k32.CreateJobObjectW(None, None)
        if not self._job:
            self._abort(f"CreateJobObjectW failed: {ctypes.WinError(ctypes.get_last_error())}")
        h = _k32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, proc.pid)
        assigned = bool(h) and bool(_k32.AssignProcessToJobObject(self._job, h))
        err = ctypes.get_last_error()
        if h:
            _k32.CloseHandle(h)
        if not assigned:
            if proc.poll() is None:
                self._abort(f"could not place pid {proc.pid} in a job object: {ctypes.WinError(err)}")
            self.close()  # it already ended: nothing is left to control
        elif not _resume(proc.pid) and proc.poll() is None:
            why = f"could not resume pid {proc.pid} after placing it in the job: {ctypes.WinError(ctypes.get_last_error())}"
            try:
                self._force()  # the job: whatever ran of the client, and anything it started
                ended = self._wait_gone(REAP_WAIT)
            except ProcError:
                ended = False
            if not ended:
                raise StartUnconfirmed(why)
            self._abort(why)

    def _abort(self, why: str) -> None:
        self.close()  # start() kills the process, since no tree took ownership of it
        raise ProcError(why)

    def _members_alive(self) -> bool:
        if not self._job:
            return False
        info = _Accounting()
        if not _k32.QueryInformationJobObject(self._job, JOB_OBJECT_BASIC_ACCOUNTING, ctypes.byref(info), ctypes.sizeof(info), None):
            raise ProcError(f"QueryInformationJobObject failed: {ctypes.WinError(ctypes.get_last_error())}")
        return info.ActiveProcesses > 0

    def _force(self) -> None:
        if self._job and not _k32.TerminateJobObject(self._job, 1):
            raise ProcError(f"TerminateJobObject failed: {ctypes.WinError(ctypes.get_last_error())}")

    def close(self) -> None:
        """Release the job handle, but only once the job is empty: a handle still needed stays open, so a tree whose end was not confirmed can still be terminated."""
        if not self._job:
            return
        try:
            if self._members_alive():
                return
        except ProcError:
            return
        _k32.CloseHandle(self._job)
        self._job = None


def _open(path: str, *, write: bool) -> int:
    flags = (os.O_WRONLY | os.O_CREAT | os.O_TRUNC if write else os.O_RDONLY) | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags, 0o600)
    if write and not WINDOWS:
        os.fchmod(fd, 0o600)  # a log may hold task text, so it is private even if the file already existed
    return fd


def start(argv: Sequence[str], *, env: Mapping[str, str], cwd: str | None = None, stdin_path: str | None = None,
          stdout_path: str | None = None, stderr_path: str | None = None) -> Tree:
    """Run argv with exactly this environment, no shell, and files (or nothing) for the three standard streams. On Linux the process
    started here is the tree's supervisor, which starts argv (see _supervise); on Windows argv is created suspended."""
    if not isinstance(argv, (list, tuple)) or not argv or not all(isinstance(a, str) for a in argv):
        raise ProcError("argv must be a non-empty list of strings")
    fds: list[int] = []
    report: int | None = None
    try:
        def stream(path: str | None, write: bool):
            if path is None:
                return subprocess.DEVNULL
            fds.append(_open(path, write=write))
            return fds[-1]

        command = list(argv)
        extra: dict = {"creationflags": CREATE_SUSPENDED} if WINDOWS else {"start_new_session": True}
        if LINUX:
            report, say = os.pipe()
            fds.append(say)  # closed here after the start, so a supervisor that dies reads as end of file
            command = [sys.executable, "-I", "-S", __file__, str(say), *command]
            extra["pass_fds"] = (say,)
        proc = subprocess.Popen(command, env=dict(env), cwd=cwd, shell=False, close_fds=True,
                                stdin=stream(stdin_path, False), stdout=stream(stdout_path, True),
                                stderr=stream(stderr_path, True), **extra)
    except (OSError, ValueError) as e:
        if report is not None:
            os.close(report)
        raise ProcError(f"cannot start {argv[0]!r}: {e}") from e
    finally:
        for fd in fds:
            os.close(fd)
    try:
        if report is not None:
            return _LinuxTree(proc, report)
        return _WindowsTree(proc) if WINDOWS else _PosixTree(proc)
    except BaseException as e:
        if report is not None:
            proc.send_signal(signal.SIGUSR1)  # ends whatever it started; unlike a kill of the supervisor, nothing is orphaned
            try:
                proc.wait(timeout=REAP_WAIT)
            except subprocess.TimeoutExpired:
                pass  # it stays, as the parent of what is left
        elif not isinstance(e, StartUnconfirmed) and proc.poll() is None:
            proc.kill()
            proc.wait()
        if report is not None and isinstance(e, ProcError):
            # "it did not start" is believed like an end: only from a supervisor that then ended cleanly, as the tree can write the pipe
            kind = StartUnconfirmed if isinstance(e, StartUnconfirmed) or proc.returncode != 0 else ProcError
            raise kind(f"cannot start {argv[0]!r}: {e}") from e
        raise


if __name__ == "__main__":  # the Linux supervisor: this file, the report descriptor, then the client's argument list
    _supervise(int(sys.argv[1]), sys.argv[2:])
    os._exit(0)  # no interpreter shutdown, which restores default signal actions: a late request must not turn a clean end into a killed one
