# SPDX-License-Identifier: AGPL-3.0-or-later
"""Process-tree control on macOS, Linux and Windows (HIVESOS.md section 4.1 items 2 and 3, RT-26 a and b).

The stubs are real processes: a parent that starts two children. Each test ends by terminating its tree, so a
failing test cannot leave sleeping processes behind.
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from hivesos import proctree
from hivesos.proctree import ProcError

WINDOWS = sys.platform == "win32"
TREE_STUB = """
import json, os, subprocess, sys, time
mode, out = sys.argv[1], sys.argv[2]
time.sleep(0.4)  # lets the adapter finish placing this process in its group or job before it starts children
kids = [subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"]) for _ in range(2)]
with open(out + ".tmp", "w") as f:
    json.dump([os.getpid()] + [k.pid for k in kids], f)
os.replace(out + ".tmp", out)
if mode == "orphan":
    sys.exit(0)
time.sleep(120)
"""
ARGS_STUB = "import json, sys; print(json.dumps(sys.argv[1:]))"
INFO_STUB = ("import json, os, sys; print(json.dumps({'cwd': os.getcwd(), 'stdin': sys.stdin.read(), "
             "'env': sorted(k for k in os.environ if k.startswith('HIVES')), 'parent_seen': 'HIVES_PARENT' in os.environ})); "
             "print('to-stderr', file=sys.stderr)")


def minimal_env(**extra):
    base = {"SYSTEMROOT": os.environ["SYSTEMROOT"]} if WINDOWS else {}
    return {**base, **extra}


def wait_for(path: Path, seconds: float = 20.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        time.sleep(0.05)
    raise AssertionError(f"{path.name} was not written within {seconds}s")


def remove_tree(path: str, seconds: float = 10.0) -> None:
    """Windows releases a finished process's working directory a moment after the process is counted as gone."""
    end = time.monotonic() + seconds
    while True:
        try:
            shutil.rmtree(path)
            return
        except PermissionError:
            if time.monotonic() >= end:
                raise
            time.sleep(0.1)


def gone(pid: int, seconds: float = 10.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if not proctree.pid_alive(pid):
            return True
        time.sleep(0.05)
    return False


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(remove_tree, str(self.dir))
        self.stub = self.dir / "tree_stub.py"
        self.stub.write_text(TREE_STUB, encoding="utf-8", newline="\n")
        self.trees = []
        self.addCleanup(self.reap)

    def reap(self) -> None:
        for t in self.trees:
            t.terminate(grace=0.2, confirm_within=10)
            t.close()

    def start(self, argv, **kw):
        kw.setdefault("env", minimal_env())
        t = proctree.start(argv, **kw)
        self.trees.append(t)
        return t

    def run_tree(self, mode):
        out = self.dir / f"pids-{mode}.json"
        t = self.start([sys.executable, str(self.stub), mode, str(out)], cwd=str(self.dir))
        return t, wait_for(out)


class TreeTests(Base):
    def test_a_running_tree_is_terminated_whole_and_termination_is_confirmed(self) -> None:
        t, pids = self.run_tree("stay")
        self.assertEqual(len(pids), 3)
        self.assertTrue(all(proctree.pid_alive(p) for p in pids))
        self.assertTrue(t.alive())
        self.assertIsNone(t.poll())
        r = t.terminate(grace=0.5, confirm_within=10)
        self.assertTrue(r.confirmed, r.detail)
        self.assertEqual(r.detail, "killed" if WINDOWS else "ended after the polite signal")  # Windows has no polite signal
        self.assertTrue(all(gone(p) for p in pids))
        self.assertFalse(t.alive())
        self.assertIsNotNone(t.poll())

    def test_children_that_outlive_their_parent_are_still_terminated(self) -> None:
        t, pids = self.run_tree("orphan")
        end = time.monotonic() + 10
        while t.poll() is None and time.monotonic() < end:  # polling also reaps the exited parent
            time.sleep(0.05)
        self.assertIsNotNone(t.poll(), "the parent should have exited")
        self.assertTrue(gone(pids[0]))
        self.assertTrue(t.alive(), "the two children keep the tree alive")
        r = t.terminate(grace=0.5, confirm_within=10)
        self.assertTrue(r.confirmed, r.detail)
        self.assertTrue(all(gone(p) for p in pids[1:]))
        self.assertFalse(t.alive())

    def test_terminating_a_tree_that_already_ended_is_confirmed_at_once(self) -> None:
        t = self.start([sys.executable, "-c", "pass"])
        end = time.monotonic() + 10
        while t.alive() and time.monotonic() < end:
            time.sleep(0.05)
        self.assertFalse(t.alive(), "alive() itself must notice that the leader finished")
        with mock.patch("os.killpg", create=True, side_effect=ProcessLookupError) as killpg:  # the group is gone
            r = t.terminate(grace=0.2, confirm_within=5)
        self.assertEqual([c.args[1] for c in killpg.call_args_list if c.args[1] != 0], [],
                         "a group that is gone must never be sent a real signal: its id may be reused")
        self.assertEqual((r.confirmed, r.detail), (True, "already ended"))
        self.assertTrue(t.terminate(grace=0.2, confirm_within=5).confirmed, "and a second call is harmless")

    def test_a_leader_that_cannot_be_collected_leaves_the_end_unconfirmed(self) -> None:
        t, pids = self.run_tree("stay")
        with mock.patch.object(t._proc, "wait", side_effect=subprocess.TimeoutExpired("x", 1)):
            r = t.terminate(grace=0.2, confirm_within=10)
        self.assertEqual(r.confirmed, False)
        self.assertIn("leader", r.detail)
        self.assertTrue(t.terminate(grace=0.2, confirm_within=10).confirmed)

    def test_a_termination_that_cannot_be_confirmed_is_reported_as_unconfirmed(self) -> None:
        t, pids = self.run_tree("stay")
        with mock.patch.object(t, "_members_alive", return_value=True):
            r = t.terminate(grace=0.1, confirm_within=0.3)
        self.assertFalse(r.confirmed)
        self.assertIn("still", r.detail)
        self.assertTrue(t.terminate(grace=0.5, confirm_within=10).confirmed)  # the real cleanup

    @unittest.skipIf(WINDOWS, "Windows ends a job at once and has no graceful signal")
    def test_a_process_that_ignores_the_polite_signal_is_killed_after_the_grace_period(self) -> None:
        code = "import signal, time, os; signal.signal(signal.SIGTERM, signal.SIG_IGN); open(os.environ['HIVES_READY'], 'w').close(); time.sleep(120)"
        ready = self.dir / "ready"
        t = self.start([sys.executable, "-c", code], env=minimal_env(HIVES_READY=str(ready)))
        end = time.monotonic() + 10
        while not ready.exists() and time.monotonic() < end:
            time.sleep(0.05)
        self.assertTrue(ready.exists())
        r = t.terminate(grace=0.3, confirm_within=10)
        self.assertTrue(r.confirmed, r.detail)
        self.assertIn("killed", r.detail)


class CloseTests(Base):
    def test_closing_a_tree_that_is_still_running_does_not_lose_control_of_it(self) -> None:
        t, pids = self.run_tree("stay")
        t.close()
        r = t.terminate(grace=0.5, confirm_within=10)
        self.assertTrue(r.confirmed, r.detail)
        self.assertNotEqual(r.detail, "already ended")
        self.assertTrue(all(gone(p) for p in pids))

    def test_a_tree_that_has_ended_can_be_closed_and_terminated_again_without_harm(self) -> None:
        t, pids = self.run_tree("stay")
        self.assertTrue(t.terminate(grace=0.5, confirm_within=10).confirmed)
        t.close()
        t.close()
        self.assertEqual(t.terminate(grace=0.2, confirm_within=5), proctree.Termination(True, "already ended"))
        self.assertFalse(t.alive())


@unittest.skipUnless(WINDOWS, "job objects exist only on Windows")
class JobObjectTests(Base):
    def launch_with_a_failing_call(self, call: str, pattern: str) -> subprocess.Popen:
        real, made = subprocess.Popen, []

        def spy(*a, **k):
            made.append(real(*a, **k))
            return made[-1]
        with mock.patch.object(subprocess, "Popen", spy), mock.patch.object(proctree._k32, call, return_value=0):
            with self.assertRaisesRegex(ProcError, pattern):
                proctree.start([sys.executable, "-c", "import time; time.sleep(120)"], env=minimal_env())
        self.assertEqual(len(made), 1)
        try:
            made[0].wait(timeout=10)
        except subprocess.TimeoutExpired:
            made[0].kill()
            self.fail("a process that could not be placed under control was left running")
        return made[0]

    def test_a_process_that_cannot_be_placed_in_a_job_is_killed_and_reported(self) -> None:
        self.launch_with_a_failing_call("AssignProcessToJobObject", "could not place pid")
        self.launch_with_a_failing_call("OpenProcess", "could not place pid")

    def test_a_job_that_cannot_be_created_is_reported_and_the_process_killed(self) -> None:
        self.launch_with_a_failing_call("CreateJobObjectW", "CreateJobObjectW failed")

    def test_a_process_that_ended_before_it_could_be_placed_is_not_an_error(self) -> None:
        real = subprocess.Popen

        def finished(*a, **k):
            p = real(*a, **k)
            p.wait(timeout=30)
            return p
        with mock.patch.object(subprocess, "Popen", finished), mock.patch.object(proctree._k32, "AssignProcessToJobObject", return_value=0):
            t = self.start([sys.executable, "-c", "pass"])
        self.assertFalse(t.alive())
        self.assertEqual(t.terminate(grace=0.2, confirm_within=5), proctree.Termination(True, "already ended"))

    def test_a_failed_job_query_or_job_termination_is_an_error_and_never_a_confirmation(self) -> None:
        t, pids = self.run_tree("stay")
        with mock.patch.object(proctree._k32, "QueryInformationJobObject", return_value=0):
            with self.assertRaisesRegex(ProcError, "QueryInformationJobObject failed"):
                t.alive()
            with self.assertRaisesRegex(ProcError, "QueryInformationJobObject failed"):
                t.terminate(grace=0.2, confirm_within=1)
        with mock.patch.object(proctree._k32, "TerminateJobObject", return_value=0):
            with self.assertRaisesRegex(ProcError, "TerminateJobObject failed"):
                t.terminate(grace=0.2, confirm_within=1)
        self.assertTrue(all(proctree.pid_alive(p) for p in pids))

    def test_a_job_that_cannot_be_queried_is_not_closed(self) -> None:
        t, pids = self.run_tree("stay")
        with mock.patch.object(proctree._k32, "QueryInformationJobObject", return_value=0):
            t.close()
        r = t.terminate(grace=0.5, confirm_within=10)
        self.assertTrue(r.confirmed, r.detail)
        self.assertNotEqual(r.detail, "already ended")
        self.assertTrue(all(gone(p) for p in pids))

    def test_starting_and_ending_many_processes_leaks_no_handles(self) -> None:
        import ctypes
        k = ctypes.WinDLL("kernel32")
        k.GetCurrentProcess.restype = ctypes.c_void_p
        k.GetProcessHandleCount.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]

        def handles() -> int:
            n = ctypes.c_ulong()
            self.assertTrue(k.GetProcessHandleCount(k.GetCurrentProcess(), ctypes.byref(n)))
            return n.value
        for _ in range(2):  # warms up lazily created handles
            proctree.start([sys.executable, "-c", "pass"], env=minimal_env()).terminate(grace=0.2, confirm_within=10)
        before = handles()
        for _ in range(15):
            t = proctree.start([sys.executable, "-c", "pass"], env=minimal_env())
            t.terminate(grace=0.2, confirm_within=10)
            t.close()
        self.assertLessEqual(handles(), before + 3)
        with mock.patch.object(proctree._k32, "AssignProcessToJobObject", return_value=0):
            for _ in range(10):  # a refused placement must not leave its job handle behind
                with self.assertRaises(ProcError):
                    proctree.start([sys.executable, "-c", "import time; time.sleep(120)"], env=minimal_env())
        self.assertLessEqual(handles(), before + 3)


class LaunchTests(Base):
    def test_rt26a_awkward_arguments_arrive_unchanged_and_no_shell_touches_them(self) -> None:
        awkward = ["has space", 'quote"inside', "semi;colon", "dollar$HOME", "percent%PATH%", "amp&pipe|redirect>less<", "caret^",
                   "single'quote", "unicode éü中文", "", "-leading-dash", "back\\slash", "trailing backslash\\"]
        out = self.dir / "args.out"
        t = self.start([sys.executable, "-c", ARGS_STUB, *awkward], stdout_path=str(out))
        end = time.monotonic() + 10
        while t.alive() and time.monotonic() < end:
            time.sleep(0.05)
        self.assertEqual(json.loads(out.read_text(encoding="utf-8")), awkward)

    def test_the_child_gets_exactly_the_environment_it_was_given(self) -> None:
        os.environ["HIVES_PARENT"] = "1"
        self.addCleanup(os.environ.pop, "HIVES_PARENT", None)
        out = self.dir / "info.out"
        t = self.start([sys.executable, "-c", INFO_STUB], env=minimal_env(HIVES_ONLY="1"), stdout_path=str(out))
        end = time.monotonic() + 10
        while t.alive() and time.monotonic() < end:
            time.sleep(0.05)
        info = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual((info["env"], info["parent_seen"]), (["HIVES_ONLY"], False))

    def test_standard_input_comes_from_a_file_output_goes_to_private_files_and_the_directory_is_honored(self) -> None:
        task = self.dir / "task.txt"
        task.write_text("the task text", encoding="utf-8", newline="\n")
        out, err = self.dir / "o.txt", self.dir / "e.txt"
        work = self.dir / "work"
        work.mkdir()
        t = self.start([sys.executable, "-c", INFO_STUB], cwd=str(work), stdin_path=str(task), stdout_path=str(out), stderr_path=str(err))
        end = time.monotonic() + 10
        while t.alive() and time.monotonic() < end:
            time.sleep(0.05)
        info = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(info["stdin"], "the task text")
        self.assertEqual(os.path.realpath(info["cwd"]), os.path.realpath(work))
        self.assertIn("to-stderr", err.read_text(encoding="utf-8"))
        if not WINDOWS:
            self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(err.stat().st_mode), 0o600)

    @unittest.skipIf(WINDOWS, "POSIX file modes")
    def test_an_existing_log_with_open_permissions_is_made_private(self) -> None:
        out = self.dir / "old.log"
        out.write_text("old", encoding="utf-8")
        os.chmod(out, 0o644)
        t = self.start([sys.executable, "-c", "print('x')"], stdout_path=str(out))
        end = time.monotonic() + 10
        while t.alive() and time.monotonic() < end:
            time.sleep(0.05)
        self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o600)
        self.assertEqual(out.read_text(encoding="utf-8").strip(), "x")

    @unittest.skipIf(WINDOWS, "POSIX file modes")
    def test_a_new_log_is_private_from_the_instant_it_is_created(self) -> None:
        out = self.dir / "new.log"
        old_umask = os.umask(0o022)
        try:
            with mock.patch("os.fchmod"):  # without the later chmod, only the creation mode protects the file
                t = self.start([sys.executable, "-c", "pass"], stdout_path=str(out))
        finally:
            os.umask(old_umask)
        t.terminate(grace=0.2, confirm_within=10)
        self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o600)

    def test_a_program_that_cannot_be_started_raises_and_leaves_nothing_behind(self) -> None:
        for argv in (["definitely-not-a-program-xyz"], ["echo hi && echo there"], [], [sys.executable, 5], [None], "not a list"):
            with self.assertRaises(ProcError, msg=str(argv)):
                proctree.start(argv, env=minimal_env())

    def test_the_reason_for_a_refused_argument_list_is_clear(self) -> None:
        for bad in ([], [sys.executable, 5], [None], "not a list", ("", 3)):
            with self.assertRaisesRegex(ProcError, "non-empty list of strings", msg=repr(bad)):
                proctree.start(bad, env=minimal_env())

    @unittest.skipIf(WINDOWS, "counts POSIX file descriptors")
    def test_starting_and_ending_many_processes_leaks_no_file_descriptors(self) -> None:
        def open_fds() -> int:
            return len(os.listdir("/dev/fd"))
        task = self.dir / "t.txt"
        task.write_text("x", encoding="utf-8")
        before = open_fds()
        for i in range(15):
            t = proctree.start([sys.executable, "-c", "pass"], env=minimal_env(), stdin_path=str(task),
                               stdout_path=str(self.dir / "o.txt"), stderr_path=str(self.dir / "e.txt"))
            t.terminate(grace=0.2, confirm_within=10)
            t.close()
        self.assertLessEqual(open_fds(), before + 1)

    def test_a_missing_input_file_is_refused_before_anything_starts(self) -> None:
        with self.assertRaises(ProcError):
            proctree.start([sys.executable, "-c", "pass"], env=minimal_env(), stdin_path=str(self.dir / "nope.txt"))


class PidTests(unittest.TestCase):
    @unittest.skipIf(WINDOWS, "POSIX signals")
    def test_a_pid_we_may_not_signal_still_counts_as_alive_and_a_missing_one_does_not(self) -> None:
        with mock.patch("os.kill", side_effect=PermissionError):
            self.assertTrue(proctree.pid_alive(1234))
        with mock.patch("os.kill", side_effect=ProcessLookupError):
            self.assertFalse(proctree.pid_alive(1234))
        with mock.patch("os.killpg", side_effect=PermissionError):
            t = proctree.start([sys.executable, "-c", "import time; time.sleep(30)"], env=minimal_env())
            try:
                self.assertTrue(t._members_alive())
            finally:
                pass
        t.terminate(grace=0.2, confirm_within=10)


    def test_pid_alive(self) -> None:
        self.assertTrue(proctree.pid_alive(os.getpid()))
        self.assertFalse(proctree.pid_alive(2**30))
        self.assertFalse(proctree.pid_alive(0))
        self.assertFalse(proctree.pid_alive(-5))


if __name__ == "__main__":
    unittest.main()
