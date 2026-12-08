# SPDX-License-Identifier: AGPL-3.0-or-later
"""Process-tree control on macOS, Linux and Windows (HIVESOS.md section 4.1 items 2 and 3, RT-26 a and b).

The stubs are real processes: a parent that starts two children. Each test ends by terminating its tree, so a
failing test cannot leave sleeping processes behind.
"""
import json
import os
import shutil
import signal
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

ROOT = Path(__file__).resolve().parent.parent
WINDOWS = sys.platform == "win32"
LINUX = sys.platform.startswith("linux")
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


@unittest.skipUnless(LINUX, "the supervisor is the Linux form of the adapter")
class SupervisorTests(Base):
    """One test per rule of the supervisor that the platform-neutral tests above do not reach."""

    def until(self, what, seconds: float = 20.0) -> None:
        end = time.monotonic() + seconds
        while not what():
            self.assertLess(time.monotonic(), end, "timed out")
            time.sleep(0.05)

    def output(self, argv, env) -> str:
        out = self.dir / "out.txt"
        t = self.start(argv, env=env, stdout_path=str(out))
        self.until(lambda: not t.alive())
        return out.read_text(encoding="utf-8")

    def test_the_client_gets_the_given_environment_and_nothing_the_interpreter_adds(self) -> None:
        # no locale is set, which makes a Python supervisor set LC_CTYPE for itself
        self.assertEqual(self.output([shutil.which("env")], {"HIVES_ONLY": "1"}), "HIVES_ONLY=1\n")

    def test_the_client_does_not_inherit_the_report_pipe(self) -> None:
        held = self.output([sys.executable, "-c", "import os; print(sum(os.path.exists(f'/proc/self/fd/{n}') for n in range(3, 200)))"], minimal_env())
        self.assertEqual(held.strip(), "0")

    def test_the_exit_code_is_the_clients_own_including_a_signal(self) -> None:
        for code, want in (("import sys; sys.exit(3)", 3), ("import os, signal; os.kill(os.getpid(), signal.SIGKILL)", -signal.SIGKILL)):
            t = self.start([sys.executable, "-c", code])
            self.until(lambda: not t.alive())
            self.assertEqual(t.poll(), want)

    def test_a_program_that_cannot_be_started_is_named_with_its_cause(self) -> None:
        with self.assertRaisesRegex(ProcError, "cannot start 'definitely-not-a-program-xyz'.*No such file") as raised:
            proctree.start(["definitely-not-a-program-xyz"], env=minimal_env())
        self.assertNotIsInstance(raised.exception, proctree.StartUnconfirmed)  # the supervisor said so: nothing started

    def test_a_supervisor_that_cannot_become_a_subreaper_starts_nothing(self) -> None:
        r, w = os.pipe()
        self.addCleanup(os.close, r)
        self.addCleanup(os.close, w)
        libc = mock.Mock()
        libc.prctl.return_value = -1
        with mock.patch.object(proctree.ctypes, "CDLL", return_value=libc), mock.patch.object(proctree.subprocess, "Popen") as popen:
            proctree._supervise(w, ["true"])
        self.assertRegex(os.read(r, 4096).decode("utf-8"), r"^f .*PR_SET_CHILD_SUBREAPER was refused\n$")
        popen.assert_not_called()

    def test_a_supervisor_that_never_reports_leaves_the_start_unconfirmed_and_is_told_to_end_its_tree(self) -> None:
        real, made = subprocess.Popen, []

        def silent(command, **k):
            made.append(real([sys.executable, "-c", "import time; time.sleep(120)"], **k))
            return made[-1]
        started = time.monotonic()
        with mock.patch.object(subprocess, "Popen", silent), mock.patch.object(proctree, "READY_WAIT", 0.5):
            with self.assertRaisesRegex(proctree.StartUnconfirmed, "did not say it started the client"):
                proctree.start([sys.executable, "-c", "pass"], env=minimal_env())
        self.assertLess(time.monotonic() - started, 20, "the wait for the supervisor is not bounded")
        self.assertEqual(made[0].wait(timeout=10), -signal.SIGUSR1)  # a stand-in with no handler: the signal that ends a tree

    def test_a_client_whose_start_report_never_arrives_is_ended_and_the_start_is_unconfirmed(self) -> None:
        real, made, pidfile = subprocess.Popen, [], self.dir / "client.pid"
        client = f"import os, time; open({str(pidfile)!r}, 'w').write(str(os.getpid())); time.sleep(120)"
        deaf = ("import os, sys\n"  # the real supervisor, except that its `r` line is lost
                f"sys.path.insert(0, {str(ROOT)!r})\n"
                "from hivesos import proctree\n"
                "write = os.write\n"
                "os.write = lambda fd, data: len(data) if data.startswith(b'r ') else write(fd, data)\n"
                "proctree._supervise(int(sys.argv[1]), sys.argv[2:])")

        def swallow(command, **k):  # command: python, -I, -S, proctree.py, descriptor, then the client's argument list
            made.append(real([sys.executable, "-c", deaf, *command[4:]], **k))
            return made[-1]
        self.addCleanup(lambda: pidfile.exists() and proctree.pid_alive(int(pidfile.read_text())) and os.kill(int(pidfile.read_text()), signal.SIGKILL))
        with mock.patch.object(subprocess, "Popen", swallow), mock.patch.object(proctree, "READY_WAIT", 3.0):
            with self.assertRaises(ProcError) as raised:
                proctree.start([sys.executable, "-c", client], env=minimal_env())
        self.assertTrue(gone(int(pidfile.read_text(encoding="utf-8")), 10), "the client was left running")
        self.assertIsInstance(raised.exception, proctree.StartUnconfirmed)
        self.assertEqual(made[0].wait(timeout=10), 0)

    def test_a_failure_line_is_believed_only_if_the_supervisor_then_ends_cleanly(self) -> None:
        real, made = subprocess.Popen, []

        def forged(command, **k):  # a process of the tree wrote the line first, and the supervisor does not end
            code = ("import os, signal, time; signal.signal(signal.SIGUSR1, signal.SIG_IGN); "
                    f"os.write({k['pass_fds'][0]}, b'f forged\\n'); time.sleep(120)")
            made.append(real([sys.executable, "-c", code], **k))
            return made[-1]
        self.addCleanup(lambda: made and (made[0].kill(), made[0].wait()))
        with mock.patch.object(subprocess, "Popen", forged), mock.patch.object(proctree, "REAP_WAIT", 1.0):
            with self.assertRaisesRegex(proctree.StartUnconfirmed, "forged"):
                proctree.start([sys.executable, "-c", "pass"], env=minimal_env())

    def test_a_lost_supervisor_is_never_a_success_or_a_confirmation_and_nothing_is_signalled(self) -> None:
        t, pids = self.run_tree("stay")
        self.addCleanup(lambda: [os.kill(p, signal.SIGKILL) for p in pids if proctree.pid_alive(p)])
        t._proc.kill()
        t._proc.wait(timeout=10)
        self.assertNotIn(t.poll(), (None, 0))
        self.assertTrue(t.alive(), "an end nobody saw is not an end")
        started = time.monotonic()
        with mock.patch("os.killpg") as killpg, mock.patch("os.kill") as kill:
            r = t.terminate(grace=30, confirm_within=30)
        self.assertEqual((r.confirmed, r.detail), (False, "the supervisor ended without saying the tree is empty"))
        self.assertLess(time.monotonic() - started, 10, "there is nothing to wait for")
        self.assertEqual((killpg.call_args_list, kill.call_args_list), ([], []), "an id nobody holds may belong to another process now")
        t.close()
        self.assertFalse(t.terminate(grace=0.2, confirm_within=1).confirmed)

    def leftover(self, grandchild: str):
        """A client that exits at once and leaves a child in its own session running `grandchild`, once that child says it is ready."""
        ready = self.dir / "ready"
        child = f"import os, signal, sys, time\n{grandchild}\nopen({str(ready)!r}, 'w').close()\ntime.sleep(120)"
        parent = f"import subprocess, sys; subprocess.Popen([sys.executable, '-c', {child!r}], start_new_session=True)"
        t = self.start([sys.executable, "-c", parent])
        self.until(ready.exists)
        self.until(lambda: t.poll() is not None)
        return t

    def test_a_leftover_is_asked_to_end_once_before_it_is_killed(self) -> None:
        said = self.dir / "asked"
        # the handler records each signal, then takes a moment over its cleanup before it ends
        t = self.leftover(f"def asked(*a):\n    os.write(os.open({str(said)!r}, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), b'x')\n"
                          "    time.sleep(0.5)\n    os._exit(0)\nsignal.signal(signal.SIGTERM, asked)")
        r = t.terminate(grace=5, confirm_within=10)
        self.assertEqual((r.confirmed, r.detail, said.read_text(encoding="utf-8")), (True, "ended after the polite signal", "x"))

    def test_a_supervisor_that_ends_cleanly_but_says_nothing_more_is_not_a_success(self) -> None:
        real = subprocess.Popen

        def mute(command, **k):  # it reports a started client and ends with status 0, nothing else
            return real([sys.executable, "-c", f"import os; os.write({k['pass_fds'][0]}, b'r 1\\n')"], **k)
        with mock.patch.object(subprocess, "Popen", mute):
            t = self.start([sys.executable, "-c", "pass"])
        t._proc.wait(timeout=30)
        self.assertEqual((t.poll(), t.alive()), (1, True))
        self.assertFalse(t.terminate(grace=0.2, confirm_within=1).confirmed)

    def test_an_end_report_written_from_inside_the_tree_is_not_a_confirmation(self) -> None:
        pidfile = self.dir / "forger.pid"
        forge = ("import os, time\n"  # a process of the tree writes `e` into its supervisor's report pipe
                 "sup = os.getppid()\n"
                 "fd = int(open(f'/proc/{sup}/cmdline', 'rb').read().split(b'\\0')[4])\n"
                 "os.write(os.open(f'/proc/{sup}/fd/{fd}', os.O_WRONLY), b'f x\\ne\\n')\n"
                 f"open({str(pidfile) + '.tmp'!r}, 'w').write(str(os.getpid()))\n"
                 f"os.replace({str(pidfile) + '.tmp'!r}, {str(pidfile)!r})\n"
                 "time.sleep(120)")
        t = self.start([sys.executable, "-c", forge])
        client = wait_for(pidfile)
        self.addCleanup(lambda: proctree.pid_alive(client) and os.kill(client, signal.SIGKILL))
        self.assertTrue(t.alive(), "a report from inside the tree ended it")
        r = t.terminate(grace=2, confirm_within=10)
        self.assertTrue(r.confirmed, r.detail)
        self.assertTrue(gone(client, 5), "a confirmed end left the client running")
        self.assertEqual(t.poll(), -signal.SIGTERM, "what the supervisor said after the forged lines was not heard")

    def test_a_launcher_that_ignores_sigchld_still_gets_the_clients_exit_code(self) -> None:
        old = signal.signal(signal.SIGCHLD, signal.SIG_IGN)  # inherited by whatever is started now
        try:
            t = self.start([sys.executable, "-c", "import time; time.sleep(0.5); raise SystemExit(7)"])
        finally:
            signal.signal(signal.SIGCHLD, old)
        self.until(lambda: not t.alive())
        self.assertEqual(t.poll(), 7)

    def test_a_later_child_with_the_clients_old_pid_cannot_replace_its_exit_code(self) -> None:
        read, write = os.pipe()
        self.addCleanup(os.close, read)
        waits = iter([(77, 7 << 8), (77, 0)])  # the client, then an adopted process that was given its pid

        def waitpid(*_):
            for item in waits:
                return item
            raise ChildProcessError
        libc = mock.Mock()
        libc.prctl.return_value = 0
        with mock.patch.object(proctree.ctypes, "CDLL", return_value=libc), mock.patch.object(proctree.signal, "signal"), \
                mock.patch.object(proctree.subprocess, "Popen", return_value=mock.Mock(pid=77, returncode=None)), \
                mock.patch.object(proctree.os, "waitpid", waitpid):
            proctree._supervise(write, ["x"])
        os.close(write)
        self.assertEqual(os.read(read, 4096), b"r 77\nx 7\ne\n")

    def test_a_pid_the_kernel_does_not_call_our_child_is_never_listed(self) -> None:
        mine = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        self.addCleanup(mine.wait)
        self.addCleanup(mine.kill)
        self.assertIn(mine.pid, proctree._children())
        with mock.patch.object(proctree.os, "listdir", return_value=["1"]):  # a /proc of another pid namespace lists pids that are not ours
            self.assertEqual(proctree._children(), [])

    def test_the_supervisor_leaves_without_interpreter_shutdown(self) -> None:
        real, marker = subprocess.Popen, self.dir / "shut-down"
        slow = ("import atexit, runpy, sys\n"  # the real supervisor script, with something for a shutdown to run
                f"atexit.register(lambda: open({str(marker)!r}, 'w').close())\n"
                f"runpy.run_path({str(ROOT / 'hivesos' / 'proctree.py')!r}, run_name='__main__')")

        def watched(command, **k):
            return real([sys.executable, "-c", slow, *command[4:]], **k)
        with mock.patch.object(subprocess, "Popen", watched):
            t = self.start([sys.executable, "-c", "pass"])
        self.assertEqual(t._proc.wait(timeout=30), 0)
        self.assertFalse(marker.exists(), "a signal arriving during shutdown could kill a supervisor that had finished")

    def test_a_leftover_that_ignores_the_polite_signal_is_killed(self) -> None:
        t = self.leftover("signal.signal(signal.SIGTERM, signal.SIG_IGN)")
        r = t.terminate(grace=0.3, confirm_within=10)
        self.assertEqual((r.confirmed, r.detail, t.alive()), (True, "killed", False))

    def test_a_launcher_with_over_a_thousand_open_files_can_still_start_a_tree(self) -> None:
        import resource
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        if hard != resource.RLIM_INFINITY and hard < 2048:
            self.skipTest("the hard limit on open files is too low")
        resource.setrlimit(resource.RLIMIT_NOFILE, (max(soft, 2048), hard))
        self.addCleanup(resource.setrlimit, resource.RLIMIT_NOFILE, (soft, hard))
        held = []
        self.addCleanup(lambda: [os.close(fd) for fd in held])
        while not held or held[-1] < 1100:  # the report pipe then gets a number select() cannot take
            held.append(os.open(os.devnull, os.O_RDONLY))
        t = self.start([sys.executable, "-c", "pass"])
        self.until(lambda: not t.alive())
        self.assertEqual(t.poll(), 0)

    def test_a_tree_whose_launcher_is_gone_is_still_supervised(self) -> None:
        out = self.dir / "launched.json"
        client = ("import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], start_new_session=True); "
                  "time.sleep(1)")  # it exits after the launcher is gone, so the supervisor reports into a closed pipe
        launcher = ("import json, os, sys\nfrom hivesos import proctree\n"
                    f"t = proctree.start([sys.executable, '-c', {client!r}], env=dict(os.environ))\n"
                    f"open({str(out)!r}, 'w').write(json.dumps(t.pid))\nos._exit(0)")
        subprocess.run([sys.executable, "-c", launcher], cwd=str(Path(__file__).resolve().parent.parent), check=True, timeout=30)
        supervisor = wait_for(out)
        self.addCleanup(lambda: proctree.pid_alive(supervisor) and os.kill(supervisor, signal.SIGUSR1))
        time.sleep(2)  # past the client's exit
        self.assertTrue(proctree.pid_alive(supervisor), "the supervisor died when nobody could hear it")
        os.kill(supervisor, signal.SIGUSR1)
        self.assertTrue(gone(supervisor), "the supervisor did not end its tree")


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

    def test_a_process_that_cannot_be_resumed_is_killed_and_reported(self) -> None:
        self.launch_with_a_failing_call("CreateToolhelp32Snapshot", "could not resume pid")  # 0 is not a snapshot with threads
        self.launch_with_a_failing_call("OpenThread", "could not resume pid")
        self.launch_with_a_failing_call("ResumeThread", "could not resume pid")  # 0: no thread was suspended
        with mock.patch.object(proctree._k32, "ResumeThread", return_value=0xFFFFFFFF):  # (DWORD) -1
            with self.assertRaisesRegex(ProcError, "could not resume pid"):
                proctree.start([sys.executable, "-c", "import time; time.sleep(120)"], env=minimal_env())

    def test_a_thread_of_another_process_is_never_resumed(self) -> None:
        with mock.patch.object(proctree._k32, "ResumeThread") as resume:
            self.launch_with_a_failing_call("GetProcessIdOfThread", "could not resume pid")  # 0 is not the client
        resume.assert_not_called()

    def test_a_thread_left_suspended_is_not_a_started_client(self) -> None:
        with mock.patch.object(proctree._k32, "ResumeThread", return_value=2):
            with self.assertRaisesRegex(ProcError, "could not resume pid"):
                proctree.start([sys.executable, "-c", "import time; time.sleep(120)"], env=minimal_env())

    def test_a_job_that_cannot_be_ended_after_a_failed_resume_leaves_the_start_unconfirmed(self) -> None:
        real, made = subprocess.Popen, []

        def spy(*a, **k):
            made.append(real(*a, **k))
            return made[-1]
        self.addCleanup(lambda: made and made[0].kill())
        with mock.patch.object(subprocess, "Popen", spy), mock.patch.object(proctree._k32, "ResumeThread", return_value=2), \
                mock.patch.object(proctree._k32, "TerminateJobObject", return_value=0):
            with self.assertRaises(proctree.StartUnconfirmed):
                proctree.start([sys.executable, "-c", "import time; time.sleep(120)"], env=minimal_env())

    def test_a_job_that_cannot_be_created_is_reported_and_the_process_killed(self) -> None:
        self.launch_with_a_failing_call("CreateJobObjectW", "CreateJobObjectW failed")

    def test_a_process_that_ended_before_it_could_be_placed_is_not_an_error(self) -> None:
        real = subprocess.Popen

        def finished(*a, **k):  # something else ended it before it was placed
            p = real(*a, **k)
            p.kill()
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
