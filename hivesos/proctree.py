# SPDX-License-Identifier: AGPL-3.0-or-later
"""Process-tree control for macOS, Linux and Windows: the one platform adapter of HIVESOS.md section 4.1 item 3.

start() runs an argument list with no shell, in its own group (POSIX) or job object (Windows). terminate() ends the
whole tree, including children that outlive their parent, and says whether the end was confirmed. A slot is released
only on a confirmed end (section 5), so an unconfirmed end is reported as unconfirmed and never rounded up.

Sources, all read on 2026-12-02 and recorded in docs/api-references/:
- POSIX: subprocess start_new_session calls setsid() in the child, so the child leads a new group whose id is its pid.
  os.killpg(pgid, sig) signals the group, and signal 0 only tests that it exists.
- Windows: CreateJobObjectW, OpenProcess, AssignProcessToJobObject, TerminateJobObject, QueryInformationJobObject
  (class 1, JOBOBJECT_BASIC_ACCOUNTING_INFORMATION, whose ActiveProcesses counts live members), GetExitCodeProcess
  and CloseHandle. Windows 8 and later accept a process that is already in another job, because jobs nest.

Known limits, each with its upgrade path:
- shortcut: the Windows job is assigned right after the process starts, so a child spawned in that first instant
  escapes it. Real provider CLIs start far slower than that. Upgrade: create the process suspended and resume it
  after assignment, if an escape is ever observed.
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
POLL = 0.05
REAP_WAIT = 5.0  # an empty group means the leader is gone, so reaping it takes moments


class ProcError(Exception):
    """A process could not be started or placed under control."""


@dataclass(frozen=True)
class Termination:
    confirmed: bool
    detail: str


if WINDOWS:
    import ctypes
    from ctypes import wintypes

    PROCESS_TERMINATE = 0x0001
    PROCESS_SET_QUOTA = 0x0100
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259
    JOB_OBJECT_BASIC_ACCOUNTING = 1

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
            if proc.poll() is not None:  # it already ended: nothing is left to control
                self.close()
            else:
                self._abort(f"could not place pid {proc.pid} in a job object: {ctypes.WinError(err)}")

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
    """Run argv with exactly this environment, no shell, and files (or nothing) for the three standard streams."""
    if not isinstance(argv, (list, tuple)) or not argv or not all(isinstance(a, str) for a in argv):
        raise ProcError("argv must be a non-empty list of strings")
    fds: list[int] = []
    try:
        def stream(path: str | None, write: bool):
            if path is None:
                return subprocess.DEVNULL
            fds.append(_open(path, write=write))
            return fds[-1]

        extra = {} if WINDOWS else {"start_new_session": True}
        proc = subprocess.Popen(list(argv), env=dict(env), cwd=cwd, shell=False, close_fds=True,
                                stdin=stream(stdin_path, False), stdout=stream(stdout_path, True),
                                stderr=stream(stderr_path, True), **extra)
    except (OSError, ValueError) as e:
        raise ProcError(f"cannot start {argv[0]!r}: {e}") from e
    finally:
        for fd in fds:
            os.close(fd)
    try:
        return _WindowsTree(proc) if WINDOWS else _PosixTree(proc)
    except BaseException:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        raise
